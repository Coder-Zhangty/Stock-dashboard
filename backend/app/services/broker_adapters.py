"""Broker execution boundary. The gateway does not expose credentials to the browser."""
from __future__ import annotations

import asyncio
import ssl
from abc import ABC, abstractmethod
from contextlib import asynccontextmanager
from uuid import NAMESPACE_URL, uuid5

import httpx

from app.core.config import settings
from app.schemas.trading import AccountBalance, AccountSnapshot, ChartOrder, Position
from app.services import paper_trading
from app.services.market_gateway import parse_instrument


class BrokerRejected(ValueError):
    """The venue explicitly rejected the action; it did not create an order."""


STATUS = {
    "working": "OPEN", "presubmitted": "OPEN", "submitted": "OPEN", "pendingsubmit": "OPEN",
    "pendingcancel": "CANCEL_PENDING", "inactive": "REJECTED", "filled": "FILLED", "partiallyfilled": "PARTIAL",
    "cancelled": "CANCELLED", "canceled": "CANCELLED", "apicancelled": "CANCELLED",
    "open": "OPEN", "closed": "FILLED", "expired": "CANCELLED", "rejected": "REJECTED",
    "submitted_all": "OPEN", "submitting": "OPEN", "filled_all": "FILLED", "filled_part": "PARTIAL",
    "cancelled_all": "CANCELLED", "cancelled_part": "CANCELLED", "failed": "REJECTED",
    "cancelling_all": "CANCEL_PENDING", "cancelling_part": "CANCEL_PENDING", "partial": "PARTIAL",
}


def status(value, default="UNKNOWN"):
    return STATUS.get(str(value).lower().replace(" ", ""), default)


def finite(value, fallback=None):
    try:
        number = float(value)
        return number if abs(number) < float("inf") else fallback
    except (ValueError, TypeError):
        return fallback


def updated(order, row, fields):
    names = ("provider_order_id", "status", "filled_qty", "filled_price")
    result = dict(zip(names, (row.get(key) for key in fields), strict=True))
    result["provider_order_id"] = str(result["provider_order_id"]) if result["provider_order_id"] is not None else order.provider_order_id
    result["status"] = status(result["status"], order.status)
    result["filled_qty"] = max(order.filled_qty, finite(result["filled_qty"], order.filled_qty))
    if result["filled_qty"] > 0:
        result["filled_price"] = finite(result["filled_price"]) or order.filled_price
        if result["status"] == "OPEN" and result["filled_qty"] < order.quantity:
            result["status"] = "PARTIAL"
    else:
        result["filled_price"] = None
    return order.model_copy(update=result)


def order_price(order, value):
    price = finite(value)
    if order.order_type != "MARKET" and price is not None and price > 0:
        return order.model_copy(update={"entry_price": price})
    return order


class BaseBrokerAdapter(ABC):
    @abstractmethod
    async def account(self, owner: str) -> AccountSnapshot: ...
    @abstractmethod
    async def place(self, order: ChartOrder) -> ChartOrder: ...
    @abstractmethod
    async def modify(self, order: ChartOrder, price: float) -> ChartOrder: ...
    @abstractmethod
    async def cancel(self, order: ChartOrder) -> ChartOrder: ...

    async def reconcile(self, orders: list[ChartOrder]) -> list[ChartOrder]:
        return orders

    async def acknowledge(self, order: ChartOrder) -> ChartOrder:
        raise BrokerRejected("This broker has no secondary confirmation")


class PaperAdapter(BaseBrokerAdapter):
    async def account(self, owner):
        return await asyncio.to_thread(paper_trading.paper_account, owner)

    async def place(self, order):
        return order.model_copy(update={"status": "OPEN"})

    async def modify(self, order, price):
        return order.model_copy(update={"entry_price": price})

    async def cancel(self, order):
        return order.model_copy(update={"status": "CANCELLED"})


def trusted_url(configured):
    url = httpx.URL(configured)
    if not url.host or url.userinfo or url.query or url.fragment or not (
        url.scheme == "https" or url.scheme == "http" and url.host in {"localhost", "127.0.0.1", "::1"}
    ):
        raise BrokerRejected("Broker gateway requires HTTPS or local loopback HTTP")
    return str(url).rstrip("/")


