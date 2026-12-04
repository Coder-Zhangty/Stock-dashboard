"""Public market-data views backed by the configured read-only Futu grant."""
import asyncio
import json
import math
import re
import time
from collections import OrderedDict
from datetime import date

import httpx
from fastapi import APIRouter, HTTPException, Query, Request, Response

from app.core.config import settings
from app.schemas.market_series import OHLCVBar, StandardOHLCV, Timeframe
from app.services import futu_quotes as futu
from app.services.indicator_clock import DAY_MS

router = APIRouter(prefix="/api/v1/market/futu", tags=["Futu market data"])
MACRO_REGIONS = ("US", "CN", "HK", "JP", "SG", "AU", "CA", "MY")
MACRO_CODE = re.compile(rf"MACRO\.({'|'.join(MACRO_REGIONS)})\.([0-9]{{1,12}})")
MACRO_TERMS = re.compile(r"\b(?:cpi|ppi|gdp|pmi|pce|inflation|unemployment|payrolls|retail sales|interest rate)\b|通胀|物价|失业|非农|利率|国内生产总值|零售", re.I)
OPTION_CODE = re.compile(r"(?P<root>[A-Z]{1,6})(?P<date>[0-9]{1,6})(?P<suffix>[CP][0-9]*)?", re.I)
EVENT_IMAGE_ORIGIN = "https://foss-quote-hk.futustatic.com"
EVENT_IMAGE_PATH = re.compile(r"/[0-9]{1,12}/prod/event_contract/event/image_url/[A-Za-z0-9_-]{1,120}\.(webp|png|jpe?g)(?:\?t=[0-9]{1,20})?")


@router.get("/event-image", response_class=Response)
async def event_image(asset: str = Query(max_length=230)):
    match = EVENT_IMAGE_PATH.fullmatch(asset)
    if not match:
        raise HTTPException(404, "Image unavailable.")
    limit = 512 * 1024
    try:
        async with asyncio.timeout(4), httpx.AsyncClient(timeout=3) as client:
            async with client.stream("GET", EVENT_IMAGE_ORIGIN + asset, follow_redirects=False) as result:
                result.raise_for_status()
                content = bytearray()
                async for chunk in result.aiter_bytes():
                    if len(content) + len(chunk) > limit:
                        raise HTTPException(404, "Image unavailable.")
                    content.extend(chunk)
    except (httpx.HTTPError, TimeoutError) as error:
        raise HTTPException(404, "Image unavailable.") from error
    extension = match[1]
    if extension == "webp" and content.startswith(b"RIFF") and content[8:12] == b"WEBP":
        media_type = "image/webp"
    elif extension == "png" and content.startswith(b"\x89PNG\r\n\x1a\n"):
        media_type = "image/png"
    elif extension in ("jpeg", "jpg") and content.startswith(b"\xff\xd8\xff"):
        media_type = "image/jpeg"
    else:
        raise HTTPException(404, "Image unavailable.")
    return Response(bytes(content), media_type=media_type, headers={
        "Cache-Control": "public, max-age=86400", "X-Content-Type-Options": "nosniff",
    })

# Only these public datasets can be requested through the instrument page.
DATASETS = {
    "basics": ("POST", "stock-basicinfo", 900),
    "snapshot": ("POST", "snapshot", 15),
    "session": ("POST", "market-state", 20),
    "depth": ("POST", "order-book", 3),
    "trades": ("GET", "{symbol}/rt-ticker", 3),
    "intraday": ("GET", "{symbol}/rt-data", 8),
    "expirations": ("GET", "{symbol}/option-expiration", 180),
    "chain": ("GET", "{symbol}/option-chain", 180),
    "futures": ("GET", "{symbol}/reference-future", 180),
    "future-specs": ("POST", "future-info", 900),
    "option-volatility": ("GET", "{symbol}/option-volatility", 120),
    "profile": ("GET", "{symbol}/company/profile", 900),
    "executives": ("GET", "{symbol}/company/executives", 900),
    "financials": ("GET", "{symbol}/financials/statements", 900),
    "valuation": ("GET", "{symbol}/valuation/detail", 300),
    "dividends": ("GET", "{symbol}/corporate-actions/dividends", 900),
    "splits": ("GET", "{symbol}/corporate-actions/splits", 900),
    "buybacks": ("GET", "{symbol}/corporate-actions/buybacks", 900),
    "earnings": ("GET", "{symbol}/financials/earnings-price-history", 900),
    "holders": ("GET", "{symbol}/shareholders/overview", 900),
    "short-interest": ("GET", "{symbol}/short/interest", 300),
    "short-volume": ("GET", "{symbol}/short/daily-volume", 300),
    "consensus": ("GET", "{symbol}/research/analyst-consensus", 900),
    "ratings": ("GET", "{symbol}/research/rating-summary", 900),
    "fund-holdings": ("GET", "{symbol}/etf/top-holdings", 900),
    "fund-assets": ("GET", "{symbol}/etf/net-assets", 900),
    "fund-style": ("GET", "{symbol}/etf/style-box", 900),
    "sectors": ("GET", "{symbol}/owner-plate", 900),
    "flow": ("GET", "{symbol}/capital-flow", 30),
    "flow-history": ("GET", "{symbol}/capital-flow/history", 300),
    "distribution": ("GET", "{symbol}/capital-distribution", 60),
    "chip-distribution": ("GET", "{symbol}/chip-distribution", 300),
    "categories": ("GET", "event-contract/category", 300),
    "event-series": ("GET", "event-contract/series", 300),
    "events": ("GET", "event-contract/events", 60),
    "contracts": ("GET", "event-contract/contracts", 60),
}


