"""Windowed excess returns over confirmed sessions and a fixed market benchmark."""
import asyncio
from bisect import bisect_left
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
import re
from statistics import mean, median
from zoneinfo import ZoneInfo

from app.core.config import settings
from app.schemas.market_series import StandardOHLCV
from app.services import hk_market_service, indicator_clock, institutional_store, market_gateway, research_center_finance as finance
from app.services.research_workflow import policy, store
from app.services.research_workflow.evidence import InputRevoked

WINDOWS = ((-5, -1), (0, 1), (0, 5), (0, 20))
MIN_SAMPLE = 8
BENCHMARKS = {"CN": ("sh000300", "CSI 300", "tencent"), "HK": ("hkHSI", "Hang Seng Index", "tencent"),
              "US": ("^GSPC", "S&P 500", "yahoo")}


def permitted(market):
    return (policy.PRIMARY[market] in policy.retained_sources(market, "identity")
            and policy.PRIMARY[market] in policy.retained_sources(market, "filings")
            and BENCHMARKS[market][2] in policy.retained_sources(market, "index_prices")
            and bool(policy.retained_sources(market, "daily_prices")))


def unlock_enabled():
    return ("cn_unlock_events" in finance.features() and bool(settings.knowledge_database_url)
            and bool(policy.retained_sources("CN", "lockups")) and permitted("CN"))


def unlock_events(rows, start, cutoff, allowed):
    output = {}
    latest = cutoff.astimezone(ZoneInfo(finance.TZ["CN"])).date()
    for row in rows:
        if (row["source"] not in allowed or row["labels"].get("status") not in {"effective", "released"}
                or not row.get("event_date")):
            continue
        confirmed = datetime.fromisoformat(row["available_at"])
        day = date.fromisoformat(row["event_date"])
        if not start <= day <= latest or confirmed > cutoff or confirmed.astimezone(ZoneInfo(finance.TZ["CN"])).date() < day:
            continue
        session = indicator_clock.session("CN", day)
        if not session or session[-1][1] > finance.millis(cutoff):
            continue
        # Multiple reported tranches and duplicate provider records are one reaction session.
        key = day.isoformat()
        output.setdefault(key, {"event_id": f'{row["source"]}:{row["record_id"]}', "title": row["name"],
                                "source": row["source"], "url": row["url"], "published_date": key,
                                "session": key, "precision": "effective_date", "confirmed_at": confirmed.isoformat()})
    return [output[key] for key in sorted(output)]


def filing_events(market, rows, cutoff, event_type="earnings"):
    timing = {}
    for row in sorted(rows, key=lambda item: (item["published_date"], item.get("published_at") or "", item["id"])):
        title = row["title"]
        if row["amended"]:
            continue
        if event_type == "repurchase":
            accepted = market == "CN" and bool(re.search(r"回购.*(?:完成|结果)|(?:首次|实施)回购", title))
        else:
            accepted = (row["kind"] == "earnings" and (market != "CN" or "业绩快报" in title)) or (
                market == "CN" and row["kind"] == "periodic" and not re.search(r"摘要|英文版", title))
        if not accepted:
            continue
        day = date.fromisoformat(row["published_date"])
        stamp = datetime.fromisoformat(row["published_at"]) if row.get("published_at") else finance.date_available(market, day)
        if stamp is None or stamp > cutoff or not (session := finance.filing_session(market, row)):
            continue
        period = re.search(r"(\d{4})年(第一季度|第三季度|半年度|度)", title) if market == "CN" and event_type == "earnings" else None
        # For sources without a reliable fiscal period, coalesce same-session rows.
        key = f"{period[1]}:{period[2]}" if period else session
        timing.setdefault(key, {"event_id": row["id"], "title": title, "source": row["source"], "url": row.get("url"),
                               "published_date": row["published_date"], "session": session,
                               "precision": "timestamp" if row.get("published_at") else "date_only"})
    return list(timing.values())


def session_prices(series, cutoff, *, traded):
    return {datetime.fromtimestamp(bar.timestamp / 1000, UTC).date(): Decimal(str(bar.close))
            for bar, _ in indicator_clock.confirmed_bars(series, (series.market,), finance.millis(cutoff))
            if bar.close > 0 and (not traded or bar.volume > 0)}


