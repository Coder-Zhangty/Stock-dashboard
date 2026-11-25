"""Poll provider candles for confirmed intraday changes; derive peers from observed sector members."""
import asyncio
import math
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from statistics import mean
from time import time

from app.core.database import get_db
from app.schemas.market_series import OHLCVBar
from app.schemas.research import RadarEvent, RadarFeed, SectorPeer, SectorPulse
from app.services import market_service, us_market_service
from app.services.indicator_clock import DAY_MS, confirmed_bars, session
from app.services.market_gateway import load_series

DEFAULT_SYMBOLS = [("CN", "600519"), ("CN", "300750"), ("CN", "601318"), ("US", "NVDA"),
                   ("US", "SPY"), ("US", "QQQ"), ("HK", "00700"), ("CRYPTO", "BTC-USD"), ("CRYPTO", "ETH-USD")]
SNAPSHOT = RadarFeed()
SECTOR_REFRESH_AT = 0.0


def utc_day(stamp):
    return datetime.fromtimestamp(stamp / 1000, timezone.utc).date()


def slot(market, stamp):
    day = utc_day(stamp)
    for idx, (start, end) in enumerate(session(market, day)):
        if start <= stamp < end:
            return day, (idx, stamp - start)
    return day, None


def detect(market, symbol, rows, minute_bars, volume_known=True):
    if len(rows) < 2:
        return []
    newest = rows[-1]
    day, segment = slot(market, newest.timestamp)
    if segment is None:
        return []
    old_volumes = {}
    highs = defaultdict(list)
    for bar in rows[:-1]:
        old_day, old_slot = slot(market, bar.timestamp)
        if old_day < day:
            highs[old_day].append(bar.high)
            if old_slot == segment and bar.volume > 0:
                old_volumes[old_day] = bar.volume
    baseline = list(old_volumes.values())[-10:]
    ratio = newest.volume / mean(baseline) if volume_known and len(baseline) >= 3 else None
    events = []
    base = {"market": market, "symbol": symbol, "timestamp": newest.timestamp + minute_bars * 60_000,
            "close": newest.close, "volume_ratio": ratio}
    last = rows[-2]
    delta = (newest.close / last.close - 1) * 100 if last.close > 0 else 0
    if ratio is not None and ratio >= 3:
        events.append(RadarEvent(**base, kind="volume", return_pct=delta))
    # Do not measure overnight gaps or missing candles as minute velocity.
    spans = (1, 3) if minute_bars == 1 else (5,)
    moves = []
    for span in spans:
        index = span // minute_bars
        if len(rows) > index and newest.timestamp - rows[-1 - index].timestamp == span * 60_000:
            previous = rows[-1 - index].close
            if previous > 0:
                moves.append((newest.close / previous - 1) * 100)
    if moves and abs(move := max(moves, key=abs)) >= 0.8:
        events.append(RadarEvent(**base, kind="velocity", return_pct=move))
    yesterday = max(highs, default=None)
    levels = ([max(highs[yesterday])] if yesterday else []) + ([max(bar.high for bar in rows[-21:-1])] if len(rows) >= 21 else [])
    if len(rows) >= 61:
        averages = [mean(bar.close for bar in rows[-length - 1:-1]) for length in (20, 40, 60)]
        if max(averages) / min(averages) <= 1.003:
            levels.append(max(averages))
    if ratio is not None and ratio >= 2:
        hit = [level for level in levels if last.close <= level < newest.close]
        if hit:
            events.append(RadarEvent(**base, kind="breakout", return_pct=delta, level=max(hit)))
    return events


def sector_pulse(sector, peers: list[SectorPeer], category="industry") -> SectorPulse | None:
    if len(peers) < 3:
        return None
    leader = max(peers, key=lambda peer: peer.change_pct)
    if leader.change_pct < 5:
        return None
    laggards = [peer for peer in peers if peer.symbol != leader.symbol and peer.amount >= 20_000_000
                and (peer.float_cap_cny or 0) >= 1_000_000_000 and 0 <= peer.change_pct <= min(2, leader.change_pct - 3)]
    return SectorPulse(sector=sector, category=category, leader=leader, average_pct=mean(item.change_pct for item in peers),
                       advancing_pct=sum(item.change_pct > 0 for item in peers) / len(peers) * 100, sample_size=len(peers),
                       laggards=sorted(laggards, key=lambda peer: peer.change_pct)[:8])


