from __future__ import annotations

import asyncio
import logging
import re
import time
from typing import Any

from fastapi import WebSocket

from app.services import market_service

logger = logging.getLogger(__name__)

SUBSCRIBE = "subscribe"
UNSUBSCRIBE = "unsubscribe"
QUOTE_UPDATE = "quote_update"
ERROR = "error"
MAX_SUBSCRIPTIONS = 100


class WSManager:
    """Manages WebSocket connections for real-time stock quotes.

    Clients subscribe to specific stock codes. Quotes are broadcast every 3 seconds
    (configurable) to all subscribed clients.
    """

    def __init__(self, poll_interval: float = 3.0):
        self.poll_interval = poll_interval
        self._connections: dict[str, WebSocket] = {}
        self._subscriptions: dict[str, set[str]] = {}  # client_id -> set of codes
        self._code_subscribers: dict[str, set[str]] = {}  # code -> set of client_ids
        self._lock = asyncio.Lock()
        self._task: asyncio.Task[Any] | None = None
        self._running = False
        self._counter = 0

    def _next_id(self) -> str:
        self._counter += 1
        return f"ws_{self._counter}"

    async def connect(self, ws: WebSocket) -> str:
        await ws.accept()
        client_id = self._next_id()
        async with self._lock:
            self._connections[client_id] = ws
            self._subscriptions[client_id] = set()
        self._ensure_polling()
        logger.info("WS client connected: %s (total: %d)", client_id, len(self._connections))
        return client_id

    async def disconnect(self, client_id: str):
        async with self._lock:
            codes = self._subscriptions.pop(client_id, set())
            for code in codes:
                sub = self._code_subscribers.get(code)
                if sub:
                    sub.discard(client_id)
                    if not sub:
                        del self._code_subscribers[code]
            self._connections.pop(client_id, None)
        logger.info("WS client disconnected: %s (remaining: %d)", client_id, len(self._connections))

    async def subscribe(self, client_id: str, codes: list[str]):
        async with self._lock:
            current = self._subscriptions.get(client_id)
            if current is None:
                return
            codes = [code for code in dict.fromkeys(codes) if code not in current][:MAX_SUBSCRIPTIONS - len(current)]
            current.update(codes)
            self._subscriptions[client_id] = current
            for code in codes:
                self._code_subscribers.setdefault(code, set()).add(client_id)
        logger.debug("Client %s subscribed to %d codes", client_id, len(codes))

    async def unsubscribe(self, client_id: str, codes: list[str]):
        async with self._lock:
            current = self._subscriptions.get(client_id, set())
            current.difference_update(codes)
            for code in codes:
                sub = self._code_subscribers.get(code)
                if sub:
                    sub.discard(client_id)
                    if not sub:
                        del self._code_subscribers[code]

    async def handle_message(self, client_id: str, data: dict[str, Any]):
        if not isinstance(data, dict):
            return
        msg_type = data.get("type")
        codes = data.get("codes", [])
        if not isinstance(codes, list):
            return
        codes = [code for code in codes[:MAX_SUBSCRIPTIONS] if isinstance(code, str) and re.fullmatch(r"[0-9]{6}", code)]
        if msg_type == SUBSCRIBE and codes:
            await self.subscribe(client_id, codes)
        elif msg_type == UNSUBSCRIBE and codes:
            await self.unsubscribe(client_id, codes)

    def _ensure_polling(self):
        if self._task and not self._task.done():
            return
        self._running = True
        self._task = asyncio.create_task(self._poll_loop())

    async def _poll_loop(self):
        while self._running:
            try:
                await self._broadcast_quotes()
            except Exception as exc:
                logger.error("WS poll error: %s", exc)
            await asyncio.sleep(self.poll_interval)

    async def _broadcast_quotes(self):
        async with self._lock:
            if not self._code_subscribers:
                return
            all_codes = list(self._code_subscribers.keys())

        if not all_codes:
            return

        try:
            quotes = await market_service.batch_quotes(all_codes)
        except Exception as exc:
            logger.warning("WS batch quotes failed: %s", exc)
            return

        if not quotes:
            return

        payload = {"type": QUOTE_UPDATE, "timestamp": time.time()}
        async with self._lock:
            deliveries = [
                (cid, ws, {code: quotes[code] for code in self._subscriptions[cid] if code in quotes})
                for cid, ws in self._connections.items()
            ]
        await asyncio.gather(*(self._send_quotes(cid, ws, payload, batch) for cid, ws, batch in deliveries if batch))

    async def _send_quotes(self, client_id: str, ws: WebSocket, payload: dict, quotes: dict):
        try:
            async with asyncio.timeout(self.poll_interval):
                for code, quote in quotes.items():
                    await ws.send_json({**payload, "data": quotes, "code": code, "quote": quote})
        except Exception:
            logger.debug("Quote delivery failed for %s", client_id)
            await self.disconnect(client_id)

    async def shutdown(self):
        self._running = False
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        async with self._lock:
            for ws in self._connections.values():
                try:
                    await ws.close()
                except Exception:
                    pass
            self._connections.clear()
            self._subscriptions.clear()
            self._code_subscribers.clear()
        logger.info("WS manager shutdown")


ws_manager = WSManager()
