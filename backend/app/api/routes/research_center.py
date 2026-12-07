from contextlib import aclosing, asynccontextmanager
import asyncio
from datetime import date, timedelta
import json
import re
from typing import Annotated, Literal
from uuid import UUID, uuid4
from zoneinfo import ZoneInfoNotFoundError

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import StreamingResponse
from starlette.background import BackgroundTask

from app.api.deps import SessionUser, get_optional_user
from app.api.routes.drawings import require_workspace_header
from app.schemas.research_center import CompareRequest, FilingKind, FinancialPeriod, ResearchMarket, ScreenRequest, Statement
from app.services import cloud_workspace, knowledge_store, research_center as center, research_center_calendar as calendar
from app.services import research_center_finance as finance, research_center_macro as macro, research_center_screen as screen, research_center_store as store
from app.services.workspace_quota import acquire_scan, release_scan
from app.services.research_workflow import backtest, daily, delivery, document_vectors, documents, earnings, industry, portfolios
from app.services.research_workflow import events as event_study
from app.services.research_workflow import policy as workflow_policy, store as workflow_store

router = APIRouter(prefix="/api/v1/research-center", tags=["research center"])
OptionalUser = Annotated[SessionUser | None, Depends(get_optional_user)]
Key = Annotated[str | None, Query(pattern=r"^[a-f0-9]{32}$")]
Cursor = Annotated[str | None, Query(max_length=48)]
LIMIT = Annotated[int, Query(ge=1, le=100)]


def require(feature):
    if feature not in finance.features():
        raise HTTPException(404, "feature_disabled")


@asynccontextmanager
async def result():
    try:
        yield
    except store.ExpiredSnapshot as exc:
        raise HTTPException(409, str(exc), headers={"Cache-Control": "no-store"}) from exc
    except store.NoDataset as exc:
        raise HTTPException(404, "instrument_not_found") from exc
    except LookupError as exc:
        raise HTTPException(404, "research_record_not_found", headers={"Cache-Control": "private, no-store"}) from exc
    except (ValueError, ZoneInfoNotFoundError) as exc:
        raise HTTPException(422, str(exc)) from exc
    except (httpx.HTTPError, TimeoutError, knowledge_store.KnowledgeUnavailable, workflow_store.Unavailable) as exc:
        raise HTTPException(503, "research_source_unavailable") from exc


def anonymous_owner(request, user):
    if user:
        return user.id
    address = request.client.host if request.client else "unknown"
    return f"guest:{address}"


def screen_identity(request, user):
    if user:
        return (f"{user.id}:{center.source_scope()}", None)
    cookie = request.cookies.get("td-research-guest", "")
    new_cookie = None
    if not re.fullmatch(r"[a-f0-9]{32}", cookie):
        cookie = new_cookie = uuid4().hex
    return (f"guest:{cookie}:{center.source_scope()}", new_cookie)


def set_screen_cookie(response, request, key):
    if key:
        response.set_cookie("td-research-guest", key, max_age=900, httponly=True,
                            secure=request.url.scheme == "https", samesite="lax", path="/api/v1/research-center")


