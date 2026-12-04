"""External observations on the chart, aligned to first known time rather than period end."""
import asyncio
from bisect import bisect_left, bisect_right
from datetime import UTC, date, datetime, timedelta

from app.core.config import settings
from app.schemas.indicator import IndicatorInput, IndicatorManifest, PlotSpec
from app.schemas.market_series import MINUTES
from app.services import institutional_store as data, knowledge_store, market_sentiment
from app.services import research_center_finance as finance, research_center_macro as macro
from app.services.indicator_clock import bar_bounds
from app.services.market_gateway import series_markets

CALENDAR = ["1D", "1W", "1M"]
LABELS = {
    "US.TREASURY.2Y": "美债收益率 2 年", "US.TREASURY.10Y": "美债收益率 10 年", "US.TREASURY.10Y2Y": "美债 10Y–2Y 利差",
    "US.FED.RRP": "美联储隔夜逆回购", "US.FED.ASSETS": "美联储总资产",
    "GLOBAL.WTI": "WTI 原油现货", "GLOBAL.BRENT": "布伦特原油现货", "GLOBAL.COPPER": "全球铜价基准",
    "CN.PMI.MANUFACTURING": "中国制造业 PMI", "CN.CPI.YOY": "中国 CPI 同比",
}
SENTIMENT = {
    "sent_market_fear_greed": ("市场恐贪分数", "Market fear and greed", "line"),
    "sent_social_buzz": ("社交热度脉冲", "Social buzz pulses", "histogram"),
    "sent_ticker_polarity": ("个股舆情情绪", "Ticker news sentiment", "line"),
    "sent_market_breadth": ("市场上涨家数占比", "Market breadth", "line"),
    "sent_divergence": ("情绪顶背离", "Sentiment bearish divergence", "segments"),
    "sent_regimes": ("极端情绪区间", "Extreme sentiment regimes", "zones"),
}


def code_id(code):
    return "edb_" + code.lower().replace(".", "_").replace("-", "_")


def manifests():
    for code in macro.REGISTRY:
        item = macro.descriptor(code)
        common = dict(
            indicator_id=code_id(code), name=LABELS.get(code, item["title"]),
            name_en=item["title"], execution="server", category="Macro & EDB", subcategory=item["theme"],
            provider=item["source"], aliases=[code], description=f'{item["unit"]} · observable release only',
            description_en=f'{item["unit"]} · observable release only', timeframes=CALENDAR,
        )
        yield IndicatorManifest(
            **common, overlay=True, inputs=[IndicatorInput(id="pane", label="绘图区", label_en="Pane",
                type="select", default="sub", options=["sub", "main"])],
            plots=[PlotSpec(id="value", title=item["unit"], type="line", pane="sub_1", color="#4c89ff")],
        )
    for id_, (zh, en, kind) in SENTIMENT.items():
        overlay = kind in {"zones", "segments"}
        plots = [PlotSpec(id="value", title=en, type=kind, pane="main" if overlay else "sub_1", color="#5b8cff")]
        inputs = []
        if id_ == "sent_regimes":
            plots = [PlotSpec(id="fear", title="Extreme fear", type="zones", pane="main", color="#26a569"),
                      PlotSpec(id="greed", title="Extreme greed", type="zones", pane="main", color="#d54747")]
        elif id_ == "sent_divergence":
            plots = [PlotSpec(id="value", title=en, type="segments", pane="main", color="#eb8559"),
                     PlotSpec(id="confirmed", title=en, type="marker", pane="main", color="#eb8559",
                              position="aboveBar", shape="arrowDown", text="Bearish divergence"),
                     PlotSpec(id="sentiment", title="Sentiment / breadth", type="line", pane="sub_1", color="#5b8cff"),
                     PlotSpec(id="divergence", title=en, type="segments", pane="sub_1", color="#eb8559")]
            inputs = [IndicatorInput(id="basis", label="背离基准", label_en="Basis", type="select",
                                     default="polarity", options=["polarity", "breadth"])]
        periods = [*MINUTES, *CALENDAR] if id_ in {"sent_social_buzz", "sent_ticker_polarity", "sent_divergence"} else CALENDAR
        yield IndicatorManifest(indicator_id=id_, name=zh, name_en=en, overlay=overlay, execution="server",
                                category="Sentiment", subcategory="Behaviour", provider="Trade Dashboard",
                                timeframes=periods, inputs=inputs, plots=plots)


def enabled(entry):
    if entry.category == "Macro & EDB":
        return "institutional" in finance.features()
    if entry.category == "Sentiment":
        return "sentiment" in finance.features()
    return True


def aligned(values, ends):
    """At each close read only the most recent observation available at that close."""
    offset, last = 0, None
    output = []
    for end in ends:
        if end is None:
            output.append(None)
            continue
        while offset < len(values) and values[offset][0] <= end:
            reading = values[offset]
            if last is None or reading[1] >= last[1]:
                last = reading
            offset += 1
        output.append(last[2] if last else None)
    return output


