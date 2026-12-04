"""Venue-specific ingestion and a bounded, replayable binary journal per live chart."""
from __future__ import annotations

import asyncio
import json
import math
import logging
import time
from collections import OrderedDict, deque
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from functools import partial
from uuid import uuid4

import httpx
import msgpack
from websockets.asyncio.client import connect
from websockets.exceptions import WebSocketException

from app.core.config import settings
from app.schemas.market_series import OHLCVBar, StandardOHLCV
from app.services import futu_quotes as futu
from app.services.futu_quote_stream import QuoteStream
from app.services.indicator_clock import DAY_MS, bar_bounds, containing_bar
from app.services.market_gateway import COINBASE_STEPS, load_series, parse_instrument

WINDOW = 4096
HISTORY = 390
MAX_STREAMS = 32
MAX_CLIENTS = 512
TICK_UPDATE, BAR_CLOSE = 0, 1
logger = logging.getLogger(__name__)
EQUITY_STEPS = {"5m": 300, "15m": 900, "30m": 1800, "1H": 3600, "1D": 86400}


class GapExpired(ValueError):
    pass


class InterruptedFeed(RuntimeError):
    pass


@dataclass(frozen=True)
class FeedKey:
    symbol: str
    timeframe: str
    source: str
    market: str = "CRYPTO"

    @property
    def seconds(self):
        return (COINBASE_STEPS if self.market == "CRYPTO" else EQUITY_STEPS)[self.timeframe]


def bridge_markets():
    if not settings.realtime_equity_ws.startswith("wss://") or not settings.realtime_equity_bearer:
        return []
    return sorted({"CN", "HK", "US"} & {part.strip() for part in settings.realtime_equity_markets.split(",")})


def equity_markets():
    return sorted(set(bridge_markets()) | futu.configured_markets(settings))


def feed_key(symbol, market, timeframe):
    if market in equity_markets() and timeframe in EQUITY_STEPS:
        instrument = parse_instrument(symbol.strip().upper(), market)
        if instrument.market != market:
            raise ValueError("Instrument market must match the chart market.")
        if market in bridge_markets():
            return FeedKey(instrument.symbol, timeframe, "licensed_equities", market)
        futu.futu_symbol(market, instrument.symbol)
        return FeedKey(instrument.symbol, timeframe, "futu", market)
    if market != "CRYPTO" or timeframe not in COINBASE_STEPS:
        raise ValueError("This chart uses periodic snapshots; no trade stream is configured.")
    symbol = parse_instrument(symbol.strip().upper(), market).symbol
    if symbol.endswith("-USDT"):
        return FeedKey(symbol, timeframe, "binance")
    if timeframe == "5m":
        return FeedKey(symbol, timeframe, "coinbase")
    raise ValueError("Coinbase live candles require the five-minute interval.")


