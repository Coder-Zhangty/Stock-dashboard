"""F10 service and reusable point-in-time snapshots."""
import asyncio
from datetime import UTC, datetime, timedelta
from functools import lru_cache
import re
from statistics import median

import httpx
from fastapi.encoders import jsonable_encoder

from app.core.config import settings
from app.schemas.research_center import Company, Coverage, Observation, STATEMENTS
from app.services import research_center_finance as finance, research_center_store as store


def scope_of(info):
    return f"{info.market}:{info.code}:{source_scope()}"


def source_scope():
    return ",".join(sorted(finance.sources()))


def model_sources():
    return set(settings.research_center_model_sources.lower().replace(" ", "").split(",")) & finance.sources()


def packed(rows):
    return [row.model_dump(mode="json") for row in rows]


def coverage(batch, has_data, incomplete=False):
    value = batch.coverage
    if value.state == "ready" and (not has_data or incomplete):
        return value.model_copy(update={"state": "partial" if has_data else "no_data",
                                        "reason": "coverage_incomplete" if has_data else "no_observations"})
    return value


async def gather(market, code, as_of=None, *, price=True, identity=None):
    company, metadata = identity or await finance.company(market, code)
    financial, quotes = await asyncio.gather(finance.financials(company, metadata),
                                           finance.quote_data(company) if price else asyncio.sleep(0, result=store.missing("Market gateway")))
    cutoff = as_of or finance.utcnow()
    observations = await asyncio.to_thread(finance.observations, financial)
    series, latest = await asyncio.to_thread(finance.valuation, company, observations, quotes, cutoff,
                                            metadata.get("single_class", False))
    return company, financial, quotes, observations, series, latest, cutoff


async def build_summary(market, code):
    identity = await finance.company(market, code)
    company, financial, quotes, observations, series, latest, as_of = await gather(market, code, identity=identity)
    metrics, overview = await asyncio.gather(
        asyncio.to_thread(finance.latest_metrics, observations, "quarter", as_of),
        asyncio.to_thread(overview_data, observations, as_of),
    )
    shown = [row for key, row in metrics.items()
             if key in {"revenue", "net_income_attributable", "operating_cash_flow", "roe"}]
    statuses = {"financials": coverage(financial, observations), "valuation": coverage(quotes, latest, len(latest) < 4)}
    if (metrics or latest) and finance.features() & {"f10", "screen", "macro"}:
        fresh = (metrics if financial.coverage.state == "ready" else {}) | (latest if quotes.coverage.state == "ready" else {})
        await asyncio.to_thread(store.save_fundamentals, company.market, company.code, source_scope(), as_of.timestamp(),
                                {"instrument": company.model_dump(mode="json"), "metrics": {row.metric_id: row.model_dump(mode="json")
                                                                                           for row in fresh.values()}})
    document = {
        "as_of": as_of.isoformat(), "financials": financial.id, "quotes": quotes.id,
        "instrument": company.model_dump(mode="json"), "quote_scope": finance.quote_scope(company),
        "verified_per_share_basis": finance.verified_per_share_basis(company.market, identity[1]),
        "financial_dataset": "finance.sec.deep" if company.market == "US" and "institutional" in finance.features()
        else "finance.sec" if company.market == "US" else finance.CN_DATASET,
        "research_facts": packed(row for row in shown if financial.coverage.state == "ready"),
        "valuation": packed(latest.values()),
        "series": [[stamp, packed(values.values())] for stamp, values in series],
        "valuation_coverage": statuses["valuation"].model_dump(mode="json"),
        "financial_coverage": statuses["financials"].model_dump(mode="json"),
    }
    key = await asyncio.to_thread(store.save_snapshot, "f10", scope_of(company), document)
    return {"instrument": company, "as_of": as_of, "snapshot_id": key, "financials": shown, "overview": overview,
            "valuation": list(latest.values()), "coverage": statuses}


