"""Observed open interest and modelled gamma exposure; dealer inventory is not observable."""
import asyncio
import math
import re
from dataclasses import dataclass
from datetime import date, datetime, time as clock, timezone
from time import time
from zoneinfo import ZoneInfo

import httpx
import numpy as np

from app.core.config import settings
from app.schemas.microstructure import OptionWall, OptionWalls, StrikeExposure
from app.services.market_gateway import Instrument, load_series, parse_expression

UTC = timezone.utc
NY = ZoneInfo("America/New_York")
CACHE = {}
WATCHED = set()


@dataclass(frozen=True)
class Contract:
    strike: float
    side: str
    expiration: datetime
    oi: float
    iv: float
    multiplier: float = 100
    gamma: float | None = None


def number(value, default=0.0):
    try:
        numeric = float(str(value).replace(",", "").rstrip("%"))
    except (TypeError, ValueError):
        return default
    return numeric if math.isfinite(numeric) else default


def us_expiry(day):
    return datetime.combine(day, clock(16), NY)


def parse_cboe(data):
    rows = []
    for row in data["data"].get("options", []):
        match = re.search(r"(\d{6})([CP])(\d{8})$", row["option"])
        if not match:
            continue
        rows.append(Contract(int(match[3]) / 1000, match[2], us_expiry(datetime.strptime(match[1], "%y%m%d").date()),
                             number(row.get("open_interest")), number(row.get("iv")), gamma=number(row.get("gamma")) or None))
    return number(data["data"].get("current_price")), rows


async def deribit(client, symbol):
    currency = symbol.split("-")[0]
    if currency not in {"BTC", "ETH"}:
        raise ValueError("Deribit coverage is BTC and ETH")
    root = "https://www.deribit.com/api/v2/public"
    summary, index = await asyncio.gather(
        client.get(f"{root}/get_book_summary_by_currency", params={"currency": currency, "kind": "option"}),
        client.get(f"{root}/get_index_price", params={"index_name": f"{currency.lower()}_usd"}),
    )
    summary.raise_for_status()
    index.raise_for_status()
    rows = []
    for row in summary.json()["result"]:
        _, expiry, strike, side = row["instrument_name"].split("-")
        expiration = datetime.strptime(expiry, "%d%b%y").replace(hour=8, tzinfo=UTC)
        rows.append(Contract(number(strike), side, expiration, number(row["open_interest"]), number(row["mark_iv"]) / 100,
                             multiplier=1))
    return "Deribit", number(index.json()["result"]["index_price"]), rows


def select_expirations(expirations, now):
    upcoming = sorted({value for value in expirations if value > now})
    if not upcoming:
        return []
    nearest = upcoming[0]
    weekly = next((value for value in upcoming if (value - now).total_seconds() >= 4 * 86400), None)
    monthly = next((value for value in upcoming if value.weekday() == 4 and 15 <= value.day <= 21
                    and (value - now).total_seconds() >= 8 * 86400), None)
    return list(dict.fromkeys(item for item in [nearest, weekly, monthly or next(
        (value for value in upcoming if (value - now).total_seconds() >= 24 * 86400), None)] if item))


async def tradier(client, symbol, now):
    base = "https://api.tradier.com/v1/markets"
    headers = {"Authorization": f"Bearer {settings.tradier_token}", "Accept": "application/json"}
    expirations, quote = await asyncio.gather(
        client.get(f"{base}/options/expirations", params={"symbol": symbol}, headers=headers),
        client.get(f"{base}/quotes", params={"symbols": symbol}, headers=headers),
    )
    expirations.raise_for_status()
    quote.raise_for_status()
    values = expirations.json()["expirations"]["date"]
    chosen = select_expirations([us_expiry(date.fromisoformat(value)) for value in values], now)

    async def chain(expiration):
        response = await client.get(f"{base}/options/chains", headers=headers,
                                    params={"symbol": symbol, "expiration": expiration.date().isoformat(), "greeks": "true"})
        response.raise_for_status()
        rows = (response.json().get("options") or {}).get("option") or []
        return [Contract(number(row["strike"]), row["option_type"][0].upper(), expiration, number(row.get("open_interest")),
                         number((row.get("greeks") or {}).get("mid_iv")), number(row.get("contract_size"), 100),
                         number((row.get("greeks") or {}).get("gamma")) or None) for row in rows]

    calls = await asyncio.gather(*(chain(exp) for exp in chosen), return_exceptions=True)
    spot = number(quote.json()["quotes"]["quote"].get("last"))
    return "Tradier", spot, [row for reply in calls if isinstance(reply, list) for row in reply]


