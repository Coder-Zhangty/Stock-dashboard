"""Deterministic financial flags and valuation history coverage."""
import asyncio
from bisect import bisect_right
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from app.services import research_center as center, research_center_finance as finance
from app.services import research_center_store as store
from fastapi.encoders import jsonable_encoder


VALUATIONS = ("pe_ttm", "pb", "ps", "ev_ebitda")


def comparable_rows(rows, cutoff):
    values = finance.latest_versions(rows, cutoff)
    income = finance.statement_rows(values, "quarter", cutoff)
    last = max((end for metric, end in income if metric == "revenue"), default=None)
    return values, income, last


def audit(rows, cutoff):
    known, indexed, end = comparable_rows(rows, cutoff)
    if end is None:
        return [{"id": id_, "status": "unavailable", "evidence": []} for id_ in
                ("receivables_vs_revenue", "inventory_days", "goodwill_to_equity", "cash_profit_gap")]

    def dated(metric, day):
        return indexed.get((metric, day))

    def last_year(metric, day):
        candidates = [row for (key, previous), row in indexed.items() if key == metric and 345 <= (day - previous).days <= 385]
        return max(candidates, key=lambda row: row.period_end, default=None)

    def result(id_, evidence, evaluate, threshold):
        used = [row for row in evidence if row is not None]
        valid = len(used) == len(evidence) and all(finance.same_basis(row, used[0]) for row in used)
        value = evaluate(*[row.value for row in used]) if valid else None
        return {"id": id_, "status": "unavailable" if value is None else "flag" if value >= threshold else "clear",
                "value": value, "threshold": threshold, "evidence": used}

    def growth_gap(new, old, revenue, prior):
        return (new / old - revenue / prior) * 100 if old > 0 and prior > 0 else None

    def inventory_days(older, new, previous_cogs, current_cogs):
        return (new / current_cogs - older / previous_cogs) * 365 if min(previous_cogs, current_cogs) > 0 else None

    def tail(metric, at):
        running = finance.trailing(known, metric, at)
        return running[0].model_copy(update={"value": running[1], "method": "trailing_disclosed_v1"}) if running else None

    quarters = sorted({day for key, day in indexed if key == "net_income_attributable"}, reverse=True)[:4]
    quarters = quarters if len(quarters) == 4 and quarters[0] == end and all(
        65 <= (right-left).days <= 122 for right, left in zip(quarters, quarters[1:])) else []
    cash = [dated(key, day) for day in quarters for key in ("operating_cash_flow", "net_income_attributable")]
    old_inventory = last_year("inventory", end)
    return [
        result("receivables_vs_revenue", [dated("receivables", end), last_year("receivables", end),
                                         dated("revenue", end), last_year("revenue", end)], growth_gap, 20),
        result("inventory_days", [old_inventory, dated("inventory", end),
                                 tail("cost_of_revenue", old_inventory.period_end) if old_inventory else None,
                                 tail("cost_of_revenue", end)], inventory_days, 25),
        result("goodwill_to_equity", [dated("goodwill", end), dated("equity_attributable", end)],
               lambda value, equity: value / equity * 100 if equity > 0 else None, 35),
        result("cash_profit_gap", cash or [None], lambda *amounts: sum(
            profit > 0 and cash < profit * Decimal(".7") for cash, profit in zip(amounts[::2], amounts[1::2], strict=True)), 3),
    ]


def ranks(series, latest, cutoff):
    output = {}
    past = [(datetime.fromtimestamp(stamp / 1000, UTC).date(), values) for stamp, values in series]
    for key in VALUATIONS:
        reading = latest.get(key)
        if not reading:
            continue
        cut = min(cutoff.date(), reading.valuation_date)
        ranks = {}
        for years in (3, 5, 10):
            start = cut - timedelta(days=round(years * 365.2425))
            sample = [(day, values[key].value) for day, values in past if start <= day < cut and key in values
                      and values[key].method == reading.method]
            good = len(sample) >= years * 40 and sample[0][0] <= start + timedelta(days=60)
            rank = ((sum(value < reading.value for _, value in sample)
                     + Decimal("0.5") * sum(value == reading.value for _, value in sample)) / len(sample)) if good else None
            ranks[str(years)] = {"rank": rank, "sample_size": len(sample), "first_date": sample[0][0] if sample else None}
        output[key] = {"current": reading, "percentiles": ranks}
    return output


async def financial_review(market, code, as_of=None):
    async def collect():
        info, financial, quotes, rows, series, latest, cutoff = await center.gather(market, code, as_of)
        flags, windows = await asyncio.gather(asyncio.to_thread(audit, rows, cutoff), asyncio.to_thread(ranks, series, latest, cutoff))
        latest_fundamentals = await asyncio.to_thread(finance.latest_metrics, rows, "quarter", cutoff)
        return {"instrument": info, "as_of": cutoff, "flags": flags, "valuation": windows,
                "fundamentals": {key: value for key, value in latest_fundamentals.items() if key in {"roe", "revenue_yoy", "net_income_yoy"}},
                "coverage": {"financials": center.coverage(financial, rows), "valuation": center.coverage(quotes, latest)}}

    if as_of is not None:
        return jsonable_encoder(await collect())
    key = f"{market}:{code}:{center.source_scope()}"

    async def load():
        return jsonable_encoder(await collect())
    batch = await store.refresh("institutional.review", key, "Institutional review", 300, load, keep=1800, timeout=25)
    if not batch.data:
        if batch.coverage.state == "no_data":
            raise store.NoDataset
        raise TimeoutError("Institutional review is not ready")
    return batch.data


def tabular_rows(scope, readings, history, fields, start, end):
    rows = []
    releases = sorted({item.available_at for item in readings if item.available_at})
    reports = {}
    for timestamp, readings_ in history:
        day = datetime.fromtimestamp(timestamp / 1000, UTC).date()
        if not start <= day <= end:
            continue
        values = dict(readings_)
        market = scope.partition(":")[0]
        sessions = finance.indicator_clock.session(market, day)
        if "roe" in fields and sessions:
            source_close = datetime.fromtimestamp(sessions[-1][1] / 1000, UTC)
            position = bisect_right(releases, source_close)
            if position and position not in reports:
                reports[position] = finance.latest_metrics(readings, "quarter", releases[position - 1]).get("roe")
            if report := reports.get(position):
                values["roe"] = report
        rows.append({"scope": scope, "date": day, "metrics": {key: str(value.value) for key in fields
                                                                 if (value := values.get(key)) and value.value is not None}})
    return rows


async def table(symbols, fields, start, end):
    if not 1 <= len(symbols) <= 4 or not fields or set(fields) - {*VALUATIONS, "roe", "market_cap", "dividend_yield"}:
        raise ValueError("Choose up to four stock symbols and supported metric IDs")
    async def read(scope):
        market, separator, code = scope.partition(":")
        if not separator or market not in finance.CURRENCIES:
            raise ValueError("Use MARKET:CODE stock symbols")
        code = finance.code_for(market, code)
        _, _, _, readings, history, _, _ = await center.gather(market, code)
        return await asyncio.to_thread(tabular_rows, f"{market}:{code}", readings, history, fields, start, end)
    datasets = await asyncio.gather(*(read(scope) for scope in dict.fromkeys(symbols)))
    return {"rows": [row for rows in datasets for row in rows], "frequency": "weekly", "point_in_time": True}