class MarketData:
    def __init__(self, quotes):
        self.quotes = quotes
        self.cache = OrderedDict()
        self.locks = tuple(asyncio.Lock() for _ in range(8))

    async def load(self, method, path, params, ttl):
        key = (method, path, json.dumps(params, sort_keys=True))
        async with self.locks[hash(key) % len(self.locks)]:
            cached = self.cache.get(key)
            if cached and cached[0] > time.monotonic():
                self.cache.move_to_end(key)
                return cached[1]
            async with httpx.AsyncClient(timeout=4) as http, asyncio.timeout(6):
                options = {"params": params} if method == "GET" else {"json": params}
                payload = await self.quotes.request(http, method, path, **options)
            self.cache[key] = (time.monotonic() + ttl, payload)
            self.cache.move_to_end(key)
            if len(self.cache) > 128:
                self.cache.popitem(last=False)
            return payload


def provider(request):
    gateway = getattr(request.app.state, "market_stream", None)
    if not gateway or not futu.configured_markets(settings):
        raise HTTPException(503, "futu_not_configured")
    return gateway.futu_data


def symbol_code(symbol):
    if not futu.valid_symbol(symbol):
        raise HTTPException(422, "invalid_symbol")
    return symbol


async def from_futu(awaitable):
    try:
        return await awaitable
    except futu.FutuQueryError as error:
        status, detail = {
            -3: (422, "invalid_parameter"), -7: (404, "invalid_symbol"),
            -8: (404, "unsupported"), -9: (403, "permission_denied"),
            -10: (404, "no_data"), -11: (429, "rate_limited"),
        }.get(error.code, (502, "futu_unavailable"))
        raise HTTPException(status, detail) from error
    except (TimeoutError, httpx.HTTPError, OSError, futu.FutuError, ValueError, KeyError, TypeError) as error:
        raise HTTPException(502, "futu_unavailable") from error


@router.get("/search")
async def search(request: Request, q: str = Query(min_length=1, max_length=80),
                 kind: str = Query("ALL", max_length=32), venue: str = Query("ALL", max_length=12)):
    data = provider(request)
    keyword = q.strip()
    if not 1 <= len(keyword.encode("utf-8")) <= 200:
        return []
    macro_code = MACRO_CODE.fullmatch(keyword.upper())
    if macro_code or kind == "EC":
        return await macro_matches(data, keyword, venue)
    result = await from_futu(data.load("GET", "search-quote", {"keyword": keyword, "page_size": 100}, 90))
    keys = ("code", "market", "name", "sc_name", "tc_name", "sec_type", "icon_url")
    rows = [{key: row[key] for key in keys if key in row}
            for row in result.get("data", {}).get("items", []) if futu.valid_symbol(row.get("code"))]
    for row in rows:
        if row["code"].startswith(("EC.", "KS.")):
            row["sec_type"] = "PREDICTION"
    term = keyword[3:] if keyword.upper().startswith("US.") else keyword
    option_code = OPTION_CODE.fullmatch(term)
    looks_like_option = option_code and len(option_code["date"]) >= 2
    if (kind == "DRVT" or kind == "ALL" and looks_like_option) and not any(row.get("sec_type") == "DRVT" for row in rows):
        try:
            rows = await option_matches(data, term, option_code, rows, venue) + rows
        except HTTPException:
            if kind == "DRVT" or not rows:
                raise
    if kind == "PREDICTION" and not any(row.get("sec_type") == "PREDICTION" for row in rows):
        rows = await event_matches(data, keyword) + rows
    if kind == "ALL" and MACRO_TERMS.search(keyword):
        try:
            rows += await macro_matches(data, keyword, venue)
        except HTTPException:
            if not rows:
                raise
    return rows


