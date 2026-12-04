import asyncio
from contextlib import suppress
from typing import Annotated
from time import monotonic
from urllib.parse import urlsplit

import msgpack
import httpx
from fastapi import APIRouter, HTTPException, Query, Request, Response, WebSocket, WebSocketDisconnect
from pydantic import Field, ValidationError

from app.api.deps import access_user, authenticate_socket
from app.core.config import settings
from app.schemas.cloud_workspace import Contract, Slug
from app.schemas.indicator import Param
from app.schemas.indicator_studio import GENERATED_ID
from app.schemas.market_series import Market
from app.services import indicator_studio
from app.services.indicator_engine import validate_params
from app.services.indicator_process import SandboxTimeout
from app.services.indicator_sandbox import SandboxError
from app.services.realtime_market import EQUITY_STEPS, GapExpired, InterruptedFeed, equity_markets, feed_key
from app.services.market_gateway import parse_instrument
from app.services.realtime_studies import packet
from app.services import futu_quotes as futu

router = APIRouter(prefix="/api/v1/market", tags=["market streaming"])


class LiveStudy(Contract):
    indicator_id: str = Field(pattern=GENERATED_ID)
    instance_id: Slug
    params: dict[str, Param] = Field(default_factory=dict, max_length=32)


def allow_socket(socket, *, user=False):
    origin = socket.headers.get("origin")
    if not origin:
        # Native clients can omit Origin; private sockets still require an access token.
        return not user or socket.headers.get("authorization", "").startswith("Bearer ")
    host = socket.headers.get("host")
    return origin in {value.strip() for value in settings.cors_origins.split(",")} or (
        urlsplit(origin).scheme in ("http", "https") and urlsplit(origin).netloc == host
    )


@router.get("/capabilities")
def capabilities():
    return {"licensed_markets": equity_markets(), "equity_timeframes": list(EQUITY_STEPS)}


@router.get("/quotes")
async def quotes(request: Request, market: Market, codes: str = Query(max_length=2_000)):
    gateway = getattr(request.app.state, "market_stream", None)
    if gateway is None:
        return {"data": {}}
    symbols = []
    for code in dict.fromkeys(codes.upper().split(",")):
        try:
            instrument = parse_instrument(code.strip(), market)
        except ValueError:
            continue
        if instrument.market == market:
            symbols.append(instrument.symbol)
    if not symbols:
        return {"data": {}}
    try:
        return {"data": await gateway.futu_quotes.snapshots(market, symbols)}
    except (OSError, ValueError, TypeError, KeyError, RuntimeError, httpx.HTTPError):
        return {"data": {}}


@router.websocket("/quote-stream")
async def quote_stream(socket: WebSocket, codes: str = Query(max_length=6_000)):
    gateway = getattr(socket.app.state, "market_stream", None)
    if not allow_socket(socket):
        await socket.close(code=1008)
        return
    symbols = {code for code in codes.split(",") if futu.valid_symbol(code)}
    await socket.accept()
    if gateway is None or not futu.configured_markets(settings) or not 1 <= len(symbols) <= 400:
        await socket.close(code=1008)
        return
    incoming = asyncio.create_task(socket.receive())
    try:
        async with gateway.quote_stream.subscribe(symbols) as listener:
            while not incoming.done():
                await pulse(listener.changed, incoming, 15)
                if incoming.done():
                    break
                updates = listener.pending
                listener.pending = {}
                listener.changed.clear()
                await asyncio.wait_for(socket.send_json({"quotes": updates, "connected": gateway.quote_stream.connected}), 5)
    except (WebSocketDisconnect, OSError, TimeoutError, futu.FutuError):
        with suppress(WebSocketDisconnect, OSError, RuntimeError):
            await socket.close(code=1013)
    finally:
        incoming.cancel()
        await asyncio.gather(incoming, return_exceptions=True)


@router.get("/gap-fill")
async def gap_fill(
    request: Request,
    symbol_id: Annotated[int, Query(gt=0)],
    from_seq: Annotated[int, Query(ge=1, le=2 ** 53 - 1)],
    epoch: Annotated[str, Query(pattern=r"^[a-f0-9]{32}$")],
):
    feed = next((item for item in request.app.state.market_stream.feeds.values() if item.id == symbol_id), None)
    if feed is None or not feed.ready:
        raise HTTPException(409, "Live source changed; request a new snapshot.")
    try:
        frames = feed.replay(from_seq - 1, epoch)
    except GapExpired as exc:
        raise HTTPException(409, str(exc)) from exc
    return Response(msgpack.packb(frames, use_bin_type=True), media_type="application/msgpack",
                    headers={"Cache-Control": "no-store", "X-Market-Epoch": feed.epoch})


