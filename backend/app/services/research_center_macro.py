"""Registry of independently identified macro series and their actual observations."""
import csv
from datetime import date, datetime
from decimal import Decimal
import io
from zoneinfo import ZoneInfo

import httpx
from app.core.config import settings

from app.services import research_center as center, research_center_finance as finance, research_center_store as store

FRED = "https://fred.stlouisfed.org"
SERIES = {
    "US.CPI.SA": ("US", "CPIAUCSL", "Consumer prices (seasonally adjusted)", "inflation", "monthly", "index", "seasonally adjusted"),
    "US.CPI.NSA": ("US", "CPIAUCNS", "Consumer prices", "inflation", "monthly", "index", "not seasonally adjusted"),
    "CN.CPI.NSA": ("CN", "CHNCPIALLMINMEI", "China consumer prices (OECD)", "inflation", "monthly", "index", "not seasonally adjusted"),
    "US.FED.TARGET.UPPER": ("US", "DFEDTARU", "Fed funds target range: upper limit", "rates", "daily", "percent", None),
    "US.FED.TARGET.LOWER": ("US", "DFEDTARL", "Fed funds target range: lower limit", "rates", "daily", "percent", None),
    "CN.CNY.USD": ("CN", "DEXCHUS", "Chinese yuan per US dollar", "fx", "daily", "CNY/USD", None),
    "US.TREASURY.2Y": ("US", "DGS2", "US Treasury yield: 2 year", "rates", "daily", "percent", None),
    "US.TREASURY.10Y": ("US", "DGS10", "US Treasury yield: 10 year", "rates", "daily", "percent", None),
    "US.TREASURY.10Y2Y": ("US", "T10Y2Y", "US Treasury curve: 10Y − 2Y", "rates", "daily", "percentage points", None),
    "US.FED.ASSETS": ("US", "WALCL", "Federal Reserve total assets", "rates", "weekly", "USD million", None),
    "US.FED.RRP": ("US", "RRPONTSYD", "Fed overnight reverse repo", "rates", "daily", "USD billion", None),
    "US.PPI": ("US", "PPIACO", "US all commodities PPI", "inflation", "monthly", "index", "not seasonally adjusted"),
    "US.VIX": ("US", "VIXCLS", "CBOE implied volatility index", "activity", "daily", "index", None),
    "US.HY.OAS": ("US", "BAMLH0A0HYM2", "US high-yield option-adjusted spread", "rates", "daily", "percent", None),
    "GLOBAL.WTI": ("US", "DCOILWTICO", "WTI crude oil spot price", "commodity", "daily", "USD/barrel", None),
    "GLOBAL.BRENT": ("US", "DCOILBRENTEU", "Brent crude oil spot price", "commodity", "daily", "USD/barrel", None),
    "GLOBAL.COPPER": ("US", "PCOPPUSDM", "Global copper benchmark", "commodity", "monthly", "USD/tonne", None),
}
CHINA = {
    "CN.CPI.YOY": ("CN", "RPT_ECONOMY_CPI", "China consumer prices: year-on-year", "inflation", "monthly", "percent", None),
    "CN.PMI.MANUFACTURING": ("CN", "RPT_ECONOMY_PMI", "China manufacturing PMI", "activity", "monthly", "index", None),
    "CN.PMI.NON_MANUFACTURING": ("CN", "RPT_ECONOMY_PMI", "China non-manufacturing PMI", "activity", "monthly", "index", None),
    "CN.LPR.1Y": ("CN", "RPTA_WEB_RATE", "China loan prime rate: one year", "rates", "monthly", "percent", None),
    "CN.LPR.5Y": ("CN", "RPTA_WEB_RATE", "China loan prime rate: five years", "rates", "monthly", "percent", None),
    "CN.M1M2.SPREAD": ("CN", "RPT_ECONOMY_CURRENCY_SUPPLY", "China M1 minus M2 growth", "liquidity", "monthly", "percentage points", None),
    "CN.PPI.YOY": ("CN", "RPT_ECONOMY_PPI", "China producer prices: year-on-year", "inflation", "monthly", "percent", None),
}
CHINA_COLUMNS = {"CN.CPI.YOY": ("NATIONAL_SAME",), "CN.PMI.MANUFACTURING": ("MAKE_INDEX",),
                 "CN.PMI.NON_MANUFACTURING": ("NMAKE_INDEX",), "CN.LPR.1Y": ("LPR1Y",), "CN.LPR.5Y": ("LPR5Y",),
                 "CN.PPI.YOY": ("BASE_SAME",), "CN.M1M2.SPREAD": ("CURRENCY_SAME", "BASIC_CURRENCY_SAME")}
