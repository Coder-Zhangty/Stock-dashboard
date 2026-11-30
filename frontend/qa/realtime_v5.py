"""Production renderer/Worker against a local 100 Hz V5 journal fixture."""
import argparse
import json
from statistics import median
from time import monotonic
from uuid import uuid4

from playwright.sync_api import expect, sync_playwright

METRICS = """() => {
  window.rtQa = { frames: [], long: [], changes: 0, start: 0, virtualHidden: false, wake: new Map() };
  const qa = window.rtQa;
  let previous = null;
  function frame(stamp) {
    if (qa.start && !document.hidden && previous !== null) qa.frames.push(stamp - previous);
    previous = stamp;
    requestAnimationFrame(frame);
  }
  requestAnimationFrame(frame);
  new PerformanceObserver(list => {
    if (qa.start) qa.long.push(...list.getEntries().map(e => e.duration));
  }).observe({entryTypes:['longtask']});
  new MutationObserver(entries => {
    if (!entries.some(e => e.target instanceof Element && e.target.closest('.workspace-chart-values'))) return;
    qa.changes++;
  }).observe(document, {childList: true, subtree: true});
  new MutationObserver(entries => {
    for (const event of entries) {
      if (qa.resumed != null && !document.hidden && !qa.wake.has(event.target)) {
        qa.wake.set(event.target, { ms: performance.now() - qa.resumed, seq: Number(event.target.dataset.marketSeq),
          stamp: Number(event.target.dataset.marketStamp) });
      }
    }
  }).observe(document, { attributes: true, subtree: true, attributeFilter: ['data-market-seq'] });
  document.addEventListener('visibilitychange', () => {
    if (!document.hidden) qa.resumed = performance.now();
  });
}"""


def install_layout(context, root, count):
    account = uuid4().hex
    email = f"rt-{account[:12]}@example.org"
    http = context.request
    assert http.post(f"{root}/api/auth/register", data={"name": "Streaming QA", "email": email, "password": account}).ok
    assert http.post(f"{root}/_qa/pro", params={"email": email}).json()["updated"]
    configs = [("talib_ema", {"timeperiod": length}) for length in (5, 10, 14, 20, 26, 40, 50, 65, 90, 120)]
    configs.extend([("boll", {"length": 20}), ("channel", {"length": 13}), ("rsi", {"length": 14}),
                    ("macd", {}), ("talib_atr", {"timeperiod": 14})])
    studies = [{"indicator_id": id_, "instance_id": f"study_{index}", "params": params}
               for index, (id_, params) in enumerate(configs)]
    layout = {"workspace_name": "Realtime QA", "version": 0, "layout_grid": "2x2" if count == 4 else "1x1",
              "panes": [{"pane_index": index, "symbol": "BTC-USDT", "market": "CRYPTO", "timeframe": "5m",
                         "active_indicators": studies} for index in range(count)]}
    reply = http.put(f"{root}/api/cloud-workspace/layouts/default", headers={"X-Workspace-Request": "1"}, data=layout)
    assert reply.ok, reply.text()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://localhost:8032")
    parser.add_argument("--foreground", type=int, default=60)
    parser.add_argument("--background", type=int, default=600)
    parser.add_argument("--panes", type=int, choices=(1, 4), default=4)
    parser.add_argument("--headed", action="store_true", help="Run regular Chromium for real tab-visibility testing")
    args = parser.parse_args()
    root = args.url.rstrip("/")
    with sync_playwright() as player:
        browser = player.chromium.launch(headless=not args.headed,
                                         args=["--disable-backgrounding-occluded-windows"] if args.headed else [])
        context = browser.new_context(viewport={"width": 1680, "height": 1100})
        install_layout(context, root, args.panes)
        page = context.new_page()
        errors = []
        gaps = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        context.on("request", lambda request: gaps.append(request.url) if "/gap-fill?" in request.url else None)
        page.add_init_script(f"({METRICS})();")
        page.goto(root, wait_until="domcontentloaded")
        page.bring_to_front()
        ready = page.locator('[data-market-stream="live"][data-market-memory="shared"]')
        expect(ready).to_have_count(args.panes, timeout=50_000)
        expect(page.locator(".workspace-primary-canvas .workspace-chart-values")).to_be_visible()
        assert page.evaluate("crossOriginIsolated")
        feed = lambda: max(row["seq"] for row in context.request.get(root + "/_qa/feed").json()["feeds"])
        before = feed()
        start = monotonic()
        page.evaluate("() => { rtQa.frames = []; rtQa.long = []; rtQa.start = performance.now(); }")
        page.wait_for_timeout(args.foreground * 1000)
        after = feed()
        rate = (after - before) / (monotonic() - start)
        stats = page.evaluate("() => { rtQa.start = 0; return {frames: rtQa.frames, long: rtQa.long, changes: rtQa.changes} }")
        fps = 1000 / median(stats["frames"])
        print(json.dumps({"foreground_s": args.foreground, "panes": args.panes, "wire_fps": round(rate, 2),
                          "raf_median_fps": round(fps, 2), "long_tasks": len(stats["long"]), "chart_updates": stats["changes"],
                          "gap_requests": len(gaps)}, ensure_ascii=False), flush=True)
        assert fps >= 55 and rate >= 95 and stats["changes"] > 0
        assert gaps, "No injected sequence gap reached the recovery endpoint"
        assert not errors, errors
        if args.background > 0:
            page.evaluate("() => { rtQa.resumed = null; rtQa.wake.clear(); }")
            front = context.new_page()
            front.goto("about:blank")
            front.bring_to_front()
            hidden = page.evaluate("document.hidden")
            if not hidden:
                # Headless Chromium may mark multiple tabs visible. The caller still tests
                # the actual scheduler with an injected visibility event, reported separately.
                page.evaluate("""() => {
                  Object.defineProperty(document, 'hidden', { configurable: true, get: () => rtQa.virtualHidden });
                  rtQa.virtualHidden = true;
                  document.dispatchEvent(new Event('visibilitychange'));
                }""")
            stamps = page.locator("[data-market-seq]").evaluate_all("nodes => nodes.map(node => Number(node.dataset.marketSeq))")
            assert len(stamps) == args.panes
            before = feed()
            front.wait_for_timeout(args.background * 1000)
            assert page.locator("[data-market-seq]").evaluate_all("nodes => nodes.map(node => Number(node.dataset.marketSeq))") == stamps
            resume_seq = feed()
            assert (resume_seq - before) / args.background >= 95
            front.close()
            page.bring_to_front()
            if not hidden:
                page.evaluate("() => { rtQa.virtualHidden = false; document.dispatchEvent(new Event('visibilitychange')); }")
            page.wait_for_function("count => rtQa.wake.size === count", arg=args.panes, timeout=2_000, polling="raf")
            restored = page.evaluate("[...rtQa.wake.values()]")
            recovery = max(item["ms"] for item in restored)
            minimum = min(item["seq"] for item in restored)
            maximum = max(item["seq"] for item in restored)
            print(json.dumps({"background_s": args.background, "real_visibility": hidden, "resume_ms": round(recovery, 1),
                              "background_draws": 0, "resume_seq": resume_seq, "drawn_sequence_range": [minimum, maximum]}), flush=True)
            assert minimum >= resume_seq - 10 and len({item["stamp"] for item in restored}) <= 2, restored
            assert recovery <= 100 and not errors, errors
        browser.close()


if __name__ == "__main__":
    main()
