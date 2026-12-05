import json
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import ValidationError

from app.api.deps import SessionUser, get_current_user
from app.api.routes.drawings import require_workspace_header
from app.schemas.delta_sync import PullResult, Push, PushResult
from app.services import delta_sync

router = APIRouter(prefix="/api/v1/sync", tags=["workspace sync"])
User = Annotated[SessionUser, Depends(get_current_user)]
push_schema = Push.model_json_schema()
# This endpoint reads its own bounded body; inline the two Pydantic definitions in OpenAPI.
operation_schema = push_schema.pop("$defs")["Operation"]
operation_schema["properties"]["changes"]["additionalProperties"] = True
push_schema["properties"]["operations"]["items"] = operation_schema


async def read_batch(request: Request) -> Push:
    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > 2_000_000:
            raise HTTPException(413, "Sync batch exceeds 2 MB.")
        data.extend(chunk)
    try:
        return Push.model_validate(json.loads(data))
    except (ValueError, RecursionError) as exc:
        reason = exc.errors()[0]["msg"] if isinstance(exc, ValidationError) else "Invalid JSON."
        raise HTTPException(422, reason) from exc


@router.post("/push", response_model=PushResult, dependencies=[Depends(require_workspace_header)],
             openapi_extra={"requestBody": {"required": True, "content": {"application/json": {"schema": push_schema}}}})
def push(user: User, batch: Annotated[Push, Depends(read_batch)]):
    return delta_sync.push(user, batch)


@router.get("/pull", response_model=PullResult)
def pull(user: User, after: int = Query(0, ge=0, le=9_007_199_254_740_991),
         since_rev: int | None = Query(None, ge=0, le=9_007_199_254_740_991),
         limit: int = Query(100, ge=1, le=250)):
    return delta_sync.pull(user.id, since_rev if since_rev is not None else after, limit)
