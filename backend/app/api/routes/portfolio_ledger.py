"""Account-scoped holdings, confirmed ledger analytics, and transactional import."""
import asyncio
from datetime import date
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response

from app.api.routes.auth import browser_write
from app.api.routes.research_workflow import PRIVATE, User, error, result
from app.schemas.portfolio_ledger import ImportCommit, ImportInput, LedgerCorrection, ManualEntry, PortfolioInput
from app.services import research_center_finance as finance, workspace_quota
from app.services.research_workflow import policy, portfolio_analytics, portfolios


def enabled(response: Response):
    response.headers.update(PRIVATE)
    if not policy.enabled() or "portfolio_ledger" not in finance.features():
        raise error(404, "feature_disabled")


router = APIRouter(prefix="/api/v1/portfolios", tags=["portfolio ledger"], dependencies=[Depends(enabled)])


@router.get("")
async def listing(user: User):
    async with result():
        return {"items": await asyncio.to_thread(portfolios.listing, user.id)}


@router.post("", status_code=201, dependencies=browser_write)
async def create(body: PortfolioInput, user: User):
    async with result():
        return await asyncio.to_thread(portfolios.create, user.id, body)


@router.get("/{portfolio_id}")
@router.get("/{portfolio_id}/ledger")
async def ledger(portfolio_id: UUID, user: User, limit: Annotated[int, Query(ge=1, le=100)] = 50,
                 offset: Annotated[int, Query(ge=0, le=portfolios.MAX_ROWS)] = 0):
    async with result():
        return await asyncio.to_thread(portfolios.view, user.id, portfolio_id, limit=limit, offset=offset)


@router.post("/{portfolio_id}/ledger", dependencies=browser_write)
async def record(portfolio_id: UUID, body: ManualEntry, user: User):
    async with result():
        return await asyncio.to_thread(portfolios.record, user.id, portfolio_id, body)


@router.post("/{portfolio_id}/ledger/{entry_id}/corrections", dependencies=browser_write)
async def correct(portfolio_id: UUID, entry_id: UUID, body: LedgerCorrection, user: User):
    async with result():
        return await asyncio.to_thread(portfolios.correct, user.id, portfolio_id, entry_id, body)


@router.get("/{portfolio_id}/corrections")
async def corrections(portfolio_id: UUID, user: User):
    async with result():
        return {"items": await asyncio.to_thread(portfolios.correction_history, user.id, portfolio_id)}


@router.post("/{portfolio_id}/imports/preview", dependencies=browser_write)
async def preview(portfolio_id: UUID, body: ImportInput, user: User):
    async with result():
        return await asyncio.to_thread(portfolios.preview, user.id, portfolio_id, body.csv_text)


@router.post("/{portfolio_id}/imports/commit", dependencies=browser_write)
async def commit(portfolio_id: UUID, body: ImportCommit, user: User):
    async with result():
        return await asyncio.to_thread(portfolios.commit, user.id, portfolio_id, body)


@router.get("/{portfolio_id}/analytics")
async def analyze(portfolio_id: UUID, user: User, scenario_from: date | None = None, scenario_to: date | None = None):
    async with result():
        if (scenario_from is None) != (scenario_to is None) or scenario_from is not None and (
            scenario_to >= finance.utcnow().date() or not 1 <= (scenario_to-scenario_from).days <= 720
        ):
            raise ValueError("invalid_scenario_window")
        book = await asyncio.to_thread(portfolios.view, user.id, portfolio_id, limit=portfolios.MAX_ROWS)
        lease = await asyncio.to_thread(workspace_quota.acquire_scan, user.id, user.tier)
        try:
            return await portfolio_analytics.calculate(book, scenario_from, scenario_to)
        finally:
            await asyncio.to_thread(workspace_quota.release_scan, lease)
