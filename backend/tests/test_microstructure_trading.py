import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4

import numpy as np
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.deps import SessionUser, get_current_user
from app.api.routes.trading import router
from app.core import database
from app.schemas.market_series import OHLCVBar, StandardOHLCV
from app.schemas.microstructure import FlowPoint
from app.schemas.trading import AccountBalance, AccountSnapshot, Asset, OrderRequest, Position, RiskRequest, TradeConfirm
from app.services import broker_adapters, historical_analogs, option_walls, order_flow, paper_trading, trading_gateway, trading_risk
from app.services.indicator_clock import confirmed_bars

DAY = 86_400_000
BASE = 1_735_689_600_000
HEADERS = {"X-Workspace-Request": "1"}


def candle(stamp, close, opening=None, low=None, high=None):
    opening = close if opening is None else opening
    return OHLCVBar(timestamp=stamp, open=opening, close=close, high=high if high is not None else max(opening, close) + 1,
                    low=low if low is not None else min(opening, close) - 1, volume=500)


def series(symbol, rows, period="1D"):
    return StandardOHLCV(symbol=symbol, market="CRYPTO", timeframe=period, bars=rows,
                         volume_unit="base_asset", source="fixture", adjustment="unadjusted")


def test_flow_aggregates_confirmed_bars_and_marks_causal_divergence():
    step = 300_000
    bars = [candle(BASE + i * step, price) for i, price in enumerate((10, 11, 12, 13))]
    observations = [FlowPoint(timestamp=item.timestamp + 1, price=item.close, buy_vol=buy, sell_vol=sell)
                    for item, (buy, sell) in zip(bars, [(10, 1), (10, 1), (1, 20), (10, 1)], strict=True)]
    result, points, total = order_flow.align_flow(series("BTC-USD", bars, "5m"), observations, BASE + 3 * step, lookback=2)
    assert total == 3 and len(points) == 3
    assert [row.cvd for row in result] == [9, 18, -1]
    assert result[-1].divergence == "bearish"
    assert points[-1].bar_timestamp == bars[2].timestamp


def test_gamma_walls_use_open_interest_and_null_when_one_side_is_missing():
    now = datetime(2026, 1, 2, tzinfo=timezone.utc)
    expiry = now + timedelta(days=14)
    rows = [option_walls.Contract(strike, side, expiry, oi, iv) for strike, side, oi, iv in [
        (90, "P", 200, .4), (100, "P", 100, .4), (100, "C", 100, .4), (110, "C", 200, .4),
    ]]
    result = option_walls.calculate_wall(rows, 100, expiry, now)
    assert result.max_pain == 100
    assert result.call_wall in {100, 110} and result.put_wall in {90, 100}
    assert sum(row.call_oi for row in result.strikes) == 300
    absent_puts = option_walls.calculate_wall(rows[2:], 100, expiry, now)
    assert absent_puts.put_wall is None and absent_puts.zero_gamma is None


def test_analogs_never_use_outcomes_during_query_and_select_nonoverlapping_windows():
    rows = [candle(BASE + i * DAY, 100 + i * .03 + 4 * np.sin(i / 5)) for i in range(180)]
    history = series("BTC-USD", rows)
    closed = confirmed_bars(history, ("CRYPTO",), BASE + 181 * DAY)
    sample = historical_analogs.collect_rows(closed)
    result = historical_analogs.search(closed[-20:], [("CRYPTO", "BTC-USD", sample)], 16, 20)
    assert result.matches and result.query_end == rows[-1].timestamp
    assert len(result.projection_cone) == 20 and [item.forward_bars for item in result.horizons] == [5, 10, 20]
    bound = closed[-16][1][0]
    selected = sorted(result.matches, key=lambda item: item.start)
    assert all(item.outcome_end <= bound for item in selected)
    assert all(first.outcome_end <= second.start for first, second in zip(selected, selected[1:]))


def test_risk_controls_concentrated_direction_and_trajectory_alignment():
    prices = np.cumprod([100, *[1.01 if i % 2 else 1.003 for i in range(79)]])
    asset = Asset(market="CRYPTO", symbol="BTC-USD")
    holding = Position(market="CRYPTO", symbol="ETH-USD", quantity=200, average_price=100, mark=110, currency="USD")
    snapshot = AccountSnapshot(broker="PAPER", balances=[AccountBalance(currency="USD", equity=100_000, cash=78_000, buying_power=78_000)],
                               positions=[holding])
    BTC = series(asset.symbol, [candle(BASE + index * DAY, price) for index, price in enumerate(prices)])
    ETH = series(holding.symbol, [candle(BASE + index * DAY, price * 2) for index, price in enumerate(prices)])
    assets = [asset, Asset(market=holding.market, symbol=holding.symbol)]
    end = BASE + 82 * DAY
    matrix = trading_risk.matrix_for(assets, [BTC, ETH], "spearman", end)
    assert matrix.samples[0][1] == 60 and matrix.coefficients[0][1] == pytest.approx(1)
    request = RiskRequest(**asset.model_dump(), side="BUY", entry_price=100, stop_loss_price=99, take_profit_price=105)
    result = trading_risk.compute_risk(request, snapshot, assets, [BTC, ETH], end)
    assert result.correlation_block and result.data_complete
    assert "STOP_NARROWER_THAN_ATR" in result.risk_warnings
    assert result.recommended_qty <= min(1000 / 1.3, 78_000 / 100.2)


