from contextlib import asynccontextmanager
import asyncio
from datetime import date, datetime, timedelta
import re
from typing import Annotated, Literal

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import AwareDatetime, Field

from app.api.deps import SessionUser, get_current_user
from app.api.routes.drawings import require_workspace_header
from app.core.config import settings
from app.schemas.cloud_workspace import Contract
from app.schemas.institutional import Dataset, Scope
from app.schemas.research_center import ResearchMarket
from app.schemas.research_report import ReportRequest
from app.services import institutional_finance, institutional_flows, institutional_research as research, institutional_store as data
from app.services import knowledge_store, market_sentiment, research_center_finance as finance
from app.services import research_center_macro as macro
from app.services.market_gateway import MarketUnavailable

router = APIRouter(prefix="/api/v1/institutional", tags=["institutional research"])
User = Annotated[SessionUser, Depends(get_current_user)]
Market = Literal["CN", "HK", "US", "CRYPTO"]


def require(feature="institutional"):
    if feature not in finance.features():
        raise HTTPException(404, "feature_disabled")


@asynccontextmanager
async def errors():
    try:
        yield
    except knowledge_store.KnowledgeUnavailable as exc:
        raise HTTPException(503, "institutional_storage_unavailable") from exc
    except (httpx.HTTPError, MarketUnavailable, TimeoutError) as exc:
        raise HTTPException(503, "institutional_source_unavailable") from exc
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(404, "institutional_data_not_found") from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


def cutoff(value):
    now = finance.utcnow()
    if value and value > now:
        raise ValueError("as_of_in_future")
    return value or now


@router.get("/instruments/{market}/{code}/review")
async def review(market: ResearchMarket, code: str):
    require()
    async with errors():
        code = finance.code_for(market, code)
        result = await institutional_finance.financial_review(market, code)
        return {**result, "commentary": await research.audit_commentary(market, code, result)}


@router.get("/instruments/{market}/{code}/consensus")
async def consensus(market: ResearchMarket, code: str, as_of: AwareDatetime | None = None):
    require()
    async with errors():
        return await research.consensus_for(market, finance.code_for(market, code), cutoff(as_of))


@router.get("/instruments/{market}/{code}/peers")
async def peers(market: ResearchMarket, code: str):
    require()
    async with errors():
        scope = f"{market}:{finance.code_for(market, code)}"
        classification, rows = await asyncio.to_thread(data.classified_peers, scope, finance.utcnow())
        return {"classification": classification, "items": rows,
                "state": "ready" if rows else "no_data"}


@router.get("/datasets/{dataset}")
async def records(dataset: Dataset, scope: Scope, as_of: AwareDatetime | None = None,
                  limit: Annotated[int, Query(ge=1, le=200)] = 50):
    require()
    if dataset == "social":
        raise HTTPException(404, "dataset_not_public")
    async with errors():
        now = cutoff(as_of)
        if dataset == "lockups":
            rows = await asyncio.to_thread(data.upcoming_unlocks, scope, now, now.date() + timedelta(days=365), limit)
        else:
            rows = await asyncio.to_thread(data.records, dataset, scope, now, limit)
        rows = await asyncio.to_thread(institutional_flows.enrich, dataset, rows, now)
        return {"items": rows, "state": "ready" if rows else "no_data" if settings.knowledge_database_url else "unsupported",
                "scope": scope, "as_of": now}


@router.get("/graph")
async def graph(scope: Scope, depth: Annotated[int, Query(ge=1, le=3)] = 2, as_of: AwareDatetime | None = None):
    require()
    async with errors():
        rows = await asyncio.to_thread(data.graph, scope, depth, cutoff(as_of))
        return {"scope": scope, "edges": rows, "state": "ready" if rows else "no_data"}


@router.get("/edb")
async def edb_catalog():
    require()
    from app.services.institutional_indicators import code_id
    return {"items": [{**macro.descriptor(code), "indicator_id": code_id(code)} for code in macro.REGISTRY]}


