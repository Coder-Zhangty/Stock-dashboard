"""Construct complete candles from real provider OHLCV, without filling missing observations."""
from datetime import datetime, timezone

from app.schemas.market_series import MINUTES, MONTHS, Market, OHLCVBar, Timeframe
from app.services.indicator_clock import DAY_MS, EPOCH, calendar_end, calendar_label, containing_bar


def source_count(timeframe: Timeframe, base: Timeframe, count: int) -> int:
    if base in MINUTES:
        width = MINUTES[timeframe] // MINUTES[base]
    elif base in MONTHS:
        width = MONTHS[timeframe] // MONTHS[base]
    else:
        width = 7 if timeframe == "1W" else MONTHS[timeframe] * 31
    # Include the two edge buckets, which may be incomplete, without unbounded provider paging.
    return min(1_200, (count + 2) * width)


def aggregate_bars(
    bars: list[OHLCVBar], market: Market, timeframe: Timeframe, base: Timeframe, as_of: int,
) -> list[OHLCVBar]:
    by_time = {bar.timestamp: bar for bar in bars}
    buckets: dict[int, int] = {}
    for stamp in by_time:
        if base in MINUTES:
            bounds = containing_bar((market,), timeframe, stamp)
            if bounds is not None:
                buckets[bounds[0]] = bounds[1]
        else:
            day = datetime.fromtimestamp(stamp / 1000, timezone.utc).date()
            label = calendar_label(day, timeframe)
            buckets[(label - EPOCH).days * DAY_MS] = (calendar_end(label, timeframe) - EPOCH).days * DAY_MS

    result = []
    for start, end in sorted(buckets.items()):
        if end > as_of:
            continue
        if base in MONTHS:
            day = datetime.fromtimestamp(start / 1000, timezone.utc).date()
            expected = []
            for _ in range(MONTHS[timeframe] // MONTHS[base]):
                expected.append((day - EPOCH).days * DAY_MS)
                day = calendar_end(day, base)
        else:
            step = MINUTES[base] * 60_000 if base in MINUTES else DAY_MS
            expected = range(start, end, step)
        if not all(stamp in by_time for stamp in expected):
            continue
        children = [by_time[stamp] for stamp in expected]
        result.append(OHLCVBar(
            timestamp=start, open=children[0].open, high=max(bar.high for bar in children),
            low=min(bar.low for bar in children), close=children[-1].close, volume=sum(bar.volume for bar in children),
        ))
    return result
