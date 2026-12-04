"""Cross-market selection over fixed snapshots and the existing causal scan runner."""
import asyncio
from datetime import timedelta
from decimal import Decimal
from operator import ge, gt, le, lt

from fastapi.encoders import jsonable_encoder

from app.core.config import settings
from app.core.database import get_db
from app.schemas.research import ScanRequest
import httpx

from app.services import market_gateway, research_center as center, research_center_finance as finance
from app.services import research_center_store as store, research_scan, research_store
from app.services.indicator_clock import confirmed_bars

OPS = {"gt": gt, "gte": ge, "lt": lt, "lte": le}


def catalog(market):
    with get_db() as conn:
        return [(market, row["code"], row["name"]) for row in conn.execute(
            f"SELECT code,name FROM {finance.TABLES[market]} ORDER BY code")]


async def universe(request):
    members = {}
    details = []
    for pool in dict.fromkeys(request.universes):
        if pool == "custom":
            rows = [(item.market, finance.code_for(item.market, item.code), item.code) for item in request.symbols]
        elif pool in {"cn_all", "hk_listed"}:
            rows = await asyncio.to_thread(catalog, "CN" if pool == "cn_all" else "HK")
        else:
            rows = await research_scan.universe(ScanRequest.model_construct(pool=pool))
        details.append({"id": pool, "count": len(rows), "source": {"sp500": "S&P 500 component table",
                        "nasdaq100": "Nasdaq-100 component table", "custom": "Selected symbols"}.get(pool, "Trade Dashboard stock directory")})
        members.update({(market, code): name for market, code, name in rows})
    if not members:
        raise ValueError("empty_universe")
    return members, details


def fundamentals_for(members, cached, request, as_of):
    candidates = {}
    unavailable, excluded = 0, 0
    issues = {}
    for key, name in members.items():
        dataset = cached.get(key, {})
        identity, metrics = dataset.get("instrument", {}), dataset.get("metrics", {})
        if request.industry_ids and not identity.get("industry_id"):
            issues["industry"] = issues.get("industry", 0) + 1
            unavailable += 1
            continue
        if request.industry_ids and identity["industry_id"] not in request.industry_ids:
            excluded += 1
            continue
        missing = [flt.metric_id for flt in request.fundamental_filters if metrics.get(flt.metric_id, {}).get("value") is None]
        if missing:
            unavailable += 1
            for metric in set(missing):
                issues[metric] = issues.get(metric, 0) + 1
            continue
        if not all(OPS[flt.operator](Decimal(metrics[flt.metric_id]["value"]), flt.value) for flt in request.fundamental_filters):
            excluded += 1
            continue
        market, code = key
        candidates[key] = {"market": market, "code": code, "name": identity.get("name", name), "industry": identity.get("industry"),
                           "currency": identity.get("currency", finance.CURRENCIES[market]), "metrics": metrics,
                           "confirmed_at": None, "values": []}
    return candidates, unavailable, excluded, issues


def ordered(rows, request):
    if request.sort == "symbol":
        return sorted(rows, key=lambda row: (row["market"], row["code"]), reverse=request.descending)
    with_value, missing = [], []
    for row in sorted(rows, key=lambda row: (row["market"], row["code"])):
        value = row["metrics"].get(request.sort, {}).get("value")
        if value is not None:
            with_value.append((Decimal(value), row))
        else:
            missing.append(row)
    return [row for _, row in sorted(with_value, key=lambda item: item[0], reverse=request.descending)] + missing


async def setup(request):
    as_of = finance.utcnow()
    members, pools = await universe(request)
    cached = await asyncio.to_thread(store.fundamentals, center.source_scope(), as_of.timestamp())
    candidates, unavailable, excluded, issues = await asyncio.to_thread(fundamentals_for, members, cached, request, as_of)
    return as_of, candidates, {
        "as_of": as_of.isoformat(), "pools": pools, "universe_total": len(members), "matched": 0,
        "unavailable": unavailable, "excluded_by_filter": excluded, "missing_metrics": issues,
    }