@pytest.fixture
def trade_db(tmp_path, monkeypatch):
    monkeypatch.setattr(database.settings, "database_url", str(tmp_path / "trade.db"))
    monkeypatch.setattr(database.settings, "upload_dir", str(tmp_path / "uploads"))
    monkeypatch.setattr(database.settings, "broker_live_enabled", False)
    database.init_db()
    with database.get_db() as connection:
        connection.executemany(
            "INSERT INTO users(id,name,email,password_hash,role,created_at) VALUES(?,?,?,?,?,?)",
            [(name, name, f"{name}@example.org", "fixture", "user", "2026-11-01") for name in ("one", "two")],
        )


def test_paper_risk_preview_revision_fill_and_oco(trade_db, monkeypatch):
    current = BASE + 80 * DAY + 1_000
    monkeypatch.setattr(trading_gateway, "now_ms", lambda: current)
    monkeypatch.setattr(paper_trading, "clock_ms", lambda: current)
    monkeypatch.setattr(trading_risk, "time", lambda: (current + 120_000) / 1000)
    histories = series("BTC-USD", [candle(BASE + i * DAY, 100 + i * .1) for i in range(79)])

    async def load(*args, **kwargs):
        return histories

    monkeypatch.setattr(trading_risk, "load_series", load)
    app = FastAPI()
    app.include_router(router)
    user = "one"
    api = "/api/trading"
    client = TestClient(app)
    assert client.get(f"{api}/brokers").status_code == 401
    app.dependency_overrides[get_current_user] = lambda: SessionUser(user, user, "", "user")
    assert client.get(f"{api}/brokers").json() == ["PAPER"]
    payload = dict(symbol="BTC-USD", market="CRYPTO", side="BUY", quantity=3, entry_price=100,
                   stop_loss_price=95, take_profit_price=115, client_id=uuid4().hex)
    assert client.post(f"{api}/preview", json=payload).status_code == 403
    response = client.post(f"{api}/preview", headers=HEADERS, json=payload)
    assert response.is_success, response.text
    decision = {"token": response.json()["token"]}
    user = "two"
    assert client.post(f"{api}/orders", headers=HEADERS, json=decision).status_code == 404
    user = "one"
    order = client.post(f"{api}/orders", headers=HEADERS, json=decision).json()
    assert order["status"] == "OPEN" and order["risk_sizing"]["atr_14"] > 0
    assert client.post(f"{api}/orders", headers=HEADERS, json=decision).json()["order_id"] == order["order_id"]
    amend = client.patch(f"{api}/orders/{order['order_id']}", headers=HEADERS, json={"price": 101, "revision": 0})
    assert amend.is_success and amend.json()["revision"] == 1, amend.text
    assert client.patch(f"{api}/orders/{order['order_id']}", headers=HEADERS, json={"price": 101, "revision": 0}).status_code == 422
    later = current + 2_000
    paper_trading.apply_bars("CRYPTO", "BTC-USD", [(candle(later, 104, opening=100), (later, later + 10_000))])
    listed = client.get(f"{api}/orders").json()
    assert len(listed) == 3
    assert next(row for row in listed if row["order_id"] == order["order_id"])["filled_price"] == 100
    assert client.get(f"{api}/account").json()["positions"][0]["quantity"] == 3
    stops = [row for row in listed if row["bracket"] == "SL"]
    assert len(stops) == 1
    assert client.patch(f"{api}/orders/{stops[0]['order_id']}", headers=HEADERS, json={"price": 94, "revision": 0}).status_code == 422
    later += 10_000
    paper_trading.apply_bars("CRYPTO", "BTC-USD", [(candle(later, 100, low=90, high=119), (later, later + 10_000))])
    statuses = {row["bracket"]: row["status"] for row in client.get(f"{api}/orders").json()}
    assert statuses["SL"] == "FILLED" and statuses["TP"] == "CANCELLED"
    paper_trading.apply_bars("CRYPTO", "BTC-USD", [(candle(later, 100, low=90, high=119), (later, later + 10_000))])
    assert statuses == {row["bracket"]: row["status"] for row in client.get(f"{api}/orders").json()}
    assert client.get(f"{api}/account").json()["positions"] == []