def overview_data(observations, cutoff):
    from app.services.institutional_finance import audit

    quarters = finance.statement_rows(observations, "quarter", cutoff)
    income = {row.period_end: row for row in finance.rolling_quarters(quarters, "net_income_attributable")}
    ends = sorted({day for metric, day in quarters if metric in {"revenue", "net_income_attributable"}}, reverse=True)
    for day in ends[:12]:
        equity = quarters.get(("equity_attributable", day))
        earlier = next((quarters["equity_attributable", prior] for prior in ends
                        if 345 <= (day - prior).days <= 385 and ("equity_attributable", prior) in quarters), None)
        profit = income.get(day)
        if (equity and earlier and profit and finance.same_basis(equity, earlier) and finance.same_basis(equity, profit)
                and equity.value + earlier.value > 0):
            quarters["roe", day] = finance.pack_observation("roe", 200 * profit.value / (equity.value + earlier.value),
                profit.source, period_end=day, available_at=max(equity.available_at, earlier.available_at, profit.available_at),
                standard=profit.standard, method="roe_ttm_v1")
    flags = [{"id": flag["id"], "value": flag["value"], "evidence": flag["evidence"]}
             for flag in audit(observations, cutoff) if flag["status"] == "flag"]
    current = ends[0] if ends else None
    previous = next((day for day in ends if 345 <= (current - day).days <= 385), None) if current else None
    if previous:
        sales, old_sales, cash, old_cash = [quarters.get((key, day)) for key in ("revenue", "operating_cash_flow")
                                           for day in (current, previous)]
        if (sales and old_sales and cash and old_cash and old_sales.value > 0
                and finance.same_basis(sales, old_sales) and finance.same_basis(cash, old_cash)
                and sales.value > old_sales.value and cash.value < old_cash.value):
            flags.append({"id": "revenue_cash_divergence", "evidence": [sales, old_sales, cash, old_cash]})
    known = finance.latest_versions(observations, cutoff)
    eps = finance.trailing(known, "diluted_eps", current) if current else None
    losses = eps[1] <= 0 if eps else current in income and income[current].value <= 0
    return {"periods": finance.periods_for(quarters, ("revenue", "net_income_attributable", "roe"), 12),
            "flags": flags, "pe_reason": "nonpositive_earnings" if losses else None}


async def summary(market, code):
    code = finance.code_for(market, code)

    async def build():
        return jsonable_encoder(await build_summary(market, code))

    cached = await store.refresh("f10.summary", f"{market}:{code}:{source_scope()}:{'institutional' in finance.features()}:v2", "Research Center", 30, build,
                                 keep=120, timeout=20)
    if not cached.data:
        if cached.coverage.state == "no_data":
            raise store.NoDataset
        raise httpx.RequestError("Research sources unavailable")
    return cached.data


async def f10_snapshot(market, code, key):
    company = Company(market=market, code=finance.code_for(market, code), name=code, currency=finance.CURRENCIES[market])
    return await asyncio.to_thread(store.snapshot, key, "f10", scope_of(company))


def batch_snapshot(key, source, dataset, scope):
    if not key:
        return None
    data = store.snapshot(key, dataset, scope)
    return store.Batch(data, Coverage(state="ready", source=source), key)


@lru_cache(maxsize=96)
def cached_periods(dataset, source, code, key, cutoff, statement, period, limit):
    batch = batch_snapshot(key, source, dataset, code)
    rows = finance.observations(batch) if batch else []
    indexed = finance.financial_statement_rows(rows, period, cutoff)
    return finance.periods_for(indexed, STATEMENTS[statement], limit)


async def statements(market, code, statement, period, limit, key):
    if key:
        data = await f10_snapshot(market, code, key)
        code = finance.code_for(market, code)
        dataset, source = ("finance.sec", finance.SEC_SOURCE) if market == "US" else ("finance.cn", finance.CN_SOURCE)
        dataset = data.get("financial_dataset", dataset)
        status = Coverage.model_validate(data["financial_coverage"])
        cutoff = datetime.fromisoformat(data["as_of"])
        source_snapshot = data["financials"]
        if source_snapshot and not await asyncio.to_thread(store.has_snapshot, source_snapshot, dataset, code):
            raise store.ExpiredSnapshot("Refresh the research snapshot.")
        periods = await asyncio.to_thread(cached_periods, dataset, source, code, source_snapshot,
                                          cutoff, statement, period, limit)
    else:
        company, meta = await finance.company(market, code)
        batch = await finance.financials(company, meta)
        rows = await asyncio.to_thread(finance.observations, batch)
        status = coverage(batch, rows)
        cutoff = finance.utcnow()
        indexed = await asyncio.to_thread(finance.financial_statement_rows, rows, period, cutoff)
        periods = finance.periods_for(indexed, STATEMENTS[statement], limit)
    if status.state == "ready" and (not periods or any(len(row["observations"]) < len(STATEMENTS[statement]) for row in periods)):
        status = status.model_copy(update={"state": "partial" if periods else "no_data", "reason": "period_coverage_incomplete"})
    return {"snapshot_id": key, "statement": statement, "period": period, "periods": periods, "coverage": status}


