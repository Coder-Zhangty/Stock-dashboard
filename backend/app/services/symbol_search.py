from __future__ import annotations

import asyncio
import csv
import logging
import sqlite3
import unicodedata
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from functools import lru_cache
from io import BytesIO
from itertools import chain
from time import monotonic
from typing import Literal
from zipfile import BadZipFile

import httpx
from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException

from app.core.database import get_db
from app.schemas.market_series import Market
from app.services.hk_market_service import POPULAR_HK
from app.services.hk_stock_seed import HK_STOCK_SEED
from app.services.market_gateway import parse_instrument
from app.services.us_market_service import POPULAR_US, US_INDICES
from app.services.us_stock_seed import US_STOCK_SEED

SearchMarket = Market | Literal["ALL"]
MARKETS: tuple[Market, ...] = ("CN", "HK", "US", "CRYPTO")
TABLES: dict[Market, str] = {"CN": "stock_list", "HK": "stock_list_hk", "US": "stock_list_us"}
CN_FEATURED = (
    ("600519", "贵州茅台"), ("000001", "平安银行"), ("300750", "宁德时代"),
    ("002594", "比亚迪"), ("600036", "招商银行"), ("000858", "五粮液"),
    ("601318", "中国平安"), ("600900", "长江电力"), ("601899", "紫金矿业"),
    ("688981", "中芯国际"), ("601398", "工商银行"), ("600030", "中信证券"),
    ("603259", "药明康德"), ("600276", "恒瑞医药"), ("000333", "美的集团"),
    ("000651", "格力电器"), ("300059", "东方财富"), ("600887", "伊利股份"),
    ("510300", "沪深300ETF"), ("510050", "上证50ETF"), ("159915", "创业板ETF"),
)
CRYPTO_NAMES = {
    "BTC": "Bitcoin", "ETH": "Ethereum", "SOL": "Solana", "XRP": "XRP",
    "DOGE": "Dogecoin", "ADA": "Cardano", "AVAX": "Avalanche", "LINK": "Chainlink",
    "LTC": "Litecoin", "DOT": "Polkadot", "BCH": "Bitcoin Cash", "UNI": "Uniswap",
    "BNB": "BNB",
}
FEATURED: dict[Market, Iterable[tuple[str, str]]] = {
    "CN": CN_FEATURED,
    "HK": POPULAR_HK,
    "US": [*POPULAR_US[:8], ("SPY", "SPDR S&P 500 ETF"), ("QQQ", "Invesco QQQ Trust"), *POPULAR_US[8:]],
    "CRYPTO": [
        (f"{code}-{quote}", name)
        for code, name in CRYPTO_NAMES.items()
        for quote in (("USDT",) if code == "BNB" else ("USD", "USDT"))
    ],
}
ALIASES = {
    ("CN", "600519"): ("Kweichow Moutai", "贵州茅臺"),
    ("CN", "002594"): ("BYD",),
    ("CN", "300750"): ("CATL",),
    ("HK", "00700"): ("Tencent", "騰訊控股"),
    ("HK", "09988"): ("Alibaba", "阿里巴巴"),
    ("HK", "01810"): ("Xiaomi", "小米"),
    ("HK", "03690"): ("Meituan", "美團"),
    ("HK", "01211"): ("BYD", "比亞迪"),
    ("US", "NVDA"): ("英伟达", "輝達"),
    ("US", "AAPL"): ("苹果", "蘋果"),
    ("US", "GOOG"): ("Google", "谷歌"),
    ("US", "GOOGL"): ("Google", "谷歌"),
    ("CRYPTO", "BTC"): ("比特币", "比特幣"),
    ("CRYPTO", "ETH"): ("以太坊",),
}
EXCHANGES = {"A": "NYSE American", "N": "NYSE", "P": "NYSE Arca", "Q": "Nasdaq", "V": "IEX", "Z": "Cboe BZX"}
EASTMONEY_MARKETS: dict[str, tuple[Market, str | None]] = {
    "沪A": ("CN", "SH"), "深A": ("CN", "SZ"), "科创板": ("CN", "SH"),
    "创业板": ("CN", "SZ"), "京A": ("CN", "BJ"),
    "港股": ("HK", "HKEX"), "美股": ("US", None),
}
logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class SymbolSuggestion:
    code: str
    name: str
    market: Market
    exchange: str | None = None
    aliases: tuple[str, ...] = ()
    kind: str = "STOCK"