async def fetch_sectors():
    import akshare as ak

    async def fetch_kind(kind, catalog, members):
        boards = await asyncio.to_thread(catalog)
        candidates = boards[boards["涨跌幅"] >= 1.0].nlargest(3 if kind == "industry" else 2, "涨跌幅")
        return await asyncio.gather(*(fetch_board(board, kind, members) for board in candidates.to_dict("records")), return_exceptions=True)

    async def fetch_board(board, kind, members):
        frame = await asyncio.to_thread(members, symbol=board["板块代码"])
        peers = []
        for row in frame.to_dict("records"):
            try:
                metrics = [float(row[field]) for field in ("涨跌幅", "成交额")]
                if all(math.isfinite(value) for value in metrics):
                    peers.append(SectorPeer(symbol=str(row["代码"]), name=row["名称"], change_pct=metrics[0],
                                            amount=metrics[1], float_cap_cny=None))
            except (KeyError, TypeError, ValueError):
                continue
        candidates = [peer.symbol for peer in peers if 0 <= peer.change_pct <= 2 and peer.amount >= 20_000_000]
        quotes = await market_service._tencent_batch_quotes(candidates[:60]) if candidates else {}
        for peer in peers:
            cap = quotes.get(peer.symbol, {}).get("circulating_market_cap", 0)
            if cap and math.isfinite(cap):
                peer.float_cap_cny = cap * 100_000_000
        return sector_pulse(board["板块名称"], peers, kind)

    replies = await asyncio.gather(fetch_kind("industry", ak.stock_board_industry_name_em, ak.stock_board_industry_cons_em),
                                   fetch_kind("concept", ak.stock_board_concept_name_em, ak.stock_board_concept_cons_em),
                                   return_exceptions=True)
    if all(isinstance(reply, Exception) for reply in replies):
        raise ValueError("Sector sources unavailable")
    return [pulse for reply in replies if not isinstance(reply, Exception) for pulse in reply if isinstance(pulse, SectorPulse)]


async def refresh():
    global SNAPSHOT, SECTOR_REFRESH_AT
    now = int(time() * 1_000)
    with get_db() as conn:
        watched = conn.execute("SELECT code, market FROM watchlist ORDER BY rowid DESC LIMIT 20").fetchall()
    markets = {"SH": "CN", "SZ": "CN", "BJ": "CN", "CN": "CN", "HK": "HK", "US": "US", "CRYPTO": "CRYPTO"}
    members = dict.fromkeys([*DEFAULT_SYMBOLS, *((markets[row["market"]], row["code"]) for row in watched if row["market"] in markets)])
    active = [(market, symbol) for market, symbol in members if any(
        start <= now <= end + 10 * 60_000 for start, end in session(market, utc_day(now))
    )]
    quota = asyncio.Semaphore(6)

    async def observe(market, symbol):
        async with quota:
            try:
                async with asyncio.timeout(20):
                    if market in {"US", "HK"}:
                        provider = symbol if market == "US" else f"{int(symbol):04d}.HK"
                        data = await us_market_service.get_us_kline(provider, "1min", 1950)
                        rows = []
                        for bar in data:
                            day = utc_day(bar["timestamp"])
                            if not any(a <= bar["timestamp"] < b for a, b in session(market, day)) or bar["timestamp"] + 60_000 > now - 30_000:
                                continue
                            if min(bar["open"], bar["close"], bar["low"]) > 0:
                                rows.append(OHLCVBar(**bar))
                        if rows and now - rows[-1].timestamp < 180_000:
                            return detect(market, symbol, rows, 1)
                    series = await load_series(symbol, market, "5m", 500)
                    rows = [bar for bar, bounds in confirmed_bars(series, (market,), now - 30_000)]
                    if rows and now - rows[-1].timestamp < 15 * 60_000:
                        return detect(market, symbol, rows, 5, series.volume_unit in {"shares", "base_asset"})
            except Exception:
                return None
            return None

    batches = await asyncio.gather(*(observe(market, symbol) for market, symbol in active))
    recent = {(item.market, item.symbol, item.timestamp, item.kind): item for item in SNAPSHOT.events if item.timestamp > now - DAY_MS}
    for batch in batches:
        for item in batch or []:
            recent[item.market, item.symbol, item.timestamp, item.kind] = item
    sectors = SNAPSHOT.sectors
    sectors_updated_at = SNAPSHOT.sectors_updated_at
    if any(market == "CN" for market, _ in active) and time() - SECTOR_REFRESH_AT > 300:
        SECTOR_REFRESH_AT = time()
        try:
            sectors = await asyncio.wait_for(fetch_sectors(), timeout=15)
            sectors_updated_at = now
        except Exception:
            pass
    SNAPSHOT = RadarFeed(updated_at=now, sectors_updated_at=sectors_updated_at, requested=len(active), available=sum(batch is not None for batch in batches),
                         events=sorted(recent.values(), key=lambda item: -item.timestamp)[:120], sectors=sectors)
