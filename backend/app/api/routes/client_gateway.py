"""One physical socket carrying the established workspace and market protocols."""
import asyncio
from contextlib import suppress
from html import escape
import re
from time import monotonic
from urllib.parse import parse_qsl, urlencode, urlsplit

import msgpack
from fastapi import APIRouter, Depends, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse

from app.api.deps import access_user, get_current_user, session_account
from app.api.routes.auth import browser_write, DevicePush
from app.core.config import settings
from app.services import alert_routing

router = APIRouter()
WORKSPACE = "/api/cloud-workspace/socket"
PRIVATE = {WORKSPACE, "/api/v1/market/study-stream"}
ROUTES = PRIVATE | {"/api/v1/market/stream", "/api/v1/market/quote-stream", "/api/ws/quotes"}
APP_ID = "com.tradedashboard.mobile"


@router.put("/api/v1/devices/register", status_code=204, dependencies=browser_write)
def register_device_push(payload: DevicePush, user=Depends(get_current_user)):
    alert_routing.register_push(user, payload.channel, payload.token)


@router.get("/.well-known/apple-app-site-association")
def apple_association():
    if not re.fullmatch(r"[A-Z0-9]{10}", settings.app_ios_team_id):
        raise HTTPException(404)
    return {"applinks": {"apps": [], "details": [{"appID": f"{settings.app_ios_team_id}.{APP_ID}",
            "paths": ["/app/chart", "/app/auth/callback"]}]}}


@router.get("/.well-known/assetlinks.json")
def android_association():
    pins = [part.strip().upper() for part in settings.app_android_sha256.split(",") if part.strip()]
    if not pins or not all(re.fullmatch(r"(?:[0-9A-F]{2}:){31}[0-9A-F]{2}", part) for part in pins):
        raise HTTPException(404)
    return [{"relation": ["delegate_permission/common.handle_all_urls"], "target": {
        "namespace": "android_app", "package_name": APP_ID, "sha256_cert_fingerprints": pins}}]


@router.get("/app/{target:path}", response_class=HTMLResponse)
def app_link(target: str, request: Request):
    target_fields = {"chart": ("symbol", "market", "timeframe", "event_id", "alert_id", "bar_timestamp", "autopilot"),
                     "auth/callback": ("code", "state")}
    if target not in target_fields or len(request.url.query) > 1024:
        raise HTTPException(404)
    params = {key: request.query_params[key] for key in target_fields[target] if key in request.query_params}
    url = f"finapp://{target}?{urlencode(params)}"
    return HTMLResponse(f'<!doctype html><html lang="zh"><meta charset="utf-8"><title>Trade Dashboard</title>'
                        f'<a href="{escape(url, quote=True)}">打开 Trade Dashboard</a></html>',
                        headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer",
                                 "Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'"})


def unpack(data):
    if not data or len(data) > 16_384:
        raise ValueError("Invalid gateway frame")
    frame = msgpack.unpackb(data, raw=False, max_str_len=8192, max_bin_len=8192,
                            max_array_len=0, max_map_len=8, max_ext_len=0)
    if not isinstance(frame, dict):
        raise ValueError("Invalid gateway frame")
    return frame


