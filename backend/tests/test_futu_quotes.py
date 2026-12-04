import asyncio
import json
from datetime import datetime
from types import SimpleNamespace

import httpx
import msgpack
import pytest
from fastapi import FastAPI

from app.api.routes import futu_market
from app.core.config import settings
from app.services import futu_quotes as futu, realtime_market as market
from app.services import futu_quote_stream
from app.services.futu_quote_stream import QuoteStream
from scripts.authorize_futu import authorization_code


def utc(value):
    return int(datetime.fromisoformat(value).timestamp() * 1000)


def row(stamp, volume, *, pushed=False, close=105):
    return {
        **({"time_ms": stamp} if pushed else {"time_key": stamp, "code": "US.AAPL"}),
        "open_price": 100, "high_price": 110, "low_price": 99, "close_price": close, "volume": volume,
    }


def test_authorization_is_only_for_quotes_and_current_terminal():
    futu.require_quote_scope("quote:read accid:123")
    with pytest.raises(futu.FutuError, match="quote:read only"):
        futu.require_quote_scope("quote:read trade:write")
    callback = "http://localhost:60355/callback?code=sample&state=session"
    assert authorization_code(callback, "session") == "sample"
    with pytest.raises(futu.FutuError, match="did not match"):
        authorization_code(callback, "another-session")


@pytest.mark.asyncio
async def test_futu_uses_same_source_and_confirms_final_bar_before_publishing_next(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "futu_oauth_file", str(tmp_path / "futu"))
    monkeypatch.setattr(settings, "futu_quote_markets", "HK,US")
    assert "US" not in market.equity_markets()
    futu.save_grant(settings, "client-id", "refresh-fixture")
    assert "refresh-fixture" not in (tmp_path / "futu").read_text()
    feed = market.Feed(1, market.feed_key("US:AAPL", "US", "5m"))
    assert feed.key.source == "futu"

    last_session_close = utc("2026-11-25T21:00:00+00:00")
    opening = utc("2026-11-27T14:30:00+00:00")
    step = 300_000
    now = opening + step + 120_000
    monkeypatch.setattr(market.time, "time", lambda: now / 1000)
    history = [row(last_session_close, 90), row(opening + step, 100), row(opening + 2 * step, 120)]
    latest = [row(opening + 2 * step, 140, close=107), row(opening + 3 * step, 10)]
    operations = []

    def handle(request):
        if request.url.path == "/oauth2/token":
            operations.append("token")
            assert b"refresh_token=refresh-fixture" in request.content
            return httpx.Response(200, json={"scope": "quote:read", "access_token": "test-access", "expires_in": 7200})
        assert request.headers["Authorization"] == "Bearer test-access"
        assert request.url.path == "/api/v1.0/quote/US.AAPL/cur-kline"
        assert request.url.params["autype"] == "0" and request.url.params["ktype"] == "6"
        count = request.url.params["num"]
        operations.append(count)
        return httpx.Response(200, json={"ret_code": 0, "data": {"kline_list": history if count == "370" else latest}})

    class Socket:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def send(self, wire):
            self.request = json.loads(wire)
            self.stage = 0

        async def recv(self):
            nonlocal now
            action = self.request["action"]
            request_id = self.request["id"]
            if action == "auth":
                assert self.request["data"] == {"auth_type": "oauth2", "authorization": "Bearer test-access"}
                return json.dumps({"id": request_id, "session_id": "session"})
            assert self.request["kline"] == [{"symbol": "US.AAPL", "period": "5m", "adjust": "none"}]
            self.stage += 1
            if self.stage == 1:
                # An update queued before the REST baseline must not overwrite its larger volume.
                candle = row(opening + 2 * step, 110, pushed=True)
            elif self.stage == 2:
                return json.dumps({"ret_code": 0, "data": {"id": request_id, "code": 0}})
            elif self.stage == 3:
                now = opening + 2 * step + 1000
                candle = row(opening + 3 * step, 30, pushed=True)
            else:
                raise futu.FutuError("fixture done")
            return json.dumps({"type": "KLINE", "symbol": "US.AAPL",
                               "data": {"period": "5m", "adjust": "none", "kl_list": [candle]}})

    client = httpx.AsyncClient
    monkeypatch.setattr(market.httpx, "AsyncClient", lambda **kwargs: client(transport=httpx.MockTransport(handle), **kwargs))
    monkeypatch.setattr(market, "connect", lambda *args, **kwargs: Socket())
    with pytest.raises(futu.FutuError, match="fixture done"):
        await market._futu(feed, futu.FutuQuotes(settings))
    feed.flush()
    assert operations == ["token", "370", "6"]
    assert feed.history[-1].close == 107 and feed.history[-1].volume == 140
    assert feed.published.timestamp == opening + 2 * step and feed.published.volume == 30
    assert [msgpack.unpackb(frame)[4] & 1 for frame in feed.replay(0, feed.epoch)] == [market.BAR_CLOSE, market.TICK_UPDATE]