def _symbol(market: Market, code: str, name: str, exchange: str | None = None,
            aliases: tuple[str, ...] = (), kind: str = "STOCK") -> SymbolSuggestion | None:
    if not isinstance(code, str) or not isinstance(name, str):
        return None
    code = code.strip().upper()
    if market == "US":
        code = code.replace("-", ".")
    try:
        code = parse_instrument(code, market).symbol
    except ValueError:
        return None
    if market == "CRYPTO":
        exchange = exchange or ("Binance" if code.endswith("-USDT") else "Coinbase")
        kind = "CRYPTO"
    elif market == "HK":
        exchange = "HKEX"
    elif market == "US" and code in US_INDICES:
        kind = "IDX"
    if kind == "STOCK" and ("ETF" in name.upper() or name.endswith("REIT")):
        kind = "ETF"
    alias_code = code.partition("-")[0] if market == "CRYPTO" else code
    return SymbolSuggestion(code, name.strip() or code, market, exchange,
                            ALIASES.get((market, alias_code), ()) + tuple(alias for alias in aliases if isinstance(alias, str) and alias),
                            kind)


_featured = {
    market: tuple(row for code, name in entries if (row := _symbol(market, code, name)))
    for market, entries in FEATURED.items()
}
_fallback = {
    "CN": (),
    "HK": tuple(row for code, name in HK_STOCK_SEED if (row := _symbol("HK", code, name))),
    "US": tuple(row for code, name in [*US_STOCK_SEED, *US_INDICES.items()] if (row := _symbol("US", code, name))),
    "CRYPTO": (),
}
_featured_order = {(row.market, row.code): index for rows in _featured.values() for index, row in enumerate(rows)}


@lru_cache(maxsize=1)
def _local_stocks(refresh_bucket: int) -> dict[Market, tuple[SymbolSuggestion, ...]]:
    # Securities tables are populated by the existing market refresh jobs.
    with get_db() as conn:
        return {
            market: tuple(
                row for code, name, exchange in conn.execute(f"SELECT code, name, market FROM {table}")
                if (row := _symbol(market, code, name, exchange if market == "CN" else None))
            )
            for market, table in TABLES.items()
        }


def _parse_hkex(content: bytes) -> list[SymbolSuggestion]:
    workbook = load_workbook(BytesIO(content), read_only=True, data_only=True)
    try:
        sheet = workbook.active
        # The published workbook can declare dimensions smaller than its data.
        sheet.reset_dimensions()
        return [
            row for code, name, category in sheet.iter_rows(min_row=4, max_col=3, values_only=True)
            if code and name and category in {"Equity", "Exchange Traded Products", "Real Estate Investment Trusts"}
            and (row := _symbol("HK", str(code), name, kind="STOCK" if category == "Equity" else "ETF"))
        ]
    finally:
        workbook.close()


async def _hkex(client: httpx.AsyncClient) -> list[SymbolSuggestion]:
    reply = await client.get("https://www.hkex.com.hk/eng/services/trading/securities/securitieslists/ListOfSecurities.xlsx")
    reply.raise_for_status()
    return await asyncio.to_thread(_parse_hkex, reply.content)


async def _nasdaq(client: httpx.AsyncClient) -> list[SymbolSuggestion]:
    reply = await client.get("https://www.nasdaqtrader.com/dynamic/SymDir/nasdaqtraded.txt")
    reply.raise_for_status()
    return [
        row for item in csv.DictReader(reply.text.splitlines(), delimiter="|")
        if item["Test Issue"] == "N" and (row := _symbol(
            "US", item["Symbol"], item["Security Name"], EXCHANGES.get(item["Listing Exchange"]),
            kind="ETF" if item.get("ETF") == "Y" else "STOCK",
        ))
    ]


