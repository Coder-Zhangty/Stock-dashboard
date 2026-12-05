"""Durable simulated fills with a bar-based execution clock and server-side OCO orders."""
from time import time
from uuid import uuid4

from app.core.database import get_db
from app.schemas.trading import AccountBalance, AccountSnapshot, ChartOrder, Position

INITIAL_CASH = {"USD": 100_000.0, "HKD": 780_000.0, "CNY": 700_000.0, "USDT": 100_000.0,
                "USDC": 100_000.0, "EUR": 90_000.0, "GBP": 75_000.0, "BTC": 1.0}
FEE, SLIPPAGE = .001, .0005


def currency(market, symbol=None):
    if market == "CRYPTO" and symbol:
        return symbol.rsplit("-", 1)[-1]
    return {"CN": "CNY", "HK": "HKD", "US": "USD", "CRYPTO": "USD"}[market]


def clock_ms():
    return int(time() * 1000)


def make_order(request, status="OPEN", reference_price=None, risk_sizing=None):
    return ChartOrder(
        **request.model_dump(exclude={"risk_per_trade_pct"}), order_id=f"ord_{uuid4().hex}", status=status, created_at=clock_ms(),
        reference_price=reference_price, risk_sizing=risk_sizing,
    )


def save(conn, order):
    conn.execute("UPDATE trade_orders SET order_json=?,status=? WHERE id=?", (order.model_dump_json(), order.status, order.order_id))


def insert(conn, owner, order, request_json):
    conn.execute("""INSERT INTO trade_orders (id,user_id,broker,client_id,request_json,order_json,status,created_at)
        VALUES (?,?,?,?,?,?,?,?)""", (order.order_id, owner, order.broker, order.client_id, request_json,
                                     order.model_dump_json(), order.status, order.created_at))


def orders(user_id, broker):
    with get_db() as conn:
        rows = conn.execute("""SELECT order_json FROM trade_orders WHERE user_id=? AND broker=?
            ORDER BY status IN ('OPEN','PARTIAL','NEEDS_CONFIRMATION','UNKNOWN','SENDING','CANCEL_PENDING') DESC, created_at DESC LIMIT 500""",
                            (user_id, broker)).fetchall()
    return [ChartOrder.model_validate_json(row["order_json"]) for row in rows]


def order_row(conn, user_id, order_id):
    row = conn.execute("SELECT * FROM trade_orders WHERE id=? AND user_id=?", (order_id, user_id)).fetchone()
    if not row:
        raise LookupError("Order not found")
    return row, ChartOrder.model_validate_json(row["order_json"])


def wallet(conn, user_id, denomination):
    row = conn.execute("SELECT cash FROM paper_trade_balances WHERE user_id=? AND currency=?", (user_id, denomination)).fetchone()
    return row["cash"] if row else INITIAL_CASH[denomination]


def paper_account(user_id):
    with get_db() as conn:
        positions = [dict(row) for row in conn.execute("SELECT * FROM paper_trade_positions WHERE user_id=?", (user_id,))]
        open_orders = [ChartOrder.model_validate_json(row["order_json"]) for row in conn.execute(
            "SELECT order_json FROM trade_orders WHERE user_id=? AND broker='PAPER' AND status='OPEN'", (user_id,),
        )]
        balances = []
        for denomination in INITIAL_CASH:
            cash = wallet(conn, user_id, denomination)
            local = [row for row in positions if currency(row["market"], row["symbol"]) == denomination]
            equity = cash + sum(row["quantity"] * row["mark"] for row in local)
            margin = sum(abs(row["quantity"]) * row["mark"] for row in local if row["quantity"] < 0)
            reserved = sum(order.quantity * (order.entry_price or order.reference_price or 0) for order in open_orders
                           if currency(order.market, order.symbol) == denomination and not order.reduce_only)
            balances.append(AccountBalance(currency=denomination, cash=cash, equity=equity,
                                           buying_power=max(0, cash - 2 * margin - reserved), margin_used=margin))
    return AccountSnapshot(broker="PAPER", balances=balances, positions=[
        Position(market=row["market"], symbol=row["symbol"], quantity=row["quantity"], average_price=row["average_price"],
                 mark=row["mark"], unrealized_pnl=(row["mark"] - row["average_price"]) * row["quantity"],
                 pnl_pct=(row["mark"] / row["average_price"] - 1) * (1 if row["quantity"] > 0 else -1),
                 currency=currency(row["market"], row["symbol"])) for row in positions
    ])