@router.get("/capabilities")
def capabilities(response: Response):
    response.headers["Cache-Control"] = "no-store"
    configured = workflow_policy.enabled()
    markets = workflow_policy.markets() if configured else []
    ready = bool(markets and workflow_store.ready())
    return {"features": {key: key in finance.features() for key in ("f10", "calendar", "screen", "macro", "institutional", "sentiment")}
                        | {"portfolio": ready and "portfolio_ledger" in finance.features(),
                           "research_library": ready and "research_library" in finance.features(), "daily_review": daily.enabled()},
             "industry_workflow": "industry_workflow" in finance.features(),
             "earnings_preview": "earnings_preview" in finance.features(),
              "workflow": {"api_version": 1, "enabled": ready, "markets": markets if ready else [],
                          "archive": ready,
                           "backtest_model": ready and {"research_backtest", "research_backtest_model"} <= finance.features(),
                          "model_analysis": ready and "workflow_model" in finance.features() and bool(workflow_policy.model_sources()),
                          "debate": ready and {"workflow_model", "workflow_debate"} <= finance.features() and bool(workflow_policy.model_sources()),
                          "share_cards": ready and "workflow_export" in finance.features() and bool(workflow_policy.export_sources()),
                          "document_model": ready and {"research_library", "research_document_model"} <= finance.features(),
                          "document_ocr": ready and "research_library" in finance.features() and documents.ocr_enabled(),
                          "document_embeddings": ready and "research_library" in finance.features() and bool(document_vectors.model()),
                          "criteria": ready and "research_criteria" in finance.features(),
                          "criteria_push": ready and "research_criteria" in finance.features() and delivery.enabled(),
                         "backtest_markets": [market for market in markets if backtest.permitted(market)]
                         if ready and "research_backtest" in finance.features() else [],
                          "event_study_markets": [market for market in markets if event_study.permitted(market)]
                          if ready and "event_studies" in finance.features() else [],
                          "unlock_study": ready and "CN" in markets and event_study.unlock_enabled(),
                         "reason": None if ready else "not_configured" if not markets else "research_storage_unavailable"},
            "screen_explain": "screen_explain" in finance.features(),
            "markets": {region: {"financials": key in finance.sources() and region != "HK", "filings": key in finance.sources(),
                                 "availability": "source_enabled" if key in finance.sources() else "not_verified"}
                        for region, key in (("CN", "eastmoney"), ("US", "sec"), ("HK", "hkex"))},
            "report_markets": [market for market, source in (("CN", "eastmoney"), ("US", "sec")) if source in center.model_sources()]}


@router.get("/instruments/{market}/{code}/summary")
async def summary(market: ResearchMarket, code: str, response: Response):
    require("f10")
    response.headers["Cache-Control"] = "public, max-age=30"
    async with result():
        return await center.summary(market, code)


@router.get("/instruments/{market}/{code}/earnings-preview")
async def earnings_preview(market: ResearchMarket, code: str, response: Response):
    require("f10")
    require("earnings_preview")
    response.headers["Cache-Control"] = "no-store"
    async with result():
        return await earnings.preview(market, finance.code_for(market, code), finance.utcnow())


@router.get("/reviews/daily")
async def daily_review(response: Response, market: Literal["CN"] = "CN", session_date: date | None = None):
    if not daily.enabled():
        raise HTTPException(404, "feature_disabled")
    response.headers["Cache-Control"] = "no-store"
    async with result():
        day = session_date or daily.active_day(finance.utcnow())
        if not 0 <= (finance.utcnow().astimezone(daily.ZONE).date()-day).days <= 730:
            raise ValueError("invalid_review_day")
        return await daily.collect(day)


@router.get("/industry-workflow")
async def industry_topics():
    require("industry_workflow")
    return {"items": industry.catalog()}


@router.get("/industry-workflow/{topic}")
async def industry_context(topic: str, response: Response):
    require("industry_workflow")
    if topic not in industry.TOPICS:
        raise HTTPException(404, "industry_topic_not_found")
    response.headers["Cache-Control"] = "no-store"
    async with result():
        return await asyncio.to_thread(industry.context, topic)


@router.get("/instruments/{market}/{code}/financials")
async def financials(market: ResearchMarket, code: str, statement: Statement = "income", period: FinancialPeriod = "quarter",
                     limit: Annotated[int | None, Query(ge=1, le=20)] = None, snapshot_id: Key = None):
    require("f10")
    async with result():
        return await center.statements(market, code, statement, period, limit or {"quarter": 8, "ttm": 8, "semiannual": 6, "annual": 5}[period],
                                       snapshot_id)


@router.get("/instruments/{market}/{code}/valuation")
async def valuation(market: ResearchMarket, code: str, range: Literal["1y", "3y", "5y"] = "3y", snapshot_id: Key = None):
    require("f10")
    async with result():
        return await center.valuations(market, code, int(range[0]), snapshot_id)


@router.get("/instruments/{market}/{code}/filings")
async def filings(market: ResearchMarket, code: str, kind: FilingKind | None = None, start: Annotated[date | None, Query(alias="from")] = None,
                  end: Annotated[date | None, Query(alias="to")] = None, limit: LIMIT = 25, cursor: Cursor = None,
                  category: Literal["periodic", "earnings", "payout", "ownership", "other"] | None = None):
    require("f10")
    if start and end and start > end:
        raise HTTPException(422, "invalid_date_range")
    async with result():
        return await center.announcements(market, code, kind, start, end, limit, cursor, category=category)