INDICES = {
    "US.SPX.IT": ("US", "^SP500-45", "S&P 500 Information Technology Index", "industry", "daily", "index", None),
    "US.SPX.FINANCIALS": ("US", "^SP500-40", "S&P 500 Financials Index", "industry", "daily", "index", None),
    "HK.HSTECH": ("HK", "^HSTECH", "Hang Seng TECH Index", "industry", "daily", "index", None),
    "CN.EM.BANK": ("CN", "90.BK0475", "EastMoney Banking Industry Index", "industry", "daily", "index", None),
}
AUTHORIZED = {
    "CN.TSF.INCREMENT": ("CN", "", "China aggregate financing increment", "rates", "monthly", "CNY", None),
    "CN.US.10Y.SPREAD": ("CN", "", "China–US ten-year government yield spread", "rates", "daily", "percentage points", None),
    "US.PMI": ("US", "", "US manufacturing PMI", "activity", "monthly", "index", None),
    "CN.LITHIUM.CARBONATE": ("CN", "", "Battery grade lithium carbonate spot", "commodity", "daily", "CNY/tonne", None),
    "CN.COPPER.CATHODE": ("CN", "", "Copper cathode spot", "commodity", "daily", "CNY/tonne", None),
    "GLOBAL.DRAM": ("US", "", "DRAM contract price", "industry", "monthly", "USD", None),
    "GLOBAL.NAND": ("US", "", "NAND contract price", "industry", "monthly", "USD", None),
    "GLOBAL.BDI": ("US", "", "Baltic Dry Index", "industry", "daily", "index", None),
    "CN.HOUSING.30CITY": ("CN", "", "Thirty-city residential property sales", "industry", "daily", "m²", None),
    "CN.HOG.GRAIN.RATIO": ("CN", "", "Hog-to-grain price ratio", "industry", "weekly", "ratio", None),
}
REGISTRY = SERIES | CHINA | INDICES | AUTHORIZED
MINIMUM = {"daily": 60, "weekly": 26, "monthly": 12, "quarterly": 8}


def descriptor(key):
    region, provider, title, theme, frequency, unit, adjustment = REGISTRY[key]
    if key in SERIES:
        source, url = "FRED", f"{FRED}/series/{provider}"
    elif key in CHINA:
        page = {"activity": "pmi", "rates": "lpr", "inflation": "cpi", "liquidity": "money"}[theme]
        if key == "CN.PPI.YOY":
            page = "ppi"
        source, url = "EastMoney", f"https://data.eastmoney.com/cjsj/{page}.html"
    elif key in AUTHORIZED:
        source, url = "Authorized import", None
    elif region == "CN":
        source, url = "EastMoney", f"https://quote.eastmoney.com/bk/{provider}.html"
    else:
        source, url = "Yahoo Finance", f"https://finance.yahoo.com/quote/{provider}/"
    return {"id": key, "region": region, "title": title, "frequency": frequency, "unit": unit,
            "seasonal_adjustment": adjustment, "theme": theme, "source": source, "url": url, "vintage": "latest_only"}


async def download(provider):
    async with httpx.AsyncClient(timeout=5, follow_redirects=False) as client:
        result = await client.get(f"{FRED}/graph/fredgraph.csv", params={"id": provider})
        result.raise_for_status()
    rows = csv.DictReader(io.StringIO(result.text))
    if not rows.fieldnames or provider not in rows.fieldnames:
        raise ValueError("Missing macro series")
    data = {}
    for item in rows:
        try:
            day = date.fromisoformat(item.get("observation_date") or item["DATE"])
            value = finance.num(item.get(provider))
            if value is not None and day <= finance.utcnow().date():
                data[day.isoformat()] = str(value)
        except (KeyError, TypeError, ValueError):
            continue
    return [[day, value] for day, value in sorted(data.items())]


async def fred_vintages(code):
    if "fred" not in finance.sources() or not settings.research_center_fred_api_key or code not in SERIES:
        return []
    provider = SERIES[code][1]
    async def load():
        end = finance.utcnow().date()
        start = end.replace(year=end.year - 12, day=1)
        params = {
            "series_id": provider, "api_key": settings.research_center_fred_api_key, "file_type": "json",
            "observation_start": start.isoformat(), "realtime_start": start.isoformat(), "realtime_end": end.isoformat(),
            "output_type": 1, "limit": 100000,
        }
        async with httpx.AsyncClient(timeout=8, follow_redirects=False) as client:
            reply = await client.get("https://api.stlouisfed.org/fred/series/observations", params=params)
            reply.raise_for_status()
        body = reply.json()
        if body.get("count", 0) > 100000:
            raise ValueError("Vintage source exceeded the bounded range")
        return [[row["date"], row["realtime_start"], str(value)] for row in body["observations"]
                if (value := finance.num(row["value"])) is not None and row["realtime_start"] > start.isoformat()]
    batch = await store.refresh("edb.alfred", provider, "ALFRED", store.DAY, load, keep=7 * store.DAY, timeout=10)
    rows = []
    for day, stated, value in batch.data or []:
        released = finance.date_available("US", date.fromisoformat(stated))
        if released:
            rows.append({"obs_date": date.fromisoformat(day), "available_at": released, "value": Decimal(value),
                         "revision": stated, "source": "fred"})
    return sorted(rows, key=lambda row: (row["available_at"], row["obs_date"], row["revision"]))


