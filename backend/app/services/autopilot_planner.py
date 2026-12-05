"""Validate model intent, execute a server-owned DAG and prepare reversible actions."""
import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime
import json
import re
from statistics import mean
from uuid import uuid4

import httpx
from fastapi import HTTPException
from fastapi.encoders import jsonable_encoder

from app.core.database import get_db
from app.schemas.autopilot import (
    Candidate, DraftInput, DraftSpec, HealthResult, LevelsResult, Member, ScanIntent, ToolResult, WorkspaceResult,
)
from app.schemas.cloud_workspace import IndicatorInstance, WorkspacePane, WorkspaceLayout
from app.schemas.drawings import DrawingObject, DrawingPoint, DrawingStyle
from app.schemas.microstructure import AnalogsRequest
from app.schemas.research import Factor, ScanRequest
from app.schemas.workspace_alert import AlertCreate, PriceRule
from app.services import (
    autopilot_risk, autopilot_workspace, canvas_agent, cloud_workspace, historical_analogs, institutional_finance,
    institutional_research, institutional_store, market_sentiment, option_walls, research_center_finance, research_facts,
    research_scan, research_store, trading_risk,
    personal_playbook,
)
from app.services.indicator_clock import confirmed_bars
from app.services.indicator_engine import manifest_for
from app.services.market_gateway import load_series
from app.services.workspace_quota import acquire_scan, quota_for, release_scan, use_deep_agent

FANOUT = 24
BROAD_UNIVERSES = {"sp500", "nasdaq100", "cn_all", "hk_listed"}


def local_intent(text):
    phrase = text.casefold()
    includes = lambda *words: any(word in phrase for word in words)
    universe = ("supply_chain" if includes("产业链", "supply chain", "供应链") else "watchlist" if includes("自选", "watchlist") else
                "nasdaq100" if includes("纳斯达克100", "nasdaq100", "nasdaq 100") else "sp500" if includes("标普500", "s&p 500", "sp500") else
                "cn_all" if includes("全a", "全a股", "all a-shares") else "hk_listed" if includes("全港股", "all hk") else "anchor")
    wall = re.search(r"(?:call wall|看涨墙)[^0-9]{0,15}(\d+(?:\.\d+)?)\s*%", phrase)
    volume = re.search(r"(?:量比|volume ratio)[^0-9]{0,10}(\d+(?:\.\d+)?)", phrase)
    top = re.search(r"(?:前|top\s*)([1-4一二三四两])", phrase)
    count = ({"一": 1, "二": 2, "两": 2, "三": 3, "四": 4}.get(top[1]) or int(top[1])) if top else 2
    # An alert can watch a future breakout without requiring it in the latest confirmed candle.
    scan_phrase = re.sub(r"(?:突破|breakout)\s*(?:警报|报警|alerts?)", "", phrase)
    industry = next((name for name in ("ai 算力", "ai算力", "半导体", "新能源", "semiconductor", "ai compute")
                     if name in phrase), None)
    return ScanIntent(
        universe=universe, direction="upstream" if includes("上游", "upstream") else "downstream" if includes("下游", "downstream") else "both",
        industry=industry, market_filter=("US" if includes("美股", "us equities") else "HK" if includes("港股", "hong kong equities")
                                         else "CN" if includes("a股", "a-shares") else None),
        asset_filter="bullish_breakout" if "突破" in scan_phrase or "breakout" in scan_phrase else "any",
        minimum_volume_ratio=float(volume[1]) if volume else 1.5 if includes("放量", "volume surge") else None,
        clean_f10=includes("排雷", "红旗", "clean f10", "financial red flag"),
        minimum_call_wall_pct=float(wall[1])/100 if wall else .08 if includes("call wall 空间", "call wall distance") else None,
        sentiment=includes("情绪", "sentiment"), analogs=includes("相似", "dtw", "analogs"), top=count,
        layout=includes("分屏", "工作区", "workspace", "layout"),
        drawings=includes("画线", "支撑", "阻力", "draw"), alerts=includes("警报", "报警", "alert"),
        drafts=includes("草稿", "预埋", "draft", "stage order"),
    )