async def macro_matches(data, keyword, venue):
    code = MACRO_CODE.fullmatch(keyword.upper())
    regions = (code[1],) if code else MACRO_REGIONS if venue == "ALL" else (venue,) if venue in MACRO_REGIONS else ()
    result = await asyncio.gather(*(from_futu(data.load("GET", "macro/indicators", {"region": region}, 3600))
                                    for region in regions), return_exceptions=True)
    if result and all(isinstance(response, Exception) for response in result):
        raise result[0]
    rows = []
    for region, response in zip(regions, result, strict=True):
        if isinstance(response, Exception):
            continue
        for row in response.get("data") or []:
            indicator = row.get("indicator_id")
            names = {key: row.get(key) for key in ("name", "sc_name", "tc_name") if row.get(key)}
            if not isinstance(indicator, int) or not names:
                continue
            if code and str(indicator) != code[2] or not code and not any(
                keyword.casefold() in name.casefold() for name in (*names.values(), str(indicator))
            ):
                continue
            rows.append({"code": f"MACRO.{region}.{indicator}", "market": region, "sec_type": "EC", **names})
    return rows[:100]


async def option_matches(data, term, option_code, rows, venue):
    root = option_code["root"] if option_code else term
    if option_code and venue in ("ALL", "US"):
        underlying = f"US.{root.upper()}"
    else:
        underlying = next((row["code"] for row in rows if row.get("sec_type") in ("STOCK", "ETF")
                           and row["code"].split(".")[0] in ("HK", "US", "JP")
                           and venue in ("ALL", row["code"].split(".")[0])
                           and (row["code"].split(".", 1)[1].casefold() == root.casefold() or any(
                               (row.get(key) or "").casefold() == root.casefold() for key in ("name", "sc_name", "tc_name")
                           ))), None)
    if not underlying:
        return []
    try:
        expires = await from_futu(data.load("GET", f"{underlying}/option-expiration", {}, 180))
        dates = sorted({row["strike_time"] for row in expires.get("data", {}).get("expiration_list", [])
                        if isinstance(row.get("strike_time"), str) and row["strike_time"] >= date.today().isoformat()
                        and (not option_code or row["strike_time"].replace("-", "")[2:].startswith(option_code["date"]))})
        if not dates:
            return []
        expiry = dates[0]
        chain = await from_futu(data.load("GET", f"{underlying}/option-chain", {"start": expiry, "end": expiry}, 180))
    except HTTPException as error:
        if error.status_code in (404, 422):
            return []
        raise
    market = underlying.split(".")[0]
    options = []
    for contract in chain.get("data", {}).get("option_chain", []):
        code = contract.get("code")
        if not futu.valid_symbol(code) or option_code and not code.split(".", 1)[1].casefold().startswith(term.casefold()):
            continue
        side = contract.get("option_type")
        strike = contract.get("strike_price")
        if side not in ("CALL", "PUT") or not isinstance(strike, (int, float)):
            continue
        options.append({"code": code, "market": market, "sec_type": "DRVT",
                         "underlying_code": underlying,
                        "name": f"{root.upper()} {expiry} {strike:g} {side.title()}",
                        "sc_name": f"{root.upper()} {expiry} {strike:g} {'认购' if side == 'CALL' else '认沽'}"})
    return options[:100]