async def valuations(market, code, years, key):
    if not key:
        key = (await summary(market, code))["snapshot_id"]
    data = await f10_snapshot(market, code, key)
    since = datetime.fromisoformat(data["as_of"]) - timedelta(days=365.2425 * years)
    values = dict(data["series"])
    for item in data["valuation"]:
        if item["valuation_date"]:
            stamp = finance.millis(datetime.fromisoformat(item["valuation_date"]).replace(tzinfo=UTC))
            # Include the latest closed, partial week in addition to historical weekly readings.
            values.setdefault(stamp, data["valuation"])
    return {"snapshot_id": key, "points": [
        {"date": datetime.fromtimestamp(stamp / 1000, UTC).date(), "observations": values}
        for stamp, values in sorted(values.items()) if stamp >= finance.millis(since) - 86_400_000],
        "coverage": data["valuation_coverage"]}


def page_slice(rows, key, offset, limit):
    return {"items": rows[offset:offset + limit], "cursor": f"{key}:{offset + limit}" if offset + limit < len(rows) else None,
            "total": len(rows)}


def cursor_parts(cursor):
    if not re.fullmatch(r"[a-f0-9]{32}:[0-9]{1,6}", cursor):
        raise ValueError("invalid_cursor")
    key, raw = cursor.split(":")
    return key, int(raw)


async def announcements(market, code, kind, start, end, limit, cursor, *, category=None):
    code = finance.code_for(market, code)
    scope = f"{market}:{code}:{kind}:{start}:{end}:{','.join(sorted(finance.sources()))}:{category}"
    if cursor:
        key, offset = cursor_parts(cursor)
        payload = await asyncio.to_thread(store.snapshot, key, "filings.page", scope)
    else:
        company, meta = await finance.company(market, code)
        batch = await finance.filings(company, meta)
        rows = sorted((row for row in batch.data or [] if (kind is None or row["kind"] == kind)
                       and (category is None or finance.filing_category(row) == category)
                       and (start is None or row["published_date"] >= start.isoformat())
                       and (end is None or row["published_date"] <= end.isoformat())),
                      key=lambda row: (row["published_date"], row["published_at"] or "", row["id"]), reverse=True)
        payload = {"items": rows, "coverage": batch.coverage.model_dump(mode="json")}
        key, offset = await asyncio.to_thread(store.save_snapshot, "filings.page", scope, payload) if len(rows) > limit else "", 0
    page = page_slice(payload["items"], key, offset, limit)
    page["items"] = [{**row, "category": finance.filing_category(row), "session_date": finance.filing_session(market, row),
                     "summary": finance.filing_summary(row)} for row in page["items"]]
    return {**page, "coverage": payload["coverage"]}


def compatible(metric, points):
    if len(points) < 2 or any(row.method != points[0].method or row.unit != points[0].unit or row.currency != points[0].currency for row in points):
        return False
    if metric in {"revenue", "net_income_attributable", "roe", "revenue_yoy", "net_income_yoy"}:
        dates = [row.period_end for row in points if row.period_end]
        return len(dates) == len(points) and (max(dates) - min(dates)).days <= 45 and len({row.standard for row in points}) == 1
    dates = [row.valuation_date for row in points if row.valuation_date]
    return len(dates) == len(points) and (max(dates) - min(dates)).days <= 7