async def interpret(user, request):
    provider, _, model, runtime = await asyncio.to_thread(canvas_agent.routed_model, user, request.model, "chart_agent")
    fallback = local_intent(request.prompt)
    if provider == "mock" or not runtime or not runtime.api_key:
        return fallback, "deterministic"
    instructions = (
        "Interpret an equity research request into one JSON ScanIntent object of the provided schema. "
        "Do not generate prices, sizes, code, URLs, accounts, confirmation tokens or execution commands. "
        "A request to execute a live order may at most request a draft, and only if the user explicitly asks for staging. "
        "Use the supplied ticker as the causal graph anchor. Return only JSON. Schema: " + json.dumps(ScanIntent.model_json_schema())
    )
    try:
        async with asyncio.timeout(15):
            response = await canvas_agent.completion(runtime, {"model": model, "max_tokens": 450,
                "messages": [{"role": "system", "content": instructions}, {"role": "user", "content": request.prompt}]})
        raw = response["content"].strip()
        if raw.startswith("```") and raw.endswith("```"):
            raw = raw.partition("\n")[2][:-3]
        intent = ScanIntent.model_validate_json(raw)
        # Only explicitly recognized user action verbs can grant a write capability to the plan.
        return intent.model_copy(update={name: getattr(intent, name) and getattr(fallback, name)
            for name in ("layout", "drawings", "alerts", "drafts")}), "model"
    except (RuntimeError, TimeoutError, httpx.HTTPError, KeyError, ValueError, TypeError, AttributeError):
        return fallback, "deterministic"


def symbol_key(row):
    return row["market"], row["symbol"]


async def supply_chain(ctx, _):
    if "institutional" not in research_center_finance.features():
        return {"items": [], "reason": "INSTITUTIONAL_DISABLED"}
    request, intent = ctx["request"], ctx["intent"]
    scope = f"{request.market}:{request.symbol}"
    if intent.industry:
        edges = await asyncio.to_thread(institutional_store.industry_graph, intent.industry, ctx["as_of"])
    else:
        edges = await asyncio.to_thread(institutional_store.graph, scope, 2, ctx["as_of"])
    selected = {}
    frontier = {scope}
    for _ in range(2):
        following = set()
        for edge in edges:
            a, b, relation = edge["source_symbol"], edge["target_symbol"], edge["relation_type"]
            if relation == "CUSTOMER":
                a, b = b, a  # from customer toward its supplier
            if relation not in {"SUPPLIER", "CUSTOMER"}:
                continue
            neighbors = []
            if (intent.industry or a in frontier) and intent.direction != "downstream":
                neighbors.append(b)
            if (intent.industry or b in frontier) and intent.direction != "upstream":
                neighbors.append(a)
            for other in neighbors:
                if (intent.industry or other != scope) and other not in selected:
                    selected[other] = edge
                    following.add(other)
        frontier = following
    items = [{"market": key.split(":")[0], "symbol": key.split(":")[1], "dependency_score": edge["dependency_score"],
              "source": edge["source"], "available_at": edge["published_at"].isoformat(), "url": edge["reference_url"],
              "segment": edge["segment_name"]}
             for key, edge in selected.items() if not intent.market_filter or key.startswith(f"{intent.market_filter}:")]
    return {"items": items, "edges": len(edges), "reason": None if items else "NO_AUTHORIZED_GRAPH_MATCHES"}


async def universe(ctx, _):
    intent, user, request = ctx["intent"], ctx["user"], ctx["request"]
    pool = intent.universe
    if pool == "watchlist":
        members = [(asset.market, asset.symbol, asset.symbol) for asset in await asyncio.to_thread(trading_risk.watch_assets, user.id)]
    elif pool == "hk_listed":
        def market_members():
            with get_db() as conn:
                return [("HK", row["code"], row["name"]) for row in conn.execute("SELECT code,name FROM stock_list_hk ORDER BY code")]
        members = await asyncio.to_thread(market_members)
    elif pool == "anchor":
        members = [(request.market, request.symbol, request.symbol)]
    else:
        members = await research_scan.universe(scan_request(pool))
    return {"items": [dict(market=market, symbol=symbol, name=name) for market, symbol, name in members],
            "reason": None if members else "NO_ELIGIBLE_UNIVERSE"}


