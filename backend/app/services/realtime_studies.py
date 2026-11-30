"""Saved sandbox studies run on an independently bounded clock."""
import asyncio
import json
from contextlib import contextmanager
from dataclasses import dataclass, field
from time import monotonic

from app.services import indicator_studio

INTERVAL = .5
MAX_ENTRIES = 256
MAX_PER_OWNER = 12


@dataclass
class StudySlot:
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    started: float = -INTERVAL
    refs: int = 0
    response: tuple | None = None


class StudyPool:
    def __init__(self, calculate=None):
        self.entries = {}
        self.owners = {}
        self.workers = asyncio.Semaphore(4)
        self.calculate = calculate or self._calculate
        self.active = 0
        self.peak = 0

    @contextmanager
    def acquire(self, owner, instance, key):
        id_ = (owner, instance, key)
        now = monotonic()
        for saved, slot in tuple(self.entries.items()):
            if slot.refs == 0 and now - slot.started >= INTERVAL:
                del self.entries[saved]
        count = self.owners.get(owner, 0)
        if count >= MAX_PER_OWNER or id_ not in self.entries and len(self.entries) >= MAX_ENTRIES:
            raise ValueError("Live study capacity reached.")
        slot = self.entries.setdefault(id_, StudySlot())
        slot.refs += 1
        self.owners[owner] = count + 1
        try:
            yield slot
        finally:
            slot.refs -= 1
            if self.owners[owner] == 1:
                del self.owners[owner]
            else:
                self.owners[owner] -= 1

    @staticmethod
    async def _calculate(definition, series, params):
        values = await indicator_studio.evaluate_definition(definition, series, params)
        return indicator_studio._payload(definition, series.bars, values)

    async def update(self, slot, feed, definition, params):
        async with slot.lock:
            while (remaining := slot.started + INTERVAL - monotonic()) > 0:
                await asyncio.sleep(remaining)
            async with self.workers:
                key = (feed.epoch, feed.seq, definition.manifest.indicator_id, json.dumps(params, sort_keys=True))
                if slot.response and slot.response[0] == key:
                    return slot.response
                if not feed.ready or (series := feed.snapshot()) is None or not series.bars:
                    return None
                slot.started = monotonic()
                self.active += 1
                self.peak = max(self.peak, self.active)
                try:
                    payload = await self.calculate(definition, series, params)
                    slot.response = key, payload
                    return slot.response
                finally:
                    self.active -= 1


def packet(payload, *, cold):
    if cold:
        return payload.model_dump(exclude_none=True)
    return {
        "timestamps": payload.timestamps[-2:],
        "plots": {plot.id: plot.data[-2:] for plot in payload.plots},
    }
