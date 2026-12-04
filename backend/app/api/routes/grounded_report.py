from typing import Annotated

import httpx
from fastapi import APIRouter, Depends, HTTPException, Response

from app.api.deps import SessionUser, get_current_user
from app.api.routes.drawings import require_workspace_header
from app.schemas.research_report import DeterministicFactSheet, FactRequest, ReportRequest, ResearchReport
from app.services import grounded_report, research_facts
from app.services.market_gateway import MarketUnavailable
from app.services.research_center_store import ExpiredSnapshot

router = APIRouter(prefix="/api/v1/research", tags=["data-grounded research"], dependencies=[Depends(require_workspace_header)])
User = Annotated[SessionUser, Depends(get_current_user)]


async def result(task, response):
    response.headers["Cache-Control"] = "no-store"
    try:
        return await task
    except MarketUnavailable as exc:
        raise HTTPException(503, str(exc)) from exc
    except httpx.HTTPError as exc:
        raise HTTPException(502, "The market data provider is unavailable.") from exc
    except TimeoutError as exc:
        raise HTTPException(504, "Research facts did not complete before the deadline.") from exc
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc
    except ExpiredSnapshot as exc:
        raise HTTPException(409, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.post("/fact-sheet", response_model=DeterministicFactSheet)
async def fact_sheet(request: FactRequest, user: User, response: Response):
    return await result(research_facts.extract(user, request), response)


@router.post("/report", response_model=ResearchReport)
async def report(request: ReportRequest, user: User, response: Response):
    return await result(grounded_report.generate(user, request), response)