def scan_request(pool):
    factor = Factor(indicator_id="volume", plot_id="volume", operator="gt", threshold=0)
    return ScanRequest(pool=pool if pool in {"sp500", "nasdaq100", "cn_all"} else "custom",
                       factors=[factor], refresh_missing=pool not in BROAD_UNIVERSES)


async def scan(ctx, dependencies):
    intent = ctx["intent"]
    query = scan_request(intent.universe)
    source_members = {(item["market"], item["symbol"]): item for source in dependencies.values() for item in source["items"]
                      if not intent.market_filter or intent.market_filter == item["market"]}
    members = [(market, symbol, item.get("name") or symbol) for (market, symbol), item in source_members.items()]
    if not members:
        return {"items": [], "reason": "NO_ELIGIBLE_UNIVERSE", "count": 0, "unavailable": 0}
    received = []
    async for batch in research_scan.scan(query, ctx["user"].id, members=members, as_of=ctx["stamp"]):
        received.extend(batch.matches)
    filtered, missing, exclusions = [], batch.unavailable, {}
    for offset in range(0, len(received), 128):
        chunk = received[offset:offset+128]
        stored = await asyncio.to_thread(research_store.get, [(x.market, x.symbol) for x in chunk], "1D",
                                        ctx["stamp"] - 90 * 60_000, ctx["stamp"])
        for item in chunk:
            series = stored.get((item.market, item.symbol))
            bars = [bar for bar, _ in confirmed_bars(series, (item.market,), ctx["stamp"]-60_000)] if series else []
            past = bars[-21:-1]
            if len(past) < 20 or not (baseline := mean(bar.volume for bar in past)):
                missing += 1
                continue
            last = bars[-1]
            ratio = last.volume / baseline
            resistance_bar = max(past, key=lambda bar: (bar.high, bar.timestamp))
            support_bar = min(past, key=lambda bar: (bar.low, -bar.timestamp))
            resistance, support = resistance_bar.high, support_bar.low
            reason = ("INVALID_CONFIRMED_PRICES" if last.close <= 0 or support <= 0 else
                      "VOLUME_RATIO_BELOW_THRESHOLD" if intent.minimum_volume_ratio and ratio < intent.minimum_volume_ratio else
                      "NO_CONFIRMED_BREAKOUT" if intent.asset_filter == "bullish_breakout" and last.close <= resistance else None)
            if reason:
                exclusions[reason] = exclusions.get(reason, 0) + 1
                continue
            filtered.append({**source_members[(item.market, item.symbol)], "name": item.name, "confirmed_at": item.confirmed_at,
                             "volume_ratio": ratio, "close": last.close, "timestamp": last.timestamp,
                             "resistance": resistance, "support": support, "resistance_at": resistance_bar.timestamp,
                             "support_at": support_bar.timestamp})
    filtered.sort(key=lambda row: (-row["volume_ratio"], row["market"], row["symbol"]))
    followup = intent.clean_f10 or intent.minimum_call_wall_pct is not None or intent.drawings or intent.drafts
    limit = FANOUT if intent.universe in BROAD_UNIVERSES and followup else len(filtered)
    return {"items": filtered[:limit], "count": len(members), "unavailable": missing,
            "excluded": exclusions, "shortlisted": len(filtered),
            "fanout_limit": limit if limit < len(filtered) else None}


async def each(rows, fetch):
    slots = asyncio.Semaphore(8)

    async def run(item):
        try:
            async with slots, asyncio.timeout(18):
                return item, await fetch(item)
        except (httpx.HTTPError, RuntimeError, LookupError, ValueError, TimeoutError, PermissionError, HTTPException):
            return item, None
    return await asyncio.gather(*(run(row) for row in rows))


