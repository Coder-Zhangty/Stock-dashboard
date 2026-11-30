"""Run the actual AST subprocess pool with 200 independent live subscriptions."""
import argparse
import asyncio
from contextlib import suppress
from statistics import median
from time import monotonic, time
from uuid import uuid4

import psutil

from app.services import indicator_studio as studio
from app.schemas.market_series import OHLCVBar, StandardOHLCV
from app.services.indicator_engine import validate_params
from app.services.indicator_process import indicator_workers
from app.services.realtime_market import Feed, feed_key
from app.services.realtime_studies import INTERVAL, StudyPool, packet


async def benchmark(users, seconds):
    target = feed_key("BTC-USDT", "CRYPTO", "5m")
    interval = target.seconds * 1000
    start = int(time() * 1000) // interval * interval
    def point(stamp, offset=0):
        close = 120 + offset / 100
        return OHLCVBar(timestamp=stamp, open=120, high=max(121, close), low=118, close=close, volume=80 + offset)

    feed = Feed(1, target)
    snapshot = StandardOHLCV(symbol=target.symbol, market="CRYPTO", timeframe=target.timeframe,
                             source=target.source, volume_unit="base_asset", adjustment="unadjusted",
                             bars=[point(start - interval * i, i % 100) for i in range(390, 0, -1)])
    feed.bootstrap(snapshot, start)
    feed.source_ready()
    server = psutil.Process()
    measures = []
    starts = {}
    completed = [0] * users
    minimum = INTERVAL
    last_cpu = {}
    peak_processes = 0
    total_worker_cpu = 0.

    async def ticks():
        index = 0
        while True:
            feed.candle(point(start, index % 100), False)
            feed.flush()
            index += 1
            await asyncio.sleep(.01)

    async with indicator_workers():
        definition = await studio.prepare_definition(studio.EXAMPLE, "fixture", feed.snapshot())
        params = validate_params(definition.manifest, {})
        throttle = StudyPool()

        async def simulate(user):
            nonlocal minimum
            with throttle.acquire(f"owner_{user}", f"instance_{uuid4().hex}", target) as slot:
                stamp = -1
                while monotonic() < finish:
                    changed = feed.changed
                    reply = await throttle.update(slot, feed, definition, params)
                    if reply:
                        (epoch, seq, _, _), value = reply
                        if stamp != seq:
                            stamp = seq
                            data = packet(value, cold=completed[user] == 0)
                            if completed[user]:
                                assert len(data["timestamps"]) == 2
                                minimum = min(minimum, slot.started - starts[user])
                            starts[user] = slot.started
                            completed[user] += 1
                    with suppress(TimeoutError):
                        await asyncio.wait_for(changed.wait(), timeout=.6)

        async def measure():
            nonlocal peak_processes, total_worker_cpu
            while monotonic() < finish:
                children = server.children()
                peak_processes = max(peak_processes, len(children))
                rss = 0
                for child in children:
                    with child.oneshot(), suppress(psutil.NoSuchProcess):
                        rss += child.memory_info().rss
                        cpu = child.cpu_times()
                        used = cpu.user + cpu.system
                        total_worker_cpu += max(0., used - last_cpu.get(child.pid, 0.))
                        last_cpu[child.pid] = used
                measures.append(rss / 1024 ** 2)
                await asyncio.sleep(.25)

        begin = monotonic()
        finish = begin + seconds
        ticker = asyncio.create_task(ticks())
        try:
            await asyncio.gather(measure(), *(simulate(i) for i in range(users)))
        finally:
            ticker.cancel()
            await asyncio.gather(ticker, return_exceptions=True)
        elapsed = monotonic() - begin
        print(f"{users} concurrent simulated owners, {sum(completed)} calculations, "
              f"{peak_processes} subprocesses / {throttle.peak} scheduler slots; min interval {minimum * 1000:.1f} ms; "
              f"peak {max(measures):.1f} MiB RSS, settled median {median(measures[len(measures)//2:]):.1f} MiB; "
              f"worker CPU ~{total_worker_cpu / elapsed:.2f} cores; residual waiters {len(throttle.owners)}")
        assert min(completed) >= 2, min(completed)
        assert not throttle.owners and throttle.active == 0
        assert peak_processes <= 4 and throttle.peak <= 4 and minimum >= .499
    assert not server.children()


if __name__ == "__main__":
    command = argparse.ArgumentParser(description=__doc__)
    command.add_argument("--users", type=int, default=200, choices=range(1, 257), metavar="[1,256]")
    command.add_argument("--seconds", type=int, default=20)
    args = command.parse_args()
    asyncio.run(benchmark(args.users, args.seconds))
