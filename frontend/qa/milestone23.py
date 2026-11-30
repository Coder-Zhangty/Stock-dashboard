"""Exercise the production UI against PostgreSQL, local embeddings and real market data."""
import argparse
import re
from uuid import uuid4

from playwright.sync_api import expect, sync_playwright

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://localhost:8030")
    parser.add_argument("--require-model", action="store_true")
    args = parser.parse_args()
    root = args.url.rstrip("/")
    headers = {"X-Workspace-Request": "1"}
    with sync_playwright() as driver:
        browser = driver.chromium.launch()
        deck = browser.new_context(viewport={"width": 1440, "height": 1000}, locale="zh-CN")
        client = deck.request
        account = uuid4().hex
        registration = client.post(f"{root}/api/auth/register", data={"name": "Grounded Research QA",
            "email": f"report-{account[:10]}@example.org", "password": account})
        assert registration.ok, registration.status
        studies = [{"instance_id": "ema_short", "indicator_id": "talib_ema", "params": {"timeperiod": 20}},
                   {"instance_id": "ema_long", "indicator_id": "talib_ema", "params": {"timeperiod": 50}},
                   {"instance_id": "rsi", "indicator_id": "rsi", "params": {}}]
        layout = {"workspace_name": "Report QA", "version": 0, "layout_grid": "1x1",
                  "panes": [{"pane_index": 0, "symbol": "NVDA", "market": "US", "timeframe": "1D",
                             "active_indicators": studies}]}
        assert client.put(f"{root}/api/cloud-workspace/layouts/default", headers=headers, data=layout).ok
        page = deck.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(root + "/?panel=ai")
        expect(page.locator(".workspace-primary-canvas canvas").first).to_be_visible(timeout=45_000)
        expect(page.locator(".workspace-primary-canvas .workspace-chart-symbol")).to_contain_text(
            re.compile(r"NVDA|NVIDIA"), timeout=30_000)
        with deck.expect_event("response", predicate=lambda response: "/api/v1/knowledge/cards?" in response.url,
                               timeout=20_000) as catalog:
            page.get_by_role("button", name="图解知识库", exact=True).click()
        dialog = page.get_by_role("dialog", name="图解知识库")
        assert catalog.value.ok, (catalog.value.status, catalog.value.text()[:400])
        catalog_payload = catalog.value.json()
        assert catalog_payload["counts"]["INDICATOR"] >= 500 and catalog_payload["counts"]["PATTERN"] >= 500
        assert catalog_payload["source"] == "postgresql"
        expect(dialog.get_by_text(re.compile(r"\d+\s*指标\s*·\s*\d+\s*形态\s*·\s*PostgreSQL"))).to_be_visible()
        dialog.get_by_role("searchbox").fill("看涨吞没")
        dialog.get_by_role("button", name=re.compile("低位放量看涨吞没")).click(timeout=20_000)
        player = dialog.get_by_role("region", name="微剧本 K 线动画")
        expect(player.locator("canvas")).to_be_visible()
        initial = player.locator("canvas").evaluate("(canvas) => canvas.toDataURL()")
        player.get_by_role("button", name="前进").click()
        assert player.locator("canvas").evaluate("(canvas) => canvas.toDataURL()") != initial
        player.get_by_role("button", name="后退").click()
        progress = player.get_by_role("slider")
        expect(progress).to_have_value("0")
        player.get_by_role("button", name="播放", exact=True).click()
        expect(progress).not_to_have_value("0", timeout=3_500)
        player.get_by_role("button", name="暂停", exact=True).click()
        progress.focus()
        progress.press("End")
        expect(player.get_by_text("形态反向边界", exact=False)).to_be_visible()
        player.get_by_role("button", name="反例", exact=True).click()
        expect(progress).to_have_value("0")
        progress.focus()
        progress.press("End")
        expect(player.locator("[data-warning=true]")).to_be_visible()
        dialog.get_by_role("button", name="量化规则", exact=True).click()
        expect(dialog.get_by_text("定义与计算")).to_be_visible()
        page.keyboard.press("Escape")

        page.get_by_role("button", name="数据锚定研报", exact=True).click()
        expect(page.get_by_role("textbox", name="针对活跃图窗的投研问题")).to_be_visible()
        page.get_by_role("textbox", name="针对活跃图窗的投研问题").fill("请对比短期和长期均线，并检查量价与形态是否共振。")
        with deck.expect_event("response", predicate=lambda response: response.url.endswith("/api/v1/research/report"),
                               timeout=120_000) as pending:
            page.get_by_role("button", name="生成研报", exact=True).click()
        response = pending.value
        assert response.ok, response.status
        report = response.json()
        assert report["fact_sheet"]["symbol"] == "NVDA" and report["fact_sheet"]["source"] == "yahoo"
        assert report["retrieval"] == "hybrid", report["retrieval"]
        assert {"ema_short", "ema_long", "rsi"} <= {item["instance_id"] for item in report["fact_sheet"]["active_indicators"]}
        assert {"metadata", "keyword", "semantic"} == {lane for item in report["knowledge"] for lane in item["retrieval"]}
        if args.require_model:
            assert report["mode"] == "model", report["note"]
        for text in ("客观盘面诊断", "指标与形态共振", "假信号风险与失效防线", "数据时效与收盘状态"):
            expect(page.get_by_role("heading", name=text, exact=True)).to_be_visible(timeout=15_000)
        assert not errors, errors
        print("Chromium animation/playback/seek/counterexample and report render: OK")
        print("Report:", report["fact_sheet"]["symbol"], report["freshness"]["source"], report["freshness"]["latest_bar_status"],
              report["retrieval"], report["mode"], report["model"] or report["note"])
        browser.close()


if __name__ == "__main__":
    main()
