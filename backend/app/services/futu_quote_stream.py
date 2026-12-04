"""One upstream quote connection shared by the chart and watchlists."""
import asyncio
import json
import math
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass, field

import httpx
from websockets.asyncio.client import connect
from websockets.exceptions import WebSocketException

from app.services import futu_quotes as futu

LIMIT = 400


@dataclass(eq=False)
class QuoteListener:
    symbols: set
    pending: dict = field(default_factory=dict)
    changed: asyncio.Event = field(default_factory=asyncio.Event)


class QuoteStream:
    def __init__(self, quotes):
        self.quotes = quotes
        self.listeners = set()
        self.latest = {}
        self.task = None
        self.connected = False

    @asynccontextmanager
    async def subscribe(self, symbols):
        if len(self.listeners) >= 128 or len(symbols | self.symbols()) > LIMIT:
            raise futu.FutuError("Live quote capacity reached.")
        listener = QuoteListener(symbols)
        self.listeners.add(listener)
        self._seed(listener)
        if self.task is None or self.task.done():
            self.task = asyncio.create_task(self.run())
        try:
            yield listener
        finally:
            self.listeners.discard(listener)

    def symbols(self):
        return {symbol for listener in self.listeners for symbol in listener.symbols}

    def _seed(self, listener):
        for symbol in listener.symbols:
            if symbol in self.latest:
                listener.pending[symbol] = self.latest[symbol]
        listener.changed.set()

    def publish(self, message):
        symbol = message.get("symbol")
        if message.get("type") != "QUOTE" or not isinstance(symbol, str):
            return
        listeners = [listener for listener in self.listeners if symbol in listener.symbols]
        if not listeners:
            return
        data = message.get("data")
        if not isinstance(data, dict):
            return
        stamp, price = data.get("data_time_ms"), data.get("last_price")
        if type(stamp) is not int or not 0 < stamp <= 253402300799000 or \
                type(price) not in (int, float) or not math.isfinite(price):
            return
        prior = self.latest.get(symbol)
        if prior and stamp < prior["data_time_ms"]:
            return
        self.latest[symbol] = data
        for listener in listeners:
            listener.pending[symbol] = data
            listener.changed.set()

    def connection_status(self, connected):
        if self.connected != connected:
            self.connected = connected
            for listener in self.listeners:
                if not connected:
                    listener.pending.clear()
                listener.changed.set()

    async def run(self):
        delay = 1
        while self.listeners:
            try:
                async with httpx.AsyncClient(timeout=5) as http, connect(
                    futu.QUOTE_WS, open_timeout=7, ping_interval=20, ping_timeout=20, max_size=128_000, max_queue=32,
                ) as socket:
                    token = await self.quotes.bearer(http)
                    await futu.command(socket, "auth", data={"authorization": token, "auth_type": "oauth2"})
                    subscribed, declined = set(), set()
                    refresh_at = time.monotonic() + 300
                    idle_until = time.monotonic() + 15
                    self.connection_status(True)
                    delay = 1
                    while self.listeners or time.monotonic() < idle_until:
                        desired = self.symbols()
                        if desired:
                            idle_until = time.monotonic() + 15
                        if removed := subscribed - desired:
                            await futu.command(socket, "unsubscribe", quote=sorted(removed), on_push=self.publish)
                            subscribed -= removed
                            for symbol in removed:
                                self.latest.pop(symbol, None)
                        declined &= desired
                        if added := desired - subscribed - declined:
                            skipped = set()
                            await futu.command(socket, "subscribe", quote=sorted(added), on_push=self.publish, skipped=skipped)
                            declined.update(skipped & added)
                            subscribed.update(added - skipped)
                        if time.monotonic() >= refresh_at:
                            await futu.command(socket, "refresh", data={"authorization": await self.quotes.bearer(http)},
                                               on_push=self.publish)
                            refresh_at = time.monotonic() + 300
                        try:
                            message = await asyncio.wait_for(socket.recv(), 0.75)
                        except TimeoutError:
                            continue
                        self.publish(json.loads(message))
            except (WebSocketException, httpx.HTTPError, OSError, ValueError, TypeError, KeyError, RuntimeError, TimeoutError):
                pass
            finally:
                self.connection_status(False)
                self.latest.clear()
            if self.listeners:
                await asyncio.sleep(delay)
                delay = min(20, delay * 2)

    async def close(self):
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