class JsonBroker(BaseBrokerAdapter):
    def __init__(self, base, headers=None, verify=True):
        self.base = trusted_url(base)
        self.headers = headers
        self.verify = verify

    async def call(self, method, path, **kwargs):
        async with httpx.AsyncClient(timeout=12, verify=self.verify, trust_env=False, follow_redirects=False, headers=self.headers) as client:
            result = await client.request(method, self.base + path, **kwargs)
            if not result.is_success:
                if result.status_code in {400, 401, 403, 404, 422}:
                    raise BrokerRejected(f"Broker returned HTTP {result.status_code}")
                result.raise_for_status()
            return result.json() if result.content else {}


class IBKRAdapter(JsonBroker):
    def __init__(self):
        ca = settings.broker_ibkr_ca_file
        super().__init__(settings.broker_ibkr_url, verify=ssl.create_default_context(cafile=ca) if ca else True)
        self.account_id = settings.broker_ibkr_account

    async def account(self, owner):
        ledger = await self.call("GET", f"/portfolio/{self.account_id}/ledger")
        positions = []
        for index in range(20):
            page = await self.call("GET", f"/portfolio/{self.account_id}/positions/{index}")
            if not page:
                break
            positions.extend(page)
        balances = [AccountBalance(currency=denom, equity=finite(row.get("netliquidationvalue"), 0),
                                   cash=finite(row.get("cashbalance"), 0), buying_power=max(0, finite(row.get("cashbalance"), 0)),
                                   margin_used=finite(row.get("maintmarginreq")))
                    for denom, row in ledger.items() if denom in {"USD", "HKD", "CNY"} and isinstance(row, dict)]
        result = []
        for row in positions:
            qty, basis = finite(row.get("position"), 0), finite(row.get("avgPrice"), 0)
            mark, pnl = finite(row.get("mktPrice")), finite(row.get("unrealizedPnl"))
            if not qty:
                continue
            denom = row.get("currency") or "USD"
            market = {"HKD": "HK", "CNY": "CN"}.get(denom, "US")
            try:
                symbol = parse_instrument(str(row["contractDesc"]).split()[0].replace("-", "."), market).symbol
            except (ValueError, KeyError, IndexError):
                continue
            result.append(Position(market=market, symbol=symbol, quantity=qty, average_price=basis, currency=denom,
                                   mark=mark, unrealized_pnl=pnl, pnl_pct=pnl / (abs(qty) * basis) if pnl is not None and basis > 0 else None))
        return AccountSnapshot(broker="IBKR", balances=balances, positions=result)

    async def contract(self, order):
        symbol = str(int(order.symbol)) if order.market == "HK" else order.symbol
        rows = await self.call("GET", "/iserver/secdef/search", params={"symbol": symbol})
        currency = paper_trading.currency(order.market)
        matches = [row for row in rows if str(row.get("symbol", "")).replace(" ", ".") == symbol
                   and row.get("currency", currency) == currency and any(
                       section.get("secType") == "STK" for section in row.get("sections", []))]
        if len(matches) != 1:
            raise BrokerRejected("A unique IBKR stock contract could not be resolved")
        return int(matches[0]["conid"])

    @staticmethod
    def payload(order, conid, price=None):
        data = {"conid": conid, "side": order.side, "quantity": order.quantity, "tif": "DAY",
                "orderType": {"MARKET": "MKT", "LIMIT": "LMT", "STOP": "STP"}[order.order_type], "outsideRTH": False}
        if order.order_type != "MARKET":
            data["price"] = price if price is not None else order.entry_price
        return data

    @staticmethod
    def reply(order, result):
        rows = result if isinstance(result, list) else [result]
        first = rows[0] if rows else {}
        if first.get("error"):
            raise BrokerRejected("IBKR rejected the order")
        if first.get("message") and first.get("id") and not first.get("order_id"):
            text = first["message"]
            message = "\n".join(str(item) for item in text) if isinstance(text, list) else str(text)
            return order.model_copy(update={"status": "NEEDS_CONFIRMATION", "confirmation": str(first["id"]), "venue_notice": message[:1200]})
        if not first.get("order_id"):
            return order.model_copy(update={"status": "UNKNOWN"})
        return order.model_copy(update={"status": status(first.get("order_status"), "OPEN"),
                                        "provider_order_id": str(first["order_id"]), "confirmation": None, "venue_notice": None})

    async def place(self, order):
        conid = await self.contract(order)
        parent = self.payload(order, conid) | {"cOID": order.client_id, "acctId": self.account_id}
        batch = [parent]
        for name, value in (("STP", order.stop_loss_price), ("LMT", order.take_profit_price)):
            if value is not None:
                batch.append({"conid": conid, "side": "SELL" if order.side == "BUY" else "BUY", "quantity": order.quantity,
                              "price": value, "tif": "GTC", "orderType": name, "parentId": order.client_id,
                              "acctId": self.account_id, "outsideRTH": False, "cOID": f"{order.client_id}-{name}"})
        return self.reply(order, await self.call("POST", f"/iserver/account/{self.account_id}/orders", json={"orders": batch}))

    async def acknowledge(self, order):
        if not order.confirmation:
            raise BrokerRejected("No venue confirmation is pending")
        return self.reply(order, await self.call("POST", f"/iserver/reply/{order.confirmation}", json={"confirmed": True}))

    async def modify(self, order, price):
        result = await self.call("POST", f"/iserver/account/{self.account_id}/order/{order.provider_order_id}",
                                 json=self.payload(order, await self.contract(order), price))
        return self.reply(order.model_copy(update={"entry_price": price}), result)

    async def cancel(self, order):
        result = await self.call("DELETE", f"/iserver/account/{self.account_id}/order/{order.provider_order_id}")
        if result.get("error"):
            raise BrokerRejected("IBKR refused to cancel")
        # IBKR queues the cancel; the account feed decides whether a fill won the race.
        return order.model_copy(update={"status": "CANCEL_PENDING"})

    async def reconcile(self, orders):
        response = await self.call("GET", "/iserver/account/orders")
        rows = [row for row in response.get("orders", []) if (row.get("acct") or row.get("account")) == self.account_id]
        by_key = {str(row.get("orderId")): row for row in rows}
        by_client = {row.get("order_ref"): row for row in rows if row.get("order_ref")}
        result = []
        known_legs = {item.order_id: item for item in orders if item.parent_id}
        for order in orders:
            match = by_key.get(order.provider_order_id) or by_client.get(order.client_id)
            current = updated(order_price(order, match.get("price")), match, ("orderId", "status", "filledQuantity", "avgPrice")) if match else order
            result.append(current)
            if order.parent_id:
                continue
            for label, suffix, kind in (("SL", "STP", "STOP"), ("TP", "LMT", "LIMIT")):
                child = by_client.get(f"{order.client_id}-{suffix}") or next((row for row in rows
                    if str(row.get("parentId") or row.get("parent_order_id") or "") == current.provider_order_id
                    and str(row.get("orderType", "")).lower() in {suffix.lower(), kind.lower()}), None)
                if child and child.get("orderId"):
                    child_id = f"{order.order_id}-{label}"
                    prior = known_legs.get(child_id)
                    size = finite(child.get("totalSize")) or (prior.quantity if prior else order.quantity)
                    price = finite(child.get("price")) or (prior.entry_price if prior else order.stop_loss_price if label == "SL" else order.take_profit_price)
                    result.append(updated((prior or order).model_copy(update={
                        "order_id": child_id, "client_id": f"{order.client_id}-{suffix}", "parent_id": order.order_id, "bracket": label,
                        "order_type": kind, "entry_price": price, "reduce_only": True, "side": "SELL" if order.side == "BUY" else "BUY",
                        "quantity": size, "stop_loss_price": None, "take_profit_price": None, "risk_sizing": None,
                    }), child, ("orderId", "status", "filledQuantity", "avgPrice")))
        known = {item.provider_order_id for item in result}
        for row in rows:
            identifier = str(row.get("orderId") or "")
            if not identifier or identifier in known or status(row.get("status")) not in {"OPEN", "PARTIAL", "CANCEL_PENDING"}:
                continue
            direction = str(row.get("side", "")).upper()
            raw = str(row.get("orderType", "")).upper()
            order_type = {"LMT": "LIMIT", "STP": "STOP", "MKT": "MARKET"}.get(raw, raw)
            denomination = row.get("currency", "USD")
            market = {"HKD": "HK", "CNY": "CN"}.get(denomination, "US")
            size = finite(row.get("totalSize")) or finite(row.get("remainingQuantity"), 0) + finite(row.get("filledQuantity"), 0)
            if row.get("secType", "STK") != "STK" or direction not in {"BUY", "SELL"} or order_type not in {"LIMIT", "MARKET", "STOP"} or size <= 0:
                continue
            try:
                symbol = parse_instrument(str(row.get("ticker", "")).replace("-", "."), market).symbol
            except ValueError:
                continue
            uuid = uuid5(NAMESPACE_URL, f"trade-dashboard:ibkr:{self.account_id}:{identifier}").hex
            item = ChartOrder(broker="IBKR", order_id=f"ord_{uuid}", client_id=f"external_{uuid}", market=market,
                              symbol=symbol, side=direction, order_type=order_type, quantity=size,
                              entry_price=finite(row.get("price")) or None, status=status(row.get("status")), created_at=0,
                              provider_order_id=identifier, read_only=True)
            result.append(updated(item, row, ("orderId", "status", "filledQuantity", "avgPrice")))
        return list({item.order_id: item for item in result}.values())


