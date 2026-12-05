import asyncio
from contextlib import suppress
import json
from typing import Annotated, Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Path, Query, WebSocket, WebSocketDisconnect

from app.api.deps import SessionUser, access_user, authenticate_socket, get_current_user
from app.api.routes.drawings import require_workspace_header
from app.core.config import settings
from app.core.database import get_db
from app.schemas.cloud_workspace import (
    HistoryEntry, LayoutWrite, ObjectVersion, RestoreRevision, TierUpdate, UserWorkspaceSnapshot, VersionedAssets, WorkspaceState,
)
from app.services import cloud_workspace as cloud
from app.services import alert_routing, sync_journal

router = APIRouter(prefix="/api/cloud-workspace", tags=["cloud workspace"])
User = Annotated[SessionUser, Depends(get_current_user)]
Key = Annotated[str, Path(pattern=r"^[A-Za-z0-9-]{1,72}$")]
WRITE = [Depends(require_workspace_header)]
Kind = Literal["drawings", "scripts"]


@router.get("", response_model=WorkspaceState)
def state(user: User):
    return cloud.state(user)


@router.get("/layouts/{key}", response_model=UserWorkspaceSnapshot)
def layout(key: Key, user: User):
    return cloud.get_layout(user, key)


@router.put("/layouts/{key}", response_model=UserWorkspaceSnapshot, dependencies=WRITE)
def write_layout(key: Key, request: LayoutWrite, user: User):
    return cloud.put_layout(user, key, request)


@router.delete("/layouts/{key}", status_code=204, dependencies=WRITE)
def delete_layout(key: Key, user: User, version: int = Query(ge=1)):
    cloud.delete_layout(user, key, version)


@router.get("/layouts/{key}/history", response_model=list[HistoryEntry])
def layout_history(key: Key, user: User):
    return cloud.history(user, key)


@router.post("/layouts/{key}/restore", response_model=UserWorkspaceSnapshot, dependencies=WRITE)
def restore_layout(key: Key, request: RestoreRevision, user: User):
    return cloud.restore(user, key, request)


@router.put("/assets", response_model=VersionedAssets, dependencies=WRITE)
def update_assets(request: VersionedAssets, user: User):
    return cloud.put_assets(user, request)


@router.get("/assets/history", response_model=list[HistoryEntry])
def assets_history(user: User):
    return cloud.history(user, cloud.ASSETS)


@router.post("/assets/restore", response_model=VersionedAssets, dependencies=WRITE)
def restore_assets(request: RestoreRevision, user: User):
    return cloud.restore(user, cloud.ASSETS, request)


@router.get("/objects/{kind}/history", response_model=list[ObjectVersion])
def object_history(kind: Kind, user: User):
    return cloud.object_history(user.id, kind)


@router.post("/objects/{kind}/restore", status_code=204, dependencies=WRITE)
def restore_object(kind: Kind, request: RestoreRevision, user: User, resource: str = Query(min_length=1, max_length=280)):
    cloud.restore_object(user.id, kind, resource, request, device=user.session_id)


@router.put("/users/{user_id}/tier", status_code=204, dependencies=WRITE)
def update_tier(user_id: Key, request: TierUpdate, user: User):
    if user.role != "admin":
        raise HTTPException(403, "Admin access required.")
    with get_db() as conn:
        if not conn.execute("UPDATE users SET workspace_tier=? WHERE id=? AND deleted_at IS NULL",
                            (request.tier, user_id)).rowcount:
            raise HTTPException(404, "User not found.")
        cloud.publish(conn, user_id, "tier")