def test_futu_start_labels_and_daily_market_date():
    opening = utc("2026-11-27T14:30:00+00:00")
    assert futu.end_labeled("US", [row(opening, 120)]) is False
    assert futu.candle_bar("US", "1H", row(opening, 120), False).timestamp == opening
    local_midnight = utc("2026-11-27T05:00:00+00:00")
    assert futu.candle_bar("US", "1D", row(local_midnight, 100, pushed=True), False, pushed=True).timestamp == utc(
        "2026-11-27T00:00:00+00:00",
    )


@pytest.mark.asyncio
async def test_futu_quote_batch_retains_names_and_does_not_invent_missing_prices(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "futu_oauth_file", str(tmp_path / "futu"))
    monkeypatch.setattr(settings, "futu_quote_markets", "HK,US")
    futu.save_grant(settings, "client-id", "refresh-fixture")
    requests = []
    stamp = utc("2026-12-01T03:00:00+00:00")

    def handle(request):
        requests.append(request.url.path)
        if request.url.path == "/oauth2/token":
            return httpx.Response(200, json={"scope": "quote:read", "access_token": "test-access", "expires_in": 7200})
        assert request.headers["Authorization"] == "Bearer test-access"
        assert json.loads(request.content)["code_list"] == ["HK.09988", "HK.00700"]
        return httpx.Response(200, json={
            "ret_code": 0, "skipped": [{"code": "HK.00700", "reason": "permission_denied"}],
            "data": {"quote_list": [{"code": "HK.09988", "name": "ALIBABA", "sc_name": "阿里巴巴",
                                     "last_price": 86.7, "data_time": stamp, "volume": 0}]},
        })

    client = httpx.AsyncClient
    monkeypatch.setattr(futu.httpx, "AsyncClient", lambda **kwargs: client(transport=httpx.MockTransport(handle), **kwargs))
    quotes = futu.FutuQuotes(settings)
    values = await quotes.snapshots("HK", ["09988", "00700"])
    assert list(values) == ["09988"]
    assert values["09988"]["name"] == "阿里巴巴" and values["09988"]["name_en"] == "ALIBABA"
    assert values["09988"]["volume"] == 0 and values["09988"]["change_pct"] is None and values["09988"]["open"] is None
    assert await quotes.snapshots("HK", ["00700"]) == {}
    assert await quotes.snapshots("HK", ["09988"]) == values
    assert requests == ["/oauth2/token", "/api/v1.0/quote/stock-quote"]


@pytest.mark.asyncio
async def test_futu_chart_snapshots_keep_stream_alignment_and_cache_adjustments_separately(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "futu_oauth_file", str(tmp_path / "futu"))
    monkeypatch.setattr(settings, "futu_quote_markets", "US")
    futu.save_grant(settings, "id", "refresh-fixture")
    values = row(utc("2026-11-27T05:00:00+00:00"), 120) | {"date": 20261127}
    previous_close = utc("2026-11-25T21:00:00+00:00")
    opening = utc("2026-11-27T14:30:00+00:00")
    requests = []

    def handle(request):
        if request.url.path == "/oauth2/token":
            return httpx.Response(200, json={"scope": "quote:read", "access_token": "test-access", "expires_in": 7200})
        kind, adjustment = request.url.params["ktype"], request.url.params["autype"]
        requests.append((kind, adjustment))
        rows = [row(previous_close, 100), row(opening + 300_000, 50)] if kind == "6" else [values]
        return httpx.Response(200, json={"ret_code": 0, "data": {"kline_list": rows}})

    client = httpx.AsyncClient
    monkeypatch.setattr(futu.httpx, "AsyncClient", lambda **kwargs: client(transport=httpx.MockTransport(handle), **kwargs))
    quotes = futu.FutuQuotes(settings)
    history = await quotes.chart_series("US", "AAPL", "1D", 30, forward=True)
    assert history.adjustment == "forward" and history.volume_unit == "shares"
    assert history.bars[0].timestamp == utc("2026-11-27T00:00:00+00:00")
    unadjusted = await quotes.chart_series("US", "AAPL", "1D", 30)
    assert unadjusted.adjustment == "unadjusted"
    intraday = await quotes.chart_series("US", "AAPL", "5m", 30)
    assert intraday.bars[-1].timestamp == opening
    assert (await quotes.chart_series("US", "AAPL", "5m", 1)).bars == intraday.bars[-1:]
    assert await quotes.chart_series("HK", "00700", "1D", 30) is None
    assert requests == [("2", "1"), ("2", "0"), ("6", "0")]