class BridgeAdapter(JsonBroker):
    """QMT, Ptrade and Tiger can run in the broker's own runtime via the typed bridge."""
    def __init__(self, broker, base):
        super().__init__(base, {"Authorization": f"Bearer {settings.broker_bridge_token}"})
        self.broker = broker

    async def account(self, owner):
        snapshot = AccountSnapshot.model_validate(await self.call("GET", "/account"))
        if snapshot.broker != self.broker:
            raise RuntimeError("Bridge returned a mismatched account")
        return snapshot

    async def place(self, order):
        return self.validate(order, await self.call("POST", "/orders", json=order.model_dump()))

    async def modify(self, order, price):
        return self.validate(order, await self.call("PATCH", f"/orders/{order.provider_order_id}", json={"price": price}))

    async def cancel(self, order):
        return self.validate(order, await self.call("DELETE", f"/orders/{order.provider_order_id}"))

    def validate(self, order, result):
        item = ChartOrder.model_validate(result)
        if item.broker != self.broker or item.client_id != order.client_id or item.symbol != order.symbol or item.market != order.market:
            raise RuntimeError("Bridge returned a mismatched order")
        return item.model_copy(update={"order_id": order.order_id, "revision": order.revision})

    async def reconcile(self, orders):
        rows = await self.call("GET", "/orders")
        by_client = {row["client_id"]: row for row in rows}
        result = [self.validate(order, by_client.pop(order.client_id)) if order.client_id in by_client else order for order in orders]
        for row in by_client.values():
            item = ChartOrder.model_validate(row)
            if item.broker == self.broker and item.provider_order_id and item.status in {"OPEN", "PARTIAL", "CANCEL_PENDING"}:
                key = uuid5(NAMESPACE_URL, f"trade-dashboard:{self.broker}:{item.provider_order_id}").hex
                result.append(item.model_copy(update={"order_id": f"ord_{key}", "read_only": True}))
        return result