def wire_frame(channel, seconds, seq, bar, event):
    # Keep exact decoded values. Pack integer ticks for the common scales and use doubles
    # for other values. The five scale bits tell the receiver which representation was used.
    flags, values = event, []
    for index, (value, scale) in enumerate(zip(
        (bar.open, bar.high, bar.low, bar.close, bar.volume), (100, 100, 100, 100, 100_000_000), strict=True,
    ), 1):
        scaled = round(value * scale) if abs(value) < (2 ** 53) / scale else None
        if scaled is not None and scaled / scale == value:
            flags |= 1 << index
            values.append(scaled)
        else:
            values.append(value)
    return msgpack.packb([channel, seconds, seq, bar.timestamp // 1000, flags, *values])


@dataclass(eq=False)
class Feed:
    id: int
    key: FeedKey
    epoch: str = field(default_factory=lambda: uuid4().hex)
    seq: int = 0
    refs: int = 0
    last_used: float = field(default_factory=time.monotonic)
    ready: bool = False
    series: StandardOHLCV | None = None
    history: deque = field(default_factory=lambda: deque(maxlen=HISTORY))
    journal: OrderedDict = field(default_factory=OrderedDict)
    closes: deque = field(default_factory=lambda: deque(maxlen=1024))
    forming: OHLCVBar | None = None
    published: OHLCVBar | None = None
    changed: asyncio.Event = field(default_factory=asyncio.Event)
    task: asyncio.Task | None = None
    # Exchange trade ordering is independent of the downstream publication sequence.
    trade_id: int = -1
    trade_timestamp: int = -1

    def notify(self):
        event, self.changed = self.changed, asyncio.Event()
        event.set()

    def bootstrap(self, series, current_start):
        unit = "base_asset" if self.key.market == "CRYPTO" else "shares"
        if series.source != self.key.source or series.volume_unit != unit or not series.bars:
            raise InterruptedFeed("History and live feed must have the same venue and volume unit.")
        self.ready = False
        self.epoch, self.seq, self.series = uuid4().hex, 0, series
        self.journal.clear()
        self.closes.clear()
        self.history = deque((bar for bar in series.bars if bar.timestamp < current_start), maxlen=HISTORY)
        self.forming = next((bar for bar in reversed(series.bars) if bar.timestamp == current_start), None)
        self.published = self.forming
        self.trade_id = self.trade_timestamp = -1

    def source_ready(self):
        if not self.ready:
            self.ready = True
            self.notify()

    def pause(self):
        self.ready = False
        self.notify()

    def frame(self, bar, event):
        self.seq += 1
        self.journal[self.seq] = wire_frame(self.id, self.key.seconds, self.seq, bar, event)
        if len(self.journal) > WINDOW:
            self.journal.popitem(last=False)
        self.notify()

    def candle(self, bar, closed):
        if self.key.market == "CRYPTO" and bar.timestamp % (self.key.seconds * 1000):
            raise InterruptedFeed("Unaligned venue candle.")
        settled = self.latest_closed()
        if settled and bar.timestamp <= settled.timestamp:
            return
        if self.forming and bar.timestamp != self.forming.timestamp:
            raise InterruptedFeed("Venue advanced without a confirmed prior bar.")
        if settled and self.key.source == "binance" and bar.timestamp > settled.timestamp + self.key.seconds * 1000:
            raise InterruptedFeed("Venue skipped an expected continuous-market bar.")
        self.forming = bar
        if closed:
            self.closes.append(bar)
            self.forming = None

    def latest_closed(self):
        return self.closes[-1] if self.closes else self.history[-1] if self.history else None

    def trade(self, trade_id, timestamp, price, size):
        """For ordered trade feeds. Authoritative cumulative feeds use candle() instead."""
        if trade_id <= self.trade_id:
            return
        if timestamp < self.trade_timestamp or not (price > 0 and size > 0 and math.isfinite(price) and math.isfinite(size)):
            raise InterruptedFeed("Invalid or out-of-order trade data.")
        stamp = timestamp // (self.key.seconds * 1000) * (self.key.seconds * 1000)
        if self.history and stamp <= self.history[-1].timestamp:
            raise InterruptedFeed("Trade belongs to an already confirmed bar.")
        self.trade_id, self.trade_timestamp = trade_id, timestamp
        if self.forming and stamp > self.forming.timestamp:
            self.candle(self.forming, True)
        bar = self.forming
        self.candle(OHLCVBar(timestamp=stamp, open=bar.open if bar else price,
                            high=max(bar.high, price) if bar else price, low=min(bar.low, price) if bar else price,
                            close=price, volume=bar.volume + size if bar else size), False)

    def flush(self):
        while self.closes:
            bar = self.closes.popleft()
            self.history.append(bar)
            self.frame(bar, BAR_CLOSE)
            self.published = None
        if self.forming and self.forming != self.published:
            self.frame(self.forming, TICK_UPDATE)
            self.published = self.forming

    def snapshot(self):
        forming = self.published
        bars = [*self.history, *([forming] if forming else [])]
        return self.series.model_copy(update={"bars": bars}) if self.series else None

    def state(self):
        return {"symbol_id": self.id, "timeframe_s": self.key.seconds, "epoch": self.epoch, "seq": self.seq,
                "source": self.key.source}

    def replay(self, after, epoch):
        earliest = self.seq - len(self.journal)
        if epoch != self.epoch or not earliest <= after <= self.seq:
            raise GapExpired("The cursor is outside the retained live journal.")
        return [self.journal[i] for i in range(after + 1, self.seq + 1)]


class Gateway:
    def __init__(self, runner=None):
        self.feeds: dict[FeedKey, Feed] = {}
        self.futu_quotes = futu.FutuQuotes(settings)
        self.quote_stream = QuoteStream(self.futu_quotes)
        self.running = runner or partial(stream_venue, futu_quotes=self.futu_quotes)
        self.next_id = 0
        self.clients = 0
        self.reaper: asyncio.Task | None = None
        self.stopped = False

    async def _prune(self):
        while True:
            await asyncio.sleep(5)
            for feed in tuple(self.feeds.values()):
                idle_limit = 5 if feed.key.source == "futu" else 45
                if not feed.refs and time.monotonic() - feed.last_used > idle_limit:
                    self.feeds.pop(feed.key)
                    if feed.task:
                        feed.task.cancel()
                        await asyncio.gather(feed.task, return_exceptions=True)

    @asynccontextmanager
    async def acquire(self, key):
        if self.stopped or self.clients >= MAX_CLIENTS:
            raise InterruptedFeed("Live connection capacity reached.")
        feed = self.feeds.get(key)
        if feed is None:
            if len(self.feeds) >= MAX_STREAMS:
                raise InterruptedFeed("Live instrument capacity reached.")
            self.next_id += 1
            feed = self.feeds[key] = Feed(self.next_id, key)
            feed.task = asyncio.create_task(self.running(feed))
        if self.reaper is None:
            self.reaper = asyncio.create_task(self._prune())
        self.clients += 1
        feed.refs += 1
        try:
            yield feed
        finally:
            self.clients -= 1
            feed.refs -= 1
            feed.last_used = time.monotonic()

    async def close(self):
        self.stopped = True
        await self.quote_stream.close()
        tasks = [feed.task for feed in self.feeds.values() if feed.task]
        if self.reaper:
            tasks.append(self.reaper)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self.feeds.clear()


def make_bar(stamp, fields):
    opening, high, low, close, volume = map(float, fields)
    return OHLCVBar(timestamp=int(stamp), open=opening, high=high, low=low, close=close, volume=volume)


async def _bootstrap(feed):
    width = feed.key.seconds * 1000
    start = int(time.time() * 1000) // width * width
    snapshot = await load_series(feed.key.symbol, "CRYPTO", feed.key.timeframe, HISTORY, fresh=True)
    if int(time.time() * 1000) // width * width != start:
        raise InterruptedFeed("Cold history crossed a bar boundary; reacquire a coherent snapshot.")
    feed.bootstrap(snapshot, start)


async def _binance(feed):
    token = feed.key.symbol.replace("-", "").lower()
    interval = feed.key.timeframe.lower()
    async with connect(f"{settings.realtime_binance_ws.rstrip('/')}/{token}@kline_{interval}",
                       open_timeout=7, max_size=64_000, max_queue=32) as sock:
        await sock.send(json.dumps({"method": "SUBSCRIBE", "params": [f"{token}@aggTrade"], "id": 1}))
        await _bootstrap(feed)
        last_event, last_trade = -1, -1
        width = feed.key.seconds * 1000
        synchronized = False
        while True:
            row = json.loads(await asyncio.wait_for(sock.recv(), timeout=15))
            if row.get("id") == 1 and row.get("result", False) is None:
                continue
            if row.get("e") == "aggTrade" and row.get("s") == token.upper():
                first, last, stamp = int(row["f"]), int(row["l"]), int(row["T"])
                if not synchronized or last <= last_trade or not feed.forming:
                    continue
                if stamp // width * width != feed.forming.timestamp or first != last_trade + 1:
                    # Two venue channels are not synchronized. Do not double-count overlapping
                    # aggregated trade ranges or invent a final bar; let the next kline rebase.
                    synchronized = False
                    continue
                feed.trade(last, stamp, float(row["p"]), float(row["q"]))
                last_trade = last
                continue
            kline = row.get("k")
            if not kline or kline.get("s") != token.upper() or kline.get("i") != interval:
                raise InterruptedFeed("Binance did not return the subscribed candle.")
            if row["E"] < last_event:
                continue
            last_event = row["E"]
            bar = make_bar(kline["t"], (kline["o"], kline["h"], kline["l"], kline["c"], kline["v"]))
            closed = kline["x"] is True
            if feed.forming and bar.timestamp == feed.forming.timestamp and kline["L"] < last_trade and not closed:
                continue
            prior = feed.latest_closed()
            if prior and bar.timestamp <= prior.timestamp:
                continue
            feed.candle(bar, closed)
            last_trade = int(kline["L"])
            synchronized = not closed and kline["n"] > 0
            if not feed.ready:
                feed.flush()
                feed.source_ready()


async def _coinbase(feed):
    async with connect(settings.realtime_coinbase_ws, open_timeout=7, max_size=256_000, max_queue=32) as sock:
        await sock.send(json.dumps({"type": "subscribe", "channel": "candles", "product_ids": [feed.key.symbol]}))
        await sock.send(json.dumps({"type": "subscribe", "channel": "heartbeats"}))
        await _bootstrap(feed)
        seq = None
        while True:
            row = json.loads(await asyncio.wait_for(sock.recv(), timeout=12))
            if row.get("type") == "error":
                raise InterruptedFeed("Coinbase rejected the subscribed instrument.")
            next_seq = row.get("sequence_num")
            if seq is not None and next_seq != seq + 1:
                raise InterruptedFeed("Coinbase candle sequence gap.")
            seq = next_seq
            if row.get("channel") != "candles":
                continue
            candles = sorted((value for event in row["events"] for value in event.get("candles", [])
                              if value.get("product_id") == feed.key.symbol), key=lambda item: int(item["start"]))
            width = feed.key.seconds * 1000
            current = int(time.time() * 1000) // width * width
            for value in candles:
                bar = make_bar(int(value["start"]) * 1000, (value["open"], value["high"], value["low"], value["close"], value["volume"]))
                if bar.timestamp != current:
                    continue
                if feed.forming and feed.forming.timestamp < current:
                    # The candle channel doesn't publish a close bit. Confirm from the
                    # authoritative REST bar before admitting the next forming candle.
                    closed = await load_series(feed.key.symbol, "CRYPTO", feed.key.timeframe, 3, fresh=True)
                    final = next((item for item in closed.bars if item.timestamp == feed.forming.timestamp), None)
                    if closed.source != feed.key.source or final is None:
                        raise InterruptedFeed("Coinbase final bar is not yet available.")
                    feed.candle(final, True)
                feed.candle(bar, False)
                if not feed.ready:
                    feed.flush()
                    feed.source_ready()


def equity_timing(feed, stamp, closed, now):
    if feed.key.timeframe == "1D" and stamp % DAY_MS:
        raise InterruptedFeed("Daily equity candles require UTC date labels.")
    span = bar_bounds((feed.key.market,), feed.key.timeframe, stamp)
    if not span or now < span[0] or (closed and now < span[1]):
        raise InterruptedFeed("Equity candle is outside the regular exchange session.")
    if feed.key.timeframe != "1D":
        # Check the class of the canonical opening rather than alignment with the UTC epoch.
        # Many markets open on the half hour or resume after a lunch break.
        opening = containing_bar((feed.key.market,), feed.key.timeframe, stamp)
        if opening is None or opening[0] != stamp:
            raise InterruptedFeed("Equity candle is not aligned to its exchange session.")
    return span


def equity_candle(feed, message, now):
    row = message["bar"]
    if len(row) != 6 or type(row[0]) is not int or row[0] % 1000 or type(message["closed"]) is not bool:
        raise InterruptedFeed("Invalid equity candle.")
    bar = make_bar(row[0], row[1:])
    equity_timing(feed, bar.timestamp, message["closed"], now)
    return bar


async def _equities(feed):
    """Normalized private upstream, preserving a single execution venue and raw price basis."""
    async with connect(settings.realtime_equity_ws, additional_headers={"Authorization": f"Bearer {settings.realtime_equity_bearer}"},
                       open_timeout=7, max_size=128_000, max_queue=32) as sock:
        await sock.send(json.dumps({"type": "subscribe", "symbol": feed.key.symbol, "market": feed.key.market,
                                    "timeframe": feed.key.timeframe, "count": HISTORY, "adjustment": "unadjusted"}))
        snapshot = json.loads(await asyncio.wait_for(sock.recv(), timeout=10))
        if snapshot["type"] != "snapshot" or snapshot["symbol"] != feed.key.symbol or snapshot["market"] != feed.key.market \
                or snapshot["timeframe"] != feed.key.timeframe or snapshot["adjustment"] != "unadjusted" \
                or not 1 <= len(snapshot["bars"]) <= HISTORY:
            raise InterruptedFeed("Equity history does not match its subscription.")
        forming = snapshot["forming"]
        now = int(time.time() * 1000)
        bars = [equity_candle(feed, {"bar": row, "closed": row[0] != forming}, now) for row in snapshot["bars"]]
        if any(a.timestamp >= b.timestamp for a, b in zip(bars, bars[1:])) or forming not in {None, bars[-1].timestamp}:
            raise InterruptedFeed("Equity history is not time-aligned.")
        series = StandardOHLCV(symbol=feed.key.symbol, market=feed.key.market, timeframe=feed.key.timeframe, bars=bars,
                               adjustment="unadjusted", source=feed.key.source, volume_unit="shares")
        seq = snapshot["seq"]
        if type(seq) is not int or seq < 0:
            raise InterruptedFeed("Invalid equity snapshot cursor.")
        feed.bootstrap(series, forming if forming is not None else bars[-1].timestamp + 1)
        feed.source_ready()
        while True:
            message = json.loads(await asyncio.wait_for(sock.recv(), timeout=25))
            if message.get("type") == "heartbeat":
                continue
            if message["type"] != "bar" or message["seq"] != seq + 1:
                raise InterruptedFeed("Equity feed sequence gap.")
            seq += 1
            feed.candle(equity_candle(feed, message, int(time.time() * 1000)), message["closed"])


async def _futu(feed, quotes):
    market, timeframe = feed.key.market, feed.key.timeframe
    symbol = futu.futu_symbol(market, feed.key.symbol)
    period, _ = futu.PERIODS[timeframe]
    async with quotes.connections, httpx.AsyncClient(timeout=8) as http, connect(
        futu.QUOTE_WS, open_timeout=7, ping_interval=20, ping_timeout=20, max_size=128_000, max_queue=32,
    ) as socket:
        async def authenticate(action):
            data = {"authorization": await quotes.bearer(http)}
            if action == "auth":
                data["auth_type"] = "oauth2"
            return await futu.command(socket, action, data=data)

        await authenticate("auth")
        pending = deque(await futu.command(socket, "subscribe", kline=[{"symbol": symbol, "period": period, "adjust": "none"}]))

        rows = [row for row in await quotes.candles(http, symbol, feed.key.timeframe, HISTORY) if row["code"] == symbol]
        end_label = timeframe != "1D" and futu.end_labeled(market, rows)
        now = int(time.time() * 1000)
        bars = [futu.candle_bar(market, timeframe, row, end_label) for row in rows]
        if not bars or any(a.timestamp >= b.timestamp for a, b in zip(bars, bars[1:])):
            raise futu.FutuError("Futu did not provide ordered history for the subscribed symbol.")
        for bar in bars:
            _, end = equity_timing(feed, bar.timestamp, False, now)
        last = bars[-1].timestamp
        markets = (feed.key.market,)
        forming = last if now < end + 3000 else last + 1
        series = StandardOHLCV(symbol=feed.key.symbol, market=feed.key.market, timeframe=feed.key.timeframe, bars=bars,
                                adjustment="unadjusted", source=feed.key.source, volume_unit="shares")
        feed.bootstrap(series, forming)
        feed.source_ready()
        refresh_at = time.monotonic() + 300

        async def settle():
            forming_bar = feed.forming
            rows = await quotes.candles(http, symbol, feed.key.timeframe, 6)
            for row in reversed(rows):
                if row["code"] != symbol:
                    continue
                final = futu.candle_bar(market, timeframe, row, end_label)
                if final.timestamp == forming_bar.timestamp and final.volume >= forming_bar.volume:
                    equity_timing(feed, final.timestamp, True, int(time.time() * 1000))
                    feed.candle(final, True)
                    return
            raise futu.FutuError("Futu has not published the final candle.")

        while True:
            now = int(time.time() * 1000)
            close_at = bar_bounds(markets, feed.key.timeframe, feed.forming.timestamp)[1] if feed.forming else None
            if close_at is not None and now >= close_at + 3000:
                await settle()
            if time.monotonic() >= refresh_at:
                pending.extend(await authenticate("refresh"))
                refresh_at = time.monotonic() + 300
            if pending:
                message = pending.popleft()
            else:
                timeout = refresh_at - time.monotonic()
                if close_at is not None:
                    timeout = min(timeout, (close_at + 3000 - int(time.time() * 1000)) / 1000)
                try:
                    message = json.loads(await asyncio.wait_for(socket.recv(), timeout=max(0.01, timeout)))
                except TimeoutError:
                    continue
            data = message.get("data") or {}
            if message.get("type") != "KLINE" or message.get("symbol") != symbol or \
                    data.get("period") != period or data.get("adjust", "none") != "none":
                continue
            for row in sorted(data.get("kl_list") or [], key=lambda row: row["time_ms"]):
                bar = futu.candle_bar(market, timeframe, row, end_label, pushed=True)
                equity_timing(feed, bar.timestamp, False, int(time.time() * 1000))
                prior = feed.latest_closed()
                if (prior and bar.timestamp <= prior.timestamp) or (feed.forming and bar.timestamp < feed.forming.timestamp):
                    continue
                if feed.forming and bar.timestamp > feed.forming.timestamp:
                    await settle()
                if not feed.forming or bar.volume >= feed.forming.volume:
                    feed.candle(bar, False)


async def stream_venue(feed, futu_quotes=None):
    async def micro_batch():
        while True:
            await asyncio.sleep(settings.realtime_batch_ms / 1000)
            if feed.ready:
                feed.flush()

    timer = asyncio.create_task(micro_batch())
    source = {"binance": _binance, "coinbase": _coinbase, "licensed_equities": _equities,
              "futu": partial(_futu, quotes=futu_quotes)}[feed.key.source]
    try:
        delay = 1
        while True:
            try:
                await source(feed)
            except (WebSocketException, httpx.HTTPError, OSError, TimeoutError, TypeError, ValueError, KeyError, RuntimeError) as error:
                delay = 1 if feed.ready else min(20, delay * 2)
                feed.pause()
                logger.debug("Realtime feed %s %s restarting (%s)", feed.key.source, feed.key.symbol, type(error).__name__)
                await asyncio.sleep(delay)
    finally:
        timer.cancel()
        await asyncio.gather(timer, return_exceptions=True)