@pytest.mark.asyncio
async def test_shared_quote_stream_delivers_only_latest_matching_quote(monkeypatch):
    stream = QuoteStream(futu.FutuQuotes(settings))
    monkeypatch.setattr(stream, "run", lambda: asyncio.sleep(60))
    chart, watchlist = {"HK.00700"}, {"HK.00700", "US.AAPL"}
    async with stream.subscribe(chart) as chart_updates, stream.subscribe(watchlist) as watchlist_updates:
        assert stream.symbols() == {"HK.00700", "US.AAPL"}
        stream.connection_status(True)
        for symbol, stamp, price in (("HK.00700", 1100, 347), ("HK.00700", 1000, 340), ("US.AAPL", 1200, 355)):
            stream.publish({"type": "QUOTE", "symbol": symbol, "data": {"data_time_ms": stamp, "last_price": price}})
        assert chart_updates.pending["HK.00700"]["last_price"] == 347
        assert "US.AAPL" not in chart_updates.pending
        assert watchlist_updates.pending["US.AAPL"]["last_price"] == 355
        stream.connection_status(False)
        assert not chart_updates.pending and not watchlist_updates.pending
    await stream.close()


@pytest.mark.asyncio
async def test_quote_stream_keeps_early_push_and_partially_accepted_subscription(monkeypatch):
    quotes = futu.FutuQuotes(settings)

    async def bearer(*args, **kwargs):
        return "Bearer fixture"

    class Socket:
        def __init__(self):
            self.incoming = asyncio.Queue()

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def send(self, body):
            message = json.loads(body)
            request_id = message["id"]
            if message["action"] == "auth":
                await self.incoming.put(json.dumps({"id": request_id, "session_id": "fixture"}))
            else:
                assert message["action"] == "subscribe"
                assert message["quote"] == ["HK.00700", "US.AAPL"]
                await self.incoming.put(json.dumps({"type": "QUOTE", "symbol": "HK.00700",
                    "data": {"data_time_ms": 1796097597000, "last_price": 347}}))
                await self.incoming.put(json.dumps({"ret_code": 0, "data": {"id": request_id, "code": 0},
                    "skipped": [{"code": "US.AAPL", "reason": "permission_denied"}]}))

        async def recv(self):
            return await self.incoming.get()

    monkeypatch.setattr(quotes, "bearer", bearer)
    monkeypatch.setattr(futu_quote_stream, "connect", lambda *args, **kwargs: Socket())
    stream = QuoteStream(quotes)
    try:
        async with stream.subscribe({"HK.00700", "US.AAPL"}) as listener:
            async with asyncio.timeout(2):
                while "HK.00700" not in listener.pending:
                    listener.changed.clear()
                    await listener.changed.wait()
            assert stream.connected and listener.pending["HK.00700"]["last_price"] == 347
    finally:
        await stream.close()


