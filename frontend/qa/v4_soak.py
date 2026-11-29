import argparse
import json
import math
import time
import uuid
from collections import Counter
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import sync_playwright

args = argparse.ArgumentParser(description="V4 Chromium acceptance with deterministic market and AI fixtures.")
args.add_argument("--seconds", type=int, default=600)
args.add_argument("--cycles", type=int, default=100)
args.add_argument("--url", default="http://127.0.0.1:4173")
args.add_argument("--layout-every", type=int, default=400, help="Wheel interactions between layout switches.")
config = args.parse_args()
base = 1_700_000_000_000
end = base + 99_999 * 300_000
markets = ["NVDA", "MSFT", "AAPL", "AMZN"]
seed = [
    {"instance_id": f"ma{i}", "indicator_id": "ma", "params": {"length": 8 + i * 5, "method": "EMA", "source": "close"},
     "colors": {}, "enabled": True}
    for i in range(12)
]
pane_list = [
    {"pane_index": i, "symbol": symbol, "market": "US", "timeframe": "5m",
     "adjustment": None, "active_indicators": seed if i == 0 else [], "main_pane_ratio": .72}
    for i, symbol in enumerate(markets)
]
summary = {"workspace_id": "default", "workspace_name": "QA", "version": 1, "updated_at": end}
snapshot = dict(summary, user_id="v4_fixture", tier="ELITE", layout_grid="2x2", panes=pane_list,
                crosshair=True, symbol_link=False, red_up=False, show_volume=True, chart_style="candles")
plots = [{"id": "average", "title": "MA", "type": "line", "pane": "main", "color": "#819cf5",
          "lineWidth": 1, "lineStyle": "solid"}]
fields = [
    {"id": "length", "label": "周期", "label_en": "Length", "type": "int", "default": 20, "min": 1, "max": 250, "step": 1},
    {"id": "method", "label": "方法", "label_en": "Method", "type": "select", "default": "SMA", "options": ["SMA", "EMA", "WMA"]},
    {"id": "source", "label": "来源", "label_en": "Source", "type": "source", "default": "close", "options": ["close"]},
]
catalog = [{"indicator_id": "ma", "name": "均线", "name_zh": "均线", "name_en": "Moving average",
            "execution": "worker", "inputs": fields, "inputs_schema": fields, "plots": plots, "overlay": True,
            "needs_volume": False, "category": "Technicals", "provider": "Original"}]


def series(symbol, market, timeframe):
    size = 100_000 if symbol == "NVDA" and timeframe == "5m" else 400
    prices = [100 + 10 * math.sin(i / 250) + 3 * math.cos(i / 19) + i * .0002 for i in range(size)]
    return dict(symbol=symbol, market=market, timeframe=timeframe, adjustment="unadjusted",
                volume_unit="shares", source="v4_fixture", bars=[
                    {"timestamp": end - (size - 1 - i) * 300_000, "open": p - .2, "high": p + 1,
                     "low": p - .8, "close": p, "volume": 1000 + i % 500}
                    for i, p in enumerate(prices)])


cache = {}
counts = Counter()
errors = []


def route(request_route):
    req = request_route.request
    parsed = urlsplit(req.url)
    path, query = parsed.path, parse_qs(parsed.query)
    if path == "/api/auth/session":
        body = {"authenticated": True, "user": {"id": "v4_fixture", "name": "QA", "email": "qa@example.net",
                                                "tier": "ELITE", "role": "user"}}
    elif path == "/api/cloud-workspace":
        body = {"cursor": 0, "tier": "ELITE", "layouts": [summary],
                "quota": {"panes": 8, "active_alerts": 50, "deep_agent_daily": 200, "concurrent_scans": 4},
                "assets": {"watch_groups": [], "favorite_indicators": [], "trading": {"broker": "paper", "risk_percent": 1}, "version": 0}}
    elif path == "/api/cloud-workspace/layouts/default":
        body = snapshot if req.method == "GET" else (snapshot | req.post_data_json | {"version": snapshot["version"] + 1})
    elif path == "/api/market/series":
        key = tuple(query[k][0] for k in ("symbol", "market", "timeframe"))
        if key not in cache:
            cache[key] = json.dumps(series(*key))
        return request_route.fulfill(body=cache[key], content_type="application/json")
    elif path == "/api/indicators":
        body = catalog
    elif path == "/api/canvas-agent/analyze":
        stamp = req.post_data_json["chart"]["bars"][-1]["timestamp"]
        counts["analyses"] += 1
        token = uuid.uuid4().hex
        body = {"message_id": token, "analysis_markdown": "Fixture test", "transaction_id": token,
                "evidence": {"data_cutoff": stamp, "latest_is_confirmed": True, "gaps": []},
                "canvas_actions": [{"action_type": "ADD_INDICATOR", "instance_id": "test_" + token, "indicator_id": "ma",
                                    "params": {"length": 34, "source": "close", "method": "EMA"}, "colors": {}, "title": "EMA 34"}],
                "undoable": True, "offline": False}
    elif path.startswith("/api/canvas-agent/transactions/"):
        counts["apply" if req.post_data_json["active"] else "undo"] += 1
        return request_route.fulfill(status=204)
    elif path.startswith(("/api/drawings", "/api/watchlist", "/api/conversations", "/api/indicator-studio")):
        body = []
    elif path == "/api/chat/providers":
        body = {"providers": [], "models": []}
    else:
        return request_route.fulfill(status=404, json={"detail": "Not part of the fixture"})
    return request_route.fulfill(json=body)