class CCXTAdapter(BaseBrokerAdapter):
    @asynccontextmanager
    async def connection(self):
        try:
            import ccxt.async_support as ccxt
        except ImportError as exc:
            raise BrokerRejected("Install ccxt to enable this exchange connector") from exc
        if settings.broker_ccxt_exchange not in ccxt.exchanges:
            raise BrokerRejected("Unknown CCXT exchange")
        connection = getattr(ccxt, settings.broker_ccxt_exchange)({
            "apiKey": settings.broker_ccxt_key, "secret": settings.broker_ccxt_secret,
            "password": settings.broker_ccxt_password or None, "enableRateLimit": True,
        })
        try:
            yield connection
        except (ccxt.InvalidOrder, ccxt.InsufficientFunds, ccxt.AuthenticationError, ccxt.NotSupported) as exc:
            raise BrokerRejected(f"Exchange refused the request: {type(exc).__name__}") from exc
        finally:
            await connection.close()

    @staticmethod
    def symbol(order):
        if order.market != "CRYPTO":
            raise BrokerRejected("CCXT supports crypto assets")
        return order.symbol.replace("-", "/")

    async def account(self, owner):
        async with self.connection() as exchange:
            balance = await exchange.fetch_balance()
            markets = await exchange.load_markets()
            totals = balance.get("total", {})
            free = balance.get("free", {})
            denominations = ("USD", "USDT", "USDC", "EUR", "GBP")
            preferred = sorted(denominations, key=lambda item: finite(free.get(item), 0), reverse=True)
            symbols = [next((f"{asset}/{denom}" for denom in preferred if f"{asset}/{denom}" in markets), None)
                       for asset, quantity in totals.items() if asset not in denominations and finite(quantity, 0) > 0]
            symbols = [symbol for symbol in symbols if symbol]
            tickers = await exchange.fetch_tickers(symbols) if symbols and exchange.has.get("fetchTickers") else {}
            positions = []
            for symbol in symbols:
                ticker = tickers.get(symbol) or await exchange.fetch_ticker(symbol)
                mark = finite(ticker.get("last"))
                asset, quote = symbol.split("/")
                if mark:
                    positions.append(Position(market="CRYPTO", symbol=symbol.replace("/", "-"), quantity=totals[asset],
                                              average_price=0, mark=mark, currency=quote))
            balances = []
            for denom in denominations:
                cash = finite(totals.get(denom), 0)
                equity = cash + sum(item.quantity * item.mark for item in positions if item.currency == denom)
                if equity > 0:
                    balances.append(AccountBalance(currency=denom, equity=equity, cash=cash, buying_power=finite(free.get(denom), 0)))
            return AccountSnapshot(broker="CCXT", positions=positions, balances=balances)

    async def place(self, order):
        async with self.connection() as exchange:
            symbol = self.symbol(order)
            await exchange.load_markets()
            if not order.reduce_only and order.side == "SELL":
                raise BrokerRejected("The configured CCXT adapter uses spot balances")
            params = {"clientOrderId": order.client_id}
            for feature, price in (("stopLoss", order.stop_loss_price), ("takeProfit", order.take_profit_price)):
                if price is not None:
                    if not exchange.feature_value(symbol, "createOrder", f"{feature}.triggerPrice"):
                        raise BrokerRejected("This venue does not support the requested native protective bracket")
                    params[feature] = {"triggerPrice": price}
            if order.order_type == "STOP":
                params["triggerPrice"] = order.entry_price
            kind = "market" if order.order_type in {"MARKET", "STOP"} else "limit"
            row = await exchange.create_order(symbol, kind, order.side.lower(), order.quantity,
                                              order.entry_price if kind == "limit" else None, params)
            return updated(order.model_copy(update={"status": "OPEN"}), row, ("id", "status", "filled", "average"))

    async def modify(self, order, price):
        async with self.connection() as exchange:
            if not exchange.has.get("editOrder"):
                raise BrokerRejected("This venue does not offer atomic order edits")
            row = await exchange.edit_order(order.provider_order_id, self.symbol(order), "limit" if order.order_type == "LIMIT" else "market",
                                            order.side.lower(), order.quantity, price if order.order_type == "LIMIT" else None,
                                            {"triggerPrice": price} if order.order_type == "STOP" else {})
            return updated(order.model_copy(update={"entry_price": price}), row, ("id", "status", "filled", "average"))

    async def cancel(self, order):
        async with self.connection() as exchange:
            row = await exchange.cancel_order(order.provider_order_id, self.symbol(order))
            return updated(order.model_copy(update={"status": "CANCEL_PENDING"}), row, ("id", "status", "filled", "average"))

    async def reconcile(self, orders):
        if not orders:
            return orders
        async with self.connection() as exchange:
            result = []
            history = {}
            for order in orders:
                row = None
                if order.status == "FILLED":
                    result.append(order)
                    continue
                symbol = self.symbol(order)
                if order.provider_order_id and exchange.has.get("fetchOrder"):
                    try:
                        row = await exchange.fetch_order(order.provider_order_id, symbol)
                    except Exception:
                        pass
                if not row:
                    if symbol not in history:
                        matches = {}
                        for feature, fetch in (("fetchOpenOrders", exchange.fetch_open_orders), ("fetchClosedOrders", exchange.fetch_closed_orders)):
                            if exchange.has.get(feature):
                                try:
                                    matches.update((item["clientOrderId"], item) for item in await fetch(symbol) if item.get("clientOrderId"))
                                except Exception:
                                    continue
                        history[symbol] = matches
                    row = history[symbol].get(order.client_id)
                if row:
                    price = row.get("triggerPrice") if order.order_type == "STOP" else row.get("price")
                    order = updated(order_price(order, price), row, ("id", "status", "filled", "average"))
                result.append(order)
            return result