async def health(ctx, deps):
    if "institutional" not in research_center_finance.features():
        return {"items": [], "reason": "INSTITUTIONAL_DISABLED"}

    async def fetch(item):
        if item["market"] not in {"US", "HK", "CN"}:
            return None
        review, consensus = await asyncio.gather(
            institutional_finance.financial_review(*symbol_key(item), ctx["as_of"]),
            institutional_research.consensus_for(*symbol_key(item), ctx["as_of"]), return_exceptions=True)
        if not isinstance(review, dict):
            return None
        return {"flags": review["flags"], "valuation": review["valuation"],
                "complete": review["coverage"]["financials"]["state"] in {"ready", "partial"}
                and all(flag["status"] != "unavailable" for flag in review["flags"]),
                "surprise": consensus.get("surprise") if isinstance(consensus, dict) else None}
    results = await each(next(iter(deps.values()))["items"], fetch)
    return {"items": [dict(market=item["market"], symbol=item["symbol"], f10=result) for item, result in results],
            "unavailable": sum(result is None for _, result in results)}


async def levels(ctx, deps):
    needs_chain = ctx["intent"].minimum_call_wall_pct is not None or ctx["intent"].drafts

    async def fetch(item):
        history = await load_series(item["symbol"], item["market"], "1D", 120)
        closed = [bar for bar, _ in confirmed_bars(history, (item["market"],), ctx["stamp"]-60_000)]
        profile = await asyncio.to_thread(research_facts.profile_levels, closed)
        table = dict(zip(("poc", "vah", "val"), profile, strict=True)) if profile else {}
        if needs_chain and item["market"] in {"US", "CRYPTO"}:
            try:
                chain = await option_walls.walls(*symbol_key(item))
                expiry = chain.expirations[0] if chain.expirations else None
                if expiry and ctx["stamp"] - 180_000 <= chain.observed_at <= autopilot_risk.now_ms():
                    table |= {"call_wall": expiry.call_wall, "put_wall": expiry.put_wall, "max_pain": expiry.max_pain,
                              "options_source": chain.source, "expiration": expiry.expiration, "observed_at": chain.observed_at}
            except (RuntimeError, ValueError, httpx.HTTPError, TimeoutError):
                pass
        return table
    results = await each(next(iter(deps.values()))["items"], fetch)
    return {"items": [dict(market=item["market"], symbol=item["symbol"], levels=result) for item, result in results],
            "unavailable": sum(not result for _, result in results)}


async def sentiment(ctx, deps):
    async def fetch(item):
        if "sentiment" in research_center_finance.features():
            return await market_sentiment.dashboard(item["market"], f"{item['market']}:{item['symbol']}", ctx["as_of"])
        return None
    results = await each(deps["rank"]["items"], fetch)
    return {"items": [dict(item, sentiment=result) for item, result in results if result is not None],
            "unavailable": sum(result is None for _, result in results)}


async def analogs(ctx, deps):
    async def fetch(item):
        data = await historical_analogs.find_analogs(AnalogsRequest(symbol=item["symbol"], market=item["market"],
            timeframe="1D", as_of=ctx["stamp"], lookback_bars=30, top_k=20, history_years=10))
        return data.model_dump(exclude={"matches"})
    items = deps["rank"]["items"]
    if not items and ctx["intent"].universe == "anchor":
        items = [{"market": ctx["request"].market, "symbol": ctx["request"].symbol}]
    results = await each(items, fetch)
    return {"items": [dict(item, analogs=result) for item, result in results if result is not None],
            "unavailable": sum(result is None for _, result in results)}


