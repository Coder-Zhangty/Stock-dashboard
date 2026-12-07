"""Normalize disclosed financial facts without changing the existing indicator series."""
import asyncio
from collections import defaultdict
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from functools import lru_cache
import json
import re
from zoneinfo import ZoneInfo

import httpx

from app.core.config import settings
from app.core.database import get_db
from app.schemas.research_center import Company, Filing, Observation, STATEMENTS
from app.services import indicator_clock, indicator_financials as existing, market_gateway
from app.services.research_center_store import DAY, NoDataset, missing, read, refresh
from app.services.research_events import SEC_HEADERS

TZ = {"US": "America/New_York", "CN": "Asia/Shanghai", "HK": "Asia/Hong_Kong"}
CURRENCIES = {"US": "USD", "CN": "CNY", "HK": "HKD"}
TABLES = {"US": "stock_list_us", "CN": "stock_list", "HK": "stock_list_hk"}
METRIC_KEYS = {key: canonical for key, canonical in zip(
    ("revenue", "gross", "operating", "income", "eps", "assets", "liabilities", "equity", "cash", "ocf", "investing", "financing", "capex", "shares"),
    (*STATEMENTS["income"], *STATEMENTS["balance"], *STATEMENTS["cash_flow"], "shares"), strict=True,
)}
SEC_SOURCE = "SEC EDGAR"
CN_SOURCE = "EastMoney dated filings"
CN_DATASET = "finance.cn.f10v2"
FORMS = {"10-K", "10-Q", "20-F", "40-F", "10-K/A", "10-Q/A", "20-F/A", "40-F/A"}
SEC = "https://data.sec.gov"
F10_REPORT = "RPT_F10_FINANCE_MAINFINADATA"
CN_REPORTS = {
    report: {**fields, **({"gross": "GROSS_PROFIT", "eps": "DILUTED_EPS"} if report == "RPT_DMSK_FN_INCOME" else {})}
    for report, fields in existing.CN_STATEMENTS.items()
}
CN_REPORTS[F10_REPORT] = {**CN_REPORTS[F10_REPORT], "eps": "EPSXS", "book_per_share": "BPS"}
METRIC_KEYS["book_per_share"] = "book_per_share"
AUDIT_KEYS = {
    "cost": "cost_of_revenue", "inventory": "inventory", "receivables": "receivables",
    "goodwill": "goodwill", "depreciation": "depreciation", "short_debt": "short_debt", "long_debt": "long_debt",
}
METRIC_KEYS.update(AUDIT_KEYS)


def features():
    value = settings.research_center_features
    if value is None:
        return {"f10"} if settings.app_env.lower() in {"development", "dev"} else set()
    return {item.strip().lower() for item in value.split(",") if item.strip()}


def sources():
    value = settings.research_center_sources
    if value is None:
        return {"eastmoney", "sec", "hkex", "tencent", "yahoo"} if settings.app_env.lower() in {"development", "dev"} else set()
    return {item.strip().lower() for item in value.split(",") if item.strip()}


def code_for(market, code):
    code = code.strip().upper()
    if market == "CN" and re.fullmatch(r"[0-9]{6}", code):
        return code
    if market == "HK" and re.fullmatch(r"[0-9]{1,5}", code):
        return code.zfill(5)
    if market == "US" and re.fullmatch(r"[A-Z][A-Z0-9]{0,11}(?:[.-][A-Z0-9]{1,5})?", code):
        return code.replace("-", ".")
    raise ValueError("invalid_symbol")


def local_day(value):
    return date.fromisoformat(value[:10])


def num(value):
    try:
        value = Decimal(str(value))
        if value.is_finite():
            return value
    except (InvalidOperation, ValueError):
        pass
    return None


def utcnow():
    return datetime.now(UTC)


def millis(value):
    return int(value.timestamp() * 1000)


@lru_cache(maxsize=8192)
def date_available(market, day):
    for days in range(1, 16):
        if segments := indicator_clock.session(market, day + timedelta(days=days)):
            return datetime.fromtimestamp(segments[0][0] / 1000, UTC)
    return None


async def json_at(url, params=None):
    async with httpx.AsyncClient(timeout=5, headers=SEC_HEADERS, follow_redirects=False) as client:
        response = await client.get(url, params=params)
        response.raise_for_status()
        return response.json()


async def sec_tickers():
    async def load():
        payload = await json_at("https://www.sec.gov/files/company_tickers.json")
        if not payload:
            raise ValueError("missing sec tickers")
        return {row["ticker"].replace("-", "."): [int(row["cik_str"]), row["title"]] for row in payload.values()}

    return await refresh("finance.sec.tickers", "US", SEC_SOURCE, DAY, load, keep=7 * DAY, timeout=8)


def local_stock(market, code):
    with get_db() as connection:
        return connection.execute(f"SELECT name FROM {TABLES[market]} WHERE code=?", (code,)).fetchone()