@router.websocket("/socket")
async def sync(socket: WebSocket, after: int = Query(default=0, ge=0), owner: str = Query(default="", max_length=90),
               delta: bool = False):
    origin = socket.headers.get("origin")
    http = "https" if socket.url.scheme == "wss" else "http"
    allowed = {f"{http}://{socket.url.netloc}", settings.auth_public_url.rstrip("/")}
    allowed.update(item for item in settings.client_origins() if item != "*")
    await socket.accept()
    try:
        user, token = await authenticate_socket(socket) if not origin or origin in allowed else (None, "")
    except WebSocketDisconnect:
        return
    if not user or owner and user.id != owner:
        await socket.close(code=4401)
        return
    connection_id = uuid4().hex
    foreground = False
    sync_cursor = -1
    sent = set()
    from app.services.llm_profiles import subscribe

    ai_subscription = subscribe(user.id)
    ai_changed = ai_subscription.__enter__()
    receive = asyncio.create_task(socket.receive())
    try:
        while True:
            ai_changed.clear()
            if not await asyncio.to_thread(access_user, socket, token):
                await socket.close(code=4401)
                break
            if delta:
                cursor = await asyncio.to_thread(sync_journal.user_clock, user.id)
                if cursor != sync_cursor:
                    if socket.scope.get("client_multiplex"):
                        await socket.send_json({"type": "SYNC_DELTA", "latest_rev": cursor})
                    else:
                        await socket.send_json({"type": "SYNC_DELTA_AVAILABLE", "cursor": cursor})
                    sync_cursor = cursor
                if foreground:
                    notices = await asyncio.to_thread(alert_routing.waiting, user.id)
                    if socket.scope.get("client_multiplex") and settings.autopilot_enabled:
                        notices += await asyncio.to_thread(alert_routing.waiting_intel, user)
                    sent.intersection_update(item["event_id"] for item in notices)
                    for item in notices:
                        if item["event_id"] not in sent:
                            await socket.send_json(item)
                            sent.add(item["event_id"])
            deltas = await asyncio.to_thread(cloud.changes, user.id, after)
            for item in deltas:
                if item.kind == "ai_profiles":
                    await socket.send_json({"type": "AI_PROFILE_SYNCED", "cursor": item.cursor})
                else:
                    await socket.send_text(item.model_dump_json())
                after = item.cursor
            if len(deltas) < 100:
                try:
                    wake = asyncio.create_task(ai_changed.wait())
                    try:
                        interval = 0.5 if socket.scope.get("client_multiplex") else 1.25
                        done, _ = await asyncio.wait({receive, wake}, timeout=interval, return_when=asyncio.FIRST_COMPLETED)
                    finally:
                        wake.cancel()
                        await asyncio.gather(wake, return_exceptions=True)
                    if receive not in done:
                        continue
                    message = receive.result()
                    if message["type"] == "websocket.disconnect":
                        break
                    receive = asyncio.create_task(socket.receive())
                    raw = message.get("text")
                    if not delta or not raw or len(raw) > 1024:
                        continue
                    try:
                        data = json.loads(raw)
                    except ValueError:
                        continue
                    if not isinstance(data, dict):
                        continue
                    if data.get("type") == "PRESENCE" and isinstance(data.get("foreground"), bool):
                        active = await asyncio.to_thread(alert_routing.heartbeat, user, connection_id, data["foreground"],
                                                         socket.client.host if socket.client else None)
                        if active is None:
                            await socket.close(code=4401)
                            break
                        foreground = active
                        if not foreground:
                            sent.clear()
                    elif data.get("type") == "ALERT_ACK" and isinstance(data.get("event_id"), str) and data["event_id"] in sent:
                        await asyncio.to_thread(alert_routing.acknowledge, user, connection_id, data["event_id"])
                    elif data.get("type") == "AUTOPILOT_ACK" and isinstance(data.get("event_id"), str) and data["event_id"] in sent:
                        await asyncio.to_thread(alert_routing.acknowledge_intel, user, connection_id, data["event_id"])
                except TimeoutError:
                    continue
    except (WebSocketDisconnect, OSError, asyncio.CancelledError):
        pass
    finally:
        ai_subscription.__exit__(None, None, None)
        receive.cancel()
        with suppress(asyncio.CancelledError):
            await asyncio.gather(receive, return_exceptions=True)
        if delta:
            with suppress(asyncio.CancelledError):
                await asyncio.to_thread(alert_routing.close, connection_id)
