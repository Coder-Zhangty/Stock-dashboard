"""Point-in-time earnings preview from approved schedules, estimates and disclosures."""
import asyncio
from datetime import datetime
from decimal import Decimal
from statistics import median
from zoneinfo import ZoneInfo

from app.services import institutional_research, institutional_store, research_center_finance as finance


async def preview(market, code, cutoff):
    scope = f"{market}:{code}"
    today = cutoff.astimezone(ZoneInfo(finance.TZ[market])).date().isoformat()
    schedule, estimates = await asyncio.gather(
        asyncio.to_thread(institutional_store.records, "earnings_schedule", scope, cutoff, 100),
        asyncio.to_thread(institutional_store.records, "consensus", scope, cutoff, 1200, True),
    )
    future = [row for row in schedule if row["labels"].get("status") in {"estimated", "confirmed", "rescheduled"}
              and (row.get("event_date") or "") >= today]
    future.sort(key=lambda row: (row["labels"]["status"] == "estimated", row["event_date"], row["source"]))
    chosen = future[0] if future else None
    interval = None
    if chosen and chosen.get("period") and chosen.get("currency"):
        candidates = {}
        for row in estimates:  # Storage returns the most recent observations first.
            labels = row["labels"]
            if (row.get("period") == chosen["period"] and row.get("currency") == chosen["currency"]
                    and labels.get("period_kind") == chosen["labels"].get("period_kind")
                    and labels.get("period_kind") in {"annual", "quarter", "half"} and labels.get("eps_basis") == "diluted"
                    and labels.get("firm") and "eps" in row["numbers"] and datetime.fromisoformat(row["available_at"]) <= cutoff):
                candidates.setdefault(labels["firm"], row)
        if len(candidates) >= 2:
            samples = [Decimal(row["numbers"]["eps"]) for row in candidates.values()]
            interval = {"low": str(min(samples)), "high": str(max(samples)), "median": str(median(samples)),
                        "firms": len(samples), "currency": chosen["currency"], "unit": "per_share",
                        "period": chosen["period"], "sources": sorted({row["source"] for row in candidates.values()})}
    actual = None
    try:
        info, metadata = await finance.company(market, code)
        financial = await finance.financials(info, metadata)
        actual = institutional_research.first_release_eps(finance.observations(financial), cutoff)
    except LookupError:
        pass
    return {"as_of": cutoff, "local_timezone": finance.TZ[market], "schedule": chosen, "expected_eps": interval,
            "alternative_dates": sorted({row["event_date"] for row in future if chosen and
                                         row["labels"]["status"] != "estimated" and row.get("period") == chosen.get("period")
                                         and row["event_date"] != chosen["event_date"]}),
            "actual_eps": actual, "surprise": institutional_research.consensus(estimates, [], cutoff, actual)["surprise"]}