async def match_playbook(ctx, deps):
    from app.services import autopilot_lifecycle

    async def fetch(item):
        scope = f"{item['market']}:{item['symbol']}"
        reading, studies, intraday, earnings = await asyncio.gather(
            autopilot_lifecycle.optional(market_sentiment.dashboard(item["market"], scope, ctx["as_of"]), 5),
            autopilot_lifecycle.optional(autopilot_lifecycle.technical(item["market"], item["symbol"], ctx["stamp"]), 5),
            autopilot_lifecycle.optional(autopilot_lifecycle.technical(item["market"], item["symbol"], ctx["stamp"], "15m"), 4),
            autopilot_lifecycle.optional(asyncio.to_thread(institutional_store.next_earnings, scope, ctx["as_of"]), 5),
        )
        context = {"symbol": item["symbol"], "market": item["market"], "volume_ratio": item.get("volume_ratio"),
                   "structure": studies["structure"] if studies else None,
                   "days_to_earnings": (date.fromisoformat(earnings["event_date"]) - ctx["as_of"].date()).days if earnings else None,
                   "fear_greed": reading["market_fear_greed"].get("score") if reading else None}
        context.update(close=item.get("close"), ema20=studies["indicators"]["ema20"] if studies else None,
                       patterns=[item["name"] for item in studies["patterns"]] if studies else [],
                       bullish_divergence=intraday["indicators"]["bullish_divergence"] if intraday else None)
        return await personal_playbook.matches(ctx["user"].id, ctx["request"].prompt, context)
    items = deps["rank"]["items"]
    if not items and ctx["intent"].universe == "anchor":
        items = [{"market": ctx["request"].market, "symbol": ctx["request"].symbol}]
    results = await each(items, fetch)
    return {"items": [{"market": item["market"], "symbol": item["symbol"], "matches": matched}
                      for item, matched in results if matched], "unavailable": sum(matched is None for _, matched in results)}


async def rank(ctx, deps):
    intent = ctx["intent"]
    f10 = {symbol_key(row): row.get("f10") for row in deps.get("wind.get_f10_health", {}).get("items", [])}
    micro = {symbol_key(row): row.get("levels") for row in deps.get("micro.get_levels", {}).get("items", [])}
    items, excluded = [], {}
    for base in deps["screener.run_scan"]["items"]:
        key = symbol_key(base)
        audit, levels_ = f10.get(key), micro.get(key)
        wall = levels_.get("call_wall") if levels_ else None
        reason = None
        if intent.clean_f10:
            if audit and any(flag["status"] == "flag" for flag in audit["flags"]):
                reason = "FINANCIAL_RED_FLAG"
            elif not audit or not audit["complete"]:
                reason = "UNVERIFIED_F10"
        if not reason and intent.minimum_call_wall_pct is not None:
            if wall is None:
                reason = "CALL_WALL_UNAVAILABLE"
            elif wall / base["close"] - 1 <= intent.minimum_call_wall_pct:
                reason = "CALL_WALL_TOO_CLOSE"
        if reason:
            excluded[reason] = excluded.get(reason, 0) + 1
        else:
            space = wall / base["close"] - 1 if wall else None
            score = min(base["volume_ratio"], 5) + min(max(space or 0, 0), .5) * 3
            items.append({**base, "f10": audit, "levels": levels_, "call_wall_space_pct": space, "rank_score": score})
    scanned = deps["screener.run_scan"]
    for reason, count in (scanned.get("excluded") or {}).items():
        if count:
            excluded[reason] = count
    if scanned.get("unavailable"):
        excluded["MARKET_DATA_UNAVAILABLE"] = scanned["unavailable"]
    if limit := scanned.get("fanout_limit"):
        excluded["NOT_VALIDATED_OUTSIDE_SHORTLIST"] = scanned["shortlisted"] - limit
    items.sort(key=lambda row: (-row["rank_score"], row["market"], row["symbol"]))
    return {"items": items[:intent.top], "count": len(items), "excluded": excluded,
            "reason": None if items else "NO_VERIFIED_CANDIDATES"}


