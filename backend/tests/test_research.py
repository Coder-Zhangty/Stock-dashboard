import asyncio
from datetime import datetime

import pytest

from app.core import database
from app.schemas.market_series import OHLCVBar, StandardOHLCV
from app.schemas.research import AttributionRequest, ScanRequest, SectorPeer, TimelineEvent
from app.services import research_events, research_radar, research_scan, research_store

DAY = 86_400_000
START = 1_767_225_600_000  # 2026-01-01


def bar(stamp, close, volume=100, opening=None):
    opening = close if opening is None else opening
    return OHLCVBar(timestamp=stamp, open=opening, high=max(opening, close) + 0.1,
                    low=min(opening, close) - 0.1, close=close, volume=volume)


def history(bars, source="fixture"):
    return StandardOHLCV(symbol="BTC-USD", market="CRYPTO", timeframe="1D",
                         bars=bars, adjustment="unadjusted", source=source, volume_unit="base_asset")


def test_scan_filters_confirmed_data_and_reuses_columnar_snapshot(tmp_path, monkeypatch):
    monkeypatch.setattr(database.settings, "database_url", str(tmp_path / "test.sqlite"))
    monkeypatch.setattr(database.settings, "upload_dir", str(tmp_path / "uploads"))
    observed = history([bar(START + i * DAY, 100 + i) for i in range(6)] + [bar(START + 6 * DAY, 10_000)])
    as_of = START + 6 * DAY + 60_000
    monkeypatch.setattr(research_scan, "time", lambda: as_of / 1000)
    calls = []

    async def load(*args, **kwargs):
        calls.append((args, kwargs))
        return observed

    monkeypatch.setattr(research_scan, "load_series", load)
    request = ScanRequest(
        symbols=[{"symbol": "BTC-USD", "market": "CRYPTO", "timeframe": "1D"}],
        factors=[
            {"indicator_id": "ma", "plot_id": "average", "operator": "lt", "threshold": 107, "params": {"length": 2}},
            {"indicator_id": "volume", "plot_id": "volume", "operator": "gte", "threshold": 100},
        ],
    )

    async def run(refresh_missing):
        query = request.model_copy(update={"refresh_missing": refresh_missing})
        return [update async for update in research_scan.scan(query, None)]

    first = asyncio.run(run(True))
    second = asyncio.run(run(False))
    assert first == second
    assert first[1].matches[0].values == [104.5, 100.0]
    assert first[1].matches[0].confirmed_at == START + 6 * DAY
    assert len(calls) == 1 and calls[0][1]["fresh"]
    research_store.put([history([bar(START, 42)], "older")], as_of - 60_000)
    cached = research_store.get([("CRYPTO", "BTC-USD")], "1D", as_of - DAY, as_of)
    assert cached["CRYPTO", "BTC-USD"].source == "fixture"
    assert cached["CRYPTO", "BTC-USD"].bars[-1].close == 105
    keys = [("CRYPTO", "BTC-USD")]
    resident = research_store.get_tensor(keys, "1D")
    revised = history(observed.bars[:5] + [bar(START + 5 * DAY, 106, 145)])
    research_store.put([revised], as_of)
    assert research_store.get_tensor(keys, "1D") is resident
    assert resident.tensor.values[0, 5, 3:].tolist() == [106, 145]
    assert asyncio.run(run(False))[1].matches[0].values == [105.0, 145.0]


def test_radar_uses_same_session_slot_without_current_volume_in_baseline():
    minute = 60_000
    bars = [bar(START + i * DAY + 30 * minute, 101, 100) for i in range(3)]
    bars += [bar(START + 3 * DAY + 29 * minute, 100), bar(START + 3 * DAY + 30 * minute, 102, 350)]
    found = research_radar.detect("CRYPTO", "BTC-USD", bars, 1)
    assert {event.kind for event in found} == {"volume", "velocity", "breakout"}
    assert all(event.volume_ratio == 3.5 for event in found)
    peer = lambda symbol, change, turnover, cap: SectorPeer(symbol=symbol, name=symbol, change_pct=change,
                                                           amount=turnover, float_cap_cny=cap)
    pulse = research_radar.sector_pulse("sector", [
        peer("leader", 7, 20e6, None), peer("lag", 1, 25e6, 2e9),
        peer("thin", 1, 10e6, 2e9), peer("unknown", 0, 25e6, None),
    ])
    assert pulse.sample_size == 4 and [item.symbol for item in pulse.laggards] == ["lag"]


def test_event_study_does_not_use_incomplete_forward_window():
    rows = [bar(START + i * DAY, 100 + i) for i in range(11)]
    rows[3] = bar(START + 3 * DAY, 102, opening=106)
    series = history(rows)
    events = [
        TimelineEvent(id="known", timestamp=START + int(2.5 * DAY), kind="earnings", precision="minute",
                      importance="high", title="Known release", actual=2, estimate=1, source="fixture"),
        TimelineEvent(id="late", timestamp=START + int(5.5 * DAY), kind="earnings", precision="minute",
                      importance="high", title="Later release", actual=2, estimate=1, source="fixture"),
    ]
    result = research_events.study(events, series, START + 9 * DAY)
    assert len(result) == 1
    assert result[0].kind == "earnings_beat" and result[0].completed == 1
    assert result[0].average_gap == pytest.approx(106 / 102 - 1)
    assert result[0].fade_rate == 1
    assert result[0].median_five_day_return == pytest.approx(107 / 102 - 1)


def test_attribution_filters_post_close_and_date_only_items(monkeypatch):
    def event(id, stamp, precision):
        return TimelineEvent(id=id, timestamp=stamp, precision=precision, kind="announcement",
                             title=id, importance="high", source="fixture")

    end = START + DAY

    async def sources(*args):
        return [event("previous", end - 20, "minute"), event("future", end + 20, "minute"),
                event("date-only", START, "date")], []

    async def ai(prompt, max_tokens):
        assert "previous" in prompt and "future" not in prompt and "date-only" not in prompt
        return "相关公告与行情时间相近，不能确定因果。"

    monkeypatch.setattr(research_events, "time", lambda: (end + DAY) / 1000)
    monkeypatch.setattr(research_events, "source_events", sources)
    monkeypatch.setattr(research_events, "local_news", lambda *args: [])
    monkeypatch.setattr(research_events, "_ai_chat", ai)
    request = AttributionRequest(symbol="BTC-USD", market="CRYPTO", timeframe="1D", timestamp=START)
    reply = asyncio.run(research_events.attribute(request))
    assert reply.status == "ok" and [item.id for item in reply.evidence] == ["previous"]


def test_release_schedules_respect_us_daylight_saving_and_indeterminate_dates():
    raw = "BEGIN:VEVENT\nDTSTART;TZID=US-Eastern:20260311T083000\nSUMMARY:Consumer Price Index\nEND:VEVENT"
    result = research_events.bls_events(raw)
    assert result[0].timestamp == int(datetime.fromisoformat("2026-03-11T12:30:00+00:00").timestamp() * 1000)
    raw = '<a href="/diaochatongjisi/116219/116225/2026110416143085995/index.html">2026年前三季度社会融资规模</a>'
    result = research_events.pboc_events(raw)
    assert result[0].precision == "date" and result[0].source == "PBOC"