def overlays(entry, history, values, ends):
    bars = history.bars
    if entry.indicator_id == "sent_regimes":
        return {regime: [
            {"start": bar.timestamp, "end": bar.timestamp, "first": bar.high, "second": bar.low}
            if ends[i] is not None and values[i] is not None and direction * (values[i] - threshold) > 0 else None
            for i, bar in enumerate(bars)
        ] for regime, direction, threshold in (("fear", -1, 20), ("greed", 1, 80))}
    if entry.indicator_id == "sent_divergence":
        price_segments = [None] * len(bars)
        sentiment_segments = [None] * len(bars)
        prior = None
        for at in range(4, len(bars)):
            peak = at - 2
            neighbors = bars[peak-2:peak+3]
            if ends[at] is None or values[peak] is None or any(
                slot != 2 and neighbor.high >= bars[peak].high for slot, neighbor in enumerate(neighbors)
            ):
                continue
            if prior is not None and bars[peak].high > bars[prior].high and values[peak] < values[prior]:
                points = {"start": bars[prior].timestamp, "end": bars[peak].timestamp}
                price_segments[at] = {**points, "first": bars[prior].high, "second": bars[peak].high}
                sentiment_segments[at] = {**points, "first": values[prior], "second": values[peak]}
            prior = peak
        return {"value": price_segments, "sentiment": values, "confirmed": [item is not None for item in price_segments],
                "divergence": sentiment_segments}
    return {"value": values}


def social_points(rows, ends, metric, hours):
    ordered = sorted(((datetime.fromisoformat(row["available_at"]), row) for row in rows), key=lambda pair: pair[0])
    stamps = [stamp for stamp, _ in ordered]
    points = []
    for end in dict.fromkeys(end for end in ends if end):
        left = bisect_left(stamps, end - timedelta(days=30))
        right = bisect_right(stamps, end)
        if left < right:
            aggregate = market_sentiment.velocity([row for _, row in reversed(ordered[left:right])], end)[str(hours)]
            points.append((end, end, aggregate[metric]))
        else:
            points.append((end, end, None))
    return points


async def readings(entry, history, as_of, params):
    from app.services.indicator_engine import serialize_payload

    cutoff = datetime.fromtimestamp(as_of / 1000, UTC) if as_of is not None else finance.utcnow()
    if not enabled(entry) or history.timeframe not in entry.timeframes:
        raise ValueError("External indicator is unavailable for this period or disabled")
    markets = series_markets(history.symbol, history.market)
    spans = [bar_bounds(markets, history.timeframe, bar.timestamp) for bar in history.bars]
    ends = [datetime.fromtimestamp(span[1] / 1000, UTC) if span and span[1] <= finance.millis(cutoff) else None
            for span in spans]
    id_ = entry.indicator_id
    points = []
    source = entry.provider
    if entry.category == "Macro & EDB":
        code = next(key for key in macro.REGISTRY if code_id(key) == id_)
        if settings.knowledge_database_url:
            try:
                rows = await asyncio.to_thread(data.vintage, code, cutoff)
                points = [(row["available_at"], row["obs_date"], float(row["value"])) for row in rows]
            except knowledge_store.KnowledgeUnavailable:
                pass
        if not points and code in macro.SERIES:
            rows = await macro.fred_vintages(code)
            points = [(row["available_at"], row["obs_date"], float(row["value"])) for row in rows if row["available_at"] <= cutoff]
        if not points:
            result = await macro.macro(code, cutoff.date().replace(year=max(1900, cutoff.year-8), day=1), cutoff.date(), None)
            # A date-only disclosure is eligible after the end of that source day.
            region = macro.descriptor(code)["region"]
            for item in result["points"]:
                if item.get("published_date"):
                    stamp = finance.date_available(region, date.fromisoformat(item["published_date"]))
                    if stamp:
                        points.append((stamp, date.fromisoformat(item["period_start"]), float(item["value"])))
    elif history.market in market_sentiment.MARKETS:
        if id_ in {"sent_market_fear_greed", "sent_regimes"}:
            rows = await market_sentiment.market_series(history.market, cutoff)
            for i, row in enumerate(rows):
                stamp = row["available_at"]
                points.append((stamp, stamp, row["score"]))
                expires = stamp + timedelta(days=7)
                if i == len(rows)-1 or rows[i+1]["available_at"] > expires:
                    points.append((expires, expires, None))
        elif id_ == "sent_market_breadth" or params.get("basis") == "breadth":
            name = "breadth_50" if history.market == "US" else "advance_share"
            try:
                rows = await asyncio.to_thread(data.records, "sentiment_factors", history.market, cutoff, 55000, True)
            except knowledge_store.KnowledgeUnavailable:
                rows = []
            points = [(datetime.fromisoformat(row["available_at"]), row["period"], float(row["numbers"]["value"]))
                      for row in rows if row["name"] == name]
        elif (start := next((end for end in ends if end), None)) is not None:
            try:
                rows = await asyncio.to_thread(data.records, "social", f"{history.market}:{history.symbol}", cutoff,
                                           15000, True, since=start - timedelta(days=30))
            except knowledge_store.KnowledgeUnavailable:
                rows = []
            key = "buzz_ratio" if id_ == "sent_social_buzz" else "polarity"
            if rows:
                points = await asyncio.to_thread(social_points, rows, ends, key, 1 if history.timeframe in MINUTES else 24)
    values = aligned(sorted(points, key=lambda point: (point[0], point[1])), ends)
    if all(value is None for value in values):
        raise ValueError("No causally dated observations are available for this chart")
    plots = overlays(entry, history, values, ends)
    payload = serialize_payload(entry, [bar.timestamp for bar in history.bars], plots)
    if params.get("pane") == "main":
        payload.plots[0].pane = "main"
        payload.plots[0].separate_scale = True
    return payload.model_copy(update={"source": source})