async def reconstruct(ctx, deps):
    request, user, intent = ctx["request"], ctx["user"], ctx["intent"]
    items = deps["rank"]["items"]
    if not items:
        return {"reason": "NO_VERIFIED_CANDIDATES"}
    if not request.workspace_id or not request.workspace_version:
        return {"reason": "NO_SAVED_WORKSPACE"}
    cached = await asyncio.to_thread(cloud_workspace.get_layout, user, request.workspace_id)
    if cached.version != request.workspace_version:
        return {"reason": "WORKSPACE_CHANGED"}
    count = min(len(items), quota_for(user.tier).panes)
    grid_size = 4 if count == 3 else count
    panes = []
    for index, item in enumerate(items[:count]):
        ids = [key for key in ("tv_supertrend", "talib_macd") if manifest_for(key)]
        panes.append(WorkspacePane(pane_index=index, symbol=item["symbol"], market=item["market"], timeframe="1D",
                     active_indicators=[IndicatorInstance(instance_id=key, indicator_id=key) for key in ids]))
    if grid_size > count:
        panes.append(WorkspacePane(pane_index=3, market=items[0]["market"], timeframe="1D"))
    layout = WorkspaceLayout.model_validate(cached.model_dump(include=set(WorkspaceLayout.model_fields)) | {
        "panes": panes, "layout_grid": {1: "1x1", 2: "2x1", 4: "2x2"}[grid_size],
        "symbol_link": False, "shared_time_axis": False,
    }) if intent.layout else WorkspaceLayout.model_validate(cached.model_dump(include=set(WorkspaceLayout.model_fields)))
    drawings, alerts = [], []
    for item in items[:count]:
        m, s = symbol_key(item)
        if intent.drawings:
            levels_ = item.get("levels") or {}
            poc, wall = levels_.get("poc"), levels_.get("call_wall")
            support = poc if poc and poc < item["close"] else item["support"]
            resistance = wall if wall and wall > item["close"] else item["resistance"]
            for name, level, stamp, color in (
                ("VPVR POC" if support == poc else "Support", support,
                 item["timestamp"] if support == poc else item.get("support_at", item["timestamp"]), "#089981"),
                ("Call Wall" if resistance == wall else "Resistance", resistance,
                 item["timestamp"] if resistance == wall else item.get("resistance_at", item["timestamp"]), "#F23645"),
            ):
                drawings.append(DrawingObject(drawing_id=f"auto_{ctx['plan_key']}_{len(drawings)}", symbol=s, market=m,
                    tool_type="horizontal_line", points=[DrawingPoint(price=level, timestamp=stamp)],
                    style=DrawingStyle(color=color, lineStyle="dashed"), label=name))
        if intent.alerts:
            alerts.append(AlertCreate(symbol=s, market=m, timeframe="1D", name=f"Autopilot · {s} breakout",
                condition=PriceRule(kind="price", operator="cross_up", level=item["resistance"])))
    pane_receipts = [pane.model_dump() | {"indicators": [indicator.indicator_id for indicator in pane.active_indicators],
                    "drawings": [drawing for drawing in drawings
                                 if (drawing.market, drawing.symbol) == (pane.market, pane.symbol)]}
                     for pane in layout.panes]
    return {"workspace": {"transaction_id": ctx["plan_key"], "layout_grid": layout.layout_grid,
                          "panes": pane_receipts, "layout": layout, "drawings": drawings, "alerts": alerts}}