def percentile(history, current):
    return Decimal(100) * (sum(value < current for value in history) + Decimal(".5") * sum(value == current for value in history)) / len(history)


async def index_points(key):
    region, provider, *_ = INDICES[key]
    zone = ZoneInfo(finance.TZ[region])
    if region == "CN":
        payload = await finance.json_at("https://push2his.eastmoney.com/api/qt/stock/kline/get", {
            "secid": provider, "fields1": "f1,f2,f3,f4,f5,f6", "fields2": "f51,f52,f53,f54,f55",
            "klt": 101, "fqt": 0, "lmt": 2000, "end": "20500101",
        })
        data = payload["data"]
        if data["code"] != provider.split(".")[1]:
            raise ValueError("Unexpected industry series")
        pairs = [(values[0], values[2]) for row in data["klines"] if len(values := row.split(",")) >= 3]
    else:
        payload = await finance.json_at(f"https://query1.finance.yahoo.com/v8/finance/chart/{provider}",
                                       {"range": "10y", "interval": "1d"})
        data = payload["chart"]["result"][0]
        if data["meta"]["symbol"] != provider or data["meta"].get("instrumentType") != "INDEX":
            raise ValueError("Unexpected industry series")
        pairs = [(datetime.fromtimestamp(stamp, zone).date().isoformat(), share)
                 for stamp, share in zip(data["timestamp"], data["indicators"]["quote"][0]["close"], strict=True)]
    result = []
    for raw_day, raw_value in pairs:
        day, value = date.fromisoformat(raw_day), finance.num(raw_value)
        session = finance.indicator_clock.session(region, day)
        if value is not None and session and session[-1][1] <= finance.millis(finance.utcnow()):
            result.append([raw_day, str(value)])
    return result


async def china_points(key):
    report = CHINA[key][1]
    columns = CHINA_COLUMNS[key]
    release = report == "RPTA_WEB_RATE"
    date_column = "TRADE_DATE" if release else "REPORT_DATE"
    result = await finance.json_at("https://datacenter-web.eastmoney.com/api/data/v1/get", {
        "reportName": report, "columns": ",".join((date_column, *columns)), "pageSize": 180, "pageNumber": 1,
        "sortColumns": date_column, "sortTypes": "-1",
    })
    rows = {}
    for item in reversed(result["result"]["data"]):
        values = [finance.num(item.get(column)) for column in columns]
        if all(value is not None for value in values):
            value = values[0] - sum(values[1:])
            day = finance.local_day(item[date_column])
            rows[day.replace(day=1).isoformat()] = [str(value), day.isoformat() if release else None]
    return [[key, *value] for key, value in sorted(rows.items())]


async def macro(key, start, end, as_of):
    meta = descriptor(key)
    source = meta["source"]
    if key in AUTHORIZED:
        return {"series": meta, "points": [], "coverage": store.missing(source, "unsupported", "requires_dated_source").coverage}
    identifier = {"FRED": "fred", "EastMoney": "eastmoney", "Yahoo Finance": "yahoo"}[source]
    if identifier not in finance.sources():
        return {"series": meta, "points": [], "coverage": store.missing(source, "permission_denied", "source_not_enabled").coverage}
    if as_of is not None:
        return {"series": meta, "points": [], "coverage": store.missing(source, "unsupported", "vintage_unavailable").coverage}
    async def load():
        if key in INDICES:
            return await index_points(key)
        if key in CHINA:
            return await china_points(key)
        return await download(SERIES[key][1])

    batch = await store.refresh(f"macro.{identifier}", key, source, 3600 if key in INDICES else store.DAY, load, keep=7 * store.DAY)
    points = []
    history = []
    offset = 0
    for raw_day, raw, *release in batch.data or []:
        day, value = date.fromisoformat(raw_day), Decimal(raw)
        if day > end:
            break
        try:
            oldest = day.replace(year=day.year - 3)
        except ValueError:
            oldest = day.replace(year=day.year - 3, day=28)
        while offset < len(history) and history[offset][0] < oldest:
            offset += 1
        if day >= start:
            sample = [item[1] for item in history[offset:]]
            rank = percentile(sample, value) if len(sample) >= MINIMUM[meta["frequency"]] else None
            points.append({"period_start": raw_day, "value": raw, "published_at": None,
                           "published_date": release[0] if release else None, "available_at": None,
                           "percentile_3y": str(rank) if rank is not None else None, "sample_size": len(sample)})
        history.append((day, value))
    status = center.coverage(batch, bool(points), len(points) < 2 and (end - start).days >= 14)
    interval = 120 if meta["frequency"] == "monthly" else 14
    if status.state == "ready" and points and (end - date.fromisoformat(points[-1]["period_start"])).days > interval:
        status = status.model_copy(update={"state": "stale", "reason": "series_delayed"})
    return {"series": meta, "points": points, "coverage": status}
