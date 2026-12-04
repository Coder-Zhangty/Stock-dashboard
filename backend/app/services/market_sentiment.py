"""Causal, source-attributed sentiment. Incomplete inputs cannot impersonate a composite."""
import asyncio
from collections import defaultdict, deque
from datetime import UTC, datetime, timedelta
import math
from statistics import mean, pstdev

import httpx

from app.services import institutional_store as data, knowledge_store, research_center_finance as finance
from app.services import research_center_macro as macro, research_center_store as cache

METHODOLOGY = "composite-v1"
# Each sleeve receives its stated weight; a sleeve score is the mean of its approved factors.
MARKETS = {
    "US": ((.30, (("vix", -1), ("vix_backwardation", -1))), (.25, (("put_call", -1),)),
           (.25, (("breadth_50", 1), ("breadth_200", 1), ("new_high_low_ratio", 1))),
           (.20, (("hy_spread", -1), ("momentum", 1)))),
    "CN": ((.35, (("limit_up_down", 1), ("limit_failure", -1), ("streak_height", 1))), (.25, (("margin_ratio", 1),)),
           (.20, (("relative_turnover", 1), ("advance_share", 1))), (.20, (("erp", -1), ("below_book_share", -1)))),
    "HK": ((.40, (("advance_share", 1), ("relative_turnover", 1))), (.30, (("short_turnover_share", -1),)),
           (.30, (("erp", -1), ("below_book_share", -1)))),
    "CRYPTO": ((.40, (("funding_8h", 1), ("long_short_ratio", 1))), (.30, (("volatility", -1), ("long_liquidations", -1))),
               (.30, (("stablecoin_growth", 1), ("social_heat", 1)))),
}
SOURCES = {"vix": "US.VIX", "hy_spread": "US.HY.OAS"}
MIN_BASELINE = 60


async def binance_funding():
    """Historical funding rate for BTCUSDT only; it is one factor, not the whole market."""
    async def load():
        async with httpx.AsyncClient(timeout=5, follow_redirects=False) as client:
            response = await client.get("https://fapi.binance.com/fapi/v1/fundingRate", params={"symbol": "BTCUSDT", "limit": 1000})
            response.raise_for_status()
        by_day = defaultdict(list)
        for row in response.json():
            stamp = datetime.fromtimestamp(int(row["fundingTime"]) / 1000, UTC)
            value = finance.num(row.get("fundingRate"))
            if row.get("symbol") == "BTCUSDT" and value is not None and abs(value) < 1:
                by_day[stamp.date()].append((stamp, float(value)))
        results = []
        for day, samples in sorted(by_day.items()):
            if len(samples) != 3 or day >= finance.utcnow().date():
                continue
            stamps = sorted(stamp for stamp, _ in samples)
            if all(7.9 <= (right-left).total_seconds() / 3600 <= 8.1 for left, right in zip(stamps, stamps[1:])):
                results.append([stamps[-1].isoformat(), day.isoformat(), mean(value for _, value in samples)])
        return results
    return await cache.refresh("sentiment.binance", "BTCUSDT", "Binance BTCUSDT", 6*3600, load)


def zscore(value, previous):
    if len(previous) < 2:
        return None
    spread = pstdev(previous)
    return (value - mean(previous)) / spread if spread else None


def percentile(value, sample):
    return (sum(other < value for other in sample) + .5 * sum(other == value for other in sample)) / len(sample)


def regime(score):
    if score is None:
        return "UNAVAILABLE"
    return ("EXTREME_FEAR" if score <= 25 else "FEAR" if score < 45 else "NEUTRAL" if score <= 55
            else "GREED" if score < 75 else "EXTREME_GREED")


