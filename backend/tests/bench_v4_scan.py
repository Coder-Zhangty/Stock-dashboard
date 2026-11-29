import asyncio
import json
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter

from app.schemas.research import ScanRequest
from app.services import research_scan as scan, research_store as store

ms = 300_000
start = 1_775_000_100_000
as_of = start + 500 * ms + 60_000
members = [("CRYPTO", f"FIXTURE-{row:05}", f"Fixture {row}") for row in range(5_000)]
request = ScanRequest(pool="crypto_usd", timeframe="5m", refresh_missing=False, factors=[
    {"indicator_id": "ma", "plot_id": "average", "params": {"length": 20, "method": "EMA"}, "operator": "gt", "threshold": 25},
    {"indicator_id": "atr", "plot_id": "atr", "operator": "gte", "threshold": .1},
    {"indicator_id": "rsi", "plot_id": "rsi", "operator": "gte", "threshold": 15},
    {"indicator_id": "macd", "plot_id": "histogram", "operator": "gt", "threshold": -10},
])


async def fixture_members(_):
    return members


async def measure():
    t = perf_counter()
    updates = [batch async for batch in scan.scan(request, None)]
    assert updates[-1].processed == 5_000 and updates[-1].unavailable == 0, updates[-1]
    return round((perf_counter() - t) * 1000, 2), sum(len(batch.matches) for batch in updates)


with TemporaryDirectory(prefix="trade-v4-scan-") as directory:
    store.ensure_storage = lambda: (str(Path(directory) / "fixture.sqlite"), directory)
    scan.universe = fixture_members
    scan.time = lambda: as_of / 1000
    with store._connect() as connection:
        connection.execute("""INSERT INTO bars
            SELECT 'CRYPTO','FIXTURE-' || lpad(s::VARCHAR, 5, '0'),'5m',? + i*300000,
            p-0.1,p+0.5,p-0.5,p,1000+i,'benchmark','unadjusted','base_asset',?
            FROM (SELECT s,i,80+s*0.01 + 3*sin(i*0.10) + i*0.05 AS p FROM range(5000) AS x(s)
                 CROSS JOIN range(500) AS y(i))""", [start, as_of])
    del connection
    cold, matches = asyncio.run(measure())
    warm = [asyncio.run(measure())[0] for _ in range(12)]
    print(json.dumps({"symbols": 5000, "bars": 500, "factors": 4, "matches": matches,
                      "cold_ms": cold, "warm_ms": warm, "warm_median_ms": median(warm)}))