def industry_reference(rows, requested, cutoff):
    industry = rows[0]["instrument"]
    if not industry.industry_id or not industry.industry_system:
        return {}
    matched = {}
    for (market, code), snapshot in store.fundamentals(source_scope(), cutoff.timestamp()).items():
        instrument = snapshot["instrument"]
        if (market == industry.market and code != industry.code and instrument.get("industry_id") == industry.industry_id
                and instrument.get("industry_system") == industry.industry_system):
            matched[code] = {key: Observation.model_validate(value) for key, value in snapshot["metrics"].items() if key in requested}
    for row in rows[1:]:
        instrument = row["instrument"]
        if (instrument.market, instrument.industry_id, instrument.industry_system) == (
                industry.market, industry.industry_id, industry.industry_system):
            matched[instrument.code] = matched.get(instrument.code, {}) | row["metrics"]
    result = {}
    for key, target in rows[0]["metrics"].items():
        values = [point.value for metrics in matched.values() if (point := metrics.get(key)) and point.value is not None
                  and compatible(key, [target, point])]
        if len(values) >= 3:
            result[key] = {"value": str(median(values)), "count": len(values), "currency": target.currency, "unit": target.unit}
    return result


async def compare(request):
    instruments = [(item.market, finance.code_for(item.market, item.code)) for item in request.instruments]
    if len(set(instruments)) != len(instruments):
        raise ValueError("duplicate_instrument")
    now = finance.utcnow()
    cutoff = request.as_of or now
    if cutoff > now:
        raise ValueError("as_of_in_future")
    price = any(key in {"pe_ttm", "pb", "dividend_yield", "market_cap"} for key in request.metric_ids)

    async def single(market, code):
        try:
            company, financial, quotes, rows, _, latest, _ = await gather(market, code, cutoff, price=price)
        except (store.NoDataset, httpx.HTTPError):
            return {"instrument": Company(market=market, code=code, name=code, currency=finance.CURRENCIES[market]),
                    "metrics": {}, "trends": [], "coverage": {"financials": Coverage(state="unavailable", source="Company directory")}}
        grouped = await asyncio.to_thread(finance.latest_metrics, rows, request.period, cutoff)
        indexed = await asyncio.to_thread(finance.statement_rows, rows, request.period, cutoff)
        return {"instrument": company, "metrics": {key: (grouped | latest)[key] for key in request.metric_ids if key in grouped or key in latest},
                "trends": finance.periods_for(indexed, ("revenue", "net_income_attributable"), 8),
                "coverage": {"financials": coverage(financial, rows), "valuation": coverage(quotes, latest, len(latest) < 4)}}

    rows = await asyncio.gather(*(single(market, code) for market, code in instruments))
    rules = {key: all(key in item["metrics"] for item in rows) and compatible(key, [item["metrics"][key] for item in rows])
             for key in request.metric_ids}
    key = await asyncio.to_thread(store.save_snapshot, "compare", ",".join(f"{market}:{code}" for market, code in instruments),
                                  {"as_of": cutoff.isoformat(), "metrics": request.metric_ids})
    industry = await asyncio.to_thread(industry_reference, rows, request.metric_ids, cutoff)
    return {"as_of": cutoff, "snapshot_id": key, "rows": rows, "comparable": rules, "industry_medians": industry}


async def fact_anchors(request):
    if not request.research_snapshot_id:
        return {}
    if "f10" not in finance.features() or request.market not in ("CN", "US", "HK"):
        raise PermissionError("Research snapshot is not available")
    from app.schemas.research_report import NumericAnchor

    document = await f10_snapshot(request.market, request.symbol, request.research_snapshot_id)
    anchors = {
        f"fundamental.{row.metric_id}": NumericAnchor(
            id=f"fundamental.{row.metric_id}", label=f"{row.metric_id} ({row.period_end} · {row.currency or row.unit})",
            value=float(row.value), timestamp=finance.millis(row.available_at), status="CONFIRMED_CLOSED",
            source=row.source, comparison_group=f"fundamental.{row.metric_id}.{row.currency or row.unit}.{row.method}",
            period_end=row.period_end, currency=row.currency, unit=row.unit, method=row.method,
        )
        for row in map(Observation.model_validate, document["research_facts"]) if row.value is not None and row.available_at
        and {finance.SEC_SOURCE: "sec", finance.CN_SOURCE: "eastmoney"}.get(row.source) in model_sources()
    }
    if not anchors:
        raise PermissionError("No disclosed facts in this snapshot are approved for model use.")
    return anchors