def executable_price(order, bar):
    if order.order_type == "MARKET":
        return bar.open * (1 + SLIPPAGE if order.side == "BUY" else 1 - SLIPPAGE)
    price = order.entry_price
    if order.order_type == "LIMIT":
        if order.side == "BUY" and bar.low <= price:
            return min(price, bar.open)
        if order.side == "SELL" and bar.high >= price:
            return max(price, bar.open)
    if order.order_type == "STOP":
        if order.side == "BUY" and bar.high >= price:
            return max(price, bar.open) * (1 + SLIPPAGE)
        if order.side == "SELL" and bar.low <= price:
            return min(price, bar.open) * (1 - SLIPPAGE)
    return None


def conditioned_entry(order, bar):
    price = executable_price(order, bar)
    if price is not None and min(order.stop_loss_price, order.take_profit_price) < price < max(order.stop_loss_price, order.take_profit_price):
        return price
    return None


def position(conn, user_id, order):
    return conn.execute("SELECT * FROM paper_trade_positions WHERE user_id=? AND market=? AND symbol=?",
                        (user_id, order.market, order.symbol)).fetchone()


def cancel_links(conn, owner, order, remaining):
    active = [ChartOrder.model_validate_json(row["order_json"]) for row in conn.execute(
        "SELECT order_json FROM trade_orders WHERE user_id=? AND broker='PAPER' AND status='OPEN'", (owner,))]
    for target in active:
        if target.order_id == order.order_id or target.symbol != order.symbol or target.market != order.market:
            continue
        if target.parent_id and (not remaining or order.parent_id is not None and target.parent_id == order.parent_id):
            save(conn, target.model_copy(update={"status": "CANCELLED", "revision": target.revision + 1}))
        elif target.parent_id and target.quantity > abs(remaining):
            save(conn, target.model_copy(update={"quantity": abs(remaining), "revision": target.revision + 1}))


def book_fill(conn, owner, order, price, bar, closed_at):
    row = position(conn, owner, order)
    quantity = row["quantity"] if row else 0.0
    old_basis = row["average_price"] if row else 0.0
    sign = 1 if order.side == "BUY" else -1
    size = min(order.quantity, abs(quantity)) if order.reduce_only else order.quantity
    if (order.reduce_only and (not size or quantity * sign >= 0)) or (not order.reduce_only and quantity * sign < 0):
        save(conn, order.model_copy(update={"status": "REJECTED", "revision": order.revision + 1}))
        return
    denomination = currency(order.market, order.symbol)
    cash = wallet(conn, owner, denomination)
    fee = size * price * FEE
    updated_cash = cash - size * price * sign - fee
    if not order.reduce_only:
        shorts = conn.execute("SELECT market,symbol,quantity,mark FROM paper_trade_positions WHERE user_id=? AND quantity<0", (owner,))
        used = sum(abs(item["quantity"]) * item["mark"] for item in shorts if currency(item["market"], item["symbol"]) == denomination)
        if cash - 2 * used < size * price + fee:
            save(conn, order.model_copy(update={"status": "REJECTED", "revision": order.revision + 1}))
            return
    from app.core.config import settings
    if settings.autopilot_enabled:
        from app.services import autopilot_risk

        today = autopilot_risk.day_for()
        autopilot_risk.paper_day(conn, owner, denomination, today)
        realized = -fee if not order.reduce_only else -sign * size * (price - old_basis) - fee
        loss_at = autopilot_risk.now_ms() if order.reduce_only and realized < 0 else None
        autopilot_risk.append_realized(conn, owner, denomination, today, realized, loss_at)
    remaining = quantity + size * sign
    conn.execute("""INSERT INTO paper_trade_balances VALUES (?,?,?) ON CONFLICT(user_id,currency)
                 DO UPDATE SET cash=excluded.cash""", (owner, denomination, updated_cash))
    if abs(remaining) < 1e-10:
        remaining = 0
        conn.execute("DELETE FROM paper_trade_positions WHERE user_id=? AND market=? AND symbol=?", (owner, order.market, order.symbol))
    else:
        average = old_basis if order.reduce_only else (old_basis * abs(quantity) + price * size) / abs(remaining)
        conn.execute("""INSERT INTO paper_trade_positions VALUES (?,?,?,?,?,?)
                     ON CONFLICT(user_id,market,symbol) DO UPDATE SET quantity=excluded.quantity,
                     average_price=excluded.average_price,mark=excluded.mark""", (owner, order.market, order.symbol, remaining, average, bar.close))
    save(conn, order.model_copy(update={"status": "FILLED", "filled_price": price, "filled_qty": size,
                                        "revision": order.revision + 1, "filled_at": closed_at}))
    if settings.autopilot_enabled:
        from app.services import autopilot_lifecycle

        autopilot_lifecycle.fill(conn, owner, order, size, price, closed_at, fee=fee, bar=bar, timing="CONFIRMED_PAPER_BAR")
    if order.reduce_only:
        cancel_links(conn, owner, order, remaining)
        return
    for label, level, kind in (("SL", order.stop_loss_price, "STOP"), ("TP", order.take_profit_price, "LIMIT")):
        if level is None:
            continue
        child = ChartOrder(
            broker="PAPER", order_id=f"ord_{uuid4().hex}", client_id=f"oco_{uuid4().hex}", side="SELL" if sign > 0 else "BUY",
            market=order.market, symbol=order.symbol, order_type=kind, quantity=size, entry_price=level,
            reduce_only=True, status="OPEN", parent_id=order.order_id, bracket=label, created_at=closed_at,
        )
        insert(conn, owner, child, "{}")