async def yahoo_options(client, symbol, now):
    from io import StringIO
    import pandas as pd

    ticker = symbol.replace(".", "-")
    url = f"https://finance.yahoo.com/quote/{ticker}/options/"
    # Yahoo's public data endpoint uses a session cookie and crumb.
    root = f"https://query1.finance.yahoo.com/v7/finance/options/{ticker}"
    try:
        await client.get("https://fc.yahoo.com")
        crumb_reply = await client.get("https://query1.finance.yahoo.com/v1/test/getcrumb")
        crumb_reply.raise_for_status()
        crumb = crumb_reply.text.strip()
        if not 1 <= len(crumb) <= 40 or "\n" in crumb:
            raise ValueError("Unexpected Yahoo session response")
        response = await client.get(root, params={"crumb": crumb})
        response.raise_for_status()
        data = response.json()["optionChain"]["result"][0]
        spot = number(data["quote"].get("regularMarketPrice"))
        dates = select_expirations([us_expiry(datetime.fromtimestamp(value, UTC).date())
                                    for value in data["expirationDates"]], now)

        async def json_chain(expiration):
            stamp = int(datetime.combine(expiration.date(), clock(), UTC).timestamp())
            initial = data.get("options", [])
            if initial and initial[0].get("expirationDate") == stamp:
                options = initial[0]
            else:
                result = await client.get(root, params={"crumb": crumb, "date": stamp})
                result.raise_for_status()
                options = result.json()["optionChain"]["result"][0]["options"][0]
            return [Contract(number(row.get("strike")), side, expiration, number(row.get("openInterest")),
                             number(row.get("impliedVolatility"))) for side, key in (("C", "calls"), ("P", "puts"))
                    for row in options.get(key, []) if row.get("contractSize", "REGULAR") == "REGULAR"]

        replies = await asyncio.gather(*(json_chain(exp) for exp in dates), return_exceptions=True)
        rows = [row for reply in replies if isinstance(reply, list) for row in reply]
        if spot > 0 and any(row.oi > 0 for row in rows):
            return "Yahoo Finance options", spot, rows
    except (httpx.HTTPError, TypeError, ValueError, KeyError, IndexError):
        pass
    dates = [now.date()]
    friday = now.date()
    from datetime import timedelta
    friday += timedelta(days=(4 - friday.weekday()) % 7)
    dates.extend((friday, friday + timedelta(days=7), friday + timedelta(days=21)))

    async def chain(day):
        stamp = int(datetime.combine(day, clock(), UTC).timestamp())
        response = await client.get(url, params={"date": stamp})
        response.raise_for_status()
        tables = await asyncio.to_thread(pd.read_html, StringIO(response.text))
        rows = []
        for table in tables:
            if "Contract Name" not in table:
                continue
            for row in table.to_dict("records"):
                match = re.search(r"(\d{6})([CP])(\d{8})$", str(row["Contract Name"]))
                if match:
                    rows.append(Contract(int(match[3]) / 1000, match[2], us_expiry(datetime.strptime(match[1], "%y%m%d").date()),
                                         number(row.get("Open Interest")), number(row.get("Implied Volatility")) / 100))
        return rows

    replies = await asyncio.gather(*(chain(day) for day in set(dates)), return_exceptions=True)
    rows = { (row.expiration, row.side, row.strike): row for reply in replies if isinstance(reply, list) for row in reply }
    market = await load_series(symbol, "US", "1D", 8)
    return "Yahoo Finance options", market.bars[-1].close, list(rows.values())