async def _coinbase(client: httpx.AsyncClient) -> list[SymbolSuggestion]:
    root = "https://api.exchange.coinbase.com"
    products, currencies = await asyncio.gather(
        client.get(f"{root}/products"), client.get(f"{root}/currencies"), return_exceptions=True,
    )
    if isinstance(products, BaseException):
        raise products
    products.raise_for_status()
    names = {}
    if isinstance(currencies, httpx.Response) and currencies.is_success:
        names = {row["id"]: row["name"] for row in currencies.json()}
    return [
        row for item in products.json()
        if item["status"] == "online" and not item.get("trading_disabled") and not item["id"].endswith("-USDT")
        and (row := _symbol("CRYPTO", item["id"], names.get(item["base_currency"], item["base_currency"])))
    ]


async def _binance(client: httpx.AsyncClient) -> list[SymbolSuggestion]:
    reply = await client.get("https://data-api.binance.vision/api/v3/ticker/price", params={"symbolStatus": "TRADING"})
    reply.raise_for_status()
    return [
        row for item in reply.json()
        if item["symbol"].endswith("USDT") and (base := item["symbol"][:-4])
        and (row := _symbol("CRYPTO", f"{base}-USDT", CRYPTO_NAMES.get(base, base)))
    ]


class _UpstreamCatalog:
    def __init__(self, market: Market, load: Callable[[httpx.AsyncClient], Awaitable[list[SymbolSuggestion]]]):
        self.market = market
        self.load = load
        self.rows: list[SymbolSuggestion] = []
        self.next_refresh = 0.0
        self.pending: asyncio.Task[None] | None = None

    def refresh(self) -> asyncio.Task[None] | None:
        if self.pending and not self.pending.done():
            return self.pending
        if monotonic() >= self.next_refresh:
            self.pending = asyncio.create_task(self._refresh())
            return self.pending
        return None

    async def _refresh(self) -> None:
        # Retain the previous catalog on temporary failures.
        self.next_refresh = monotonic() + 60
        try:
            async with httpx.AsyncClient(timeout=5, follow_redirects=True) as client:
                rows = await self.load(client)
            if rows:
                self.rows = rows
                self.next_refresh = monotonic() + 6 * 3600
        except (httpx.HTTPError, ValueError, KeyError, TypeError, BadZipFile, InvalidFileException) as exc:
            logger.debug("Symbol catalog refresh failed for %s: %s", self.load.__name__, exc)


_catalogs = (_UpstreamCatalog("HK", _hkex), _UpstreamCatalog("US", _nasdaq),
             _UpstreamCatalog("CRYPTO", _coinbase), _UpstreamCatalog("CRYPTO", _binance))
_suggestions: OrderedDict[str, tuple[float, list[SymbolSuggestion]]] = OrderedDict()


async def _eastmoney(term: str) -> list[SymbolSuggestion]:
    cached = _suggestions.get(term)
    if cached and monotonic() < cached[0]:
        _suggestions.move_to_end(term)
        return cached[1]
    try:
        async with asyncio.timeout(0.65), httpx.AsyncClient(timeout=0.6) as client:
            reply = await client.get("https://searchapi.eastmoney.com/api/suggest/get",
                                     params={"input": term, "type": 14, "count": 30})
            reply.raise_for_status()
            data = (reply.json()["QuotationCodeTable"] or {}).get("Data") or []
            rows = []
            for item in data:
                code, name = item["Code"], item["Name"]
                market, exchange = EASTMONEY_MARKETS.get(item["SecurityTypeName"], (None, None))
                if item.get("Classify") == "Fund" and item.get("MarketType") in ("1", "2"):
                    market, exchange = "CN", "SH" if item["MarketType"] == "1" else "SZ"
                if market and (row := _symbol(market, code, name, exchange, (item.get("PinYin") or "",))):
                    rows.append(row)
    except (TimeoutError, httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError):
        return cached[1] if cached else []
    _suggestions[term] = (monotonic() + 600, rows)
    _suggestions.move_to_end(term)
    if len(_suggestions) > 512:
        _suggestions.popitem(last=False)
    return rows


