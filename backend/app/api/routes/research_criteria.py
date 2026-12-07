"""Private decision checkpoints, their source context, and inbox receipts."""
import asyncio
from typing import Annotated
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Query, Response
from pydantic import Field

from app.api.routes.auth import browser_write
from app.api.routes.research_center import result as center_result
from app.api.routes.research_workflow import User, PRIVATE, error, result
from app.schemas.research_workflow import CriterionInput, CriterionReview, CriterionUpdate
from app.schemas.cloud_workspace import Contract
from app.services import research_center as center, research_center_finance as finance
from app.services.research_workflow import criteria, industry, policy


def enabled(response: Response):
    response.headers.update(PRIVATE)
    if not policy.enabled() or "research_criteria" not in finance.features():
        raise error(404, "feature_disabled")


router = APIRouter(prefix="/api/v1/research-center", tags=["research criteria"], dependencies=[Depends(enabled)])
notes_router = APIRouter(prefix="/api/v1/research-center/industry-workflow", tags=["research notes"])


class Note(Contract):
    headline: str = Field(min_length=1, max_length=120)
    note: str = Field(min_length=1, max_length=8000)


def private_notes(response: Response):
    response.headers.update(PRIVATE)
    if not policy.enabled() or "industry_workflow" not in finance.features():
        raise error(404, "feature_disabled")


@notes_router.get("/{topic}/notes", dependencies=[Depends(private_notes)])
async def read_notes(topic: str, user: User, note_id: UUID | None = None):
    async with result():
        return {"items": await asyncio.to_thread(industry.notes, user.id, topic, note_id)}


@notes_router.post("/{topic}/notes", status_code=201, dependencies=[Depends(private_notes), *browser_write])
async def save_note(topic: str, user: User, body: Note):
    async with result():
        return await asyncio.to_thread(industry.save, user.id, topic, body.headline, body.note)


@router.get("/criteria")
async def read_criteria(user: User):
    async with result():
        return {"items": await asyncio.to_thread(criteria.listing, user.id)}


@router.post("/criteria", status_code=201, dependencies=browser_write)
async def create(body: CriterionInput, user: User):
    async with result():
        return await asyncio.to_thread(criteria.create, user.id, body)


@router.get("/criteria/{criterion_id}")
async def read_criterion(criterion_id: UUID, user: User):
    async with result():
        return (await asyncio.to_thread(criteria.listing, user.id, criterion_id))[0]


@router.patch("/criteria/{criterion_id}", dependencies=browser_write)
async def reschedule(criterion_id: UUID, body: CriterionUpdate, user: User):
    async with result():
        return await asyncio.to_thread(criteria.mutate, user.id, criterion_id, body, review=False)


@router.post("/criteria/{criterion_id}/reviews", dependencies=browser_write)
async def review(criterion_id: UUID, body: CriterionReview, user: User):
    async with result():
        return await asyncio.to_thread(criteria.mutate, user.id, criterion_id, body, review=True)


@router.get("/criteria/{criterion_id}/reviews")
async def history(criterion_id: UUID, user: User):
    async with result():
        return {"items": await asyncio.to_thread(criteria.history, user.id, criterion_id)}


@router.get("/criteria/{criterion_id}/facts")
async def facts(criterion_id: UUID, user: User):
    async with result(), center_result():
        row = (await asyncio.to_thread(criteria.listing, user.id, criterion_id))[0]
        zone = ZoneInfo(finance.TZ[row["market"]])
        since = row["created_at"].astimezone(zone).date()
        output = await center.announcements(row["market"], row["code"], None, since, finance.utcnow().astimezone(zone).date(), 30, None)
        return {**output, "since": since, "coverage_limit": "latest_source_records_only"}


@router.get("/inbox")
async def read_inbox(user: User):
    async with result():
        return {"items": await asyncio.to_thread(criteria.inbox, user.id)}


@router.post("/inbox/{criterion_id}/read", dependencies=browser_write)
async def mark_read(criterion_id: UUID, revision: Annotated[int, Query(ge=1)], user: User):
    async with result():
        return await asyncio.to_thread(criteria.mark_read, user.id, criterion_id, revision)