instrument = """() => {
  const state = window.__v4 = {last: 0, intervals: [], tasks: [], frames: 0};
  new PerformanceObserver(list => state.tasks.push(...list.getEntries().map(entry => entry.duration))).observe({type:'longtask'});
  const frame = t => { if(state.last) state.intervals.push(t-state.last); state.last=t; state.frames++; requestAnimationFrame(frame) };
  requestAnimationFrame(frame);
}"""
sample = """() => ({ frames: __v4.frames, ms: __v4.intervals.reduce((a,b)=>a+b,0),
    late: __v4.intervals.filter(t => t > 20).length, long: __v4.tasks.length,
    long_ms: __v4.tasks.reduce((a,b)=>a+b,0), max_ms: Math.max(0,...__v4.tasks),
    canvases: document.querySelectorAll('.workspace-primary-canvas canvas').length,
    live_nodes: document.querySelectorAll('*').length, turns: document.querySelectorAll('.canvas-agent-turn:not([hidden])').length })"""

with sync_playwright() as pw:
    browser = pw.chromium.launch(headless=True)
    context = browser.new_context(viewport={"width": 1440, "height": 1050})
    context.route("**/api/**", route)
    page = context.new_page()
    def capture_error(error):
        failure = {"zoom": zoom, "cycle": cycle, "message": str(error), "stack": error.stack}
        errors.append(failure)
        print(json.dumps(failure), flush=True)

    cycle = zoom = 0
    page.on("pageerror", capture_error)
    page.goto(config.url + "/?panel=ai", wait_until="domcontentloaded")
    flag = page.get_by_text("纵向窗格共享时间轴", exact=True).locator("input")
    layout_menu = page.get_by_label("多图布局", exact=True)
    page.locator(".workspace-primary-canvas canvas").first.wait_for(timeout=60000)
    layout_menu.click()
    flag.check()
    layout_menu.click()
    agent = page.locator(".canvas-agent")
    if not agent.count():
        page.locator(".canvas-agent-tabs button").first.click(timeout=15000)
    agent.locator("textarea").wait_for(timeout=30000)
    page.wait_for_function("""document.querySelectorAll('.workspace-primary-canvas canvas').length >= 12
                            && document.querySelectorAll('.workspace-chart-grid .tv-lightweight-charts').length === 1""")
    cdp = context.new_cdp_session(page)
    cdp.send("HeapProfiler.enable")
    cdp.send("HeapProfiler.collectGarbage")
    start_heap = cdp.send("Runtime.getHeapUsage")
    start_dom = cdp.send("Memory.getDOMCounters")
    initial_canvas_count = page.locator(".workspace-primary-canvas canvas").count()
    page.evaluate(instrument)
    start = time.monotonic()
    chart = page.locator(".workspace-primary-canvas canvas").first
    print("started", page.evaluate(sample), flush=True)
    while time.monotonic() - start < config.seconds or cycle < config.cycles:
        elapsed = time.monotonic() - start
        if cycle < config.cycles and elapsed >= config.seconds * cycle / config.cycles:
            agent.locator("textarea").fill(f"应用测试均线 {cycle}")
            agent.locator("button[type=submit]").click()
            receipt = agent.locator(".canvas-agent-receipt").last
            receipt.get_by_role("button", name="撤销此步操作").click(timeout=30000)
            receipt.get_by_role("button", name="重做此步操作").wait_for(timeout=30000)
            cycle += 1
            if cycle % 25 == 0:
                print("cycles", cycle, "elapsed", round(elapsed), page.evaluate(sample), flush=True)
        if config.layout_every > 0 and zoom % config.layout_every == 0:
            layout_menu.click()
            flag.uncheck()
            flag.check()
            layout_menu.click()
        if zoom % 16 == 0:
            all_bars = page.get_by_role("button", name="全部", exact=True)
            all_bars.click()
        bounds = chart.bounding_box()
        if bounds:
            page.mouse.move(bounds["x"] + bounds["width"] * .6, bounds["y"] + bounds["height"] * .55)
            page.mouse.wheel(0, -150 if zoom % 16 < 8 else 150)
        zoom += 1
        page.wait_for_timeout(90)
    page.mouse.move(0, 0)
    page.evaluate("() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")
    cdp.send("HeapProfiler.collectGarbage")
    try:
        trees = cdp.send("DOM.getDetachedDomNodes").get("detachedNodes", [])
        roots = [tree.get("treeNode", {}) for tree in trees]
        attributes = [dict(zip(node.get("attributes", [])[::2], node.get("attributes", [])[1::2])) for node in roots]
        detached = {
            "trees": len(trees), "retained_ids": sum(len(tree.get("retainedNodeIds", [])) for tree in trees),
            "root_tags": Counter(node.get("nodeName", "?") for node in roots),
            "root_classes": Counter(item.get("class", "") for item in attributes),
        }
    except Exception as error:
        detached = {"unavailable": str(error)}
    metrics = page.evaluate(sample)
    metrics["fps"] = 1_000 * (metrics["frames"] - 1) / metrics["ms"]
    print(json.dumps({"duration_sec": time.monotonic() - start, "fixture": "100000 bars plus 12 overlays and 3 secondary panes",
                      "counts": counts, "zooms": zoom, "render": metrics, "errors": errors,
                      "heap_before": start_heap, "heap_after": cdp.send("Runtime.getHeapUsage"),
                      "dom_before": start_dom, "dom_after": cdp.send("Memory.getDOMCounters"), "detached": detached}), flush=True)
    assert counts["apply"] == counts["undo"] == config.cycles, counts
    assert metrics["canvases"] == initial_canvas_count, metrics
    assert not errors, errors
    if config.seconds >= 600:
        assert metrics["fps"] >= 55, metrics
        assert detached.get("trees") == 0, detached