async def stage_orders(ctx, deps):
    preferences = await asyncio.to_thread(personal_playbook.preferences, ctx["user"].id)
    adjustment = preferences.get("stop_offset_atr") or 0
    async def fetch(item):
        levels_ = item.get("levels") or {}
        entry = max(item["close"], item["resistance"])
        support = max((price for price in (item["support"], levels_.get("poc"), levels_.get("put_wall"))
                       if price is not None and price < entry), default=None)
        resistance = [x for x in (levels_.get("vah"), levels_.get("call_wall")) if x is not None and x > entry]
        if support is None or not resistance:
            return {"risk_check_passed": False, "risk_warnings": ["NO_VERIFIED_PRICE_ANCHORS"]}
        bars = await load_series(item["symbol"], item["market"], "1D", 80)
        closed = [bar for bar, _ in confirmed_bars(bars, (item["market"],), ctx["stamp"]-60_000)]
        if len(closed) < 15:
            return {"risk_check_passed": False, "risk_warnings": ["ATR_UNAVAILABLE"]}
        atr = trading_risk.ta.atr([bar.high for bar in closed], [bar.low for bar in closed], [bar.close for bar in closed], 14)[-1]
        body = DraftInput(symbol=item["symbol"], market=item["market"], broker=ctx["request"].broker, side="BUY",
                          entry_price=entry, stop_loss_price=support - (.5 + adjustment) * atr, take_profit_price=min(resistance))
        return await autopilot_workspace.price_draft(ctx["user"], body, "Confirmed structure, VPVR and a half-ATR invalidation buffer.")
    resolved = await each(deps["rank"]["items"], fetch)
    excluded = {}
    for _, value in resolved:
        if not value or not value["risk_check_passed"]:
            for reason in value["risk_warnings"] if value else ["DRAFT_DATA_UNAVAILABLE"]:
                excluded[reason] = excluded.get(reason, 0) + 1
    return {"items": [value for _, value in resolved if value and value["risk_check_passed"]],
            "excluded": excluded}


@dataclass(frozen=True)
class Tool:
    invoke: Callable[..., Awaitable[dict]]
    output: type[ToolResult]


class CrossModuleToolRegistry:
    tools = {
        "universe.resolve": Tool(universe, ToolResult[Member]),
        "wind.query_supply_chain": Tool(supply_chain, ToolResult[Member]),
        "screener.run_scan": Tool(scan, ToolResult[Candidate]),
        "wind.get_f10_health": Tool(health, ToolResult[HealthResult]),
        "micro.get_levels": Tool(levels, ToolResult[LevelsResult]),
        "sentiment.get_regime": Tool(sentiment, ToolResult[dict]),
        "pattern.dtw_search": Tool(analogs, ToolResult[dict]),
        "playbook.match": Tool(match_playbook, ToolResult[dict]),
        "rank": Tool(rank, ToolResult[Candidate]),
        "workspace.reconstruct": Tool(reconstruct, WorkspaceResult),
        "execution.stage_order": Tool(stage_orders, ToolResult[DraftSpec]),
    }


@dataclass(frozen=True)
class Node:
    tool: str
    requires: tuple[str, ...] = ()


def graph(intent, level):
    source = "wind.query_supply_chain" if intent.universe == "supply_chain" else "universe.resolve"
    pending = [Node(source), Node("screener.run_scan", (source,))]
    enrich = "screener.run_scan" if intent.universe in BROAD_UNIVERSES else source
    if intent.clean_f10:
        pending.append(Node("wind.get_f10_health", (enrich,)))
    if intent.minimum_call_wall_pct is not None or intent.drawings or intent.drafts:
        pending.append(Node("micro.get_levels", (enrich,)))
    pending.append(Node("rank", tuple(node.tool for node in pending if node.tool != source)))
    for name, enabled in [
        ("sentiment.get_regime", intent.sentiment), ("pattern.dtw_search", intent.analogs or personal_playbook.available()),
        ("playbook.match", personal_playbook.available()),
        ("workspace.reconstruct", level != "L1" and (intent.layout or intent.drawings or intent.alerts)),
        ("execution.stage_order", level != "L1" and intent.drafts),
    ]:
        if enabled:
            pending.append(Node(name, ("rank",)))
    return pending