async def search(request, owner, user_id):
    as_of, candidates, stats = await setup(request)
    rows = list(candidates.values())
    if request.technical_factors and candidates:
        command = ScanRequest(timeframe=request.timeframe, factors=request.technical_factors, refresh_missing=False)
        rows = []
        technical_unavailable = 0
        async for progress in research_scan.scan(command, user_id, members=[
            (*key, data["name"]) for key, data in candidates.items()
        ], as_of=finance.millis(as_of)):
            for match in progress.matches:
                rows.append({**candidates[match.market, match.symbol], "confirmed_at": match.confirmed_at, "values": match.values})
            technical_unavailable = progress.unavailable
            if progress.status != "done":
                yield {"status": "running", **stats, "processed": progress.processed, "candidates": len(candidates)}
        stats["unavailable"] += technical_unavailable
        stats["excluded_by_filter"] += len(candidates) - len(rows) - technical_unavailable
    stats["matched"] = len(rows)
    rows = await asyncio.to_thread(ordered, rows, request)
    key = await asyncio.to_thread(store.save_snapshot, "screen", owner, {"rows": rows, "stats": stats})
    yield {"status": "done", "snapshot_id": key, **stats, **center.page_slice(rows, key, 0, 50)}


async def page(key, owner, cursor):
    if cursor:
        cursor_id, offset = center.cursor_parts(cursor)
        if cursor_id != key:
            raise ValueError("invalid_cursor")
    else:
        offset = 0
    payload = await asyncio.to_thread(store.snapshot, key, "screen", owner)
    return {"snapshot_id": key, **payload["stats"], **center.page_slice(payload["rows"], key, offset, 50)}


async def refresh_symbols():
    from app.services import research_center_calendar as calendar
    from app.services.institutional_finance import financial_review
    if "calendar" in finance.features():
        await calendar.release_batches({"US", "CN", "HK"})
    if not finance.features() & {"f10", "screen", "macro", "calendar", "institutional"}:
        return
    for token in settings.research_center_refresh_symbols.split(","):
        market, separator, code = token.strip().partition(":")
        if not separator or market not in finance.CURRENCIES:
            continue
        try:
            active = finance.features()
            if active & {"f10", "screen", "macro"}:
                await center.summary(market, code)
            if "institutional" in active:
                await financial_review(market, code)
            if "calendar" in finance.features():
                company, metadata = await finance.company(market, code)
                await finance.filings(company, metadata)
            if "screen" in active and finance.sources() & {"yahoo", "tencent", "eastmoney"}:
                async with asyncio.timeout(8):
                    candles = await market_gateway.load_series(code, market, "1D", 500)
                    stamp = finance.millis(finance.utcnow())
                    rows = confirmed_bars(candles, (market,), stamp)
                    if candles.source in finance.sources() and rows:
                        history = candles.model_copy(update={"bars": [bar for bar, _ in rows]})
                        await asyncio.to_thread(research_store.put, [history], stamp)
        except (ValueError, RuntimeError, LookupError, OSError, httpx.HTTPError, TimeoutError):
            continue


async def refresh_financial_audits():
    from app.services import institutional_research as research
    from app.services.institutional_finance import audit

    if not research.automatic_audit_enabled():
        return
    for token in settings.research_center_refresh_symbols.split(","):
        market, _, code = token.strip().partition(":")
        if market not in {"CN", "US"}:
            continue
        try:
            code = finance.code_for(market, code)
            info, metadata = await finance.company(market, code)
            financial = await finance.financials(info, metadata)
            if financial.coverage.state != "ready":
                continue
            flags = await asyncio.to_thread(audit, finance.observations(financial), finance.utcnow())
            await research.audit_commentary(market, code, {"flags": jsonable_encoder(flags)}, refresh=True)
        except (ValueError, RuntimeError, LookupError, OSError, httpx.HTTPError, TimeoutError):
            continue