def bar_priority(order, bar):
    if order.bracket == "TP" and (order.side == "SELL" and bar.open >= order.entry_price
                                 or order.side == "BUY" and bar.open <= order.entry_price):
        return 0  # A gap through a target is known before any intrabar stop hit.
    return 1 if order.bracket == "SL" else 2


def apply_bars(market, symbol, eligible):
    from app.core.config import settings
    from app.services import autopilot_risk

    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        cursor = conn.execute("SELECT closed_at FROM paper_trade_observations WHERE market=? AND symbol=?", (market, symbol)).fetchone()
        last_close = cursor["closed_at"] if cursor else 0
        for bar, (opening, closing) in eligible:
            if closing <= last_close:
                continue
            matches = []
            tracked = set()
            today = None
            if settings.autopilot_enabled:
                today = autopilot_risk.day_for()
                denomination = currency(market, symbol)
                stamp = autopilot_risk.now_ms()
                tracked = {row["user_id"] for row in conn.execute(
                    "SELECT user_id FROM paper_trade_positions WHERE market=? AND symbol=?", (market, symbol))}
                for owner in tracked:
                    autopilot_risk.paper_day(conn, owner, denomination, today)
                conn.execute("UPDATE paper_trade_positions SET mark=? WHERE market=? AND symbol=?", (bar.close, market, symbol))
                for owner in tracked:
                    autopilot_risk.trip_paper(conn, owner, denomination, today, stamp)
            for row in conn.execute("""SELECT user_id,order_json FROM trade_orders
                WHERE broker='PAPER' AND status='OPEN' AND created_at<=? AND json_extract(order_json,'$.market')=?
                AND json_extract(order_json,'$.symbol')=?""", (opening, market, symbol)).fetchall():
                order = ChartOrder.model_validate_json(row["order_json"])
                matches.append((bar_priority(order, bar), row["user_id"], order))
            for _, owner, old in sorted(matches, key=lambda item: (item[0], item[2].created_at, item[2].order_id)):
                _, order = order_row(conn, owner, old.order_id)
                if today and not order.reduce_only:
                    try:
                        autopilot_risk.check_paper_opening(conn, owner)
                    except PermissionError:
                        continue
                if order.status != "OPEN":
                    continue
                if today and not order.reduce_only and order.client_id.startswith("rule_"):
                    rule = conn.execute("SELECT expires_at,status FROM autopilot_rules WHERE id=? AND user_id=?",
                                        (order.client_id, owner)).fetchone()
                    if rule and (rule["status"] != "ORDERED" or stamp >= rule["expires_at"]):
                        save(conn, order.model_copy(update={"status": "CANCELLED", "revision": order.revision + 1}))
                        continue
                    price = conditioned_entry(order, bar) if rule else executable_price(order, bar)
                else:
                    price = executable_price(order, bar)
                if price is not None:
                    book_fill(conn, owner, order, price, bar, closing)
                    if today:
                        autopilot_risk.trip_paper(conn, owner, currency(market, symbol), today, stamp)
            conn.execute("UPDATE paper_trade_positions SET mark=? WHERE market=? AND symbol=?", (bar.close, market, symbol))
            if today:
                from app.services import autopilot_lifecycle

                autopilot_lifecycle.mark(conn, market, symbol, bar, opening, closing, broker="PAPER")
            last_close = closing
        if last_close:
            conn.execute("""INSERT INTO paper_trade_observations VALUES (?,?,?) ON CONFLICT(market,symbol)
                         DO UPDATE SET closed_at=excluded.closed_at""", (market, symbol, last_close))
