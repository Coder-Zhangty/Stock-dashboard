import asyncio
import json
from datetime import datetime, timezone

import msgpack
import pytest
from fastapi.testclient import TestClient

from app.api.routes import realtime_market as routes
from app.core.config import settings
from app.schemas.market_series import OHLCVBar, StandardOHLCV
from app.services import realtime_market as market_stream
from app.services.realtime_market import BAR_CLOSE, TICK_UPDATE, Feed, Gateway, GapExpired, feed_key, wire_frame
from app.services.realtime_studies import StudyPool, packet
from tests.test_phase8_cloud import HEADERS, cloud_app, sign_up

STEP = 300_000
START = 1_800_000_000_000


def bar(stamp, close=105, volume=1):
    return OHLCVBar(timestamp=stamp, open=100, high=max(104, close), low=min(99, close), close=close, volume=volume)


def series(*bars):
    return StandardOHLCV(symbol="BTC-USDT", market="CRYPTO", timeframe="5m", source="binance",
                          adjustment="unadjusted", volume_unit="base_asset", bars=bars or [bar(START - STEP)])


def test_ticks_coalesce_sequence_close_reverse_and_gap_replay():
    feed = Feed(1, feed_key("BTC-USDT", "CRYPTO", "5m"))
    feed.bootstrap(series(), START)
    feed.source_ready()
    feed.trade(1, START + 100, 101.02, .125)
    feed.trade(1, START + 100, 101.02, .125)
    feed.trade(2, START + 130, 98.02, .5)
    feed.trade(3, START + 145, 103.02, .25)
    feed.flush()
    assert feed.seq == 1 and feed.published.volume == .875
    feed.flush()
    assert feed.seq == 1
    feed.trade(4, START + STEP, 104.03, 1.375)
    feed.trade(5, START + STEP * 2, 107.01, 2)
    feed.flush()
    frames = feed.replay(0, feed.epoch)
    unpacked = [msgpack.unpackb(value) for value in frames]
    assert [row[2] for row in unpacked] == [1, 2, 3, 4]
    assert [row[4] & 1 for row in unpacked] == [TICK_UPDATE, BAR_CLOSE, BAR_CLOSE, TICK_UPDATE]
    assert unpacked[1][5:] == [10102, 10302, 9802, 10302, 87500000]
    assert len(frames[-1]) <= 48
    assert feed.snapshot().bars[-1].timestamp == START + STEP * 2
    assert feed.replay(2, feed.epoch) == frames[2:]
    with pytest.raises(GapExpired):
        feed.replay(2, "old-epoch")


def test_wire_preserves_values_off_the_compact_price_grid():
    item = bar(START, 103.125, 2.125e-9)
    row = msgpack.unpackb(wire_frame(3, 300, 52, item, BAR_CLOSE))
    assert row[4] & 1 and not row[4] & 16 and not row[4] & 32
    assert row[8:] == [item.close, item.volume]


@pytest.mark.asyncio
async def test_equity_bridge_uses_session_opening_and_restarts_on_upstream_gap(monkeypatch):
    monkeypatch.setattr(settings, "realtime_equity_ws", "wss://quotes.example.local")
    monkeypatch.setattr(settings, "realtime_equity_bearer", "fixture-token")
    monkeypatch.setattr(settings, "realtime_equity_markets", "US")
    opening = int(datetime(2026, 11, 27, 14, 30, tzinfo=timezone.utc).timestamp() * 1000)
    tick = int(datetime(2026, 11, 27, 15, 45, tzinfo=timezone.utc).timestamp() * 1000)
    monkeypatch.setattr(market_stream.time, "time", lambda: tick / 1000)
    later = opening + 3_600_000
    subscription = {"symbol": "NVDA", "market": "US", "timeframe": "1H", "adjustment": "unadjusted"}
    snapshots = [
        {"type": "snapshot", **subscription, "seq": 10, "forming": later,
         "bars": [[opening, 100, 112, 98, 105, 1000], [later, 105, 109, 103, 104, 321]]},
        {"type": "bar", "seq": 11, "closed": False, "bar": [later, 105, 110, 102, 108, 450]},
        {"type": "bar", "seq": 13, "closed": False, "bar": [later, 105, 110, 102, 108, 500]},
    ]

    class Socket:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def send(self, wire):
            assert json.loads(wire) == {"type": "subscribe", **subscription, "count": 390}

        async def recv(self):
            return json.dumps(snapshots.pop(0))

    def upstream(url, **kwargs):
        assert url == settings.realtime_equity_ws
        assert kwargs["additional_headers"] == {"Authorization": "Bearer fixture-token"}
        return Socket()

    monkeypatch.setattr(market_stream, "connect", upstream)
    feed = Feed(1, feed_key("NVDA", "US", "1H"))
    with pytest.raises(market_stream.InterruptedFeed, match="sequence gap"):
        await market_stream._equities(feed)
    assert feed.ready and feed.snapshot().bars[0].timestamp == opening
    feed.flush()
    assert feed.published.close == 108 and feed.snapshot().volume_unit == "shares"
    invalid = {"closed": True, "bar": [later, 105, 110, 102, 108, 450]}
    with pytest.raises(market_stream.InterruptedFeed, match="session"):
        market_stream.equity_candle(feed, invalid, tick)