async def run_dag(ctx, nodes):
    pending = {node.tool: node for node in nodes}
    registered = CrossModuleToolRegistry.tools
    if len(nodes) != len(pending) or any(node.tool not in registered or not set(node.requires) <= pending.keys() for node in nodes):
        raise ValueError("Unregistered tool, missing dependency, or duplicate node")
    waves, visited = [], set()
    while len(visited) < len(nodes):
        wave = [node for node in nodes if node.tool not in visited and set(node.requires) <= visited]
        if not wave:
            raise ValueError("Cyclic task graph")
        waves.append(wave)
        visited.update(node.tool for node in wave)
    done, trace = {}, []

    async def execute(node):
        try:
            async with asyncio.timeout(55):
                tool = registered[node.tool]
                raw = await tool.invoke(ctx, {key: done[key] for key in node.requires})
                output = jsonable_encoder(tool.output.model_validate(raw), exclude_none=True)
            return output, "UNAVAILABLE" if output.get("reason") else "SUCCESS"
        except (ValueError, RuntimeError, httpx.HTTPError, TimeoutError, LookupError, PermissionError, HTTPException):
            return {"items": [], "reason": "TOOL_UNAVAILABLE"}, "UNAVAILABLE"

    for ready in waves:
        results = await asyncio.gather(*(execute(node) for node in ready))
        for node, (output, state) in zip(ready, results, strict=True):
            done[node.tool] = output
            trace.append({"step": len(trace)+1, "tool": node.tool, "depends_on": node.requires, "status": state,
                          "result_count": len(output.get("items", ())), "reason": output.get("reason"),
                          "coverage": {key: output[key] for key in ("unavailable", "count", "excluded", "shortlisted", "fanout_limit")
                                       if key in output}})
    return done, trace


async def plan(user, request):
    normalized = trading_risk.instrument(request)
    request = request.model_copy(update={"market": normalized.market, "symbol": normalized.symbol})
    await asyncio.to_thread(use_deep_agent, user)
    policy = await autopilot_risk.policy(user.id, request.broker)
    level = policy["effective"]["autonomy_level"]
    intent, planner = await interpret(user, request)
    stamp = autopilot_risk.now_ms()
    key = f"plan_{uuid4().hex}"
    ctx = {"user": user, "request": request, "intent": intent, "level": level, "stamp": stamp, "plan_key": key,
           "as_of": datetime.fromtimestamp(stamp / 1000, UTC)}
    lease = await asyncio.to_thread(acquire_scan, user.id, user.tier)
    try:
        outcomes, trace = await run_dag(ctx, graph(intent, level))
    finally:
        await asyncio.to_thread(release_scan, lease)
    workspace = outcomes.get("workspace.reconstruct", {}).get("workspace")
    candidates = outcomes["rank"]["items"]
    excluded = outcomes["rank"].get("excluded", {})
    relax = []
    if not candidates and excluded.get("VOLUME_RATIO_BELOW_THRESHOLD"):
        relax.append("VOLUME_RATIO")
    if not candidates and excluded.get("CALL_WALL_TOO_CLOSE"):
        relax.append("CALL_WALL_DISTANCE")
    payload = jsonable_encoder({
        "plan_id": key, "applied": False, "autonomy_level_applied": level, "intent_summary": request.prompt, "intent": intent,
        "planner": planner, "as_of_timestamp": stamp, "execution_steps_trace": trace, "candidates": candidates,
        "workspace_reconstruction": workspace,
        "draft_specs": outcomes.get("execution.stage_order", {}).get("items", []),
        "staged_draft_orders": [], "playbook_alignment_note": None,
        "playbook_matches": outcomes.get("playbook.match", {}).get("items", []),
        "sentiment": outcomes.get("sentiment.get_regime", {}).get("items", []),
        "historical_analogs": outcomes.get("pattern.dtw_search", {}).get("items", []),
        "empty_reasons": excluded,
        "suggested_relaxations": relax,
    })
    matches = [match for item in payload["playbook_matches"] for match in item["matches"]]
    if matches:
        first = matches[0]
        conflicts = [item["condition"] for item in first["checks"] if item["state"] == "CONFLICT"]
        missing = [item["condition"] for item in first["checks"] if item["state"] == "UNAVAILABLE"]
        payload["playbook_alignment_note"] = (f"匹配个人战法：{first['title']}"
            + (f"；当前不满足：{'、'.join(conflicts)}" if conflicts else "")
            + (f"；缺少证据：{'、'.join(missing)}" if missing else ""))
    if level == "L1" or not (workspace or payload["draft_specs"]):
        return payload
    return await asyncio.to_thread(autopilot_workspace.save_plan, user, request, payload)