async def _sec_company(code, tickers):
    if not tickers.data:
        raise httpx.RequestError("SEC directory unavailable")
    entry = tickers.data.get(code)
    if not entry:
        raise NoDataset
    cik, name = entry
    body = await json_at(f"{SEC}/submissions/CIK{cik:010}.json")
    # Multiple listed classes and funds cannot use issuer-wide share counts for valuation.
    single_class = sum(item[0] == cik for item in tickers.data.values()) == 1 and len(body.get("tickers", [])) == 1
    sic = str(body.get("sic") or "")
    company = Company(market="US", code=code, issuer_id=f"sec:{cik}", name=body.get("name") or name, currency="USD",
                      industry=body.get("sicDescription") or None, industry_system="SEC SIC" if sic else None,
                      industry_id=f"sic:{sic}" if sic else None, description=body.get("description") or None)
    rows = body.get("filings", {}).get("recent", {})
    filings = parse_sec_filings(cik, rows)
    return {"company": company.model_dump(mode="json"), "filings": filings, "cik": cik,
            "single_class": single_class, "public_company": bool(sic or any(x["kind"] == "periodic" for x in filings))
            and sic not in {"6722", "6726", "6770"}}


def parse_sec_filings(cik, rows):
    result = []
    for index, accession in enumerate(rows.get("accessionNumber", [])):
        try:
            form, doc = rows["form"][index], rows["primaryDocument"][index]
            if not re.fullmatch(r"\d{10}-\d{2}-\d{6}", accession) or not re.fullmatch(r"[\w./-]{1,180}", doc) or ".." in doc or doc.startswith("/"):
                continue
            published = local_day(rows["filingDate"][index])
            exact = rows.get("acceptanceDateTime", [])
            stamp = datetime.fromisoformat(exact[index]).astimezone(UTC) if exact and exact[index] else None
            if form in FORMS:
                kind = "periodic"
            elif form in {"8-K", "8-K/A"} and "2.02" in rows.get("items", [])[index].split(","):
                kind = "earnings"
            else:
                kind = "other"
            ownership = form in {"3", "4", "5", "3/A", "4/A", "5/A", "144", "144/A"} or form.startswith(("SC 13", "SCHEDULE 13"))
            periods = rows.get("reportDate", [])
            period = local_day(periods[index]) if periods and periods[index] and kind == "periodic" else None
            result.append(Filing(id=f"sec:{accession}", title=f"{form} · {doc}", kind=kind, source=SEC_SOURCE,
                                 url=f"https://www.sec.gov/Archives/edgar/data/{cik}/{accession.replace('-', '')}/{doc}",
                                 published_date=published, published_at=stamp, amended=form.endswith("/A"),
                                 period_end=period, category="ownership" if ownership else None).model_dump(mode="json"))
        except (ValueError, TypeError, IndexError, KeyError):
            continue
    return result


def verified_per_share_basis(market, metadata):
    if not metadata.get("single_class"):
        return False
    if market == "CN":
        return True
    # An SEC listing alone cannot establish the conversion between an ADR and issuer EPS.
    return market == "US" and any(row["title"].partition(" · ")[0] in {"10-K", "10-Q"} and not row["amended"]
                                  for row in metadata.get("filings", ()))


async def _cn_report(report, code):
    return await json_at("https://datacenter-web.eastmoney.com/api/data/v1/get", {
        "reportName": report, "columns": "ALL", "filter": f'(SECURITY_CODE="{code}")',
        "pageSize": 40, "sortColumns": "REPORT_DATE", "sortTypes": "-1",
    })


async def company(market, code):
    code = code_for(market, code)
    if market == "US" and "sec" in sources():
        tickers = await sec_tickers()
        age = 900 if settings.research_center_auto_audit and "institutional" in features() else DAY
        batch = await refresh("finance.sec.company", code, SEC_SOURCE, age, lambda: _sec_company(code, tickers))
        if batch.data:
            if not batch.data["public_company"]:
                raise NoDataset
            return Company.model_validate(batch.data["company"]), batch.data
        if batch.coverage.state == "no_data":
            raise NoDataset
        entry = tickers.data.get(code) if tickers.data else None
        if not entry:
            raise httpx.RequestError("SEC submissions unavailable")
        cik, name = entry
        return Company(market=market, code=code, name=name, currency="USD", issuer_id=f"sec:{cik}"), {
            "cik": cik, "filings": [], "single_class": False,
        }
    if market == "HK" and "hkex" in sources():
        batch = await hk_identity(code)
        if batch.data:
            return Company.model_validate(batch.data["company"]), batch.data
        if batch.coverage.state == "no_data":
            raise NoDataset
    if market == "CN" and "eastmoney" in sources():
        batch = await cn_finance(code)
        if batch.data:
            return Company.model_validate(batch.data["company"]), {"single_class": True}
    row = await asyncio.to_thread(local_stock, market, code)
    if row is None:
        raise NoDataset
    return Company(market=market, code=code, name=row["name"], currency=CURRENCIES[market]), {}


def pack_observation(metric, value, source, *, currency=None, **context):
    unit = "percent" if metric.endswith("_yoy") or metric in {"roe", "dividend_yield"} else "multiple" if metric in {"pe_ttm", "pb", "ps", "ev_ebitda"} \
        else "per_share" if metric in {"diluted_eps", "book_per_share"} else "currency"
    return Observation(metric_id=metric, value=value, source=source, unit=unit,
                       currency=currency if unit in {"currency", "per_share"} and metric != "shares" else None,
                       **context)


def duration(start, end):
    return (end-start).days + 1 if start else 0