def test_websocket_snapshot_and_binary_gap_endpoint_share_journal(cloud_app):
    routes_app = cloud_app
    routes_app.include_router(routes.router)

    async def fixture(feed):
        feed.bootstrap(series(), START)
        feed.candle(bar(START), False)
        feed.flush()
        feed.source_ready()
        await asyncio.sleep(.1)
        feed.candle(bar(START, 106), True)
        feed.candle(bar(START + STEP, 107), False)
        feed.flush()
        await asyncio.Future()

    routes_app.state.market_stream = Gateway(fixture)
    routes_app.state.live_studies = StudyPool()
    with TestClient(routes_app) as web:
        path = "/api/v1/market/stream?symbol=BTC-USDT&market=CRYPTO&timeframe=5m"
        with web.websocket_connect(path) as socket:
            message = socket.receive_json()
            snapshot = socket.receive_json() if message["type"] == "waiting" else message
            assert snapshot["type"] == "snapshot"
            assert snapshot["forming"] == START and snapshot["seq"] == 1
            final, live = socket.receive_bytes(), socket.receive_bytes()
            query = {"symbol_id": snapshot["symbol_id"], "epoch": snapshot["epoch"], "from_seq": "2"}
            reply = web.get("/api/v1/market/gap-fill", params=query)
            assert reply.status_code == 200 and msgpack.unpackb(reply.content) == [final, live]
            assert web.get("/api/v1/market/gap-fill", params=query | {"epoch": "0" * 32}).status_code == 409
        with web.websocket_connect(path + f"&epoch={snapshot['epoch']}&after=2") as socket:
            assert socket.receive_bytes() == live
        web.portal.call(routes_app.state.market_stream.close)


def test_study_socket_authenticates_owner_and_emits_full_history_then_tail(cloud_app, monkeypatch):
    from types import SimpleNamespace
    from fastapi import WebSocketDisconnect

    cloud_app.include_router(routes.router)
    release = asyncio.Event()
    identifier = "ai_" + "2" * 32
    definition = SimpleNamespace(manifest=SimpleNamespace(indicator_id=identifier))

    async def fixture(feed):
        feed.bootstrap(series(*(bar(START - STEP * i) for i in range(5, 0, -1))), START)
        feed.source_ready()
        await release.wait()
        feed.candle(bar(START), False)
        feed.flush()
        await asyncio.Future()

    async def calc(definition, series, params):
        timestamps = [item.timestamp for item in series.bars]
        return SimpleNamespace(timestamps=timestamps, model_dump=lambda **kwargs: {"timestamps": timestamps},
                               plots=[SimpleNamespace(id="curve", data=[item.close for item in series.bars])])

    calls = []

    def owned(owner, id_):
        calls.append((owner, id_))
        assert id_ == identifier
        return definition

    monkeypatch.setattr(routes.indicator_studio, "get_saved", owned)
    monkeypatch.setattr(routes, "validate_params", lambda manifest, params: params)
    cloud_app.state.market_stream = Gateway(fixture)
    cloud_app.state.live_studies = StudyPool(calc)
    with TestClient(cloud_app) as web:
        path = "/api/v1/market/study-stream?symbol=BTC-USDT&market=CRYPTO&timeframe=5m"
        headers = HEADERS | {"Origin": "http://testserver"}
        with web.websocket_connect(path, headers=headers) as anonymous:
            with pytest.raises(WebSocketDisconnect) as denied:
                anonymous.receive_json()
            assert denied.value.code == 4401
        sign_up(web, "live-study-owner")
        with web.websocket_connect(path, headers=headers) as socket:
            socket.send_json({"indicator_id": identifier, "instance_id": "live"})
            cold = socket.receive_json()
            assert cold["type"] == "full" and len(cold["payload"]["timestamps"]) == 5
            web.portal.call(release.set)
            hot = socket.receive_json()
            assert hot["type"] == "tail" and hot["epoch"] == cold["epoch"] and hot["seq"] == cold["seq"] + 1
            assert hot["payload"]["timestamps"] == [START - STEP, START]
        assert len(calls) == 1
        web.portal.call(cloud_app.state.market_stream.close)


@pytest.mark.asyncio
async def test_study_throttle_keeps_latest_closed_and_forming_points():
    from types import SimpleNamespace

    feed = Feed(1, feed_key("BTC-USDT", "CRYPTO", "5m"))
    feed.bootstrap(series(*(bar(START - STEP * i) for i in range(10, 0, -1))), START)
    feed.source_ready()
    definition = SimpleNamespace(manifest=SimpleNamespace(indicator_id="ai_probe"))
    clock = asyncio.get_running_loop().time
    starts = []

    async def calculate(definition, series, params):
        starts.append(clock())
        return SimpleNamespace(timestamps=[item.timestamp for item in series.bars],
                               plots=[SimpleNamespace(id="rsi", data=list(range(len(series.bars))))])

    throttle = StudyPool(calculate)
    with throttle.acquire("owner", "instance", feed.key) as slot:
        await throttle.update(slot, feed, definition, {})
        for i in range(10):
            feed.candle(bar(START, 105 + i), False)
            feed.flush()
        (_, seq, _, _), result = await throttle.update(slot, feed, definition, {})
        assert starts[1] - starts[0] >= .49 and seq == 10
        assert packet(result, cold=False)["timestamps"] == [START - STEP, START]