@pytest.mark.asyncio
async def test_futu_business_throttle_shares_cooldown_across_endpoints(monkeypatch):
    quotes = futu.FutuQuotes(settings)
    async def fake_bearer(*args, **kwargs):
        return "Bearer fixture"

    monkeypatch.setattr(quotes, "bearer", fake_bearer)
    calls = []

    def handle(request):
        calls.append(request.url.path)
        return httpx.Response(200, json={"ret_code": -11}, headers={"Retry-After": "3"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as http:
        for path in ("stock-quote", "US.AAPL/cur-kline"):
            with pytest.raises(futu.FutuQueryError) as error:
                await quotes.request(http, "GET", path)
            assert error.value.code == -11
    assert calls == ["/api/v1.0/quote/stock-quote"]


@pytest.mark.asyncio
async def test_futu_directory_chart_and_option_chain_routes_preserve_contract_codes(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "futu_oauth_file", str(tmp_path / "futu"))
    monkeypatch.setattr(settings, "futu_quote_markets", "HK,US")
    (tmp_path / "futu").touch()
    quotes = futu.FutuQuotes(settings)
    calls = []

    async def upstream(_http, _method, path, **options):
        calls.append(path)
        if path == "search-quote":
            return {"data": {"items": [{"code": "HK.HSImain", "market": "HK", "sec_type": "FUTURE"}]}}
        if path == "HK.HSImain/cur-kline":
            return {"data": {"kline_list": [row(utc("2026-11-27T05:00:00+00:00"), 500) |
                                              {"code": "HK.HSImain", "date": 20261127}]}}
        assert path == "US.AAPL/option-chain" and options["params"] == {"start": "2026-12-18", "end": "2026-12-18"}
        return {"data": {"option_chain": [{"code": "US.AAPL261218C350000"}]}}

    monkeypatch.setattr(quotes, "request", upstream)
    app = FastAPI()
    app.state.market_stream = SimpleNamespace(futu_data=futu_market.MarketData(quotes))
    app.include_router(futu_market.router)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as api:
        root = "/api/v1/market/futu"
        search = await api.get(f"{root}/search", params={"q": "HSI"})
        assert search.json()[0]["code"] == "HK.HSImain"
        chart = await api.get(f"{root}/series", params={"symbol": "HK.HSImain", "timeframe": "1D"})
        assert chart.json()["symbol"] == "HK.HSImain" and chart.json()["market"] == "FUTU"
        chain = await api.get(f"{root}/data/chain", params={"symbol": "US.AAPL", "expiry": "2026-12-18"})
        assert chain.json()["data"]["option_chain"][0]["code"] == "US.AAPL261218C350000"
        assert (await api.get(f"{root}/data/trade-order", params={"symbol": "US.AAPL"})).status_code == 404
        assert (await api.get(f"{root}/series", params={"symbol": "US.AAPL/other", "timeframe": "1D"})).status_code == 422
    assert calls == ["search-quote", "HK.HSImain/cur-kline", "US.AAPL/option-chain"]


@pytest.mark.asyncio
async def test_search_uses_option_chain_and_macro_directory(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "futu_oauth_file", str(tmp_path / "futu"))
    monkeypatch.setattr(settings, "futu_quote_markets", "HK,US")
    (tmp_path / "futu").touch()
    quotes = futu.FutuQuotes(settings)

    async def upstream(_http, _method, path, **options):
        if path == "search-quote":
            return {"data": {"items": [{"code": "BD.12345", "name": "Example bond", "sec_type": "BOND"}]
                                      if options["params"]["keyword"] == "bond" else []}}
        if path == "US.AAPL/option-expiration":
            return {"data": {"expiration_list": [{"strike_time": "2098-12-18"}]}}
        if path == "US.AAPL/option-chain":
            assert options["params"] == {"start": "2098-12-18", "end": "2098-12-18"}
            return {"data": {"option_chain": [
                {"code": "US.AAPL981218C350000", "strike_price": 350, "option_type": "CALL"},
                {"code": "US.AAPL981218P350000", "strike_price": 350, "option_type": "PUT"},
            ]}}
        if path == "macro/indicators":
            assert options["params"] == {"region": "US"}
            return {"data": [{"indicator_id": 1003000001, "name": "US Core CPI",
                              "sc_name": "美国核心CPI"}]}
        if path == "event-contract/series":
            return {"data": {"series": [{"series_code": "KS.KXNBA.SERIES", "series_name": "Basketball"}]}}
        if path == "event-contract/events":
            assert options["params"]["series"] == "KS.KXNBA.SERIES"
            return {"data": {"events": [{"event_code": "KS.KXNBA-27.EVENT", "event_name": "Finals 2027"}]}}
        if path == "event-contract/contracts":
            assert options["params"]["event"] == "KS.KXNBA-27.EVENT"
            return {"data": {"contracts": [{"contract_code": "KS.KXNBA-27-SAS", "title": "San Antonio to win"}]}}
        assert path == "macro/indicator-chart"
        stamp = utc("2026-11-27T05:00:00+00:00")
        return {"data": {"items": [{"data_time": stamp * 1000, "value": "0.0374"}]}}

    monkeypatch.setattr(quotes, "request", upstream)
    app = FastAPI()
    app.state.market_stream = SimpleNamespace(futu_data=futu_market.MarketData(quotes))
    app.include_router(futu_market.router)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as api:
        base = "/api/v1/market/futu"
        option = await api.get(f"{base}/search", params={"q": "us.aapl981218c", "kind": "DRVT", "venue": "US"})
        assert [entry["code"] for entry in option.json()] == ["US.AAPL981218C350000"]
        bond = await api.get(f"{base}/search", params={"q": "bond"})
        assert bond.json()[0]["code"] == "BD.12345"
        event = await api.get(f"{base}/search", params={"q": "KS.KXNBA-27", "kind": "PREDICTION"})
        assert event.json()[0]["code"] == "KS.KXNBA-27-SAS"
        econ = await api.get(f"{base}/search", params={"q": "核心", "kind": "EC", "venue": "US"})
        assert econ.json()[0]["code"] == "MACRO.US.1003000001"
        history = await api.get(f"{base}/series", params={"symbol": econ.json()[0]["code"], "timeframe": "1D"})
        assert history.json()["bars"][0]["close"] == 0.0374