class FutuAdapter(BaseBrokerAdapter):
    async def _run(self, market, action, *, unlock=False):
        def call():
            try:
                import futu
            except ImportError as exc:
                raise BrokerRejected("Install futu-api to enable OpenD") from exc
            if market not in {"US", "HK", "CN"}:
                raise BrokerRejected("OpenD supports stock orders")
            route = {"US": futu.TrdMarket.US, "HK": futu.TrdMarket.HK, "CN": futu.TrdMarket.CN}
            context = futu.OpenSecTradeContext(filter_trdmarket=route[market], host=settings.broker_futu_host,
                                               port=settings.broker_futu_port)
            try:
                if unlock and settings.broker_futu_unlock:
                    code, _ = context.unlock_trade(password=settings.broker_futu_unlock)
                    if code != futu.RET_OK:
                        raise BrokerRejected("OpenD could not unlock this account")
                return action(context, futu)
            finally:
                context.close()
        return await asyncio.to_thread(call)

    async def account(self, owner):
        def read(context, futu):
            kwargs = {"trd_env": futu.TrdEnv.REAL, "acc_id": settings.broker_futu_account}
            ret, funds = context.accinfo_query(**kwargs)
            code, inventory = context.position_list_query(**kwargs)
            if ret != futu.RET_OK or code != futu.RET_OK:
                raise BrokerRejected("OpenD account not accessible")
            balances = []
            denom = str(funds.iloc[0].get("currency", "HKD")) if len(funds) else "HKD"
            for _, row in funds.iterrows():
                for currency in ("USD", "HKD", "CNY"):
                    prefix = currency.lower()
                    cash = finite(row.get(f"{prefix}_cash"), finite(row.get("cash"), 0) if currency == denom else None)
                    if cash is not None:
                        balances.append(AccountBalance(currency=currency, cash=cash, equity=finite(
                            row.get(f"{prefix}_assets"), finite(row.get("total_assets"), 0) if currency == denom else cash),
                            buying_power=finite(row.get("power"), cash) if currency == denom else cash,
                            margin_used=finite(row.get("maintenance_margin")) if currency == denom else None))
            positions = []
            for _, row in inventory.iterrows():
                exchange, _, symbol = row["code"].partition(".")
                market = {"SH": "CN", "SZ": "CN", "HK": "HK", "US": "US"}.get(exchange)
                qty = finite(row.get("qty"), 0)
                if str(row.get("position_side")).upper() == "SHORT":
                    qty = -abs(qty)
                if market and qty:
                    positions.append(Position(market=market, symbol=symbol, quantity=qty, average_price=finite(row.get("cost_price"), 0),
                                              mark=finite(row.get("nominal_price")), unrealized_pnl=finite(row.get("pl_val")),
                                              pnl_pct=finite(row.get("pl_ratio"), 0) / 100, currency=paper_trading.currency(market)))
            return AccountSnapshot(broker="FUTU", balances=balances, positions=positions)
        return await self._run(settings.broker_futu_market, read)

    async def place(self, order):
        if order.stop_loss_price or order.take_profit_price:
            raise BrokerRejected("OpenD cannot submit these orders as an atomic protective bracket")
        def place(context, futu):
            market = ("SH" if order.symbol.startswith("6") else "SZ") if order.market == "CN" else order.market
            kind = {"LIMIT": futu.OrderType.NORMAL, "MARKET": futu.OrderType.MARKET, "STOP": futu.OrderType.STOP}[order.order_type]
            ret, data = context.place_order(price=order.entry_price or 0, qty=order.quantity, code=f"{market}.{order.symbol}",
                                            trd_side=getattr(futu.TrdSide, order.side), order_type=kind, trd_env=futu.TrdEnv.REAL,
                                            acc_id=settings.broker_futu_account, remark=order.client_id,
                                            **({"aux_price": order.entry_price} if order.order_type == "STOP" else {}))
            if ret != futu.RET_OK or data.empty:
                raise BrokerRejected("OpenD refused the order")
            return updated(order.model_copy(update={"status": "OPEN"}), data.iloc[0],
                           ("order_id", "order_status", "dealt_qty", "dealt_avg_price"))
        return await self._run(order.market, place, unlock=True)

    async def _modify(self, order, price, cancel):
        def write(context, futu):
            op = futu.ModifyOrderOp.CANCEL if cancel else futu.ModifyOrderOp.NORMAL
            ret, data = context.modify_order(op, order.provider_order_id, qty=order.quantity, price=price,
                                             trd_env=futu.TrdEnv.REAL, acc_id=settings.broker_futu_account,
                                             **({"aux_price": price} if not cancel and order.order_type == "STOP" else {}))
            if ret != futu.RET_OK:
                raise BrokerRejected("OpenD refused to modify the order")
            return order.model_copy(update={"status": "CANCEL_PENDING"} if cancel else {"entry_price": price})
        return await self._run(order.market, write, unlock=True)

    async def modify(self, order, price):
        return await self._modify(order, price, False)

    async def cancel(self, order):
        return await self._modify(order, order.entry_price or 0, True)

    async def reconcile(self, orders):
        async def read(market):
            def query(context, futu):
                code, items = context.order_list_query(trd_env=futu.TrdEnv.REAL, acc_id=settings.broker_futu_account)
                return items.to_dict("records") if code == futu.RET_OK else []
            return await self._run(market, query)
        batches = await asyncio.gather(*(read(market) for market in {item.market for item in orders}), return_exceptions=True)
        rows = [row for batch in batches if isinstance(batch, list) for row in batch]
        by_id = {str(row["order_id"]): row for row in rows}
        by_client = {row.get("remark"): row for row in rows}
        output = []
        for order in orders:
            row = by_id.get(order.provider_order_id) or by_client.get(order.client_id)
            if row:
                price = row.get("aux_price") if order.order_type == "STOP" else row.get("price")
                order = updated(order_price(order, price), row, ("order_id", "order_status", "dealt_qty", "dealt_avg_price"))
            output.append(order)
        return output


