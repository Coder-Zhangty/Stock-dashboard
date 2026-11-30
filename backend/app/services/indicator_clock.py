"""Confirmation bounds for market data. Calendar labels are never treated as close times."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from functools import lru_cache
from itertools import product

import exchange_calendars
import numpy as np
import pandas as pd

from app.schemas.market_series import CALENDAR_TIMEFRAMES, MINUTES, MONTHS, Market, OHLCVBar, StandardOHLCV, Timeframe

DAY_MS = 86_400_000
TIMEFRAME_ORDER = (*MINUTES, *CALENDAR_TIMEFRAMES)
EXCHANGES = {"CN": "XSHG", "HK": "XHKG", "US": "XNYS"}
EPOCH = date(1970, 1, 1)


@lru_cache(maxsize=3)
def _calendar(market: Market):
    return exchange_calendars.get_calendar(EXCHANGES[market])


@lru_cache(maxsize=16_384)
def session(market: Market, day: date) -> tuple[tuple[int, int], ...]:
    if market == "CRYPTO":
        start = (day - EPOCH).days * DAY_MS
        return ((start, start + DAY_MS),)
    schedule = _calendar(market).schedule
    key = pd.Timestamp(day)
    if key not in schedule.index:
        return ()
    row = schedule.loc[key]
    opening, closing = (int(row[field].value // 1_000_000) for field in ("open", "close"))
    if pd.isna(row["break_start"]):
        return ((opening, closing),)
    return ((opening, int(row["break_start"].value // 1_000_000)),
            (int(row["break_end"].value // 1_000_000), closing))


def calendar_label(day: date, timeframe: Timeframe) -> date:
    if timeframe == "1W":
        return day - timedelta(days=day.weekday())
    if timeframe in MONTHS:
        return day.replace(month=(day.month - 1) // MONTHS[timeframe] * MONTHS[timeframe] + 1, day=1)
    return day


def calendar_end(label: date, timeframe: Timeframe) -> date:
    if timeframe in MONTHS:
        month = label.month - 1 + MONTHS[timeframe]
        return date(label.year + month // 12, month % 12 + 1, 1)
    return label + timedelta(days=7 if timeframe == "1W" else 1)


@lru_cache(maxsize=8192)
def bar_bounds(markets: tuple[Market, ...], timeframe: Timeframe, timestamp: int) -> tuple[int, int] | None:
    day = datetime.fromtimestamp(timestamp / 1000, timezone.utc).date()
    if timeframe in MINUTES:
        ends = []
        for market in markets:
            segment = next((end for start, end in session(market, day) if start <= timestamp < end), None)
            if segment is None:
                return None
            ends.append(min(segment, timestamp + MINUTES[timeframe] * 60_000))
        return timestamp, max(ends)

    end = calendar_end(day, timeframe)
    # Refuse periods that extend beyond an authoritative holiday schedule.
    for market in markets:
        if market == "CRYPTO":
            continue
        calendar = _calendar(market)
        if day < calendar.first_session.date() or end - timedelta(days=1) > calendar.last_session.date():
            return None
    first_open = None
    last_close = None
    while day < end:
        sessions = [session(market, day) for market in markets]
        if first_open is None and all(sessions):
            first_open = max(segments[0][0] for segments in sessions)
        for segments in sessions:
            if segments:
                last_close = max(last_close or 0, segments[-1][1])
        day += timedelta(days=1)
    return (first_open, last_close) if first_open is not None and last_close is not None else None


def confirmed_bars(series: StandardOHLCV, markets: tuple[Market, ...], as_of: int) -> list[tuple[OHLCVBar, tuple[int, int]]]:
    return [(bar, span) for bar in series.bars
             if (span := bar_bounds(markets, series.timeframe, bar.timestamp)) and span[1] <= as_of]


def containing_bar(markets: tuple[Market, ...], timeframe: Timeframe, stamp: int) -> tuple[int, int] | None:
    day = datetime.fromtimestamp(stamp / 1000, timezone.utc).date()
    if timeframe in MINUTES:
        segment_bounds = [next(((start, end) for start, end in session(market, day) if start <= stamp < end), None)
                          for market in markets]
        if any(span is None for span in segment_bounds):
            return None
        start = max(span[0] for span in segment_bounds)
        end = min(span[1] for span in segment_bounds)
        width = MINUTES[timeframe] * 60_000
        opening = start + (stamp - start) // width * width
        return opening, min(end, opening + width)
    return bar_bounds(markets, timeframe, (calendar_label(day, timeframe) - EPOCH).days * DAY_MS)


def missing_open(markets: tuple[Market, ...], timeframe: Timeframe, after: int, before: int) -> bool:
    """Tell an expected observation from a legitimate lunch, holiday, or overnight gap."""
    opening = datetime.fromtimestamp(after / 1000, timezone.utc).date()
    closing = datetime.fromtimestamp(before / 1000, timezone.utc).date()
    while opening <= closing:
        if timeframe in MINUTES:
            width = MINUTES[timeframe] * 60_000
            for spans in product(*(session(market, opening) for market in markets)):
                start = max(left for left, _ in spans)
                end = min(right for _, right in spans)
                first = start + max(0, (after - start + width - 1) // width) * width
                if first < min(end, before):
                    return True
        elif opening == calendar_label(opening, timeframe):
            span = bar_bounds(markets, timeframe, (opening - EPOCH).days * DAY_MS)
            if span and after <= span[0] < before:
                return True
        opening += timedelta(days=1)
    return False


def align_confirmed(lower_opens: list[int | None], higher_closes: list[int], values: np.ndarray) -> np.ndarray:
    """As-of join against actual close times; equality is available to the *next* bar."""
    output = np.full(len(lower_opens), np.nan)
    if not higher_closes:
        return output
    opens = np.asarray([value if value is not None else -1 for value in lower_opens], dtype=np.int64)
    indices = np.searchsorted(higher_closes, opens, side="right") - 1
    valid = indices >= 0
    output[valid] = values[indices[valid]]
    return output
