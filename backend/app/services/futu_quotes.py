"""Read-only Futunn Web API: OAuth, current candles and push session messages."""
from __future__ import annotations

import asyncio
import json
import math
import os
import re
import tempfile
import time
from collections import OrderedDict, deque
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4
from zoneinfo import ZoneInfo

import httpx

from app.core.secrets import SecretsManager
from app.schemas.market_series import OHLCVBar, StandardOHLCV
from app.services.indicator_clock import DAY_MS, EPOCH, containing_bar, session

API_URL = "https://webapi.futunn.com"
QUOTE_WS = "wss://webapi-quote.futunn.com/ws"
PERIODS = {"5m": ("5m", 6), "15m": ("15m", 7), "30m": ("30m", 8), "1H": ("60m", 9), "1D": ("1D", 2)}
REST_PERIODS = {**{period: item[1] for period, item in PERIODS.items()}, "1m": 1, "3m": 10, "10m": 26,
                "2H": 14, "3H": 29, "4H": 15, "1W": 3, "1M": 4, "3M": 11, "12M": 5}
CANDLE_FIELDS = ("open_price", "high_price", "low_price", "close_price", "volume")
HISTORY_LIMIT = 370
VENUES = ("HK", "US", "SH", "SZ", "BJ", "SG", "JP", "KR", "AU", "CA", "BMS", "BMD", "FX", "GI",
          "CC", "KS", "EC", "BD", "FD", "FT", "FTSN", "FTSP", "TFD")
SYMBOL_PATTERN = rf"(?:{'|'.join(VENUES)})\.[A-Za-z0-9.][A-Za-z0-9._+-]{{0,126}}"


class FutuError(RuntimeError):
    pass


class FutuQueryError(FutuError):
    def __init__(self, code):
        self.code = code
        super().__init__(f"Futu quote request was rejected ({code}).")


def valid_symbol(symbol):
    return isinstance(symbol, str) and re.fullmatch(SYMBOL_PATTERN, symbol) is not None


def configured_markets(settings):
    if not settings.futu_oauth_file or not Path(settings.futu_oauth_file).is_file():
        return set()
    return {"CN", "HK", "US"} & {market.strip().upper() for market in settings.futu_quote_markets.split(",")}


def futu_symbol(market, symbol):
    if market == "HK":
        return f"HK.{symbol.zfill(5)}"
    if market == "US" and not symbol.startswith("^"):
        return f"US.{symbol}"
    if market == "CN":
        exchange = "SH" if symbol.startswith(("5", "6", "9")) and not symbol.startswith("920") else "SZ"
        if symbol.startswith(("4", "8", "920")):
            exchange = "BJ"
        return f"{exchange}.{symbol}"
    raise ValueError("This symbol is not supported by the Futu stock stream.")


def require_quote_scope(scope):
    scopes = {item for item in scope.split() if not item.startswith("accid:")}
    if scopes != {"quote:read"}:
        raise FutuError("Authorize Futu with quote:read only.")


def save_grant(settings, client_id, refresh_token):
    path = Path(settings.futu_oauth_file)
    encrypted = SecretsManager(settings).encrypt(json.dumps({"client_id": client_id, "refresh_token": refresh_token}))
    with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", encoding="utf-8", delete=False) as file:
        temporary = Path(file.name)
        try:
            file.write(encrypted)
            file.close()
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


def response_data(payload, operation):
    result = payload.get("ret_code", payload.get("code"))
    if result != 0 or payload.get("skipped"):
        code = result if type(result) is int else "invalid response"
        raise FutuError(f"Futu {operation} was rejected ({code}).")
    return payload.get("data") or {}