def normalize_sec(payload, filings):
    metadata = {row["id"][4:]: row for row in filings if row["kind"] == "periodic"}
    facts = payload.get("facts", {})
    rows = {}
    floor = utcnow().date() - timedelta(days=(12 if "institutional" in features() else 8) * 366)
    for concept, metric in METRIC_KEYS.items():
        if concept == "book_per_share":
            continue
        tags = ("EarningsPerShareDiluted", "DilutedEarningsLossPerShare") if concept == "eps" else existing.TAGS[concept]
        if concept == "equity":
            tags = ("StockholdersEquity", "EquityAttributableToOwnersOfParent")
        for namespace, standard in (("us-gaap", "US GAAP"), ("ifrs-full", "IFRS"), ("dei", None)):
            for tag in tags:
                units = facts.get(namespace, {}).get(tag, {}).get("units", {})
                for unit, entries in units.items():
                    currency, _, denominator = unit.partition("/")
                    if (concept == "shares" and unit != "shares" or concept == "eps" and denominator != "shares"
                            or concept not in {"shares", "eps"} and not re.fullmatch(r"[A-Z]{3}", unit)):
                        continue
                    for item in entries:
                        try:
                            if item["form"] not in FORMS:
                                continue
                            end, filed = local_day(item["end"]), local_day(item["filed"])
                            start = local_day(item["start"]) if concept not in existing.BALANCE else None
                            accession = item["accn"]
                            if end < floor or filed < end or start and not 45 <= duration(start, end) <= 390:
                                continue
                            value = num(item["val"])
                            if value is None:
                                continue
                            filing = metadata.get(accession, {})
                            published = filing.get("published_at")
                            exact = datetime.fromisoformat(published) if published else None
                            candidate = pack_observation(metric, value, SEC_SOURCE, currency=currency, period_start=start,
                                                         period_end=end, published_date=filed, published_at=exact,
                                                         available_at=exact or date_available("US", filed), standard=standard,
                                                         revision=accession, method="reported")
                            rows.setdefault((metric, start, end, accession, unit), candidate)
                        except (ValueError, KeyError, TypeError):
                            continue
    return [row.model_dump(mode="json") for row in rows.values()]


def normalize_cn(reports, previous=()):
    prior = {(row["metric_id"], row["period_end"], row["revision"].split(":observed:")[0]): row
             for row in previous}
    rows = {}
    for report in reversed(CN_REPORTS):  # Formal statements before summary fallback.
        for item in reports.get(report, []):
            try:
                end = local_day(item["REPORT_DATE"])
                notice = local_day(item["NOTICE_DATE"])
                revised = max(notice, local_day(item["UPDATE_DATE"])) if item.get("UPDATE_DATE") else notice
                if notice < end or (end.month, end.day) not in {(3, 31), (6, 30), (9, 30), (12, 31)}:
                    continue
                for concept, column in CN_REPORTS[report].items():
                    if concept not in METRIC_KEYS or (concept == "cash" and report == F10_REPORT):
                        continue
                    value = num(item.get(column))
                    if value is None:
                        continue
                    if concept == "shares" and value != num(item.get("A_FREE_SHARE")):
                        continue  # Cannot assign issuer-wide shares to this listing.
                    metric = METRIC_KEYS[concept]
                    start = end.replace(month=1, day=1) if concept not in existing.BALANCE | {"book_per_share"} else None
                    currency = item.get("CURRENCY") or "CNY"
                    version = f"{report}:{revised.isoformat()}"
                    old = prior.get((metric, end.isoformat(), version))
                    available = date_available("CN", revised)
                    if old:
                        if num(old["value"]) == value:
                            version = old["revision"]
                            available = datetime.fromisoformat(old["available_at"]) if old["available_at"] else None
                        else:
                            revised_at = utcnow()
                            version += f":observed:{revised_at.isoformat()}"
                            available = revised_at
                    candidate = pack_observation(metric, value, CN_SOURCE, currency=currency, period_start=start,
                                                 period_end=end, published_date=notice, available_at=available,
                                                 revision=version, standard="CAS", method="reported")
                    rows.setdefault((metric, start, end, revised), candidate)
                if report == F10_REPORT:
                    shares = rows.get(("shares", None, end, revised))
                    book = rows.get(("book_per_share", None, end, revised))
                    key = ("equity_attributable", None, end, revised)
                    if shares and book and shares.value > 0 and key not in rows:
                        rows[key] = pack_observation(key[0], book.value * shares.value, CN_SOURCE, currency=book.currency,
                            period_end=end, published_date=notice, available_at=max(book.available_at, shares.available_at),
                            revision=f"{book.revision}:{shares.revision}:book_times_shares", standard=book.standard,
                            method="disclosed_book_per_share_times_confirmed_shares")
            except (ValueError, KeyError, TypeError):
                continue
    combined = {(row["metric_id"], row["period_end"], row["revision"]): row for row in previous}
    for row in rows.values():
        data = row.model_dump(mode="json")
        key = (row.metric_id, data["period_end"], row.revision)
        combined.setdefault(key, data)
    return list(combined.values())


