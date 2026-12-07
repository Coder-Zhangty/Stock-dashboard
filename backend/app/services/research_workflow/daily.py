"""Index review and versioned, date-verified A-share limit pools."""
import asyncio
from collections import Counter, defaultdict
from datetime import UTC, datetime, timedelta
from decimal import Decimal
import json
import re
from statistics import mean
from zoneinfo import ZoneInfo

import httpx

from app.core.config import settings
from app.core.database import get_db
from app.services import hk_market_service, indicator_clock, institutional_store, knowledge_store, market_gateway
from app.services import research_center_finance as finance, research_center_store as cache
from app.services.research_workflow import policy, store

ZONE = ZoneInfo("Asia/Shanghai")
INDICES = ("sh000001", "sz399001", "sz399006", "sh000300", "sh000688")
POOLS = {"up": "getTopicZTPool", "failed": "getTopicZBPool", "down": "getTopicDTPool"}


def enabled():
    return "daily_review" in finance.features() and "tencent" in policy.retained_sources("CN", "index_prices")


def active_day(now):
    today = now.astimezone(ZONE).date()
    for offset in range(9):
        day = today - timedelta(days=offset)
        periods = indicator_clock.session("CN", day)
        if periods and periods[0][0] <= finance.millis(now):
            return day
    raise ValueError("exchange_calendar_unavailable")


def previous_days(day, count=2):
    result = []
    for gap in range(1, max(22, count*2+25)):
        stamp = day-timedelta(days=gap)
        if indicator_clock.session("CN", stamp):
            result.append(stamp)
            if len(result) == count:
                break
    return result[:count]


def tiers(current, previous):
    groups = defaultdict(list)
    for row in current:
        groups[row["industry"]].append(row)
    historical = [Counter(row["industry"] for row in prior) if prior is not None else None for prior in previous]
    rows = []
    for industry, members in groups.items():
        past = [counts[industry] if counts is not None else None for counts in historical]
        if len(members) >= 3:
            tier = ("unknown" if None in past or len(past) != 2 else "persistent" if min(past) >= 2 else "today")
        else:
            tier = "scattered" if len(members) == 2 else "single"
        members.sort(key=lambda item: (-item["streak"], item["seal"] or "99:99:99", item["code"]))
        rows.append({"industry": industry, "tier": tier, "size": len(members), "prior": past,
                     "ladder": dict(Counter(item["streak"] for item in members)), "members": members})
    order = {"persistent": 0, "today": 1, "unknown": 2, "scattered": 3, "single": 4}
    return sorted(rows, key=lambda row: (order[row["tier"]], -row["size"], row["industry"]))


def normalize_pool(payload, day):
    stamp = day.strftime("%Y%m%d")
    data = payload.get("data") or {}
    if payload.get("rc") != 0 or not isinstance(data.get("pool"), list):
        raise ValueError("limit_pool_unavailable")
    if str(data.get("qdate")) != stamp:
        raise ValueError("limit_pool_session_unverified")
    rows = {}
    for row in data["pool"]:
        code = str(row.get("c", ""))
        if not re.fullmatch(r"[0-9]{6}", code):
            continue
        raw = str(row.get("fbt") or "").zfill(6)
        seal = f"{raw[:2]}:{raw[2:4]}:{raw[4:]}" if re.fullmatch(r"(?:09|1[0-5])[0-5][0-9][0-5][0-9]", raw) else None
        rows[code] = {"code": code, "name": str(row.get("n") or code)[:50], "industry": str(row.get("hybk") or "Unclassified")[:50],
                      "streak": max(1, int(row.get("lbc") or 1)), "seal": seal}
    return list(rows.values())