def end_labeled(market, rows):
    """Infer the intraday label convention from exchange session boundaries."""
    conventions = set()
    for row in rows:
        stamp = row["time_key"]
        day = datetime.fromtimestamp(stamp / 1000, timezone.utc).date()
        for start, end in session(market, day):
            if stamp == start:
                conventions.add(False)
            if stamp == end:
                conventions.add(True)
    if len(conventions) != 1:
        raise FutuError("Futu intraday timestamps could not be aligned to an exchange session.")
    return conventions.pop()


def candle_bar(market, timeframe, row, end_label, *, pushed=False):
    stamp = row["time_ms" if pushed else "time_key"]
    if type(stamp) is not int or stamp % 1000:
        raise FutuError("Futu returned an invalid candle timestamp.")
    if timeframe == "1D":
        if row.get("date"):
            day = datetime.strptime(str(row["date"]), "%Y%m%d").date()
        else:
            instant = datetime.fromtimestamp(stamp / 1000, timezone.utc)
            local = ZoneInfo("America/New_York" if market == "US" else "Asia/Hong_Kong")
            day = instant.date() if stamp % DAY_MS == 0 else instant.astimezone(local).date()
        stamp = (day - EPOCH).days * DAY_MS
    elif end_label:
        span = containing_bar((market,), timeframe, stamp - 1)
        if span is None or span[1] != stamp:
            raise FutuError("Futu bar is not aligned to a session close label.")
        stamp = span[0]
    opening, high, low, close, volume = map(float, (row[field] for field in CANDLE_FIELDS))
    if market != "FUTU" and min(opening, high, low, close) <= 0:
        raise FutuError("Futu returned an empty or invalid equity candle.")
    return OHLCVBar(timestamp=stamp, open=opening, high=high, low=low, close=close, volume=volume)


