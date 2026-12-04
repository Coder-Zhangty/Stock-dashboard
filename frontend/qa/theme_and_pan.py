"""Check both themes on the production workbench and drag the plot on both axes."""
import argparse
import math
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect, sync_playwright


CANVAS_PROBE = r"""
window.marketPaint = {price: [], time: [], backgrounds: new Set()};
const text = CanvasRenderingContext2D.prototype.fillText;
CanvasRenderingContext2D.prototype.fillText = function (value, ...rest) {
  const cell = this.canvas.closest('td');
  if (cell?.closest('.workspace-primary-canvas') && cell.querySelector('canvas') === this.canvas) {
    const isPrice = cell.cellIndex === 2 && /^-?[0-9][0-9.,]*%?$/.test(value);
    if (isPrice && cell.parentElement.rowIndex === 0) marketPaint.price.push(Number(String(value).replace(/[,%]/g, '')));
    if (cell.cellIndex === 1 && cell.parentElement.rowIndex > 0) marketPaint.time.push(`${value}@${rest[0]}`);
  }
  return text.call(this, value, ...rest);
};
const fill = CanvasRenderingContext2D.prototype.fillRect;
CanvasRenderingContext2D.prototype.fillRect = function (x, y, w, h) {
  const host = this.canvas.closest('.terminal-chart-card, .workspace-primary-canvas');
  if (host && w > 100 && h > 100) marketPaint.backgrounds.add(this.fillStyle);
  const cell = this.canvas.closest('td');
  if (cell?.closest('.workspace-primary-canvas') && cell.querySelector('canvas') === this.canvas
      && w === this.canvas.width && h === this.canvas.height) {
    if (cell.cellIndex === 2 && cell.parentElement.rowIndex === 0) marketPaint.price = [];
    if (cell.cellIndex === 1 && cell.parentElement.rowIndex > 0) marketPaint.time = [];
  }
  return fill.call(this, x, y, w, h);
};
"""


def verify_colors(elements, light):
    colors = elements.evaluate_all(
        """nodes => nodes.filter(n => n.getClientRects().length).map(n => {
          const css = getComputedStyle(n);
          const canvas = document.createElement('canvas');
          const ctx = canvas.getContext('2d');
          function luminance() {
            const [r,g,b] = ctx.getImageData(0, 0, 1, 1).data;
            const linear = x => x / 255 <= .04045 ? x / 255 / 12.92 : ((x / 255 + .055) / 1.055) ** 2.4;
            return .2126 * linear(r) + .7152 * linear(g) + .0722 * linear(b);
          }
          const surfaces = [];
          for (let parent = n; parent; parent = parent.parentElement) {
            surfaces.unshift(getComputedStyle(parent).backgroundColor);
          }
          for (const color of surfaces) {
            ctx.fillStyle = color;
            ctx.fillRect(0, 0, 1, 1);
          }
          const bg = luminance();
          ctx.fillStyle = css.color;
          ctx.fillRect(0, 0, 1, 1);
          const fg = luminance();
          return { tag: n.tagName, text: n.innerText?.slice(0, 35), bg, contrast: (Math.max(bg, fg) + .05) / (Math.min(bg, fg) + .05) };
        })"""
    )
    assert colors and all((row["bg"] > 0.50 if light else row["bg"] < 0.25) for row in colors), colors
    assert all(row["contrast"] >= 4.5 for row in colors), colors


def click(element):
    expect(element).to_be_visible()
    if element.page.evaluate("Boolean(window.electronAPI?.isElectron)"):
        # Keep the native window's compositor current before injecting a pointer click.
        element.page.screenshot(timeout=5000, scale="css")
        element.click(force=True)
    else:
        element.click()