async def event_matches(data, keyword):
    series = await from_futu(data.load("GET", "event-contract/series", {}, 300))
    term = keyword.casefold().removeprefix("ks.").removeprefix("ec.")
    matches = [row for row in series.get("data", {}).get("series", [])
               if futu.valid_symbol(row.get("series_code")) and (term in (row.get("series_name") or "").casefold()
                   or term in row["series_code"].casefold().removeprefix("ks.").removesuffix(".series")
                   or row["series_code"].casefold().removeprefix("ks.").removesuffix(".series") in term)]
    if not matches:
        return []
    events = await from_futu(data.load("GET", "event-contract/events",
        {"series": matches[0]["series_code"], "page_size": 50, "page_flag": ""}, 60))
    candidates = [row for row in events.get("data", {}).get("events", []) if futu.valid_symbol(row.get("event_code"))]
    exact = next((row for row in candidates if term in (row.get("event_name") or "").casefold()
                  or term in row["event_code"].casefold().removeprefix("ks.").removesuffix(".event")
                  or row["event_code"].casefold().removeprefix("ks.").removesuffix(".event") in term), None)
    if exact is None:
        return []
    contracts = await from_futu(data.load("GET", "event-contract/contracts",
        {"event": exact["event_code"], "page_size": 50, "page_flag": ""}, 60))
    return [{"code": row["contract_code"], "market": "KS", "sec_type": "PREDICTION", "name": row.get("title"), "icon_url": exact.get("icon_url")}
            for row in contracts.get("data", {}).get("contracts", []) if futu.valid_symbol(row.get("contract_code"))]


@router.get("/series", response_model=StandardOHLCV, response_model_exclude_none=True)
async def series(request: Request, symbol: str, timeframe: Timeframe, count: int = Query(370, ge=1, le=370)):
    data = provider(request)
    if macro := MACRO_CODE.fullmatch(symbol):
        if timeframe != "1D":
            raise HTTPException(422, "unsupported_interval")
        result = await from_futu(data.load("GET", "macro/indicator-chart", {"indicator_id": int(macro[2]), "period": 10}, 3600))
        bars = {}
        for point in result.get("data", {}).get("items", []):
            try:
                value = float(point["value"])
                stamp = int(point["data_time"]) // 1000 // DAY_MS * DAY_MS
            except (ValueError, KeyError, TypeError, OverflowError):
                continue
            if stamp > 0 and math.isfinite(value) and stamp not in bars:
                bars[stamp] = OHLCVBar(timestamp=stamp, open=value, high=value, low=value, close=value, volume=0)
        if not bars:
            raise HTTPException(404, "no_data")
        return StandardOHLCV(symbol=symbol, market="FUTU", timeframe=timeframe, adjustment="provider", source="futu",
                             volume_unit="none", bars=[bars[stamp] for stamp in sorted(bars)[-count:]])
    symbol_code(symbol)
    if timeframe not in futu.REST_PERIODS:
        raise HTTPException(422, "unsupported_interval")
    snapshot = await from_futu(data.quotes.chart_series("FUTU", symbol, timeframe, count))
    if snapshot is None:
        raise HTTPException(404, "no_data")
    return snapshot


@router.get("/quotes")
async def quotes(request: Request, codes: str = Query(max_length=6_000)):
    data = provider(request)
    symbols = list(dict.fromkeys(symbol_code(code) for code in codes.split(",")))
    if len(symbols) > 400:
        raise HTTPException(422, "too_many_symbols")
    return {"data": await from_futu(data.quotes.snapshots("FUTU", symbols))}


@router.get("/data/{dataset}")
async def instrument_data(
    request: Request, dataset: str, symbol: str = "", expiry: date | None = None,
    statement: int = Query(1, ge=1, le=4), category: int | None = Query(None, ge=1),
    cursor: str = Query("", max_length=256),
):
    data = provider(request)
    if dataset not in DATASETS:
        raise HTTPException(404, "unsupported")
    method, path, ttl = DATASETS[dataset]
    if dataset not in {"categories", "event-series"}:
        symbol_code(symbol)
    params = {}
    if method == "POST":
        params = {"code": symbol, "num": 60} if dataset == "depth" else {"code_list": [symbol]}
    elif dataset == "chain":
        if expiry is None:
            raise HTTPException(422, "expiry_required")
        params = {"start": expiry.isoformat(), "end": expiry.isoformat()}
    elif dataset == "trades":
        params = {"num": 80}
    elif dataset == "financials":
        params = {"limit": 10, "statement_type": statement, "next_key": cursor}
    elif dataset == "event-series" and category:
        params = {"category_id": category}
    elif dataset in {"events", "contracts"}:
        if len(cursor) > 64:
            raise HTTPException(422, "invalid_cursor")
        params = {"series" if dataset == "events" else "event": symbol, "page_size": 50, "page_flag": cursor}
    result = await from_futu(data.load(method, path.format(symbol=symbol), params, ttl))
    return {"data": result.get("data"), "pagination": result.get("pagination")}