def test_live_preview_requires_explicit_consent_and_does_not_retry_uncertain_order(trade_db, monkeypatch):
    user = SessionUser("one", "one", "one@example.org", "user")
    sends = []

    async def fail(order):
        sends.append(order.order_id)
        raise TimeoutError("unknown result")

    monkeypatch.setattr(broker_adapters, "adapter", lambda *_: SimpleNamespace(place=fail))

    async def guard(*args):
        return 100, None

    monkeypatch.setattr(trading_gateway, "guard", guard)
    async def work():
        request = OrderRequest(symbol="NVDA", market="US", broker="IBKR", side="BUY", quantity=1, entry_price=100,
                               stop_loss_price=95, client_id=uuid4().hex)
        quote = await trading_gateway.preview(user, request)
        with pytest.raises(PermissionError):
            await trading_gateway.place(user, TradeConfirm(token=quote.token))
        confirm = TradeConfirm(token=quote.token, confirm_live=True)
        first = await trading_gateway.place(user, confirm)
        again = await trading_gateway.place(user, confirm)
        assert first == again and first.status == "UNKNOWN" and sends == [first.order_id]

    asyncio.run(work())


def test_ibkr_native_bracket_confirmation_and_reconciliation(monkeypatch):
    monkeypatch.setattr(broker_adapters.settings, "broker_ibkr_url", "https://127.0.0.1:5000/v1/api")
    monkeypatch.setattr(broker_adapters.settings, "broker_ibkr_account", "DU123")
    adapter = broker_adapters.IBKRAdapter()
    request = OrderRequest(symbol="NVDA", market="US", broker="IBKR", side="BUY", quantity=4, entry_price=100,
                           stop_loss_price=95, take_profit_price=110, client_id="fake_order_01")
    order = paper_trading.make_order(request, "SENDING")
    replies = [
        [{"symbol": "NVDA", "currency": "USD", "conid": 123, "sections": [{"secType": "STK"}]}],
        [{"id": "reply-1", "message": ["Confirm attached orders"]}],
        [{"order_id": "101", "order_status": "Submitted"}],
        {"orders": [
            {"acct": "DU123", "orderId": 101, "status": "Filled", "filledQuantity": 4, "avgPrice": 99},
            {"acct": "DU123", "orderId": 102, "status": "Submitted", "parentId": 101, "orderType": "STP", "price": 96},
            {"acct": "DU123", "orderId": 103, "status": "Submitted", "parentId": 101, "orderType": "LMT", "price": 110},
        ]},
    ]
    calls = []

    async def mock_call(method, path, **kwargs):
        calls.append((method, path, kwargs))
        return replies.pop(0)

    monkeypatch.setattr(adapter, "call", mock_call)

    async def work():
        waiting = await adapter.place(order)
        assert waiting.status == "NEEDS_CONFIRMATION" and waiting.venue_notice == "Confirm attached orders"
        working = await adapter.acknowledge(waiting)
        current, stop, target = await adapter.reconcile([working])
        assert (current.status, current.filled_qty, current.filled_price) == ("FILLED", 4, 99)
        assert (stop.bracket, stop.order_type, stop.entry_price, stop.provider_order_id) == ("SL", "STOP", 96, "102")
        assert (target.bracket, target.order_type, target.entry_price, target.provider_order_id) == ("TP", "LIMIT", 110, "103")

    asyncio.run(work())
    batch = calls[1][2]["json"]["orders"]
    assert calls[1][:2] == ("POST", "/iserver/account/DU123/orders")
    assert all(child["parentId"] == batch[0]["cOID"] and child["side"] == "SELL" for child in batch[1:])
    assert calls[2] == ("POST", "/iserver/reply/reply-1", {"json": {"confirmed": True}})


def test_bridge_maps_external_order_without_persisting_for_shared_accounts(trade_db, monkeypatch):
    monkeypatch.setattr(broker_adapters.settings, "broker_live_enabled", True)
    monkeypatch.setattr(broker_adapters.settings, "broker_live_users", "one,two")
    monkeypatch.setattr(broker_adapters.settings, "broker_qmt_url", "http://127.0.0.1:8100")
    monkeypatch.setattr(broker_adapters.settings, "broker_bridge_token", "fixture")
    order = paper_trading.make_order(OrderRequest(symbol="600519", market="CN", broker="QMT", side="BUY", quantity=100,
                                                 entry_price=1_200, stop_loss_price=1_170, client_id="fixture-client"))
    order.provider_order_id = "venue-1"

    async def mock_call(self, method, path):
        assert (method, path) == ("GET", "/orders")
        return [order.model_dump()]

    monkeypatch.setattr(broker_adapters.BridgeAdapter, "call", mock_call)

    async def work():
        for name in ("one", "two"):
            user = SessionUser(name, name, f"{name}@example.org", "user")
            result = await trading_gateway.sync_orders(user, "QMT")
            assert len(result) == 1 and result[0].read_only
            assert paper_trading.orders(user.id, "QMT") == []

    asyncio.run(work())