async def pulse(changed, incoming, timeout):
    waiter = asyncio.create_task(changed.wait())
    try:
        done, _ = await asyncio.wait((waiter, incoming), timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
        if incoming in done:
            raise WebSocketDisconnect
        return waiter in done
    finally:
        waiter.cancel()
        await asyncio.gather(waiter, return_exceptions=True)


async def send_snapshot(socket, feed):
    state = feed.state()
    series = feed.snapshot()
    await socket.send_json({"type": "snapshot", **state, "symbol": feed.key.symbol,
                            "adjustment": series.adjustment, "volume_unit": series.volume_unit,
                            "forming": feed.published.timestamp if feed.published else None,
                            "bars": [[b.timestamp, b.open, b.high, b.low, b.close, b.volume] for b in series.bars]})
    return state["epoch"], state["seq"]


async def send_market(socket, feed, incoming, epoch, after):
    while True:
        changed = feed.changed
        if not feed.ready:
            await socket.send_json({"type": "waiting", "source": feed.key.source})
            if not await pulse(changed, incoming, 20):
                await socket.close(code=1013)
                return
            continue
        try:
            buffered = feed.replay(after, epoch)
        except GapExpired:
            async with asyncio.timeout(8):
                epoch, after = await send_snapshot(socket, feed)
            continue
        async with asyncio.timeout(8):
            for data in buffered:
                await socket.send_bytes(data)
                after += 1
        if not await pulse(changed, incoming, 15):
            await socket.send_json({"type": "heartbeat", **feed.state()})


@router.websocket("/stream")
async def stream(socket: WebSocket, symbol: str, market: str, timeframe: str,
                 epoch: str = "", after: int = -1):
    if not allow_socket(socket) or len(symbol) > 48 or after > 2 ** 53 - 1:
        await socket.close(code=1008)
        return
    try:
        target = feed_key(symbol, market, timeframe)
    except ValueError:
        await socket.close(code=1008)
        return
    await socket.accept()
    incoming = asyncio.create_task(socket.receive())
    try:
        async with socket.app.state.market_stream.acquire(target) as feed:
            await send_market(socket, feed, incoming, epoch, after)
    except (OSError, WebSocketDisconnect, asyncio.CancelledError):
        pass
    except (InterruptedFeed, TimeoutError):
        with suppress(OSError, RuntimeError, WebSocketDisconnect):
            await socket.close(code=1013)
    finally:
        incoming.cancel()
        with suppress(asyncio.CancelledError):
            await asyncio.gather(incoming, return_exceptions=True)


@router.websocket("/study-stream")
async def study_stream(socket: WebSocket, symbol: str, market: str, timeframe: str, owner: str = ""):
    if not allow_socket(socket, user=True) or len(symbol) > 48:
        await socket.close(code=1008)
        return
    await socket.accept()
    try:
        user, token = await authenticate_socket(socket)
    except WebSocketDisconnect:
        return
    if user is None or owner and user.id != owner:
        await socket.close(code=4401)
        return
    try:
        target = feed_key(symbol, market, timeframe)
    except ValueError:
        await socket.close(code=1008)
        return
    incoming = None
    try:
        raw = await asyncio.wait_for(socket.receive_text(), 5)
        if len(raw) > 8192:
            raise ValueError("Study subscription is too large.")
        study = LiveStudy.model_validate_json(raw)
        definition = await asyncio.to_thread(indicator_studio.get_saved, user.id, study.indicator_id)
        params = validate_params(definition.manifest, study.params)
        pool = socket.app.state.live_studies
        incoming = asyncio.create_task(socket.receive())
        async with socket.app.state.market_stream.acquire(target) as feed:
            with pool.acquire(user.id, study.instance_id, target) as slot:
                sent_epoch, sent_seq = None, -1
                validate_at = monotonic() + 15
                while True:
                    if incoming.done():
                        break
                    if monotonic() >= validate_at:
                        current = await asyncio.to_thread(access_user, socket, token)
                        if current is None or current.id != user.id:
                            await socket.close(code=4401)
                            return
                        latest = await asyncio.to_thread(indicator_studio.get_saved, user.id, study.indicator_id)
                        if latest != definition:
                            await socket.close(code=1012)
                            return
                        validate_at = monotonic() + 15
                    changed = feed.changed
                    if feed.ready and (feed.epoch, feed.seq) != (sent_epoch, sent_seq):
                        reply = await pool.update(slot, feed, definition, params)
                        if reply:
                            (epoch, seq, _, _), value = reply
                            cold = epoch != sent_epoch
                            await asyncio.wait_for(socket.send_json({
                                "type": "full" if cold else "tail", "epoch": epoch, "seq": seq,
                                "instance_id": study.instance_id, "payload": packet(value, cold=cold),
                            }), 8)
                            sent_epoch, sent_seq = epoch, seq
                    if not await pulse(changed, incoming, 15):
                        await socket.send_json({"type": "heartbeat"})
    except (OSError, WebSocketDisconnect, asyncio.CancelledError):
        pass
    except (ValueError, ValidationError, indicator_studio.IndicatorNotFound, InterruptedFeed, SandboxTimeout, SandboxError, TimeoutError):
        with suppress(OSError, RuntimeError, WebSocketDisconnect):
            await socket.close(code=1013)
    finally:
        if incoming:
            incoming.cancel()
            with suppress(asyncio.CancelledError):
                await asyncio.gather(incoming, return_exceptions=True)