async def cn_finance(code):
    async def load():
        batches = await asyncio.gather(*(_cn_report(report, code) for report in CN_REPORTS), return_exceptions=True)
        reports = {report: (body.get("result") or {}).get("data") or []
                   for report, body in zip(CN_REPORTS, batches, strict=True) if isinstance(body, dict)}
        if not any(reports.values()):
            if any(isinstance(batch, BaseException) for batch in batches):
                raise httpx.RequestError("Financial source unavailable")
            raise NoDataset
        identity = next(iter(reports.get(F10_REPORT) or next(rows for rows in reports.values() if rows)))
        industry = identity.get("INDUSTRY_NAME") or None
        info = Company(market="CN", code=code, name=identity.get("SECURITY_NAME_ABBR") or code, currency="CNY",
                       issuer_id=f"cn:{code}", industry=industry, industry_id=(
                           f"eastmoney:{identity['INDUSTRY_CODE']}" if identity.get("INDUSTRY_CODE") else None),
                       industry_system="EastMoney" if industry else None)
        row = await asyncio.to_thread(read, CN_DATASET, code) or await asyncio.to_thread(read, "finance.cn", code)
        prior = json.loads(row["payload"]).get("observations", ()) if row and row["payload"] else ()
        return {"company": info.model_dump(mode="json"), "observations": normalize_cn(reports, prior)}

    age = 900 if settings.research_center_auto_audit and "institutional" in features() else 6 * 3600
    return await refresh(CN_DATASET, code, CN_SOURCE, age, load, keep=14 * DAY)


async def financials(info, metadata):
    if info.market == "HK":
        return missing("HKEX / Futu", reason="hk_disclosure_versions_unverified")
    if info.market == "CN":
        return await cn_finance(info.code) if "eastmoney" in sources() else missing(CN_SOURCE, "permission_denied", "source_not_enabled")
    if "sec" not in sources():
        return missing(SEC_SOURCE, "permission_denied", "source_not_enabled")

    async def load():
        raw = await json_at(f"{SEC}/api/xbrl/companyfacts/CIK{metadata['cik']:010}.json")
        return {"observations": await asyncio.to_thread(normalize_sec, raw, metadata["filings"])}

    dataset = "finance.sec.deep" if "institutional" in features() else "finance.sec"
    age = 900 if settings.research_center_auto_audit and "institutional" in features() else 6 * 3600
    return await refresh(dataset, info.code, SEC_SOURCE, age, load, keep=7 * DAY)


def observations(batch):
    return [Observation.model_validate(row) for row in batch.data.get("observations", ())] if isinstance(batch.data, dict) else []


def latest_versions(rows, as_of):
    selected = {}
    for row in sorted(rows, key=lambda row: (row.available_at or datetime.min.replace(tzinfo=UTC), row.revision or "")):
        if row.available_at is not None and row.available_at <= as_of:
            selected[row.metric_id, row.period_start, row.period_end, row.currency] = row
    return list(selected.values())


def same_basis(a, b):
    return (a.currency, a.standard, a.source) == (b.currency, b.standard, b.source)


def statement_rows(rows, period, cutoff):
    known = latest_versions(rows, cutoff)
    output = {}
    target = {"quarter": (65, 122), "semiannual": (150, 210), "annual": (325, 390)}[period]
    ends = {row.period_end for row in known if row.period_start and target[0] <= duration(row.period_start, row.period_end) <= target[1]}
    if period == "quarter":
        ends.update(row.period_end for row in known if row.period_start)
    by_start = defaultdict(list)
    for row in known:
        if row.period_start:
            by_start[row.metric_id, row.period_start].append(row)
        if row.period_end not in ends:
            continue
        length = duration(row.period_start, row.period_end)
        if not length or target[0] <= length <= target[1]:
            output[(row.metric_id, row.period_end)] = row
    if period in {"quarter", "semiannual"}:
        for alternatives in by_start.values():
            ordered = sorted(alternatives, key=lambda row: row.period_end)
            for prior, current in zip(ordered, ordered[1:]):
                key = current.metric_id, current.period_end
                if key in output or current.metric_id == "diluted_eps" or not same_basis(prior, current):
                    continue
                days = (current.period_end - prior.period_end).days
                if target[0] <= days <= target[1] and max(duration(current.period_start, current.period_end), 0) <= 390:
                    output[key] = current.model_copy(update={
                        "period_start": prior.period_end + timedelta(days=1), "value": current.value - prior.value,
                        "available_at": max(current.available_at, prior.available_at), "method": "cumulative_difference_v1",
                        "revision": f"{current.revision}-{prior.revision}",
                    })
    return output


def rolling_quarters(quarters, metric):
    rows = sorted((row for (key, _), row in quarters.items() if key == metric and row.period_start and row.value is not None),
                  key=lambda row: row.period_end)
    for i in range(3, len(rows)):
        window = rows[i-3:i+1]
        first, last = window[0], window[-1]
        if (325 <= duration(first.period_start, last.period_end) <= 390
                and all(same_basis(row, last) and 65 <= duration(row.period_start, row.period_end) <= 122 for row in window)
                and all(later.period_start == earlier.period_end + timedelta(days=1)
                        for earlier, later in zip(window, window[1:]))):
            yield last.model_copy(update={"value": sum(row.value for row in window), "period_start": first.period_start,
                                          "available_at": max(row.available_at for row in window),
                                          "revision": None, "published_at": None, "published_date": None,
                                          "method": "four_consecutive_quarters_ttm"})


def financial_statement_rows(rows, period, cutoff):
    if period != "ttm":
        return statement_rows(rows, period, cutoff)
    quarters = statement_rows(rows, "quarter", cutoff)
    balances = {key: row for key, row in quarters.items() if key[0] in STATEMENTS["balance"]}
    flows = {metric for group in ("income", "cash_flow") for metric in STATEMENTS[group]} - {"diluted_eps"}
    return balances | {(key, row.period_end): row for key in flows for row in rolling_quarters(quarters, key)}