@router.websocket("/ws")
async def client_gateway(socket: WebSocket):
    origin = socket.headers.get("origin")
    scheme = "https" if socket.url.scheme == "wss" else "http"
    allowed = {f"{scheme}://{socket.url.netloc}", settings.auth_public_url.rstrip("/"), *settings.client_origins()}
    if origin and (origin == "*" or origin not in allowed):
        await socket.close(code=1008)
        return
    await socket.accept()
    lock = asyncio.Lock()
    streams = {}

    async def send(frame):
        async with lock, asyncio.timeout(6):
            await socket.send_bytes(msgpack.packb(frame, use_bin_type=True))

    async def substream(id_, route, query, queue, token):
        scope = dict(socket.scope, path=route, raw_path=route.encode(), query_string=query.encode(), client_multiplex=True)
        if token:
            scope["headers"] = [(k, v) for k, v in scope["headers"] if k != b"authorization"]
            scope["headers"].append((b"authorization", b"Bearer " + token.encode()))

        async def logical_send(event):
            kind = event["type"]
            if kind == "websocket.accept":
                await send({"type": "OPEN", "id": id_})
            elif kind == "websocket.send":
                payload = event.get("bytes")
                await send({"type": "DATA", "id": id_, "data": payload if payload is not None else event.get("text", "")})
            elif kind == "websocket.close":
                await send({"type": "CLOSE", "id": id_, "code": event.get("code", 1000)})

        try:
            await socket.app.router(scope, queue.get, logical_send)
        except (ValueError, WebSocketDisconnect, OSError, TimeoutError):
            with suppress(WebSocketDisconnect, OSError, TimeoutError, RuntimeError):
                await send({"type": "CLOSE", "id": id_, "code": 1013})
        finally:
            if streams.get(id_, (None,))[0] is queue:
                streams.pop(id_, None)

    try:
        hello = unpack(await asyncio.wait_for(socket.receive_bytes(), 5))
        token = hello.get("token", "")
        if hello.get("type") != "HELLO" or not isinstance(token, str) or len(token) > 4096:
            raise ValueError("Expected gateway handshake")
        user = await asyncio.to_thread(access_user, socket, token)
        if token and user is None:
            await socket.close(code=4401)
            return
        await send({"type": "READY"})
        last_packet, checked = monotonic(), 0
        while True:
            stamp = monotonic()
            if stamp - last_packet > 60:
                await socket.close(code=1013)
                return
            if user and stamp - checked >= 1:
                checked = stamp
                if not await asyncio.to_thread(session_account, user.session_id, user.id):
                    await send({"type": "FORCE_LOGOUT"})
                    await socket.close(code=4403)
                    return
                if not await asyncio.to_thread(access_user, socket, token):
                    await socket.close(code=4401)
                    return
            try:
                frame = unpack(await asyncio.wait_for(socket.receive_bytes(), 1))
            except TimeoutError:
                continue
            last_packet = monotonic()
            kind, id_ = frame.get("type"), frame.get("id")
            if kind == "PING":
                await send({"type": "PONG"})
                continue
            if not isinstance(id_, int) or isinstance(id_, bool) or not 1 <= id_ <= 2 ** 31 - 1:
                raise ValueError("Invalid stream ID")
            if kind == "SUBSCRIBE":
                target = frame.get("target")
                if not isinstance(target, str) or len(target) > 8192:
                    raise ValueError("Invalid stream target")
                endpoint = urlsplit(target)
                if endpoint.scheme or endpoint.netloc or endpoint.fragment or endpoint.path not in ROUTES:
                    raise ValueError("Unknown stream")
                if endpoint.path in PRIVATE and user is None:
                    await send({"type": "CLOSE", "id": id_, "code": 4401})
                    continue
                if id_ in streams or len(streams) >= 48:
                    await send({"type": "CLOSE", "id": id_, "code": 1008})
                    continue
                query = dict(parse_qsl(endpoint.query, max_num_fields=12))
                if endpoint.path in PRIVATE and query.get("owner", user.id) != user.id:
                    await send({"type": "CLOSE", "id": id_, "code": 4403})
                    continue
                queue = asyncio.Queue(maxsize=16)
                queue.put_nowait({"type": "websocket.connect"})
                task = asyncio.create_task(substream(id_, endpoint.path, endpoint.query, queue, token))
                streams[id_] = (queue, task)
            elif id_ in streams:
                queue, task = streams[id_]
                if kind == "UNSUBSCRIBE":
                    streams.pop(id_)
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
                elif kind == "DATA":
                    data = frame.get("data")
                    if not isinstance(data, (str, bytes)):
                        raise ValueError("Invalid stream data")
                    queue.put_nowait({"type": "websocket.receive", "text" if isinstance(data, str) else "bytes": data})
    except (WebSocketDisconnect, OSError, asyncio.CancelledError):
        pass
    except (ValueError, TypeError, RuntimeError, asyncio.QueueFull, TimeoutError):
        with suppress(WebSocketDisconnect, OSError, RuntimeError):
            await socket.close(code=1008)
    finally:
        tasks = [task for _, task in streams.values()]
        for task in tasks:
            task.cancel()
        with suppress(asyncio.CancelledError):
            await asyncio.gather(*tasks, return_exceptions=True)