@router.post("/compare", dependencies=[Depends(require_workspace_header)])
async def compare(body: CompareRequest, request: Request, response: Response, user: OptionalUser):
    require("f10")
    response.headers["Cache-Control"] = "private, no-store"
    lease = await asyncio.to_thread(acquire_scan, anonymous_owner(request, user), user.tier if user else "FREE")
    try:
        async with result():
            return await center.compare(body)
    finally:
        await asyncio.to_thread(release_scan, lease)


@router.get("/events")
async def events(
    response: Response, user: OptionalUser, timezone: Annotated[str, Query(max_length=80)] = "Asia/Shanghai",
    start: Annotated[date | None, Query(alias="from")] = None, end: Annotated[date | None, Query(alias="to")] = None,
    regions: Annotated[str, Query(max_length=20)] = "CN,HK,US", kinds: Annotated[str, Query(max_length=80)] = "earnings,dividend,macro,ipo",
    status: Literal["tentative", "confirmed", "rescheduled", "cancelled", "released"] | None = None,
    watchlist_only: bool = False, portfolio_id: UUID | None = None, limit: LIMIT = 50, cursor: Cursor = None,
):
    require("calendar")
    private = watchlist_only or portfolio_id is not None
    if private and not user:
        raise HTTPException(401, "Authentication required.", headers={"Cache-Control": "private, no-store"})
    if portfolio_id and (not workflow_policy.enabled() or "portfolio_ledger" not in finance.features()):
        raise HTTPException(404, "feature_disabled")
    response.headers["Cache-Control"] = "private, no-store" if private else "public, max-age=60"
    async with result():
        default_start, default_end = calendar.default_range(timezone)
        if start and not 1900 <= start.year <= 2099 or end and not 1900 <= end.year <= 2099:
            raise ValueError("invalid_calendar_query")
        end = end or (start + timedelta(days=6) if start else default_end)
        start = start or default_start
        market_set, kind_set = set(regions.split(",")), set(kinds.split(","))
        if end < start or (end - start).days > 92 or market_set - {"CN", "HK", "US"} or kind_set - {"earnings", "dividend", "macro", "ipo"}:
            raise ValueError("invalid_calendar_query")
        scope_parts = [start.isoformat(), end.isoformat(), timezone, regions, kinds, status,
                       user.id if private else None, center.source_scope()]
        if portfolio_id:
            scope_parts.append(str(portfolio_id))
        scope = json.dumps(scope_parts)
        if cursor:
            key, offset = center.cursor_parts(cursor)
            payload = await asyncio.to_thread(store.snapshot, key, "calendar.page", scope)
        else:
            watched = await asyncio.to_thread(cloud_workspace.flatten_watchlist, user.id) if watchlist_only else []
            watched = [(row.market, row.code) if not isinstance(row, dict) else (row["market"], row["code"]) for row in watched]
            if portfolio_id:
                book = await asyncio.to_thread(portfolios.view, user.id, portfolio_id, limit=0)
                watched.extend((row["market"], row["code"]) for row in book["positions"])
                watched = list(dict.fromkeys(watched))
            if not private:
                from app.core.config import settings
                watched = [tuple(item.split(":", 1)) for item in settings.research_center_refresh_symbols.split(",") if ":" in item]
            rows, coverage = await calendar.calendar(start, end, timezone, market_set, kind_set, watched, private)
            if status:
                rows = [row for row in rows if row["status"] == status]
            payload = {"rows": rows, "coverage": center.packed(coverage)}
            key = await asyncio.to_thread(store.save_snapshot, "calendar.page", scope, payload) if len(rows) > limit else ""
            offset = 0
        return {**center.page_slice(payload["rows"], key, offset, limit), "coverage": payload["coverage"]}