async def pool(kind, day, closed):
    version = store.digest(settings.research_workflow_source_rules)[:16]
    key = f"CN:{day}:{kind}:{'closed' if closed else 'live'}:{version}:v1"
    if "eastmoney" not in policy.retained_sources("CN", "limit_pools") or not settings.research_workflow_eastmoney_pool_token:
        return cache.missing("eastmoney", "permission_denied", "limit_pool_not_configured")

    async def load():
        data = await finance.json_at(f"https://push2ex.eastmoney.com/{POOLS[kind]}", {
            "ut": settings.research_workflow_eastmoney_pool_token, "dpt": "wz.ztzt", "Pageindex": 0,
            "pagesize": 1000, "sort": "fbt:asc", "date": day.strftime("%Y%m%d"),
        })
        return {"rows": normalize_pool(data, day)}
    keep = min(30, policy.lifetime("CN", {("eastmoney", "limit_pools")}).days)*86_400
    return await cache.refresh("daily_review.pool", key, "eastmoney", keep if closed else 120, load,
                                keep=keep if closed else 300, timeout=8)


async def index_review(code, day):
    rows = await hk_market_service.get_tencent_calendar_kline(code, "daily", 750, forward=False)
    bars = market_gateway.normalize([row for row in rows if row.get("adjustment") == "unadjusted"], "CN", "1D")
    dated = {datetime.fromtimestamp(bar.timestamp/1000, UTC).date(): Decimal(str(bar.close)) for bar in bars if bar.close > 0}
    current = dated.get(day)
    old = previous_days(day, 1)
    before = dated.get(old[0]) if old else None
    if current is None or before is None:
        return None
    points = [value for date, value in sorted(dated.items()) if date <= day]
    return {"code": code, "close": str(current), "return_pct": str((current/before-1)*100),
             "above": {str(n): current > mean(points[-n:]) if len(points) >= n else None for n in (20, 60, 250)}}


def observed_breadth(day, cutoff, frozen):
    stamp = cutoff.astimezone(ZONE)
    bounds = indicator_clock.session("CN", day)
    close = datetime.fromtimestamp(bounds[-1][1]/1000, ZONE)
    if stamp.date() != day or (frozen and stamp < close+timedelta(minutes=15)):
        raise ValueError("breadth_snapshot_unavailable")
    # Compare provider timestamps and nonzero trading volume, never default zeros from stock_list.
    reference = close if frozen else stamp
    floor = reference - timedelta(minutes=15)
    with get_db() as conn:
        rows = conn.execute("""SELECT code,quote_at,latest_price,prev_close FROM stock_list
            WHERE quote_source='tencent' AND quote_at IS NOT NULL AND volume>0 AND latest_price>0 AND prev_close>0""").fetchall()
    by_code = {}
    for row in rows:
        if not re.fullmatch(r"(?:00[0-3]|30[01]|60[0135]|68[89])\d{3}", row["code"]):
            continue
        try:
            at = datetime.fromisoformat(row["quote_at"])
        except (TypeError, ValueError):
            continue
        if at.tzinfo is None or not floor <= at <= cutoff:
            continue
        if at.astimezone(ZONE).date() != day:
            continue
        price, previous = finance.num(row["latest_price"]), finance.num(row["prev_close"])
        if price is not None and previous and previous > 0:
            by_code[row["code"]] = str((price/previous-1)*100)
    if not by_code:
        raise ValueError("no_date_verified_breadth_quotes")
    return {"quotes": by_code, "as_of": cutoff.isoformat()}


async def breadth(day, cutoff, frozen):
    if "tencent" not in policy.retained_sources("CN", "breadth_quotes"):
        return None
    version = store.digest(settings.research_workflow_source_rules)[:16]
    keep = min(30, policy.lifetime("CN", {("tencent", "breadth_quotes")}).days)*86_400
    key = f"CN:{day}:{'closed' if frozen else 'live'}:tencent:{version}:v1"
    if cutoff.astimezone(ZONE).date() != day:
        row = await asyncio.to_thread(cache.read, "daily_review.breadth", key)
        return json.loads(row["payload"]) if row and row["payload"] else None
    snapshot = await cache.refresh("daily_review.breadth", key, "tencent", keep if frozen else 120,
                                   lambda: asyncio.to_thread(observed_breadth, day, cutoff, frozen),
                                    keep=keep if frozen else 180, timeout=4)
    return snapshot.data