@lru_cache(maxsize=32_768)
def _normalize(text: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


def _rank(row: SymbolSuggestion, term: str) -> int:
    ticker = row.code.lower()
    if row.market == "US":
        code_term = term.replace("-", ".")
    elif row.market == "CRYPTO":
        ticker = ticker.replace("-", "")
        code_term = term.replace("-", "").replace("/", "") or term
    else:
        code_term = term
    unpadded = ticker.lstrip("0") if row.market == "HK" else ticker
    names = tuple(_normalize(name) for name in (row.name, *row.aliases))
    if code_term == ticker or code_term == unpadded:
        return 0
    if term in names:
        return 1
    if ticker.startswith(code_term) or unpadded.startswith(code_term):
        return 2
    if any(name.startswith(term) for name in names):
        return 3
    if code_term in ticker:
        return 4
    if any(term in name for name in names):
        return 5
    return 6


def _add_matches(
    matches: dict[tuple[Market, str], tuple[int, SymbolSuggestion]], rows: Iterable[SymbolSuggestion], term: str,
) -> None:
    for row in rows:
        rank = _rank(row, term)
        if rank == 6:
            continue
        key = (row.market, row.code)
        previous = matches.get(key)
        if previous is None or rank < previous[0] or (rank == previous[0] and row.exchange and not previous[1].exchange):
            matches[key] = rank, row


async def search_symbols(query: str, market: SearchMarket, limit: int) -> list[SymbolSuggestion]:
    term = _normalize(query)
    markets = MARKETS if market == "ALL" else (market,)
    catalogs = [catalog for catalog in _catalogs if catalog.market in markets]
    pending = [(catalog, task) for catalog in catalogs if (task := catalog.refresh())]
    if not term:
        featured = [rows[index] for index in range(limit) for item in markets
                    if index < len(rows := _featured[item])]
        return featured[:limit]

    try:
        local = await asyncio.to_thread(_local_stocks, int(monotonic() / 10))
    except sqlite3.Error:
        local = {}
    matches: dict[tuple[Market, str], tuple[int, SymbolSuggestion]] = {}
    for item in markets:
        _add_matches(matches, chain(_featured[item], local.get(item, ()), _fallback[item]), term)
    for catalog in catalogs:
        _add_matches(matches, catalog.rows, term)

    strong_markets = {key[0] for key, (rank, _) in matches.items() if rank <= 3}
    cold = [(catalog, task) for catalog, task in pending if not catalog.rows and not strong_markets]
    waits = [task for _, task in cold]
    eastmoney = None
    directory_markets = {"CN", "HK"} if term.isascii() else {"CN", "HK", "US"}
    # Chinese names can describe listings in several markets even when a local match exists.
    needs_directory = not strong_markets or not term.isascii()
    if len(term) >= 2 and needs_directory and directory_markets.intersection(markets) - strong_markets:
        eastmoney = asyncio.create_task(_eastmoney(term))
        waits.append(eastmoney)
    if waits:
        await asyncio.wait(waits, timeout=0.15 if strong_markets else 0.7)
    for catalog, _ in cold:
        _add_matches(matches, catalog.rows, term)
    if eastmoney and eastmoney.done():
        _add_matches(matches, (row for row in eastmoney.result() if row.market in markets), term)

    ordered = sorted(matches.values(), key=lambda hit: (
        hit[0], _featured_order.get((hit[1].market, hit[1].code), 100), len(hit[1].code), hit[1].code,
    ))
    return [row for _, row in ordered[:limit]]