def periods_for(rows, indicator_ids, limit):
    ends = sorted({end for metric, end in rows if metric in indicator_ids}, reverse=True)[:limit]
    return [{"period_end": end, "observations": [rows[key] for metric in indicator_ids if (key := (metric, end)) in rows]} for end in ends]


def latest_metrics(rows, period, cutoff):
    indexed = statement_rows(rows, period, cutoff)
    end = max((day for (metric, day) in indexed if metric in ("revenue", "net_income_attributable")), default=None)
    result = {metric: row for (metric, day), row in indexed.items() if day == end and metric != "shares"}
    for metric, growth in (("revenue", "revenue_yoy"), ("net_income_attributable", "net_income_yoy")):
        if current := result.get(metric):
            old = next((row for (key, day), row in sorted(indexed.items(), reverse=True)
                        if key == metric and 340 <= (end - day).days <= 390 and same_basis(row, current)), None)
            if old and old.value > 0:
                result[growth] = pack_observation(growth, (current.value / old.value - 1) * 100, current.source,
                                                  period_end=end, available_at=max(current.available_at, old.available_at),
                                                  standard=current.standard, method=f"{period}_yoy_v1")
    known = latest_versions(rows, cutoff)
    if end and (equity := result.get("equity_attributable")):
        old = next((row for row in sorted(known, key=lambda row: row.period_end, reverse=True)
                    if row.metric_id == "equity_attributable" and 340 <= (end - row.period_end).days <= 390 and same_basis(row, equity)), None)
        income = trailing(known, "net_income_attributable", end)
        if old and income and same_basis(equity, income[0]) and (base := (old.value + equity.value) / 2) > 0:
            result["roe"] = pack_observation("roe", income[1] / base * 100, equity.source, period_end=end,
                                             available_at=max(old.available_at, equity.available_at, income[0].available_at),
                                             standard=equity.standard, method="roe_ttm_v1")
    return result


def trailing(rows, metric, end):
    annual = next((row for row in rows if row.metric_id == metric and row.period_end == end
                   and 325 <= duration(row.period_start, row.period_end) <= 390), None)
    if annual:
        return annual, annual.value
    cutoff = max((row.available_at for row in rows), default=utcnow())
    for period, count, gaps in (("quarter", 4, (65, 122)), ("semiannual", 2, (150, 210))):
        candidates = [row for (key, day), row in sorted(statement_rows(rows, period, cutoff).items(), reverse=True)
                      if key == metric and day <= end][:count]
        if (len(candidates) == count and candidates[0].period_end == end
                and all(same_basis(row, candidates[0]) for row in candidates)
                and all(gaps[0] <= (later.period_end - earlier.period_end).days <= gaps[1]
                        for later, earlier in zip(candidates, candidates[1:]))):
            return candidates[0].model_copy(update={"period_start": candidates[-1].period_start,
                                                     "available_at": max(row.available_at for row in candidates)}), sum(row.value for row in candidates)
    return None


async def filings(info, metadata):
    if info.market == "HK":
        if "hkex" not in sources():
            return missing("HKEXnews", "permission_denied", "source_not_enabled")
        if "stock_id" not in metadata:
            return missing("HKEXnews", "unavailable", "source_unavailable")
        return await refresh("filings.hk", info.code, "HKEXnews", 900, lambda: hk_filings(info.code, metadata["stock_id"]))
    if info.market == "US":
        if "sec" not in sources():
            return missing(SEC_SOURCE, "permission_denied", "source_not_enabled")
        tickers = await sec_tickers()
        return await refresh("filings.sec", info.code, SEC_SOURCE, 900, lambda: sec_filings(info.code, tickers))
    if "eastmoney" not in sources():
        return missing("EastMoney", "permission_denied", "source_not_enabled")
    return await refresh("filings.cn", info.code, "EastMoney", 900, lambda: cn_filings(info.code))


async def sec_filings(code, tickers):
    return (await _sec_company(code, tickers))["filings"]


HKEX = "https://www1.hkexnews.hk"


async def hk_identity(code):
    async def load():
        async with httpx.AsyncClient(timeout=5, follow_redirects=False) as client:
            response = await client.get(HKEX + "/search/prefix.do", params={
                "callback": "callback", "lang": "EN", "type": "A", "name": code, "market": "SEHK",
            })
            response.raise_for_status()
        raw = re.fullmatch(r"callback\((.*)\);", response.text.strip(), re.S)
        if not raw:
            raise ValueError("Invalid HKEX security lookup")
        match = next((row for row in json.loads(raw[1]).get("stockInfo", []) if row.get("code") == code), None)
        if not match:
            raise NoDataset
        info = Company(market="HK", code=code, name=match["name"], currency="HKD", issuer_id=f"hkex:{int(match['stockId'])}")
        return {"company": info.model_dump(mode="json"), "stock_id": int(match["stockId"])}

    return await refresh("finance.hk.company", code, "HKEXnews", DAY, load)