class FutuQuotes:
    def __init__(self, settings):
        self.settings = settings
        self.connections = asyncio.Semaphore(8)
        self._lock = asyncio.Lock()
        self._grant = ""
        self._token = ""
        self._renew_at = 0.0
        self._retry_at = 0.0
        self._quote_locks = {market: asyncio.Lock() for market in ("CN", "HK", "US", "FUTU")}
        self._quotes = OrderedDict()
        self._series = OrderedDict()
        self._series_locks = tuple(asyncio.Lock() for _ in range(8))
        self._requests = deque()
        self._cooldown = 0.0

    async def bearer(self, http, rejected=None):
        async with self._lock:
            grant = Path(self.settings.futu_oauth_file).read_text(encoding="utf-8")
            # The operator can atomically replace the grant after re-authorizing.
            if grant != self._grant:
                self._grant, self._token, self._retry_at = grant, "", 0.0
            now = time.monotonic()
            if self._token and self._token != rejected and now < self._renew_at:
                return f"Bearer {self._token}"
            if now < self._retry_at:
                raise FutuError("Futu OAuth refresh is temporarily unavailable.")
            self._retry_at = now + 30
            credentials = json.loads(SecretsManager(self.settings).decrypt(grant))
            response = await http.post(f"{API_URL}/oauth2/token", data={"grant_type": "refresh_token", **credentials})
            if not response.is_success:
                raise FutuError("Futu OAuth refresh failed. Re-authorize the account if the grant expired.")
            payload = response.json()
            require_quote_scope(payload["scope"])
            token = payload["access_token"]
            if not isinstance(token, str) or not token:
                raise FutuError("Futu returned an invalid access token.")
            self._token = token
            self._renew_at = time.monotonic() + max(0, int(payload["expires_in"]) - 120)
            self._retry_at = 0.0
            return f"Bearer {self._token}"

    async def request(self, http, method, path, **kwargs):
        url = f"{API_URL}/api/v1.0/quote/{path}"
        token = await self.bearer(http)

        async def send(authorization):
            now = time.monotonic()
            while self._requests and now - self._requests[0] >= 60:
                self._requests.popleft()
            if len(self._requests) >= 80 or now < self._cooldown:
                raise FutuQueryError(-11)
            self._requests.append(now)
            return await http.request(method, url, headers={"Authorization": authorization}, **kwargs)

        response = await send(token)
        if response.status_code == 401:
            response = await send(await self.bearer(http, rejected=token.removeprefix("Bearer ")))
        payload = response.json() if response.is_success else {}
        code = payload.get("ret_code", payload.get("code"))
        if response.status_code == 429 or code == -11:
            header = response.headers.get("Retry-After", "")
            delay = min(60, max(1, int(header))) if header.isascii() and header.isdecimal() and len(header) <= 5 else 5
            self._cooldown = max(self._cooldown, time.monotonic() + delay)
            raise FutuQueryError(-11)
        response.raise_for_status()
        if code != 0:
            raise FutuQueryError(code)
        return payload

    async def candles(self, http, symbol, timeframe, count, *, forward=False):
        params = {"num": min(HISTORY_LIMIT, count), "ktype": REST_PERIODS[timeframe], "autype": int(forward), "extended_time": 0}
        return (await self.request(http, "GET", f"{symbol}/cur-kline", params=params))["data"]["kline_list"]

    async def chart_series(self, market, code, timeframe, count, *, forward=False):
        native = market == "FUTU"
        if native:
            if not configured_markets(self.settings) or not valid_symbol(code) or timeframe not in REST_PERIODS or forward:
                return None
        elif market not in configured_markets(self.settings) or timeframe not in PERIODS or (forward and timeframe != "1D"):
            return None
        symbol = code if native else futu_symbol(market, code)
        key = (market, symbol, timeframe, forward)
        async with self._series_locks[hash(key) % len(self._series_locks)]:
            cached = self._series.get(key)
            if not cached or cached[0] <= time.monotonic():
                async with httpx.AsyncClient(timeout=4) as http:
                    raw = await self.candles(http, symbol, timeframe, HISTORY_LIMIT, forward=forward)
                rows = [row for row in raw if row.get("code") == symbol]
                end_label = not native and timeframe != "1D" and end_labeled(market, rows)
                bars = {}
                for row in rows:
                    try:
                        if native and timeframe not in {"1D", "1W", "1M", "3M", "12M"}:
                            bar = candle_bar(market, timeframe, row, False)
                        elif native:
                            bar = candle_bar(market, "1D", row, False)
                        else:
                            bar = candle_bar(market, timeframe, row, end_label)
                    except (FutuError, ValueError, TypeError, KeyError):
                        continue
                    bars[bar.timestamp] = bar
                cached = (time.monotonic() + (15 if forward else 4), [bars[stamp] for stamp in sorted(bars)])
                self._series[key] = cached
            self._series.move_to_end(key)
            if len(self._series) > 128:
                self._series.popitem(last=False)
        if not cached[1]:
            return None
        unit = "none" if native and symbol.startswith("CC.") else "provider" if native else "shares"
        return StandardOHLCV(symbol=code, market=market, timeframe=timeframe, bars=cached[1][-count:],
                             adjustment="forward" if forward else "unadjusted", source="futu", volume_unit=unit)

    async def snapshots(self, market, codes):
        enabled = configured_markets(self.settings)
        if market not in enabled and not (market == "FUTU" and enabled):
            return {}
        symbols = {}
        for code in codes[:400]:
            try:
                if market == "FUTU":
                    if valid_symbol(code):
                        symbols[code] = code
                else:
                    symbols[futu_symbol(market, code)] = code
            except ValueError:
                continue
        async with self._quote_locks[market]:
            now = time.monotonic()
            missing = [symbol for symbol in symbols if self._quotes.get((market, symbol), (0, None))[0] <= now]
            if missing:
                quotes = await self._load_quotes(missing, market, symbols)
                for symbol in missing:
                    key = (market, symbol)
                    self._quotes[key] = (time.monotonic() + (2 if symbol in quotes else 20), quotes.get(symbol))
                    self._quotes.move_to_end(key)
                while len(self._quotes) > 512:
                    self._quotes.popitem(last=False)
            return {code: row for symbol, code in symbols.items() if (row := self._quotes.get((market, symbol), (0, None))[1])}

    async def _load_quotes(self, symbols, market, codes):
        async with httpx.AsyncClient(timeout=4) as http:
            payload = await self.request(http, "POST", "stock-quote", json={"code_list": symbols})
            return {
                row["code"]: stock_quote(row, market, codes[row["code"]])
                for row in (payload.get("data") or {}).get("quote_list", [])
                if row.get("code") in symbols and quote_price_available(row, native=market == "FUTU")
            }


