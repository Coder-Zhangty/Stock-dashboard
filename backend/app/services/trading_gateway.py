"""Risk-checked and idempotent execution, separated from market-data and venue adapters."""
import asyncio
from collections import OrderedDict
from time import time
from uuid import uuid4

import httpx

from app.core.database import get_db
from app.core.config import settings
from app.schemas.trading import ChartOrder, OrderRequest, RiskCheck, RiskRequest, TradePreview
from app.services import broker_adapters, paper_trading as paper, trading_risk as risk
from app.services.indicator_clock import confirmed_bars
from app.services.market_gateway import load_series

PENDING = OrderedDict()
LOCKS = [asyncio.Lock() for _ in range(64)]
UNCERTAIN = {"UNKNOWN", "SENDING", "CANCEL_PENDING", "NEEDS_CONFIRMATION"}
POLLABLE = {"OPEN", "PARTIAL", "CANCEL_PENDING", "UNKNOWN", "SENDING", "FILLED"}


def lock(user_id, broker):
    return LOCKS[hash((user_id if broker == "PAPER" else "live", broker)) % len(LOCKS)]


def now_ms():
    return int(time() * 1000)


async def price_for(request):
    if request.order_type != "MARKET":
        return request.entry_price
    series = await load_series(request.symbol, request.market, "5m", 12, fresh=True)
    closed = confirmed_bars(series, (request.market,), now_ms() - 15_000)
    if not closed or now_ms() - closed[-1][1][1] > 30 * 60_000:
        raise ValueError("No recent confirmed price is available for a market order")
    return closed[-1][0].close


async def guard(user, request, venue, *, ignore_order_id=None, autonomous=False):
    obj = risk.instrument(request)
    if (obj.symbol, obj.market) != (request.symbol, request.market):
        raise ValueError("Use the canonical market and symbol")
    step = risk.lot(obj.market)
    if abs(risk.floor_lot(request.quantity + step * 1e-8, step) - request.quantity) > step * 1e-6:
        raise ValueError(f"Quantity must be a multiple of {step}")
    account = await venue.account(user.id)
    price = await price_for(request)
    holding = next((position for position in account.positions if position.market == request.market and position.symbol == request.symbol), None)
    direction = 1 if request.side == "BUY" else -1
    current_orders = paper.orders(user.id, request.broker)
    if request.broker != "PAPER":
        current_orders = await venue.reconcile([item for item in current_orders if item.status in POLLABLE or item.status == "NEEDS_CONFIRMATION"])
    if request.reduce_only:
        other = sum(max(0, item.quantity - item.filled_qty) for item in current_orders if item.reduce_only and not item.parent_id
                    and item.order_id != ignore_order_id and item.status in {"OPEN", "PARTIAL", *UNCERTAIN}
                    and (item.symbol, item.market, item.side) == (obj.symbol, obj.market, request.side))
        available = abs(holding.quantity) if holding and holding.quantity * direction < 0 else 0
        if request.quantity + other > available + 1e-9:
            raise ValueError("Closing quantity exceeds the available position")
        return price, None
    if holding and holding.quantity * direction < 0:
        raise ValueError("Close the existing opposite position before opening a new one")
    if any(item.order_id != ignore_order_id and not item.reduce_only and item.status in {"OPEN", "PARTIAL", *UNCERTAIN}
           and item.symbol == request.symbol and item.market == request.market for item in current_orders):
        raise ValueError("An opening order is already pending for this instrument")
    if ignore_order_id and request.broker == "PAPER":
        old = next((item for item in current_orders if item.order_id == ignore_order_id), None)
        if old and old.entry_price:
            for balance in account.balances:
                if balance.currency == paper.currency(obj.market, obj.symbol):
                    balance.buying_power += old.quantity * old.entry_price
    risk_request = RiskRequest(
        market=request.market, symbol=request.symbol, broker=request.broker, side=request.side, entry_price=price,
        stop_loss_price=request.stop_loss_price, take_profit_price=request.take_profit_price,
        risk_per_trade_pct=request.risk_per_trade_pct,
    )
    if settings.autopilot_enabled:
        from app.services import autopilot_risk

        decision = await autopilot_risk.assess(user.id, risk_request, account, quantity=request.quantity, autonomous=autonomous)
        if not decision["allowed"]:
            raise ValueError(f"Risk gateway: {', '.join(decision['warnings'])}")
        return price, RiskCheck.model_validate(decision["sizing"])
    check = await risk.risk_check(risk_request, account)
    if check.correlation_block:
        raise ValueError("Order blocked: correlated with a concentrated position above 0.75")
    if not check.data_complete:
        raise ValueError("Order blocked: insufficient confirmed ATR or portfolio correlation data")
    if request.quantity > check.recommended_qty + step * 1e-7:
        raise ValueError(f"Order exceeds the risk or buying-power ceiling ({check.recommended_qty:g})")
    return price, check