@router.post("/screen", dependencies=[Depends(require_workspace_header)])
async def run_screen(body: ScreenRequest, request: Request, response: Response, user: OptionalUser):
    require("screen")
    if body.explain:
        require("screen_explain")
    private_pools = {"watchlist", "holdings"} & set(body.universes)
    if private_pools and not user:
        raise HTTPException(401, "Authentication required.")
    if (private_pools and not body.explain) or ("holdings" in body.universes) != (body.portfolio_id is not None):
        raise HTTPException(422, "invalid_owner_universe")
    if body.portfolio_id and (not workflow_policy.enabled() or "portfolio_ledger" not in finance.features()):
        raise HTTPException(404, "feature_disabled")
    scope, key = screen_identity(request, user)
    lease = await asyncio.to_thread(acquire_scan, anonymous_owner(request, user), user.tier if user else "FREE")
    if body.explain or not body.technical_factors:
        try:
            response.headers["Cache-Control"] = "private, no-store"
            set_screen_cookie(response, request, key)
            async with result():
                if body.explain:
                    return await screen.explain(body, scope, user.id if user else None)
                async with aclosing(screen.search(body, scope, user.id if user else None)) as stream:
                    return await anext(stream)
        finally:
            await asyncio.to_thread(release_scan, lease)

    async def updates():
        try:
            async with asyncio.timeout(90), aclosing(screen.search(body, scope, user.id if user else None)) as stream:
                async for item in stream:
                    yield json.dumps(item, ensure_ascii=False) + "\n"
        except (ValueError, LookupError, PermissionError, httpx.HTTPError, TimeoutError) as exc:
            yield json.dumps({"status": "error", "reason": type(exc).__name__}) + "\n"

    stream = StreamingResponse(updates(), media_type="application/x-ndjson", headers={
        "Cache-Control": "private, no-store", "X-Accel-Buffering": "no",
    }, background=BackgroundTask(release_scan, lease))
    set_screen_cookie(stream, request, key)
    return stream


@router.get("/screen/{snapshot_id}")
async def screen_page(snapshot_id: str, request: Request, response: Response, user: OptionalUser, cursor: Cursor = None):
    require("screen")
    response.headers["Cache-Control"] = "private, no-store"
    async with result():
        return await screen.page(snapshot_id, screen_identity(request, user)[0], cursor)


@router.get("/macro/series")
async def series(region: ResearchMarket | None = None, frequency: Literal["daily", "weekly", "monthly", "quarterly"] | None = None,
                 theme: Literal["inflation", "rates", "fx", "activity", "industry", "commodity"] | None = None):
    require("macro")
    records = [macro.descriptor(key) for key in macro.REGISTRY if key not in macro.AUTHORIZED]
    return {"items": [row for row in records if (not region or row["region"] == region) and
                      (not frequency or row["frequency"] == frequency) and (not theme or row["theme"] == theme)],
            "coverage": store.missing("FRED / EastMoney", "partial", "us_pmi_not_verified").coverage}


@router.get("/macro/series/{series_id}/observations")
async def observations(series_id: str, start: Annotated[date | None, Query(alias="from")] = None,
                       end: Annotated[date | None, Query(alias="to")] = None, as_of: date | None = None):
    require("macro")
    if series_id not in macro.REGISTRY or series_id in macro.AUTHORIZED:
        raise HTTPException(404, "series_not_found")
    end = end or finance.utcnow().date()
    if not 1900 <= end.year <= 2099:
        raise HTTPException(422, "invalid_date_range")
    start = start or end - timedelta(days=3 * 365)
    if end < start or (end - start).days > 10 * 366:
        raise HTTPException(422, "invalid_date_range")
    async with result():
        return await macro.macro(series_id, start, end, as_of)


@router.get("/industries")
async def industries():
    if not finance.features() & {"macro", "screen", "f10"}:
        raise HTTPException(404, "feature_disabled")
    cached = await asyncio.to_thread(store.fundamentals, center.source_scope(), finance.utcnow().timestamp())
    groups = {}
    for row in cached.values():
        item = row["instrument"]
        if key := item.get("industry_id"):
            group = groups.setdefault(key, {"id": key, "name": item["industry"], "system": item["industry_system"], "symbols": []})
            group["symbols"].append({"market": item["market"], "code": item["code"], "name": item["name"]})
    return {"items": sorted(groups.values(), key=lambda row: row["id"]),
            "coverage": store.missing("SIC / EastMoney", "partial", "industry_constituents_incomplete").coverage}


@router.get("/industries/{industry_id}/constituents")
async def constituents(industry_id: str, limit: LIMIT = 100):
    directory = await industries()
    row = next((item for item in directory["items"] if item["id"] == industry_id), None)
    if row is None:
        raise HTTPException(404, "industry_not_found")
    return {"industry": industry_id, "system": row["system"], "items": row["symbols"][:limit],
            "total": len(row["symbols"]), "coverage": directory["coverage"]}