@router.get("/edb/{code}")
async def edb(code: str, start: date | None = None, end: date | None = None, as_of: AwareDatetime | None = None):
    require()
    async with errors():
        as_at = cutoff(as_of)
        end = end or as_at.date()
        start = start or end - timedelta(days=3*365)
        if (end-start).days not in range(366 * 16):
            raise ValueError("invalid_date_range")
        if code not in macro.REGISTRY:
            raise HTTPException(404, "series_not_found")
        rows = await asyncio.to_thread(data.vintage, code, as_at)
        if not rows and code in macro.SERIES:
            rows = [row for row in await macro.fred_vintages(code) if row["available_at"] <= as_at]
        if rows:
            latest = {row["obs_date"]: row for row in rows if start <= row["obs_date"] <= end}
            points = [{"period_start": day, "value": str(row["value"]), "available_at": row["available_at"],
                       "revision": row["revision"], "source": row["source"],
                       **{key: str(row[key]) for key in ("yoy_pct", "mom_pct") if row.get(key) is not None}}
                      for day, row in sorted(latest.items())]
            return {"series": {**macro.descriptor(code), "vintage": "point_in_time"}, "points": points,
                    "coverage": {"state": "ready" if points else "no_data", "source": rows[-1]["source"]}}
        return await macro.macro(code, start, end, as_at.date() if as_of is not None else None)


@router.get("/table")
async def table(symbols: str = Query(max_length=120), fields: str = Query(max_length=110),
                start: date = Query(), end: date = Query()):
    require()
    if not 1900 <= start.year <= end.year <= 2099 or not 0 <= (end - start).days <= 10 * 366:
        raise HTTPException(422, "invalid_date_range")
    async with errors():
        async with asyncio.timeout(25):
            return await institutional_finance.table(symbols.upper().split(","), fields.lower().split(","), start, end)


@router.get("/sentiment/{market}")
async def sentiment(market: Market, code: str | None = Query(None, max_length=24), as_of: AwareDatetime | None = None):
    require("sentiment")
    async with errors():
        if code and market != "CRYPTO":
            code = finance.code_for(market, code)
        elif code and not re.fullmatch(r"[A-Z0-9]{2,12}-[A-Z0-9]{2,8}", code):
            raise ValueError("invalid_symbol")
        return await market_sentiment.dashboard(market, f"{market}:{code}" if code else market, cutoff(as_of))


@router.get("/sentiment/positioning/{scope}")
async def positioning(scope: Scope):
    require("sentiment")
    async with errors():
        now = finance.utcnow()
        rows = await asyncio.to_thread(data.records, "positioning", scope, now, 3000)
        value = await asyncio.to_thread(market_sentiment.positioning, rows, now)
        return value


class ReportQuery(Contract):
    scope: Scope
    question: str = Field(min_length=2, max_length=1200)
    days: int = Field(default=30, ge=1, le=365)
    model: str | None = Field(default=None, max_length=180)


@router.post("/reports/query", dependencies=[Depends(require_workspace_header)])
async def report(body: ReportQuery, user: User, response: Response):
    require()
    response.headers["Cache-Control"] = "private, no-store"
    async with errors():
        return await research.query_reports(user, body.scope, body.question, body.days, body.model)


@router.post("/graph/transmission", dependencies=[Depends(require_workspace_header)])
async def transmission(body: ReportQuery, user: User, response: Response):
    require()
    response.headers["Cache-Control"] = "private, no-store"
    async with errors():
        return await research.transmission(user, body.scope, body.question, body.model)


@router.post("/committee", dependencies=[Depends(require_workspace_header)])
async def committee(body: ReportRequest, user: User, response: Response):
    require()
    response.headers["Cache-Control"] = "private, no-store"
    async with errors():
        return await research.committee(user, body)