async def hk_filings(code, stock_id):
    day = utcnow().astimezone(ZoneInfo(TZ["HK"])).date()
    payload = await json_at(HKEX + "/search/titleSearchServlet.do", {
        "sortByOptions": "DateTime", "sortDir": "0", "category": "0", "market": "SEHK", "stockId": stock_id,
        "documentType": "", "fromDate": (day - timedelta(days=365)).strftime("%Y%m%d"),
        "toDate": day.strftime("%Y%m%d"), "t1code": "-2", "t2Gcode": "-2", "t2code": "-2",
        "searchType": "0", "rowRange": "100", "lang": "en",
    })
    result = []
    for row in json.loads(payload["result"]):
        try:
            symbols = re.split(r"<br\s*/?>", row["STOCK_CODE"])
            path, identifier, title = row["FILE_LINK"], row["NEWS_ID"], row["TITLE"]
            if code not in symbols or not re.fullmatch(r"\d+", identifier) or not re.fullmatch(r"/listedco/listconews/sehk/[\w/.-]+", path, re.I) or ".." in path:
                continue
            local = datetime.strptime(row["DATE_TIME"], "%d/%m/%Y %H:%M").replace(tzinfo=ZoneInfo(TZ["HK"]))
            category = (title + " " + row.get("LONG_TEXT", "")).lower()
            kind = "periodic" if any(term in category for term in ("annual report", "interim report", "financial statements")) \
                else "earnings" if any(term in category for term in ("quarterly results", "interim results", "results announcement", "preliminary results")) \
                else "dividend" if "dividend" in category else "other"
            if local <= utcnow():
                result.append(Filing(id=f"hkex:{identifier}", title=title, kind=kind, source="HKEXnews", url=HKEX + path,
                                     published_date=local.date(), published_at=local.astimezone(UTC),
                                     amended="revised" in category or "correction" in category).model_dump(mode="json"))
        except (TypeError, ValueError, KeyError):
            continue
    return result


async def cn_filings(code):
    url = "https://np-anotice-stock.eastmoney.com/api/security/ann"
    result = []
    for page in range(1, 4):
        raw = await json_at(url, {"page_size": 50, "page_index": page, "ann_type": "A",
                                  "stock_list": code, "client_source": "web", "f_node": 0, "s_node": 0})
        if "data" not in raw:
            raise ValueError("Invalid announcement response")
        entries = (raw["data"] or {}).get("list") or []
        for item in entries:
            try:
                title, ref = item["title"], item["art_code"]
                if not re.fullmatch(r"AN[0-9]{12,24}", ref) or not any(x.get("stock_code") == code for x in item.get("codes", [])):
                    continue
                kind = "periodic" if re.search(r"年度报告|季度报告|半年度报告", title) else "earnings" if re.search(r"业绩预告|业绩快报", title) \
                    else "dividend" if re.search(r"分红|分配|派息", title) else "other"
                result.append(Filing(id=f"eastmoney:{ref}", title=title, kind=kind, source="EastMoney",
                                     url=f"https://pdf.dfcfw.com/pdf/H2_{ref}_1.pdf", published_date=local_day(item["notice_date"]),
                                     amended=bool(re.search(r"修订|更正", title))).model_dump(mode="json"))
            except (ValueError, KeyError, TypeError):
                continue
        if len(entries) < 50:
            break
    return list({entry["id"]: entry for entry in result}.values())


def filing_category(row):
    if row.get("category"):
        return row["category"]
    title = row["title"].lower()
    if re.search(r"回购|购回|回購|购回股份|repurchas|buy[ -]?back", title) or row["kind"] == "dividend":
        return "payout"
    form = row["title"].partition(" · ")[0]
    if (row["source"] == SEC_SOURCE and (form.removesuffix("/A") in {"3", "4", "5", "144"} or form.startswith(("SC 13", "SCHEDULE 13")))
            or re.search(r"权益变动|減持|减持|增持|持股变动|股权变动|股權變動|disclosure of interest|change in shareholding|shareholding change", title)):
        return "ownership"
    return row["kind"]


def filing_summary(row):
    if row["source"] != SEC_SOURCE:
        return row["title"]
    form = row["title"].partition(" · ")[0]
    label = {"10-K": "Annual financial report", "10-Q": "Quarterly financial report", "20-F": "Annual report of a foreign issuer",
             "40-F": "Annual report of a Canadian issuer", "3": "Initial beneficial ownership statement",
             "4": "Reported change in beneficial ownership", "5": "Annual beneficial ownership statement",
             "144": "Notice of proposed sale of restricted securities"}.get(form.removesuffix("/A"))
    if row["kind"] == "earnings":
        label = "Current report announcing financial results"
    if not label:
        return row["title"]
    return f"{label} ({form})" + (f" for the period ended {row['period_end']}." if row.get("period_end") else ".")


def filing_session(market, row):
    day = date.fromisoformat(row["published_date"])
    ends = indicator_clock.session(market, day)
    stamp = row.get("published_at")
    if stamp and ends and millis(datetime.fromisoformat(stamp)) < ends[-1][1]:
        return day.isoformat()
    opened = date_available(market, day)
    return opened.astimezone(ZoneInfo(TZ[market])).date().isoformat() if opened else None