def composite(market, observations):
    """Observations are (availability, observation date, factor, value, source)."""
    specs = MARKETS[market]
    allowed = {name for _, sleeve in specs for name, _ in sleeve}
    history = defaultdict(lambda: deque(maxlen=252))
    last = {}
    seen = defaultdict(dict)
    daily = defaultdict(list)
    for stamp, day, key, value, source in sorted(observations):
        daily[stamp.date()].append((stamp, day, key, value, source))
    output = []
    for arrivals in daily.values():
        for stamp, day, key, value, source in arrivals:
            if key not in allowed:
                continue
            seen[key][day] = value
            current_day = max(seen[key])
            if day < current_day:
                continue
            prior = [(point, raw) for point, raw in sorted(seen[key].items()) if point < day][-252:]
            history[key] = deque((raw for _, raw in prior), maxlen=252)
            z = zscore(value, history[key]) if len(history[key]) >= MIN_BASELINE else None
            last[key] = (stamp, z, value, source)
        cutoff = max(item[0] for item in arrivals)
        used = {}
        coverage = 0.0
        score = 0.0
        complete = True
        for weight, factors in specs:
            sleeve = []
            for name, sign in factors:
                entry = last.get(name)
                if not entry or entry[1] is None or cutoff - entry[0] > timedelta(days=7):
                    complete = False
                    continue
                span, z, value, origin = entry
                used[name] = {"value": value, "z": z, "source": origin, "available_at": span.isoformat()}
                sleeve.append(max(-3., min(3., sign * z)))
                coverage += weight / len(factors)
            if sleeve:
                score += weight * mean(sleeve)
        score = 100 / (1 + math.exp(-score)) if complete else None
        ranks = {}
        for years in (3, 10):
            start = cutoff - timedelta(days=round(years * 365.2425))
            candidates = [item for item in output if item["score"] is not None and item["available_at"] >= start]
            sufficient = len(candidates) >= years * 200 and candidates[0]["available_at"] - start < timedelta(days=90)
            ranks[f"percentile_{years}y"] = percentile(score, [item["score"] for item in candidates]) if score is not None and sufficient else None
        warnings = []
        if market == "US" and used.get("vix", {}).get("value", 0) >= 30 and used.get("put_call", {}).get("value", 0) > 1:
            warnings.append("us_volatility_and_put_call")
        if market == "US" and "vix" in used and used["vix"]["value"] < 15:
            warnings.append("us_low_volatility")
        if market == "CN" and score is not None and score < 25 and ranks["percentile_3y"] is not None and ranks["percentile_3y"] < .1:
            warnings.append("cn_fear_low_percentile")
        if market == "CRYPTO" and used.get("funding_8h", {}).get("value", 0) > .0005:
            warnings.append("crypto_long_crowding")
        output.append({"available_at": cutoff, "score": score, "regime": regime(score), "coverage": round(coverage, 4),
                       "factors": used, "warnings": warnings, **ranks})
    return output


async def market_series(market, cutoff):
    if market not in MARKETS:
        raise ValueError("Unknown market")
    market_sources = set(finance.sources())

    def imported():
        try:
            return data.records("sentiment_factors", market, cutoff, 55_000, history=True)
        except knowledge_store.KnowledgeUnavailable:
            return []

    raw = await asyncio.to_thread(imported)
    facts = [(datetime.fromisoformat(row["available_at"]), row["period"], row["name"], float(row["numbers"]["value"]), row["source"])
             for row in raw]
    if market == "CRYPTO" and "binance" in market_sources and not any(row[2] == "funding_8h" for row in facts):
        batch = await binance_funding()
        facts.extend((stamp, day, "funding_8h", value, "binance") for raw_stamp, day, value in batch.data or []
                     if (stamp := datetime.fromisoformat(raw_stamp)) <= cutoff)
    if market == "US" and "fred" in market_sources:
        # CSV history lacks historical release/revision timestamps. Only learn the latest reading at collection time.
        for name, code in SOURCES.items():
            vintage = await macro.fred_vintages(code)
            if vintage:
                facts.extend((row["available_at"], row["obs_date"].isoformat(), name, float(row["value"]), "fred")
                             for row in vintage if row["available_at"] <= cutoff)
                continue
            def read_fred(name=name, code=code):
                return macro.download(macro.SERIES[code][1])
            batch = await cache.refresh("sentiment.fred", name, "FRED", 86400, read_fred)
            if batch.data and batch.coverage.data_as_of and batch.coverage.data_as_of <= cutoff:
                day, number = batch.data[-1]
                facts.append((batch.coverage.data_as_of, day, name, float(number), "fred"))
    return await asyncio.to_thread(composite, market, facts)


