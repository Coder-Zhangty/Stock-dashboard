"""Columnar OHLCV cache used by the cross-sectional scanner."""
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from threading import RLock

import duckdb
import numpy as np
import pandas as pd

from app.core.database import ensure_storage
from app.schemas.market_series import OHLCVBar, StandardOHLCV
from app.services.indicator_clock import bar_bounds
from app.services.market_tensor import MarketTensor

LOCK = RLock()
TENSORS = OrderedDict()
GENERATION = 0


@dataclass(frozen=True)
class ScanSnapshot:
    tensor: MarketTensor
    closes: np.ndarray
    fetched_at: np.ndarray
    traded_volume: np.ndarray

    def refresh(self, history: StandardOHLCV, fetched_at: int) -> bool:
        row = self.tensor.indexes.get((history.market, history.symbol))
        if row is None:
            return True
        market = (history.market,)
        closed = [(bar, span[1]) for bar in history.bars
                  if (span := bar_bounds(market, history.timeframe, bar.timestamp)) is not None][-500:]
        size = len(closed)
        if size > self.tensor.values.shape[1]:
            return False
        values = np.asarray([(bar.open, bar.high, bar.low, bar.close, bar.volume) for bar, _ in closed]).reshape(size, 5)
        stamps = np.asarray([bar.timestamp for bar, _ in closed], dtype=np.int64)
        times = [close for _, close in closed]
        prior = self.tensor.lengths[row]
        overwrite = size == prior and size > 0 and stamps[-1] == self.tensor.timestamps[row, size - 1]
        append = size == prior + 1 and size > 0
        if (overwrite or append) and np.array_equal(self.tensor.timestamps[row, :size - 1], stamps[:-1]) \
                and np.array_equal(self.tensor.values[row, :size - 1], values[:-1]):
            self.tensor.update(history.market, history.symbol, closed[-1][0])
            self.closes[row, size - 1] = times[-1]
        else:
            self.tensor.lengths[row] = size
            self.tensor.timestamps[row, :size] = stamps
            self.tensor.values[row, :size] = values
            self.closes[row, :size] = times
            self.closes[row, size:] = np.iinfo(np.int64).max
        self.fetched_at[row] = fetched_at
        self.traded_volume[row] = history.volume_unit in {"shares", "base_asset"}
        return True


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
    global GENERATION
    rows = [
        (item.market, item.symbol, item.timeframe, bar.timestamp, bar.open, bar.high, bar.low, bar.close,
         bar.volume, item.source, item.adjustment, item.volume_unit, fetched_at)
        for item in series for bar in item.bars
    ]
    if not rows:
        return
    columns = "market symbol timeframe timestamp open high low close volume source adjustment volume_unit fetched_at".split()
    frame = pd.DataFrame(rows, columns=columns)
    database, _ = ensure_storage()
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
            accepted = set(conn.execute("SELECT DISTINCT market,symbol,timeframe FROM accepted").fetchall())
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        if accepted:
            GENERATION += 1
        for key, snapshot in list(TENSORS.items()):
            if key[0] == database and any(not snapshot.refresh(item, fetched_at) for item in series
                                         if key[1] == item.timeframe and (item.market, item.symbol, item.timeframe) in accepted):
                del TENSORS[key]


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


def get_tensor(keys: list[tuple[str, str]], timeframe: str) -> ScanSnapshot:
    """Read columns directly from DuckDB and reuse the resident snapshot on subsequent scans."""
    database, _ = ensure_storage()
    cache_key = (database, timeframe, tuple(keys))
    with LOCK:
        existing = TENSORS.get(cache_key)
        if existing is not None:
            TENSORS.move_to_end(cache_key)
            return existing
        revision = GENERATION
        with _connect() as conn:
            conn.register("universe", pd.DataFrame(keys, columns=["market", "symbol"]).assign(member=np.arange(len(keys))))
            rows = conn.execute("""SELECT member,timestamp,open,high,low,close,volume,fetched_at,volume_unit
                FROM bars JOIN universe USING (market, symbol)
                WHERE timeframe=? ORDER BY member,timestamp""", [timeframe]).fetchnumpy()

    member = rows["member"]
    stamps = rows["timestamp"]
    close_times = np.zeros(len(member), dtype=np.int64)
    markets = np.asarray([market for market, _ in keys])
    for market in np.unique(markets):
        selected = markets[member] == market
        dates, inverse = np.unique(stamps[selected], return_inverse=True)
        bounds = [bar_bounds((str(market),), timeframe, int(stamp)) for stamp in dates]
        close_times[selected] = np.asarray([span[1] if span else 0 for span in bounds], dtype=np.int64)[inverse]
    keep = close_times > 0
    member = member[keep]
    lengths = np.bincount(member, minlength=len(keys))
    offsets = lengths.cumsum() - lengths
    counts = np.minimum(lengths, 500)
    slot = np.arange(len(member)) - offsets[member] - (lengths - counts)[member]
    recent = slot >= 0
    rows_kept = np.flatnonzero(keep)[recent]
    member, slot = member[recent], slot[recent]
    shape = (len(keys), int(counts.max(initial=0)))
    values = np.empty((*shape, 5), dtype=np.float64)
    timestamps = np.zeros(shape, dtype=np.int64)
    closes = np.full(shape, np.iinfo(np.int64).max, dtype=np.int64)
    fetched = np.full(len(keys), -1, dtype=np.int64)
    traded_volume = np.zeros(len(keys), dtype=bool)
    for index, field in enumerate(("open", "high", "low", "close", "volume")):
        values[member, slot, index] = rows[field][rows_kept]
    timestamps[member, slot] = stamps[rows_kept]
    closes[member, slot] = close_times[rows_kept]
    tail = slot == counts[member] - 1
    fetched[member[tail]] = rows["fetched_at"][rows_kept[tail]]
    traded_volume[member[tail]] = np.isin(rows["volume_unit"][rows_kept[tail]], ("shares", "base_asset"))
    tensor = MarketTensor(values, timestamps, counts.astype(np.int32), {key: row for row, key in enumerate(keys)})
    snapshot = ScanSnapshot(tensor, closes, fetched, traded_volume)
    with LOCK:
        if revision == GENERATION:
            TENSORS[cache_key] = snapshot
            while len(TENSORS) > 2:
                TENSORS.popitem(last=False)
    return snapshot


def historical_rows(timeframe, before):
    """Stream a stable read-only result by instrument without holding the write lock during DTW."""
    from itertools import groupby

    with LOCK:
        with _connect() as conn:
            items = conn.execute("""SELECT market,symbol,timestamp,close,high,low,volume FROM bars
                WHERE timeframe=? AND timestamp<? ORDER BY market,symbol,timestamp""", [timeframe, before]).fetchall()
    for (market, symbol), rows in groupby(items, key=lambda item: item[:2]):
        yield market, symbol, [row[2:] for row in rows]