def cn_distributions(rows, code, since):
    splits, dividends = {}, {}
    for row in rows:
        if row.get("SECURITY_CODE") != code or row.get("ASSIGN_PROGRESS") != "实施分配":
            continue
        try:
            day = local_day(row["EX_DIVIDEND_DATE"])
            notice = local_day(row["NOTICE_DATE"])
        except (TypeError, KeyError, ValueError):
            continue
        if not since <= day <= utcnow().date() or notice >= day:
            continue
        ex = int(datetime.combine(day, datetime.min.time(), ZoneInfo(TZ["CN"])).timestamp())
        shares_per_ten = num(row.get("BONUS_IT_RATIO"))
        if shares_per_ten is None:
            shares_per_ten = (num(row.get("BONUS_RATIO")) or Decimal(0)) + (num(row.get("IT_RATIO")) or Decimal(0))
        if shares_per_ten > 0:
            splits[ex] = str(1 + shares_per_ten / 10)
        if (cash := num(row.get("PRETAX_BONUS_RMB"))) is not None and cash > 0:
            dividends[ex] = str(cash / 10)
    return sorted(splits.items()), sorted(dividends.items())


async def eastmoney_actions(code, since):
    response = await json_at("https://datacenter-web.eastmoney.com/api/data/v1/get", {
        "reportName": "RPT_SHAREBONUS_DET", "columns": "ALL", "filter": f'(SECURITY_CODE="{code}")',
        "pageSize": 100, "pageNumber": 1, "sortColumns": "EX_DIVIDEND_DATE", "sortTypes": "-1",
    })
    result = response.get("result")
    if not result or result["pages"] > 1 or len(result.get("data") or []) != result["count"]:
        raise ValueError("Incomplete corporate action feed")
    return cn_distributions(result.get("data") or [], code, since)


def quote_scope(info):
    extended = info.market == "US" and "institutional" in features()
    return f"{info.market}:{info.code}:{int('yahoo' in sources())}:{int('eastmoney' in sources())}:{int(extended)}:f10v3"


async def quote_data(info):
    if info.market == "HK":
        return missing("HKEX / Futu", reason="hk_disclosure_versions_unverified")
    if "yahoo" not in sources() and info.market == "US" or info.market == "CN" and "tencent" not in sources():
        return missing("Market gateway", "permission_denied", "source_not_enabled")

    async def yahoo_data():
        ticker = info.code.replace(".", "-") if info.market == "US" else info.code + (
            ".SS" if info.code.startswith(("5", "6", "9")) else ".SZ")
        params = {"interval": "1d", "events": "div,splits"}
        if "institutional" in features() and info.market == "US":
            now = int(utcnow().timestamp())
            params.update(period1=now - 12 * 366 * DAY, period2=now)
        else:
            params["range"] = "5y"
        data = await json_at(f"https://query1.finance.yahoo.com/v8/finance/chart/{ticker}", params)
        result = data["chart"]["result"][0]
        if result["meta"].get("currency") != info.currency or result["meta"].get("instrumentType") != "EQUITY":
            raise ValueError("Unverified quote currency or asset type")
        return result

    async def load():
        if info.market == "US":
            meta = await yahoo_data()
            quotes = yahoo_closes(meta, info.market)
            payload = {"quotes": quotes, "source": "yahoo"}
        else:
            history = await market_gateway.load_series(info.code, info.market, "1D", 1320, adjustment="unadjusted")
            closed = indicator_clock.confirmed_bars(history, (info.market,), millis(utcnow()))
            payload = {"quotes": [[bar.timestamp, span[1], str(bar.close)] for bar, span in closed], "source": history.source}
            meta = None
            if "eastmoney" in sources() and closed:
                since = datetime.fromtimestamp(closed[0][0].timestamp / 1000, UTC).date() - timedelta(days=390)
                try:
                    splits, dividends = await eastmoney_actions(info.code, since)
                    return {**payload, "splits": splits, "dividends": dividends, "action_source": "EastMoney distributions"}
                except (httpx.HTTPError, KeyError, TypeError, ValueError):
                    pass
            if "yahoo" in sources():
                try:
                    async with asyncio.timeout(2):
                        meta = await yahoo_data()
                except (httpx.HTTPError, KeyError, IndexError, TypeError, TimeoutError, ValueError):
                    pass
        if meta is not None:
            events = meta.get("events") or {}
            payload["splits"] = [[int(item["date"]), str(Decimal(str(item["numerator"])) / Decimal(str(item["denominator"])))]
                                 for item in (events.get("splits") or {}).values() if item["denominator"] > 0]
            payload["dividends"] = [[int(item["date"]), str(item["amount"])]
                                    for item in (events.get("dividends") or {}).values()]
            if payload["quotes"] and meta.get("timestamp") and (
                payload["quotes"][0][0] // 1000 < min(meta["timestamp"]) - 368 * DAY
            ):
                payload.pop("dividends", None)
        return payload

    return await refresh("valuation", quote_scope(info), "Market gateway", 300, load, timeout=9)


def yahoo_closes(response, market):
    zone = ZoneInfo(TZ[market])
    now = millis(utcnow())
    values = response["indicators"]["quote"][0]["close"]
    quotes = []
    for stamp, raw in zip(response["timestamp"], values, strict=True):
        day = datetime.fromtimestamp(stamp, zone).date()
        segments = indicator_clock.session(market, day)
        price = num(raw)
        if segments and segments[-1][1] <= now and price is not None and price > 0:
            bar = millis(datetime.combine(day, datetime.min.time(), UTC))
            quotes.append([bar, segments[-1][1], str(price)])
    return quotes