def normalized_session_observations(rows, day, cutoff, allowed):
    records = {}
    for row in rows:
        stamp = row.get("event_date")
        if (row["source"] not in allowed or not stamp or stamp > day.isoformat() or row.get("currency") != "CNY"
                or row["labels"].get("universe") != "sh_sz_a_shares" or not row["labels"].get("method_version")):
            continue
        session = indicator_clock.session("CN", datetime.fromisoformat(stamp).date())
        seen = datetime.fromisoformat(row["available_at"])
        if not session or not session[-1][1] <= finance.millis(seen) <= finance.millis(cutoff):
            continue
        key = row["source"], row["labels"]["method_version"]
        by_day = records.setdefault(key, {})
        if stamp not in by_day or seen > datetime.fromisoformat(by_day[stamp]["available_at"]):
            by_day[stamp] = row

    current = sorted((key for key, by_day in records.items() if day.isoformat() in by_day))
    return [(key, records[key][day.isoformat()], records[key]) for key in current]


def session_metrics(rows, day, cutoff, allowed):
    outputs = []
    prior = [value.isoformat() for value in previous_days(day, 60)]
    for (source, version), row, series in normalized_session_observations(rows, day, cutoff, allowed):
        numbers = row["numbers"]
        turnover = finance.num(numbers.get("turnover_cny"))
        balance = finance.num(numbers.get("margin_balance_cny"))
        impressions = [finance.num(numbers.get(key)) for key in ("up", "down", "flat", "unknown", "universe_count")]
        market_breadth = None
        if all(value is not None for value in impressions) and sum(impressions[:4]) == impressions[4]:
            market_breadth = {key: int(value) for key, value in zip(("up", "down", "flat", "unknown", "count"), impressions, strict=True)}
        averages = {}
        for window in (20, 60):
            values = [finance.num(series.get(stamp, {}).get("numbers", {}).get("turnover_cny")) for stamp in prior[:window]]
            baseline = mean(values) if len(values) == window and all(value is not None for value in values) else None
            averages[str(window)] = {"count": sum(value is not None for value in values), "mean": str(baseline) if baseline is not None else None,
                                     "ratio": str(turnover/baseline) if turnover is not None and baseline and baseline > 0 else None}
        outputs.append({"source": source, "method_version": version, "as_of": row["available_at"], "url": row["url"],
                        "turnover_cny": str(turnover) if turnover is not None else None, "turnover_vs_prior": averages,
                        "margin_balance_cny": str(balance) if balance is not None else None, "breadth": market_breadth})
    return outputs


async def approved_review(day, stamp):
    result = {"session_metrics": [], "industry_flows": [], "dragon_tiger": []}
    async def fetch(name, count):
        allowed = policy.retained_sources("CN", name)
        if not allowed:
            return [], allowed
        try:
            rows = await asyncio.to_thread(institutional_store.records, name, "CN", stamp, count, allowed_sources=allowed)
        except knowledge_store.KnowledgeUnavailable:
            return [], allowed
        return rows, allowed

    batches = await asyncio.gather(fetch("session_review", 500), fetch("industry_flows", 300), fetch("dragon_tiger", 300))
    result["session_metrics"] = await asyncio.to_thread(session_metrics, batches[0][0], day, stamp, batches[0][1])
    close = indicator_clock.session("CN", day)[-1][1]
    for key, (rows, allowed) in zip(("industry_flows", "dragon_tiger"), batches[1:], strict=True):
        result[key] = [{"name": row["name"], "source": row["source"], "url": row["url"], "as_of": row["available_at"],
                        "method_version": row["labels"].get("method_version"),
                        "net_flow_cny": row["numbers"].get("net_flow_cny") if row.get("currency") == "CNY" else None}
                       for row in rows if row["source"] in allowed and row.get("event_date") == day.isoformat()
                       and close <= finance.millis(datetime.fromisoformat(row["available_at"])) <= finance.millis(stamp)][:20]
    return result