def verify_pan(page):
    row = page.locator(".workspace-primary-canvas tr").first

    def center(cell):
        box = row.locator("td").nth(cell).bounding_box()
        return box["x"] + box["width"] * .55, box["y"] + box["height"] * .44

    def read_axis():
        # A screenshot also commits a pending canvas paint in a native window.
        if page.evaluate("Boolean(window.electronAPI?.isElectron)"):
            page.screenshot(timeout=5000, scale="css")
        page.wait_for_function("marketPaint.price.length >= 3 && marketPaint.time.length >= 1", polling=50)
        page.evaluate("() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")
        return page.evaluate("({price: [...new Set(marketPaint.price)], time: [...new Set(marketPaint.time)]})")

    def drag(dx, dy):
        x, y = center(1)
        page.mouse.move(x, y)
        page.mouse.down()
        page.mouse.move(x + dx, y + dy, steps=16)
        page.mouse.up()
        return read_axis()

    for logarithmic in (False, True):
        log_button = page.get_by_role("button", name="对数坐标", exact=True)
        if logarithmic:
            click(log_button)
        expect(log_button).to_have_attribute("aria-pressed", str(logarithmic).lower())
        before = read_axis()
        vertical = drag(0, 160)
        assert min(vertical["price"]) > min(before["price"]), (before, vertical)
        assert set(before["time"]) == set(vertical["time"]), (before, vertical)
        horizontal = drag(290, 0)
        assert set(horizontal["time"]) != set(vertical["time"]), (vertical, horizontal)
        # Ignore the last-trade label: the axis tick spacing and range remain manual through a horizontal pan.
        assert len(set(horizontal["price"]) & set(vertical["price"])) >= 3, (vertical, horizontal)
        diagonal = drag(-170, -140)
        assert set(diagonal["time"]) != set(horizontal["time"]), (horizontal, diagonal)
        assert min(diagonal["price"]) < min(horizontal["price"]), (horizontal, diagonal)
        click(page.get_by_role("button", name="适应价格范围", exact=True))
        page.wait_for_function("""before => {
          const after = new Set(marketPaint.price);
          return after.size >= 3 && (before.length !== after.size || before.some(tick => !after.has(tick)));
        }""", arg=diagonal["price"])
        before_wheel = read_axis()
        page.mouse.move(*center(2))
        page.mouse.wheel(0, -160)
        page.wait_for_function("""before => {
          const after = marketPaint.price;
          return after.length >= 3 && Math.max(...after) - Math.min(...after) < before;
        }""", arg=max(before_wheel["price"]) - min(before_wheel["price"]))
        click(page.get_by_role("button", name="适应价格范围", exact=True))
        if logarithmic:
            click(log_button)
    click(page.locator(".drawing-toolbar").get_by_role("button", name="趋势工具", exact=True))
    click(page.get_by_role("button", name="垂直线", exact=True))
    page.mouse.click(*center(1))
    page.wait_for_function("""() => JSON.parse(localStorage.getItem('trade-dashboard:chart-drawings:CRYPTO:BTC-USDT') || '[]')
      .some(drawing => drawing.kind === 'vertical')""")
    page.keyboard.press("Escape")
    layout = page.locator("details:has(.workspace-grid-options)")
    click(layout.locator("summary"))
    shared = layout.get_by_role("checkbox", name="纵向窗格共享时间轴")
    shared.check(force=True)
    click(layout.get_by_role("button", name="2 张图", exact=True))
    expect(page.locator(".workspace-chart-grid")).to_have_attribute("data-shared-axis", "true")
    expect(page.locator(".workspace-primary-canvas tr").nth(2)).to_be_visible(timeout=60000)
    page.evaluate("() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")
    before = read_axis()
    vertical = drag(0, 85)
    assert min(vertical["price"]) > min(before["price"]), (before, vertical)
    click(layout.locator("summary"))
    shared.uncheck(force=True)
    click(layout.get_by_role("button", name="1 张图", exact=True))
    print("Two-axis panning, wheel zoom, auto reset, shared-axis layout, and drawing placement pass", flush=True)


