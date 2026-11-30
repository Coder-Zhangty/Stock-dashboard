"""Local-only fixture for V5 browser load tests. Never use this app for live quotes."""
import asyncio
import math
import os
import time
from contextlib import asynccontextmanager
from pathlib import Path
import msgpack

from app.core.config import settings
from app.core.database import get_db
from app.schemas.market_series import OHLCVBar, StandardOHLCV
from app.services import indicator_studio, market_gateway
from app.services.realtime_market import BAR_CLOSE, TICK_UPDATE, Gateway, feed_key
from app.api.routes import market_series

if not settings.frontend_dist_dir:
    settings.frontend_dist_dir = str(Path(__file__).resolve().parents[2] / "frontend/dist")

from app.main import app  # noqa: E402 - the static mount uses the fixture's build directory.

RATE = 100
TICKS_PER_BAR = int(os.getenv("REALTIME_QA_TICKS_PER_BAR", "1000"))


def anchor(seconds):
    return (int(time.time()) // seconds) * seconds * 1000


def item(timestamp, index, tick=0):
    opening = round(130 + 2 * math.sin(index / 12), 2)
    close = round(opening + .01 * (tick % 23), 2)
    return OHLCVBar(timestamp=timestamp, open=opening, high=round(opening + max(.15, min(tick, 22) * .01), 2), low=round(opening - .12, 2),
                    close=close, volume=100 + tick)


def history(symbol, timeframe, *, start=None, count=390):
    key = feed_key(symbol, "CRYPTO", timeframe)
    start = start if start is not None else anchor(key.seconds)
    return StandardOHLCV(symbol=symbol, market="CRYPTO", timeframe=timeframe, source=key.source,
                          adjustment="unadjusted", volume_unit="base_asset",
                          bars=[item(start - key.seconds * 1000 * i, -i) for i in range(count, 0, -1)])


async def fixture_series(symbol, market, timeframe, count, *args, **kwargs):
    if market == "CRYPTO":
        return history(symbol, timeframe, count=count)
    return await market_gateway.load_series(symbol, market, timeframe, count, *args, **kwargs)


async def quotes(feed):
    width = feed.key.seconds * 1000
    start = anchor(feed.key.seconds)
    feed.bootstrap(history(feed.key.symbol, feed.key.timeframe, start=start), start)
    feed.source_ready()
    clock = asyncio.get_running_loop().time
    reference = clock()
    tick = 0
    while True:
        await asyncio.sleep(max(.0005, reference + tick / RATE - clock()))
        # This fixture deliberately bypasses the 150 ms outbound window to stress the client.
        # The state machine, frame encoding, WebSocket, and replay journal are the production implementations.
        index, step = divmod(tick, TICKS_PER_BAR)
        bar = item(start + index * width, index, step)
        closing = step == TICKS_PER_BAR - 1
        feed.candle(bar, closing)
        feed.flush()
        tick += 1


original = app.router.lifespan_context


@asynccontextmanager
async def lifespan(application):
    market_series.load_series = fixture_series
    indicator_studio.load_series = fixture_series
    async with original(application):
        await application.state.market_stream.close()
        application.state.market_stream = Gateway(quotes)
        yield


app.router.lifespan_context = lifespan


@app.post("/_qa/pro")
def qa_pro(email: str):
    with get_db() as connection:
        row = connection.execute("UPDATE users SET workspace_tier='PRO' WHERE email=? RETURNING id", (email,)).fetchone()
    return {"updated": bool(row)}


@app.get("/_qa/feed")
async def qa_feed():
    markets = app.state.market_stream
    return {"feeds": [item.state() for item in markets.feeds.values()], "clients": markets.clients,
            "study_workers": app.state.live_studies.peak}


# FastAPI's "/" static mount is the last match, so reserve the test-only URLs ahead of it.
qa = [route for route in app.router.routes if route.path.startswith("/_qa/")]
app.router.routes[:] = qa + [route for route in app.router.routes if route not in qa]


class DropSelectedFrame:
    """Drop a binary frame after the journal append so the real recovery endpoint can replay it."""
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "websocket" or scope["path"] != "/api/v1/market/stream":
            return await self.app(scope, receive, send)

        first = None

        async def faulty(message):
            nonlocal first
            if (payload := message.get("bytes")):
                seq = msgpack.unpackb(payload)[2]
                if first is None:
                    first = seq
                if seq == first + 17:
                    return
            await send(message)

        await self.app(scope, receive, faulty)


app.add_middleware(DropSelectedFrame)