def study(sessions, prices, benchmark, events):
    def returns(index, start, stop):
        left, right = index + start - 1, index + stop
        if left < 0 or right >= len(sessions):
            return {"value": None, "reason": "window_outside_coverage"}
        days = sessions[left:right+1]
        if any(day not in prices or day not in benchmark for day in days):
            return {"value": None, "reason": "missing_or_suspended_session"}
        before, end = days[0], days[-1]
        return {"value": str((prices[end]/prices[before] - benchmark[end]/benchmark[before]) * 100), "reason": None}

    output = []
    positions = [bisect_left(sessions, date.fromisoformat(item["session"])) for item in events]
    for index, item in enumerate(events):
        position = positions[index]
        if position >= len(sessions) or sessions[position].isoformat() != item["session"]:
            values = [{"value": None, "reason": "window_outside_coverage"} for _ in WINDOWS]
        else:
            values = [returns(position, start, stop) for start, stop in WINDOWS]
        overlap = any(other != index and abs(other_position - position) <= 25 for other, other_position in enumerate(positions))
        output.append({**item, "windows": values, "overlap": overlap})
    summaries = []
    for index, (start, stop) in enumerate(WINDOWS):
        values = [Decimal(item["windows"][index]["value"]) for item in output if item["windows"][index]["value"] is not None]
        enough = len(values) >= MIN_SAMPLE
        summaries.append({"start": start, "end": stop, "count": len(values),
                          "mean": str(mean(values)) if enough else None, "median": str(median(values)) if enough else None,
                          "positive_pct": str(Decimal(100) * sum(row > 0 for row in values) / len(values)) if enough else None})
    return output, summaries


async def benchmark_history(market, count):
    ticker, _, provider = BENCHMARKS[market]
    if provider == "yahoo":
        return await market_gateway.load_series(ticker, market, "1D", count, adjustment="unadjusted")
    rows = await hk_market_service.get_tencent_calendar_kline(ticker, "daily", count, forward=False)
    if not rows or any(row["adjustment"] != "unadjusted" for row in rows):
        raise market_gateway.MarketUnavailable("Approved benchmark series unavailable")
    return StandardOHLCV(symbol=ticker, market=market, timeframe="1D", adjustment="unadjusted", source=provider,
                         volume_unit="none", bars=market_gateway.normalize(rows, market, "1D"))


async def collect(market, code, start, cutoff, event_type):
    if not permitted(market):
        raise InputRevoked
    company, metadata = await finance.company(market, code)
    local_end = cutoff.astimezone(ZoneInfo(finance.TZ[market])).date()
    count = min(1000, (local_end - start).days + 15)
    if event_type == "unlock" and not unlock_enabled():
        raise InputRevoked
    records, history, benchmark = await asyncio.gather(
        asyncio.to_thread(institutional_store.records, "lockups", f"{market}:{code}", cutoff, 200,
                          allowed_sources=policy.retained_sources(market, "lockups"))
        if event_type == "unlock" else finance.filings(company, metadata),
        market_gateway.load_series(code, market, "1D", count, adjustment="forward"),
        benchmark_history(market, count),
    )
    sources = {policy.PRIMARY[market], history.source, benchmark.source}
    if (history.source not in policy.retained_sources(market, "daily_prices")
            or benchmark.source not in policy.retained_sources(market, "index_prices")):
        raise InputRevoked
    if history.adjustment != "forward" or benchmark.adjustment != "unadjusted":
        raise ValueError("event_price_basis_unverified")

    def closed(series):
        confirmed = indicator_clock.confirmed_bars(series, (market,), finance.millis(cutoff))
        return series.model_copy(update={"bars": [bar for bar, _ in confirmed]}).model_dump(mode="json")

    if event_type == "unlock":
        items = unlock_events(records, start, cutoff, policy.retained_sources("CN", "lockups"))
        sources.update(item["source"] for item in items)
        coverage = {"state": "partial" if items else "no_data", "reason": "only_confirmed_available_records"}
    else:
        items = [item for item in filing_events(market, records.data or [], cutoff, event_type)
                 if item["published_date"] >= start.isoformat()]
        coverage = records.coverage.model_dump(mode="json")
    return {"kind": "event_study_input_v1", "event_type": event_type, "sources": sorted(sources), "items": items, "stock": closed(history),
            "benchmark": closed(benchmark), "coverage": coverage}


def run(market, start, cutoff, snapshot):
    policy.lifetime(market, policy.archive_requirements(snapshot, market))
    history = StandardOHLCV.model_validate(snapshot["stock"])
    benchmark = StandardOHLCV.model_validate(snapshot["benchmark"])
    local_end = cutoff.astimezone(ZoneInfo(finance.TZ[market])).date()
    prices = session_prices(history, cutoff, traded=True)
    benchmark_prices = session_prices(benchmark, cutoff, traded=False)
    # The exchange calendar, not the stock's observed dates, defines each event window.
    lower = start - timedelta(days=12)
    days = [lower + timedelta(days=offset) for offset in range((local_end-lower).days+1)]
    sessions = [day for day in days if (schedule := indicator_clock.session(market, day))
                and schedule[-1][1] <= finance.millis(cutoff)]
    items, windows = study(sessions, prices, benchmark_prices, snapshot["items"])
    return {"kind": "event_study", "event_type": snapshot.get("event_type", "earnings"),
            "method": "price_return_difference_v1", "sources": snapshot["sources"],
            "as_of": cutoff.isoformat(), "benchmark": BENCHMARKS[market][1],
            "stock_adjustment": history.adjustment, "benchmark_adjustment": benchmark.adjustment, "minimum_sample": MIN_SAMPLE,
            "filing_coverage": snapshot["coverage"], "items": items, "windows": windows, "input_sha256": store.digest(snapshot)}
