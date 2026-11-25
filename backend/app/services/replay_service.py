"""Server-held historical snapshots; only the revealed prefix is sent to the chart."""
import asyncio
from collections import OrderedDict
from time import monotonic, time
from uuid import uuid4

from app.schemas.market_series import StandardOHLCV
from app.schemas.replay import ReplayAction, ReplayStart, ReplayUpdate
from app.services.indicator_backtest import PaperAccount
from app.services.indicator_clock import confirmed_bars
from app.services.market_gateway import load_series, series_markets

SESSION_TTL = 60 * 60
SESSIONS: OrderedDict = OrderedDict()


class ReplayNotFound(LookupError):
    pass


class ReplayConflict(RuntimeError):
    pass


class Replay:
    def __init__(self, owner: str | None, request: ReplayStart, series: StandardOHLCV, bounds: list, start: int):
        self.id = uuid4().hex
        self.owner = owner
        self.request = request
        self.series = series
        self.bounds = bounds
        self.start = start
        self.revision = 0
        self.last_access = monotonic()
        self.last_action: ReplayAction | None = None
        self.last_reply: ReplayUpdate | None = None
        self.tradable = series.market != "SYNTHETIC"
        self.reset()

    @property
    def bar(self):
        return self.series.bars[self.cursor]

    @property
    def can_step(self):
        return not self.finished and self.cursor + 1 < len(self.series.bars)

    def reset(self):
        self.account = PaperAccount(self.request.initial_cash, self.request.fee_bps, self.request.slippage_bps)
        self.cursor = self.start
        self.finished = False
        self.pending = self.stop = self.target = None
        self.account.mark(self.bar.timestamp, self.bar.close)

    def step(self):
        if not self.can_step:
            raise ValueError("No next confirmed bar")
        next_bar = self.series.bars[self.cursor + 1]
        if self.tradable and min(next_bar.open, next_bar.close, next_bar.low) <= 0:
            raise ValueError("The next bar cannot be used for simulated fills")
        self.cursor += 1
        bar = self.bar
        opening, closing = self.bounds[self.cursor]
        if self.pending:
            self.account.fill(self.pending, bar.open, bar.timestamp, opening, "open")
            self.pending = None
            if not self.account.quantity:
                self.stop = self.target = None
        if self.account.quantity:
            stop, target = self.stop, self.target
            if stop is not None and bar.open <= stop:
                self.account.fill("sell", bar.open, bar.timestamp, opening, "stop")
            elif target is not None and bar.open >= target:
                self.account.fill("sell", bar.open, bar.timestamp, opening, "target")
            elif stop is not None and bar.low <= stop:
                self.account.fill("sell", stop, bar.timestamp, closing, "stop")
            elif target is not None and bar.high >= target:
                self.account.fill("sell", target, bar.timestamp, closing, "target")
            if not self.account.quantity:
                self.stop = self.target = None
        self.account.mark(bar.timestamp, bar.close)
        self.finished = not self.can_step

    def trade(self, action: str):
        side, timing = action.split("_")
        if self.pending:
            raise ValueError("Cancel the pending order first")
        if (side == "buy" and (self.account.quantity or not self.account.cash)) or (side == "sell" and not self.account.quantity):
            raise ValueError("The current position does not support this order")
        if timing == "open":
            if not self.can_step:
                raise ValueError("No next confirmed bar")
            self.pending = side
        else:
            if any(fill.timestamp == self.bar.timestamp and fill.reason == "close" for fill in self.account.fills[-3:]):
                raise ValueError("Only one manual close fill is allowed per bar")
            self.account.fill(side, self.bar.close, self.bar.timestamp, self.bounds[self.cursor][1], "close")
            self.account.mark(self.bar.timestamp, self.bar.close)
            if side == "sell":
                self.stop = self.target = None

    def reply(self, replace=False, append=False):
        bars = self.series.bars[:self.cursor + 1] if replace else [self.bar] if append else []
        return ReplayUpdate(
            replay_id=self.id, revision=self.revision, replace=replace, bars=bars, cutoff=self.bar.timestamp,
            can_step=self.can_step, tradable=self.tradable, volume_unit=self.series.volume_unit,
            cash=self.account.cash, quantity=self.account.quantity, equity=self.account.points[-1].equity,
            pending=self.pending, stop=self.stop, target=self.target, fills=self.account.fills,
            report=self.account.report(self.series) if self.finished else None,
        )

    def apply(self, request: ReplayAction) -> ReplayUpdate:
        if request == self.last_action and self.last_reply is not None:
            return self.last_reply
        if request.revision != self.revision:
            raise ReplayConflict("The replay changed; retry the last action or start a new replay")
        action = request.action
        if action == "reset":
            self.reset()
        elif self.finished:
            raise ValueError("The replay has ended; reset to continue")
        elif action == "finish":
            self.pending = None
            self.finished = True
        elif action == "step":
            self.step()
        elif action == "cancel":
            if self.pending == "buy":
                self.stop = self.target = None
            self.pending = None
        elif not self.tradable:
            raise ValueError("This series is not a single tradable instrument")
        elif action == "risk":
            if not self.account.quantity and self.pending != "buy":
                raise ValueError("Open a position or queue a buy before setting stop and target")
            if (request.stop is not None and request.stop >= self.bar.close) or (request.target is not None and request.target <= self.bar.close):
                raise ValueError("The stop must be below, and the target above, the revealed close")
            self.stop, self.target = request.stop, request.target
        else:
            self.trade(action)
        self.revision += 1
        self.last_action = request
        self.last_reply = self.reply(replace=action == "reset", append=action == "step")
        return self.last_reply


async def start_replay(owner: str | None, request: ReplayStart) -> ReplayUpdate:
    as_of = int(time() * 1000)
    markets = series_markets(request.symbol, request.market)
    options = {"adjustment": request.adjustment} if request.adjustment else {}
    series = await load_series(request.symbol, request.market, request.timeframe, 390, fresh=True, **options)
    known = await asyncio.to_thread(confirmed_bars, series, markets, as_of)
    visible_count = sum(bar.timestamp <= request.cutoff for bar, _ in known)
    if not visible_count:
        raise ValueError("The selected cutoff precedes available confirmed history")
    visible, bounds = zip(*known, strict=True)
    if visible_count == len(visible):
        raise ValueError("Pick an earlier bar with at least one subsequent confirmed bar")
    snapshot = series.model_copy(update={"bars": list(visible)})
    replay = Replay(owner, request, snapshot, list(bounds), visible_count - 1)
    if min(replay.bar.open, replay.bar.close, replay.bar.low) <= 0:
        replay.tradable = False
    since = monotonic() - SESSION_TTL
    while SESSIONS and (len(SESSIONS) >= 128 or next(iter(SESSIONS.values())).last_access < since):
        SESSIONS.popitem(last=False)
    SESSIONS[replay.id] = replay
    return replay.reply(replace=True)


def act(owner: str | None, action: ReplayAction) -> ReplayUpdate:
    replay = SESSIONS.get(action.replay_id)
    if not replay or replay.owner != owner or monotonic() - replay.last_access > SESSION_TTL:
        raise ReplayNotFound("This replay has expired or is unavailable")
    replay.last_access = monotonic()
    SESSIONS.move_to_end(replay.id)
    return replay.apply(action)