def fixture_series(route):
    query = parse_qs(urlsplit(route.request.url).query)
    if query["market"][0] != "CRYPTO":
        return route.continue_()
    timeframe = query["timeframe"][0]
    step = {"1h": 3_600_000, "2h": 7_200_000, "1d": 86_400_000}.get(timeframe.lower())
    if step is None:
        return route.continue_()
    bars = []
    for index in range(360):
        price = round(60_000 + index * 18 + 1_200 * math.sin(index / 10), 2)
        bars.append({"timestamp": 1795996800000 - (360 - index) * step, "open": price,
                     "high": price + 160, "low": price - 180, "close": price + (100 if index % 2 else -100),
                     "volume": 100 + index})
    route.fulfill(json={"market": "CRYPTO", "symbol": query["symbol"][0], "timeframe": timeframe,
                        "adjustment": "unadjusted", "source": "qa", "volume_unit": "base_asset", "bars": bars})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("url")
    parser.add_argument("--electron", help="CDP endpoint for an isolated Electron QA profile")
    parser.add_argument("--screenshots", type=Path)
    parser.add_argument("--theme-only", action="store_true")
    args = parser.parse_args()
    with sync_playwright() as playwright:
        if args.electron:
            browser = playwright.chromium.connect_over_cdp(args.electron)
            context = browser.contexts[0]
            page = context.pages[0]
            cdp = context.new_cdp_session(page)
            cdp.send("Emulation.clearDeviceMetricsOverride")
            cdp.send("Emulation.setFocusEmulationEnabled", {"enabled": True})
        else:
            browser = playwright.chromium.launch()
            page = browser.new_page(viewport={"width": 1440, "height": 950})
        page.set_default_timeout(15000)
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.route("**/api/market/series?*", fixture_series)
        page.route_web_socket("**/api/v1/market/stream?*", lambda socket: socket.close())
        page.route("**/api/news/summary/enabled", lambda route: route.fulfill(json={"enabled": True}))
        page.route("**/api/news/summary", lambda route: route.fulfill(json={"summary": "市场资讯摘要"}))
        page.add_init_script(CANVAS_PROBE + """
          if (!localStorage.getItem('trade-dashboard:workspace')) {
            const symbol = {market:'CRYPTO',code:'BTC-USDT'};
            localStorage.setItem('trade-dashboard:workspace', JSON.stringify({symbol,period:'120min'}));
          }
          if (new URLSearchParams(location.search).get('view') === 'chart') {
            for (const key of Object.keys(localStorage)) {
              if (key.startsWith('trade-dashboard:desktop-viewport-')) localStorage.removeItem(key);
            }
          }
        """)
        url = args.url.rstrip("/")
        chart_url = url + ("/?desktop=1&view=chart&market=CRYPTO&symbol=BTC-USDT&period=120min" if args.electron else "/")
        page.goto(chart_url, wait_until="domcontentloaded")
        page.bring_to_front()

        def screenshot(name):
            if args.screenshots:
                client = "windows" if args.electron else "web"
                page.screenshot(path=args.screenshots / f"{client}-{name}.png", animations="disabled")

        def settings(theme, audit=False):
            dialog = page.locator(".app-settings-dialog[open]")
            if args.electron:
                # Invoke the menu item through the DOM: the native title bar may take focus during navigation.
                page.locator(".desktop-menu-items > button").first.evaluate("(button) => button.click()")
            else:
                click(page.get_by_role("button", name="设置", exact=True))
            expect(dialog).to_have_accessible_name("外观与行情", timeout=15000)
            dialog.get_by_role("combobox", name="主题").select_option(theme)
            expect(page.locator("html")).to_have_attribute("data-theme", theme)
            if audit:
                verify_colors(dialog.locator(".settings-section p, .settings-display select"), theme == "light")
                click(dialog.get_by_role("button", name="账户与安全"))
                fields = dialog.locator(".account-form input")
                if args.electron and not fields.count():
                    fields = dialog.locator(".account-form .account-note")
                expect(fields.first).to_be_visible()
                verify_colors(fields, theme == "light")
            click(dialog.get_by_role("button", name="关闭"))

        expect(page.locator(".workspace-primary-canvas canvas").first).to_be_visible(timeout=60000)
        if not args.theme_only:
            settings("dark")
            verify_pan(page)

        for theme in ("light", "dark"):
            light = theme == "light"
            settings(theme, audit=True)
            click(page.locator("details:has(.workspace-grid-options) summary"))
            labels = page.locator("details[open]:has(.workspace-grid-options) label")
            labels.nth(1).hover(force=True)
            verify_colors(labels, light)
            screenshot(f"grid-{theme}")
            click(page.locator("details[open]:has(.workspace-grid-options) summary"))
            verify_colors(page.locator(".drawing-toolbar"), light)
            click(page.locator(".workspace-toolbar .workspace-indicator-trigger"))
            catalog = page.locator(".indicator-catalog")
            catalog.locator(".catalog-searchbar input").fill("boll")
            row = catalog.locator(".catalog-result-main").first
            expect(row).to_be_visible()
            if light:
                click(row)
            row.hover(force=True)
            edit = catalog.locator(".catalog-instance-toolbar button[aria-expanded]").first
            expect(edit).to_be_visible()
            if edit.get_attribute("aria-expanded") != "true":
                click(edit)
            fields = catalog.locator(".catalog-parameters input[type=number]")
            expect(fields.first).to_be_visible()
            verify_colors(fields, light)
            fields.first.scroll_into_view_if_needed()
            screenshot(f"indicator-{theme}")
            page.keyboard.press("Escape")
            click(page.get_by_role("button", name="图解知识库", exact=True))
            knowledge = page.locator(".knowledge-dialog")
            expect(knowledge).to_be_visible()
            verify_colors(knowledge.locator(".knowledge-list input, .knowledge-list select"), light)
            click(knowledge.get_by_role("button", name="关闭"))
            click(page.locator(".workspace-research-tool"))
            verify_colors(page.locator(".research-tools-card h3"), light)
            click(page.locator(".workspace-research-tool"))
            click(page.locator(".cloud-toolbar-button"))
            cloud = page.locator(".cloud-workspace-dialog")
            expect(cloud).to_be_visible()
            verify_colors(cloud.locator("h2, section > p"), light)
            click(cloud.get_by_role("button", name="关闭"))
            click(page.locator(".workspace-ai-tool"))
            chat = page.locator(".workspace-sidebar-chat :is(.chat-panel, .workspace-chat-login)")
            expect(chat).to_be_visible()
            fields = chat.locator("textarea, .account-form input")
            if args.electron and not fields.count():
                fields = chat.locator(".account-form .account-note")
            expect(fields.first).to_be_visible()
            verify_colors(fields, light)
            click(page.locator(".workspace-ai-tool"))

        if args.electron:
            click(page.locator(".desktop-chrome-screener"))
        else:
            click(page.get_by_role("navigation").get_by_role("button", name="股票筛选器", exact=True))
        click(page.get_by_role("button", name="截面选股", exact=True))
        click(page.get_by_role("button", name="财经快讯", exact=True))
        expect(page.locator(".terminal-summary-body")).to_have_text("市场资讯摘要")
        for theme in ("light", "dark"):
            settings(theme)
            verify_colors(page.locator(".research-form select, .research-form input:not([type=checkbox]), .research-form > p"),
                          theme == "light")
            verify_colors(page.locator(".terminal-summary h3, .terminal-summary-body, .terminal-summary select"), theme == "light")
            screenshot(f"scanner-news-{theme}")

        click(page.get_by_role("button", name="板块", exact=True))
        sector = page.get_by_role("button", name="行业板块", pressed=True)
        for theme in ("light", "dark"):
            settings(theme)
            verify_colors(sector, theme == "light")

        minute_route = "**/api/market/minute/600519"
        minute_data = [{"time": f"09:{30 + index}", "price": 1400 + index, "avg_price": 1400 + index / 2,
                        "volume": 100 + 10 * index} for index in range(20)]
        page.route(minute_route, lambda route: route.fulfill(
            json={"data": minute_data, "date": "2026-11-30", "prev_close": 1403}))
        if args.electron:
            page.goto(url + "/?desktop=1&view=detail&market=CN&symbol=600519")
        else:
            page.evaluate("""localStorage.setItem('trade-dashboard:workspace', JSON.stringify({
              symbol:{market:'CN',code:'600519'},period:'daily'
            }))""")
            page.goto(url)
            click(page.locator(".workspace-quote-panel").get_by_role("button", name="个股详情"))
        detail = page.locator(".terminal-chart-card")
        expect(detail.get_by_text("1419.00", exact=False).first).to_be_visible(timeout=30000)
        for theme, fill in (("light", "#ffffff"), ("dark", "#101010")):
            page.evaluate("marketPaint.backgrounds.clear()")
            settings(theme)
            verify_colors(page.locator(".terminal-chart-toolbar button"), theme == "light")
            page.wait_for_function("fill => marketPaint.backgrounds.has(fill)", arg=fill)
            screenshot(f"detail-{theme}")
        page.unroute(minute_route)
        page.route(minute_route, lambda route: route.fulfill(json={"data": []}))
        empty = detail.get_by_text("暂无分时数据", exact=False)
        expect(empty).to_be_visible()
        for theme in ("light", "dark"):
            settings(theme)
            verify_colors(empty, theme == "light")
        bars = [{"trade_date": f"2026-11-{day:02}", "open": 1400 + day, "high": 1403 + day,
                 "low": 1399 + day, "close": 1402 + day, "volume": 100 + day, "amount": 140_000}
                for day in range(1, 21)]
        page.route("**/api/market/kline/600519?*", lambda route: route.fulfill(json={"data": bars}))
        click(detail.get_by_role("button", name="K线", exact=True))
        expect(detail.locator("canvas").first).to_be_visible()
        for theme, fill in (("light", "#ffffff"), ("dark", "#101010")):
            page.evaluate("marketPaint.backgrounds.clear()")
            settings(theme)
            verify_colors(detail.locator(".terminal-chart-toolbar button:not(:disabled)"), theme == "light")
            page.wait_for_function("fill => marketPaint.backgrounds.has(fill)", arg=fill)
            screenshot(f"detail-kline-{theme}")
        assert not errors, errors
        print("Both themes: layout, drawing rail, parameter fields, knowledge, research, cloud, account/AI, scanner/news, and detail canvas", flush=True)


if __name__ == "__main__":
    main()