def calculate_wall(rows, spot, expiration, now):
    strike = np.array([row.strike for row in rows])
    oi = np.array([row.oi for row in rows])
    multiplier = np.array([row.multiplier for row in rows])
    call = np.array([row.side == "C" for row in rows])
    iv = np.array([row.iv for row in rows])
    quoted = np.array([row.gamma or 0 for row in rows])
    duration = max((expiration - now).total_seconds(), 60) / (365 * 86400)
    iv_time = np.where(iv > 0, iv * math.sqrt(duration), 1)

    def gamma(price):
        d1 = (np.log(price / strike) + .5 * iv_time ** 2) / iv_time
        value = np.exp(-.5 * d1 ** 2) / (price * iv_time * math.sqrt(2 * math.pi))
        return np.where(iv > 0, value, 0)

    exposures = np.where(quoted > 0, quoted, gamma(spot)) * oi * multiplier * spot ** 2 * .01
    strikes = np.unique(strike)
    payout = np.maximum(strikes[:, None] - strike, 0) * call + np.maximum(strike - strikes[:, None], 0) * ~call
    max_pain = float(strikes[np.argmin(payout @ (oi * multiplier))])
    out = []
    for level in strikes:
        at = strike == level
        out.append(StrikeExposure(strike=level, call_oi=oi[at & call].sum(), put_oi=oi[at & ~call].sum(),
                                  call_gex=exposures[at & call].sum(), put_gex=-exposures[at & ~call].sum()))
    call_peak = max(out, key=lambda row: row.call_gex)
    put_peak = min(out, key=lambda row: row.put_gex)
    # Fixed-IV spot scenarios; sides are an explicit sign convention, not trading-desk positions.
    grid = np.linspace(max(spot * .7, float(strikes[0])), min(spot * 1.3, float(strikes[-1])), 121)
    zero = None
    if grid[-1] > grid[0] and np.any(iv[call] > 0) and np.any(iv[~call] > 0):
        signs = np.where(call, 1, -1)
        values = np.array([np.sum(gamma(price) * oi * multiplier * signs) for price in grid])
        flips = [float(x - y * (x2 - x) / (y2 - y)) for x, x2, y, y2 in zip(grid, grid[1:], values, values[1:])
                 if y * y2 < 0]
        zero = min(flips, key=lambda price: abs(price - spot)) if flips else None
    nearest = min((row for row in rows if row.iv > 0 and row.oi > 0), key=lambda row: (abs(row.strike - spot), -row.oi), default=None)
    return OptionWall(expiration=expiration.isoformat(), call_wall=call_peak.strike if call_peak.call_gex > 0 else None,
                      atm_iv=nearest.iv if nearest else None,
                      put_wall=put_peak.strike if put_peak.put_gex < 0 else None, zero_gamma=zero, max_pain=max_pain,
                      net_gex=float(np.sum(exposures[call]) - np.sum(exposures[~call])), strikes=out)


async def walls(market, symbol, refresh=False):
    parsed = parse_expression(symbol, market)
    if not isinstance(parsed, Instrument) or parsed.market not in {"US", "CRYPTO"} or (
        parsed.market == "CRYPTO" and parsed.symbol not in {"BTC-USD", "ETH-USD"}
    ):
        raise ValueError("Option chains are available for US equities/ETFs, BTC-USD and ETH-USD")
    key = parsed.market, parsed.symbol
    if len(WATCHED) < 30:
        WATCHED.add(key)
    now = datetime.now(UTC)
    hit = CACHE.get(key)
    if hit and not refresh and time() - hit[0] < 180:
        return hit[1]
    async with httpx.AsyncClient(follow_redirects=True, timeout=9, headers={"User-Agent": "Mozilla/5.0 TradeDashboard Research research@example.org"}) as client:
        if parsed.market == "CRYPTO":
            source, spot, rows = await deribit(client, parsed.symbol)
        else:
            source, spot, rows = "Cboe delayed", 0, []
            if settings.tradier_token:
                try:
                    source, spot, rows = await tradier(client, parsed.symbol, now)
                except (httpx.HTTPError, ValueError, KeyError, TypeError):
                    pass
            if not rows:
                try:
                    name = f"_{parsed.symbol[1:]}" if parsed.symbol.startswith("^") else parsed.symbol
                    response = await client.get(f"https://cdn.cboe.com/api/global/delayed_quotes/options/{name}.json")
                    response.raise_for_status()
                    spot, rows = parse_cboe(response.json())
                    source = "Cboe delayed"
                except (httpx.HTTPError, KeyError, ValueError, TypeError):
                    pass
            if not rows:
                source, spot, rows = await yahoo_options(client, parsed.symbol, now)
    rows = [row for row in rows if row.oi > 0 and row.strike > 0 and row.expiration > now and row.side in {"C", "P"}]
    choices = select_expirations([row.expiration for row in rows], now)
    if not choices or spot <= 0:
        if hit:
            return hit[1]
        raise ValueError("No active options with open interest are available from the providers")
    series = [calculate_wall([row for row in rows if row.expiration == expiration], spot, expiration, now) for expiration in choices]
    result = OptionWalls(symbol=parsed.symbol, market=parsed.market, source=source, spot=spot,
                         observed_at=int(now.timestamp() * 1000), expirations=series)
    if len(CACHE) >= 60 and key not in CACHE:
        CACHE.pop(next(iter(CACHE)))
    CACHE[key] = time(), result
    return result


async def refresh_walls():
    limit = asyncio.Semaphore(3)

    async def one(market, symbol):
        async with limit:
            await walls(market, symbol, refresh=True)

    await asyncio.gather(*(one(*key) for key in tuple(WATCHED)), return_exceptions=True)