async def preview(user, request):
    venue = broker_adapters.adapter(user, request.broker)
    price, check = await guard(user, request, venue)
    valid_until = now_ms() + 60_000
    while PENDING and (len(PENDING) >= 500 or next(iter(PENDING.values()))[2] < now_ms()):
        PENDING.popitem(last=False)
    token = uuid4().hex
    PENDING[token] = (user.id, request, valid_until)
    return TradePreview(token=token, expires_at=valid_until, estimated_price=price, risk=check, live=request.broker != "PAPER")


def idempotent(user, request):
    with get_db() as conn:
        row = conn.execute("SELECT request_json,order_json FROM trade_orders WHERE user_id=? AND broker=? AND client_id=?",
                           (user.id, request.broker, request.client_id)).fetchone()
    if row:
        if row["request_json"] != request.model_dump_json():
            raise ValueError("Client order ID already belongs to a different request")
        return ChartOrder.model_validate_json(row["order_json"])
    return None


async def place(user, decision):
    saved = PENDING.get(decision.token)
    if not saved or saved[0] != user.id:
        raise LookupError("Order preview not found")
    _, request, expires = saved
    if request.broker != "PAPER" and not decision.confirm_live:
        raise PermissionError("Explicit live order confirmation is required")
    venue = broker_adapters.adapter(user, request.broker)
    async with lock(user.id, request.broker):
        existing = idempotent(user, request)
        if existing:
            return existing
        if expires < now_ms():
            raise ValueError("Order preview expired")
        price, check = await guard(user, request, venue)
        order = paper.make_order(request, status="OPEN" if request.broker == "PAPER" else "SENDING",
                                 reference_price=price if request.order_type == "MARKET" else None, risk_sizing=check)
        with get_db() as conn:
            if settings.autopilot_enabled and request.broker == "PAPER" and not request.reduce_only:
                from app.services import autopilot_risk

                conn.execute("BEGIN IMMEDIATE")
                autopilot_risk.check_paper_opening(conn, user.id)
            paper.insert(conn, user.id, order, request.model_dump_json())
        if request.broker == "PAPER":
            return order
        try:
            result = await venue.place(order)
        except broker_adapters.BrokerRejected:
            result = order.model_copy(update={"status": "REJECTED"})
        except Exception:
            result = order.model_copy(update={"status": "UNKNOWN"})
        with get_db() as conn:
            paper.save(conn, result)
            if settings.autopilot_enabled:
                from app.services.autopilot_lifecycle import venue_fill

                venue_fill(conn, user.id, result, now_ms())
        return result


async def sync_orders(user, broker):
    venue = broker_adapters.adapter(user, broker)
    async with lock(user.id, broker):
        records = paper.orders(user.id, broker)
        if broker == "PAPER":
            return records
        known = [order for order in records if order.status in POLLABLE and not order.read_only]
        updated = await venue.reconcile(known)
        by_id = {row.order_id: row for row in records if not row.read_only}
        with get_db() as conn:
            for row in updated:
                if row.read_only:
                    by_id[row.order_id] = row
                    continue
                old = by_id.get(row.order_id)
                if old is None:
                    paper.insert(conn, user.id, row, "{}")
                elif old != row:
                    row = row.model_copy(update={"revision": old.revision + 1})
                    paper.save(conn, row)
                if settings.autopilot_enabled and (old is None or old.filled_qty != row.filled_qty):
                    from app.services.autopilot_lifecycle import venue_fill

                    venue_fill(conn, user.id, row, now_ms())
                by_id[row.order_id] = row
        return list(by_id.values())