def enabled_brokers(user):
    enabled = ["PAPER"]
    approved = {item.strip().lower() for item in settings.broker_live_users.split(",") if item.strip()}
    if not settings.broker_live_enabled or not ({user.id.lower(), user.email.lower()} & approved):
        return enabled
    configured = {
        "IBKR": settings.broker_ibkr_url and settings.broker_ibkr_account,
        "FUTU": settings.broker_futu_host and settings.broker_futu_account,
        "CCXT": settings.broker_ccxt_exchange and settings.broker_ccxt_key and settings.broker_ccxt_secret,
        "TIGER": settings.broker_tiger_url and settings.broker_bridge_token,
        "QMT": settings.broker_qmt_url and settings.broker_bridge_token,
        "PTRADE": settings.broker_ptrade_url and settings.broker_bridge_token,
    }
    return enabled + [broker for broker, available in configured.items() if available]


def adapter(user, broker):
    if broker not in enabled_brokers(user):
        raise PermissionError("This broker is not enabled for the account")
    direct = {"PAPER": PaperAdapter, "IBKR": IBKRAdapter, "FUTU": FutuAdapter, "CCXT": CCXTAdapter}
    if broker in direct:
        return direct[broker]()
    return BridgeAdapter(broker, getattr(settings, f"broker_{broker.lower()}_url"))
