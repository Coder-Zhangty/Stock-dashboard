"""Columnar OHLCV cache used by the cross-sectional scanner."""
from pathlib import Path
from threading import RLock

import duckdb
import pandas as pd

from app.core.database import ensure_storage
from app.schemas.market_series import OHLCVBar, StandardOHLCV

LOCK = RLock()


def _connect():
    db, _ = ensure_storage()
    path = Path(db).with_suffix(".research.duckdb")
    connection = duckdb.connect(str(path), config={"threads": "2"})
    connection.execute("""CREATE TABLE IF NOT EXISTS bars (
        market VARCHAR, symbol VARCHAR, timeframe VARCHAR, timestamp BIGINT,
        open DOUBLE, high DOUBLE, low DOUBLE, close DOUBLE, volume DOUBLE,
        source VARCHAR, adjustment VARCHAR, volume_unit VARCHAR, fetched_at BIGINT,
        PRIMARY KEY (market, symbol, timeframe, timestamp)
    )""")
    return connection


def put(series: list[StandardOHLCV], fetched_at: int):
    rows = [
        (item.market, item.symbol, item.timeframe, bar.timestamp, bar.open, bar.high, bar.low, bar.close,
         bar.volume, item.source, item.adjustment, item.volume_unit, fetched_at)
        for item in series for bar in item.bars
    ]
    if not rows:
        return
    columns = "market symbol timeframe timestamp open high low close volume source adjustment volume_unit fetched_at".split()
    frame = pd.DataFrame(rows, columns=columns)
    with LOCK, _connect() as conn:
        conn.register("incoming", frame)
        conn.execute("BEGIN")
        try:
            # Replace each series as one snapshot; never splice different adjustments or sources.
            conn.execute("""CREATE TEMP TABLE accepted AS SELECT i.* FROM incoming i
                LEFT JOIN (SELECT market,symbol,timeframe,max(fetched_at) AS newest FROM bars GROUP BY ALL) b
                USING (market,symbol,timeframe) WHERE b.newest IS NULL OR i.fetched_at >= b.newest""")
            conn.execute("""DELETE FROM bars USING (SELECT DISTINCT market,symbol,timeframe FROM accepted) i
                WHERE bars.market=i.market AND bars.symbol=i.symbol AND bars.timeframe=i.timeframe""")
            conn.execute("INSERT INTO bars SELECT * FROM accepted")
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise


def get(keys: list[tuple[str, str]], timeframe: str, min_fetched_at: int, max_fetched_at: int) -> dict:
    frame = pd.DataFrame(keys, columns=["market", "symbol"])
    with LOCK, _connect() as conn:
        conn.register("universe", frame)
        rows = conn.execute("""SELECT b.* FROM bars b JOIN universe u USING (market, symbol)
            WHERE timeframe=? AND fetched_at BETWEEN ? AND ? ORDER BY market,symbol,timestamp""",
            [timeframe, min_fetched_at, max_fetched_at]).fetchall()
    grouped = {}
    for market, symbol, period, stamp, opening, high, low, close, volume, source, adjustment, unit, _ in rows:
        key = (market, symbol)
        if key not in grouped:
            grouped[key] = StandardOHLCV(market=market, symbol=symbol, timeframe=period, source=source,
                                         adjustment=adjustment, volume_unit=unit, bars=[])
        grouped[key].bars.append(OHLCVBar(timestamp=stamp, open=opening, high=high, low=low, close=close, volume=volume))
    return grouped


def historical_rows(timeframe, before):
    """Stream a stable read-only result by instrument without holding the write lock during DTW."""
    from itertools import groupby

    with LOCK:
        with _connect() as conn:
            items = conn.execute("""SELECT market,symbol,timestamp,close,high,low,volume FROM bars
                WHERE timeframe=? AND timestamp<? ORDER BY market,symbol,timestamp""", [timeframe, before]).fetchall()
    for (market, symbol), rows in groupby(items, key=lambda item: item[:2]):
        yield market, symbol, [row[2:] for row in rows]
