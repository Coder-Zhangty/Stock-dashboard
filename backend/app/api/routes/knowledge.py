from typing import Annotated

from fastapi import APIRouter, HTTPException, Path, Query

from app.schemas.knowledge import CardType, CatalogPage, KnowledgeCard
from app.services import knowledge_store

router = APIRouter(prefix="/api/v1/knowledge", tags=["knowledge"])


@router.get("/cards", response_model=CatalogPage)
async def cards(kind: CardType | None = None, q: str = Query("", max_length=160),
                category: str | None = Query(None, max_length=64), indicator_id: str | None = Query(None, max_length=64),
                pattern_id: str | None = Query(None, max_length=64), trend_context: str | None = Query(None, max_length=64),
                offset: int = Query(0, ge=0, le=100_000), limit: int = Query(24, ge=1, le=60)):
    try:
        return await knowledge_store.list_cards(kind=kind, category=category, q=q, indicator=indicator_id, pattern=pattern_id,
                                                trend=trend_context, offset=offset, limit=limit)
    except knowledge_store.KnowledgeUnavailable as exc:
        raise HTTPException(503, str(exc)) from exc


@router.get("/cards/{card_id}", response_model=KnowledgeCard, response_model_exclude_none=True)
async def card(card_id: Annotated[str, Path(pattern=r"^[a-z0-9_]{1,64}$")]):
    try:
        result = await knowledge_store.get_card(card_id)
    except knowledge_store.KnowledgeUnavailable as exc:
        raise HTTPException(503, str(exc)) from exc
    if result is None:
        raise HTTPException(404, "Knowledge card not found.")
    return result