def velocity(rows, cutoff):
    signed = []
    seen = set()
    for row in rows:
        stamp = datetime.fromisoformat(row["available_at"])
        if cutoff - timedelta(days=30) <= stamp <= cutoff:
            key = row.get("labels", {}).get("canonical_id") or row.get("url")
            if key and key in seen:
                continue
            if key:
                seen.add(key)
            readings = row["numbers"]
            signed.append((stamp, float(readings["prob_positive"]) - float(readings["prob_negative"]),
                           float(readings.get("weight", 1))))
    result = {}
    for hours in (1, 24):
        width = timedelta(hours=hours)
        buckets = defaultdict(list)
        for stamp, score, weight in signed:
            buckets[int((cutoff - stamp) / width)].append((score, weight))

        def avg(bucket):
            denominator = sum(weight for _, weight in bucket)
            return sum(score * weight for score, weight in bucket) / denominator if denominator else None

        current = buckets.get(0, [])
        history = [len(buckets.get(i, [])) for i in range(1, 30 * 24 // hours)]
        prior = [value for i, bucket in buckets.items() if i and (value := avg(bucket)) is not None]
        reading = avg(current)
        baseline = mean(history)
        result[str(hours)] = {"count": len(current), "polarity": reading,
                              "dispersion": pstdev([score for score, _ in current]) if len(current) > 1 else None,
                              "buzz_ratio": len(current) / baseline if baseline else None,
                              "buzz_z": zscore(len(current), history),
                              "sentiment_z": zscore(reading, prior) if reading is not None else None}
    return result


def positioning(rows, cutoff):
    if not rows:
        return {"status": "no_data"}
    observed = rows[0]
    observed_at = datetime.fromisoformat(observed["available_at"])
    if cutoff - observed_at > timedelta(days=10):
        return {"status": "stale", "source": observed["source"], "available_at": observed["available_at"]}
    result = {**observed["numbers"], "source": observed["source"], "available_at": observed["available_at"],
              "status": "ready"}
    if "smart_money_net_flow" in result and "retail_net_flow" in result and observed.get("currency"):
        result.update(currency=observed["currency"], contrary_flow=float(result["smart_money_net_flow"]) * float(result["retail_net_flow"]) < 0)
    metrics = ("social_heat", "institutional_concentration", "turnover")
    ranks = {}
    for key in metrics:
        start = cutoff - timedelta(days=3 * 365)
        baseline = [(stamp, float(row["numbers"][key])) for row in rows[1:] if key in row["numbers"]
                    and (stamp := datetime.fromisoformat(row["available_at"])) >= start and row["source"] == observed["source"]]
        unique = dict(baseline)
        if key in result and len(unique) >= 600 and min(unique) <= start + timedelta(days=90):
            ranks[key] = percentile(float(result[key]), list(unique.values()))
    result["percentiles"] = ranks
    result["crowded_trade_warning"] = all(value > .95 for value in ranks.values()) if len(ranks) == len(metrics) else None
    return result


async def dashboard(market, scope, cutoff, prefer_snapshot=True):
    latest = None
    if prefer_snapshot:
        saved = await asyncio.to_thread(data.latest_sentiment, market, cutoff, METHODOLOGY)
        if saved:
            point = saved["market_fear_greed"]
            if (cutoff - datetime.fromisoformat(point["available_at"]) <= timedelta(hours=24)
                    and {item["source"] for item in point["factors"].values()} <= set(data.approved())):
                latest = point
    if latest is None:
        readings = await market_series(market, cutoff)
        latest = readings[-1] if readings and cutoff - readings[-1]["available_at"] <= timedelta(days=7) else {
            "score": None, "regime": "UNAVAILABLE", "coverage": 0, "factors": {},
        }
    social, flows = await asyncio.gather(
        asyncio.to_thread(data.records, "social", scope, cutoff, 15000, since=cutoff - timedelta(days=30)),
        asyncio.to_thread(data.records, "positioning", scope, cutoff, 3000),
    )
    return {"scope": scope, "methodology": METHODOLOGY, "market_fear_greed": latest,
            "ticker_sentiment": velocity(social, cutoff) if social else None,
            "social_sources": sorted({row["source"] for row in social}),
            "positioning_flow": positioning(flows, cutoff)}


async def refresh_markets():
    if "sentiment" not in finance.features():
        return
    from fastapi.encoders import jsonable_encoder
    cutoff = finance.utcnow()
    for market in MARKETS:
        try:
            dashboard_data = await dashboard(market, market, cutoff, prefer_snapshot=False)
        except knowledge_store.KnowledgeUnavailable:
            continue
        if dashboard_data["market_fear_greed"].get("score") is not None:
            key = dashboard_data["market_fear_greed"]["available_at"]
            await asyncio.to_thread(data.save_sentiment, market, key, METHODOLOGY, jsonable_encoder(dashboard_data))