async def change_order(user, broker, order_id, revision, *, price=None, acknowledge=False):
    venue = broker_adapters.adapter(user, broker)
    async with lock(user.id, broker):
        with get_db() as conn:
            row, order = paper.order_row(conn, user.id, order_id)
        if order.revision != revision or order.broker != broker:
            raise ValueError("Order changed; refresh before making another change")
        if order.read_only:
            raise ValueError("This order was created outside the workspace and is read-only")
        if settings.autopilot_enabled and broker != "PAPER" and not order.reduce_only and (price is not None or acknowledge):
            raise PermissionError("Verified live broker risk telemetry is unavailable")
        if acknowledge:
            if order.status != "NEEDS_CONFIRMATION" or broker == "PAPER":
                raise ValueError("No venue acknowledgement is pending")
        elif order.status not in {"OPEN", "PARTIAL"}:
            raise ValueError("Only active orders can be changed")
        sizing = order.risk_sizing
        if price is not None:
            if settings.autopilot_enabled and order.broker == "PAPER" and not order.reduce_only and order.client_id.startswith("rule_"):
                with get_db() as conn:
                    hosted = conn.execute("SELECT 1 FROM autopilot_rules WHERE id=? AND user_id=?",
                                          (order.client_id, user.id)).fetchone()
                if hosted:
                    raise PermissionError("Cancel and re-authorize a signed rule to change its opening price")
            if order.order_type == "MARKET":
                raise ValueError("Market orders have no editable price")
            if order.bracket:
                if order.bracket == "SL":
                    # A protective stop may be tightened; weakening it changes the confirmed risk budget.
                    tighter = price >= order.entry_price if order.side == "SELL" else price <= order.entry_price
                    if not tighter:
                        raise ValueError("A protective stop may only be tightened")
            elif row["request_json"] != "{}":
                request = OrderRequest.model_validate_json(row["request_json"]).model_copy(update={"entry_price": price})
                _, sizing = await guard(user, request, venue, ignore_order_id=order.order_id)
        if price is None and not acknowledge and order.bracket == "SL":
            raise ValueError("Protective stops cancel automatically when the position closes")
        if broker == "PAPER":
            with get_db() as conn:
                conn.execute("BEGIN IMMEDIATE")
                _, fresh = paper.order_row(conn, user.id, order_id)
                if fresh.revision != revision or fresh.status != order.status:
                    raise ValueError("Order changed during the edit")
                if settings.autopilot_enabled and price is not None and not fresh.reduce_only:
                    from app.services import autopilot_risk

                    autopilot_risk.check_paper_opening(conn, user.id)
                changes = {"entry_price": price, "created_at": now_ms(), "risk_sizing": sizing} if price is not None else {"status": "CANCELLED"}
                result = order.model_copy(update=changes | {"revision": revision + 1})
                paper.save(conn, result)
                return result
        try:
            result = (await venue.acknowledge(order) if acknowledge else await venue.cancel(order) if price is None
                      else await venue.modify(order, price))
        except broker_adapters.BrokerRejected:
            raise
        except Exception:
            result = order.model_copy(update={"status": "UNKNOWN"})
        else:
            if price is not None:
                result = result.model_copy(update={"risk_sizing": sizing})
        result = result.model_copy(update={"revision": revision + 1})
        with get_db() as conn:
            paper.save(conn, result)
            if settings.autopilot_enabled:
                from app.services.autopilot_lifecycle import venue_fill

                venue_fill(conn, user.id, result, now_ms())
        return result


async def tick_paper():
    with get_db() as conn:
        keys = conn.execute("""SELECT DISTINCT json_extract(order_json,'$.market'),json_extract(order_json,'$.symbol')
            FROM trade_orders WHERE broker='PAPER' AND status='OPEN'
            UNION SELECT market,symbol FROM paper_trade_positions
            UNION SELECT market,symbol FROM autopilot_rules WHERE ? AND status IN ('ARMED','ORDERED')""",
                            (settings.autopilot_enabled,)).fetchall()
    slots = asyncio.Semaphore(6)

    async def process(market, symbol):
        async with slots:
            try:
                now = now_ms() - 15_000
                series = await load_series(symbol, market, "5m", 240, fresh=True)
                closed = confirmed_bars(series, (market,), now)
                if closed:
                    await asyncio.to_thread(paper.apply_bars, market, symbol, closed)
                    if settings.autopilot_enabled:
                        from app.services import autopilot_rules

                        await autopilot_rules.on_bars(market, symbol, closed)
            except (ValueError, httpx.HTTPError, RuntimeError):
                return

    await asyncio.gather(*(process(*key) for key in keys))