def value_on(info, known, quote, cutoff, single_class):
    _, close, value = quote
    stamp = datetime.fromtimestamp(close / 1000, UTC)
    day = stamp.astimezone(ZoneInfo(TZ[info.market])).date()
    known = [row for row in known if row.currency == info.currency or row.metric_id == "shares"]
    end = max((row.period_end for row in known if row.metric_id == "revenue"), default=None)
    price = Decimal(value)
    split_rows = cutoff.get("splits")
    dividends = cutoff.get("dividends")
    origin = cutoff["source"]
    splits = [(datetime.fromtimestamp(at, ZoneInfo(TZ[info.market])).date(), Decimal(ratio)) for at, ratio in split_rows or ()]
    if origin == "yahoo":
        if split_rows is None:
            return {}
        for when, ratio in splits:
            if day < when:
                price *= ratio
    result = {}
    methods = {}
    if end and single_class and split_rows is not None:
        share = max((row for row in known if row.metric_id == "shares" and row.value > 0
                     and 0 <= (day - row.period_end).days <= 365), key=lambda row: row.period_end, default=None)
        if share:
            shares = share.value
            for when, ratio in splits:
                if share.period_end < when <= day:
                    shares *= ratio
            cap = price * shares
            result["market_cap"] = cap
            if equity := next((row for row in known if row.metric_id == "equity_attributable" and row.period_end == end and row.value > 0), None):
                result["pb"] = cap / equity.value
            if "institutional" in features() or info.market == "CN":
                income = trailing(known, "net_income_attributable", end)
                if income and income[1] > 0:
                    result["pe_ttm"] = cap / income[1]
                    methods["pe_ttm"] = "market_cap_over_ttm_parent_profit_v1"
            if "institutional" in features():
                sales = trailing(known, "revenue", end)
                if sales and sales[1] > 0:
                    result["ps"] = cap / sales[1]
                operating = trailing(known, "operating_income", end)
                depreciation = trailing(known, "depreciation", end)
                balance = {row.metric_id: row.value for row in known if row.period_end == end}
                debt_fields = {"short_debt", "long_debt", "cash_and_equivalents"}
                if operating and depreciation and same_basis(operating[0], depreciation[0]) and debt_fields <= balance.keys():
                    ebitda = operating[1] + depreciation[1]
                    ev = cap + balance["short_debt"] + balance["long_debt"] - balance["cash_and_equivalents"]
                    if ebitda > 0 and ev > 0:
                        result["ev_ebitda"] = ev / ebitda
        eps = trailing(known, "diluted_eps", end)
        if "pe_ttm" not in result and eps and eps[1] > 0 and not any(eps[0].period_start <= when <= day for when, _ in splits):
            result["pe_ttm"] = price / eps[1]
        if "pb" not in result and (book := max((row for row in known if row.metric_id == "book_per_share" and row.value > 0),
                                               key=lambda row: row.period_end, default=None)):
            adjusted = book.value
            for when, ratio in splits:
                if book.period_end < when <= day:
                    adjusted /= ratio
            result["pb"] = price / adjusted
    if dividends is not None:
        amount = Decimal(0)
        for at, amount_str in dividends:
            ex_day = datetime.fromtimestamp(at, ZoneInfo(TZ[info.market])).date()
            if 0 <= (day - ex_day).days < 365:
                dividend = Decimal(amount_str)
                for when, ratio in splits:
                    if day < when:
                        dividend *= ratio
                amount += dividend
        result["dividend_yield"] = amount / price * 100
    provenance = f"{origin} / {SEC_SOURCE if info.market == 'US' else CN_SOURCE}"
    if cutoff.get("action_source"):
        provenance += f" / {cutoff['action_source']}"
    return {metric: pack_observation(metric, amount, provenance,
                                     currency=info.currency, valuation_date=day, period_end=end,
                                     available_at=stamp, method=methods.get(metric, f"{metric}_v1")) for metric, amount in result.items()}


def valuation(info, rows, quote, as_of, single_class):
    if not isinstance(quote.data, dict):
        return [], {}
    data = quote.data
    quotes = [item for item in data["quotes"] if item[1] <= millis(as_of)]
    weekly = {}
    last = {}
    ordered = sorted((row for row in rows if row.available_at), key=lambda row: (row.available_at, row.revision or ""))
    offset, known = 0, {}
    for index, item in enumerate(quotes):
        day = datetime.fromtimestamp(item[0] / 1000, UTC).date()
        monday = indicator_clock.calendar_label(day, "1W")
        stamp = int(datetime.combine(monday, datetime.min.time(), UTC).timestamp() * 1000)
        span = indicator_clock.bar_bounds((info.market,), "1W", stamp)
        week_end = span and span[1] == item[1]
        if not week_end and index != len(quotes) - 1:
            continue
        close = datetime.fromtimestamp(item[1] / 1000, UTC)
        while offset < len(ordered) and ordered[offset].available_at <= close:
            row = ordered[offset]
            known[row.metric_id, row.period_start, row.period_end, row.currency] = row
            offset += 1
        visible = [row for row in known.values() if (day - row.period_end).days <= 700]
        point = value_on(info, visible, item, data, single_class)
        if week_end:
            weekly[item[0]] = point
        if index == len(quotes) - 1:
            last = point
    return list(weekly.items()), last