async def collect(day):
    stamp = finance.utcnow()
    periods = indicator_clock.session("CN", day)
    if not periods or day > active_day(stamp):
        raise ValueError("not_a_closed_or_active_cn_session")
    close = datetime.fromtimestamp(periods[-1][1]/1000, UTC)
    frozen = stamp >= close + timedelta(minutes=15)
    # Do not present a pre-finalization snapshot as a closed review.
    phase = "closed" if frozen else "provisional"

    async def load():
        before = previous_days(day)
        pending = [*(pool(kind, day, frozen) for kind in POOLS), *(pool("up", date, True) for date in before)]
        indexes, limit, observed, licensed = await asyncio.gather(
            asyncio.gather(*(index_review(code, day) for code in INDICES), return_exceptions=True),
            asyncio.gather(*pending), breadth(day, stamp, frozen), approved_review(day, stamp))
        index = [item for item in indexes if isinstance(item, dict)]
        counts = {key: len(batch.data["rows"]) if batch.data else None for key, batch in zip(POOLS, limit[:3], strict=True)}
        ladder = tiers(limit[0].data["rows"], [batch.data["rows"] if batch.data else None for batch in limit[3:]]) if limit[0].data else []
        data = {"market": "CN", "session_date": day.isoformat(), "state": phase, "observed_at": stamp.isoformat(),
                "indices": index, "index_source": "tencent", "limit_source": "eastmoney", "limit_counts": counts,
                "previous_dates": [date.isoformat() for date in before], "industry_groups": ladder,
                "breadth": None, "previous_limit_up_followthrough": None,
                "gaps": [], **licensed}
        if all(item["turnover_cny"] is None for item in licensed["session_metrics"]):
            data["gaps"].append("turnover_source_unverified")
        if all(item["margin_balance_cny"] is None for item in licensed["session_metrics"]):
            data["gaps"].append("margin_source_unverified")
        if not licensed["industry_flows"]:
            data["gaps"].append("capital_flow_unverified")
        if observed:
            prices = {code: Decimal(value) for code, value in observed["quotes"].items()}
            data["breadth"] = {"up": sum(value > 0 for value in prices.values()), "down": sum(value < 0 for value in prices.values()),
                               "flat": sum(value == 0 for value in prices.values()), "count": len(prices),
                               "as_of": observed["as_of"], "source": "tencent", "scope": "observed_sh_sz_a_shares"}
            if len(limit) > 3 and limit[3].data:
                previous = limit[3].data["rows"]
                values = [prices[row["code"]] for row in previous if row["code"] in prices]
                data["previous_limit_up_followthrough"] = {"date": before[0].isoformat(), "count": len(values), "total": len(previous),
                                                           "mean_pct": str(mean(values)) if values else None}
        elif all(item["breadth"] is None for item in licensed["session_metrics"]):
            data["gaps"].append("market_breadth_unverified")
        if len(index) < len(INDICES):
            data["gaps"].append("indices_incomplete")
        if None in counts.values():
            data["gaps"].append("limit_pool_incomplete")
        return data | {"version": store.digest(data)}

    version = store.digest([settings.research_workflow_source_rules, settings.research_workflow_retention_days,
                            sorted(policy.retained_sources())])[:16]
    requirements = {(source, dataset) for dataset in ("session_review", "industry_flows", "dragon_tiger")
                    for source in policy.retained_sources("CN", dataset)}
    requirements.update((source, dataset) for source, dataset in (("tencent", "index_prices"), ("tencent", "breadth_quotes"),
                                                                    ("eastmoney", "limit_pools"))
                        if source in policy.retained_sources("CN", dataset))
    keep = min(30, policy.lifetime("CN", requirements).days)*86_400
    key = f"CN:{day}:{phase}:{version}:v4"
    batch = await cache.refresh("daily_review", key, "market review", 900 if frozen else 120, load,
                                 keep=keep, timeout=17)
    if not batch.data:
        raise httpx.RequestError("Daily review sources unavailable")
    return batch.data


async def refresh():
    now = finance.utcnow()
    day = now.astimezone(ZONE).date()
    periods = indicator_clock.session("CN", day)
    if periods and 15 <= (now.timestamp()*1000-periods[-1][1])/60_000 <= 60:
        try:
            await collect(day)
        except (ValueError, httpx.HTTPError):
            return
