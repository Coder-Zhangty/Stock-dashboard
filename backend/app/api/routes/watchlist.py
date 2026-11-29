from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import ValidationError

from app.api.deps import SessionUser, get_current_user, get_optional_user
from app.api.routes.drawings import require_workspace_header
from app.schemas.cloud_workspace import Slug, WatchSymbol
from app.services import cloud_workspace, watchlist_service

router = APIRouter(prefix="/api/watchlist", tags=["watchlist"])


class WatchlistAddBody(WatchSymbol):
    group: Slug | None = None


@router.get("")
async def get_watchlist(legacy: bool = False, user: SessionUser | None = Depends(get_optional_user)):
    if legacy and (not user or user.role != "admin"):
        raise HTTPException(403, "Admin access required.")
    if legacy:
        return await watchlist_service.get_watchlist()
    if user:
        return cloud_workspace.flatten_watchlist(user.id)
    return []


@router.post("", dependencies=[Depends(require_workspace_header)])
def add_to_watchlist(body: WatchlistAddBody, user: SessionUser = Depends(get_current_user)):
    try:
        cloud_workspace.update_watchlist(user, body.group, item=WatchSymbol.model_validate(body.model_dump(exclude={"group"})))
    except ValidationError as exc:
        raise HTTPException(422, "Watchlist allows 260 symbols per group and 600 in total.") from exc
    return {"ok": True, "code": body.code, "name": body.name}


@router.delete("/{code}", dependencies=[Depends(require_workspace_header)])
def remove_from_watchlist(code: str, market: str | None = None, group: Slug | None = None, user: SessionUser = Depends(get_current_user)):
    cloud_workspace.update_watchlist(user, group, code=code, market=market)
    return {"ok": True, "code": code}