def quote_price_available(row, *, native):
    price = row.get("last_price")
    return type(price) in (int, float) and math.isfinite(price) and (price > 0 or native and bool(row.get("data_time")))


def stock_quote(row, market, code):
    price = float(row["last_price"])
    previous = float(row.get("prev_close_price") or 0)
    stamp = row.get("data_time_ms", row.get("data_time"))
    now = datetime.now(timezone.utc)
    now_ms = now.timestamp() * 1000
    currency = {"CN": "CNY", "HK": "HKD", "US": "USD"}.get(market)
    regular_start = next((start for start, end in session(market, now.date()) if start <= now_ms < end), None) if currency else None
    volume = row.get("volume")
    if market == "FUTU" and code.startswith("CC."):
        # The quote interface omits volume precision on crypto markets.
        volume = None
    return {
        "code": code, "market": market, "name": row.get("sc_name") or row.get("name") or code,
        "name_en": row.get("name") or None, "latest_price": price, "prev_close": previous,
        "change_amount": price - previous if previous > 0 else None,
        "change_pct": (price / previous - 1) * 100 if previous > 0 else None,
        "open": row.get("open_price") or None, "high": row.get("high_price") or None, "low": row.get("low_price") or None,
        "volume": volume, "amount": row.get("turnover"),
        "turnover": row.get("turnover_rate"), "amplitude": row.get("amplitude"),
        "currency": currency, "source": "futu",
        "quote_at": datetime.fromtimestamp(stamp / 1000, timezone.utc).isoformat() if stamp else None,
        "suspended": row.get("suspension") is True,
        "regular_open": regular_start is not None if currency else None,
        "futu_fields": {key: row[key] for key in (
            "pre_market", "after_market", "overnight", "option_ex_data", "future_ex_data",
            "event_contract_ex_data", "sec_status", "dark_status", "listing_date",
        ) if key in row},
        "stale": regular_start is not None and now_ms - max(stamp or 0, regular_start) > 90_000,
    }


async def command(socket, action, *, on_push=None, skipped=None, **params):
    request_id = uuid4().hex
    await socket.send(json.dumps({"id": request_id, "action": action, **params}))
    pending = []
    async with asyncio.timeout(8):
        while True:
            payload = json.loads(await socket.recv())
            if payload.get("type"):
                if on_push is not None:
                    on_push(payload)
                elif payload["type"] == "KLINE":
                    pending.append(payload)
                    if len(pending) >= 128:
                        raise FutuError("Too many Futu updates while waiting for a response.")
                continue
            data = payload.get("data") or {}
            reply_id = payload.get("id") or data.get("id")
            if reply_id and reply_id != request_id:
                continue
            if action in {"auth", "refresh"}:
                if not (payload.get("session_id") or data.get("session_id")):
                    raise FutuError(f"Futu WebSocket {action} was rejected.")
            elif skipped is not None and payload.get("ret_code") in (-8, -9):
                skipped.update(params.get("quote", []))
            elif skipped is not None and payload.get("ret_code") == 0 and data.get("code", 0) == 0:
                skipped.update(item["code"] for item in payload.get("skipped", []) if isinstance(item, dict) and "code" in item)
            elif response_data(payload, "subscription").get("code", 0) != 0:
                raise FutuError("Futu WebSocket subscription was rejected.")
            return pending
