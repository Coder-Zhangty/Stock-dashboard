"""Exercise the F10 dashboard on a local candidate with live disclosures."""
import argparse
from datetime import date
from urllib.parse import urlencode, urlsplit

from playwright.sync_api import expect, sync_playwright


TARGETS = (("CN", "600519"), ("US", "AAPL"), ("US", "LCID"))


def check(page, root, market, code, theme, *, touch=False, desktop=False):
    page.add_init_script(f"""
      localStorage.setItem('aurora-locale', 'en-US')
      localStorage.setItem('trade-dashboard:web-theme', '{theme}')
    """)
    params = {"view": "chart", "market": market, "symbol": code, "research": "f10"}
    if desktop:
        params["desktop"] = "1"
    page.goto(f"{root}/?{urlencode(params)}", wait_until="domcontentloaded")
    if desktop:
        page.bring_to_front()
        panel = page.get_by_role("dialog", name="Research center")
        panel.get_by_role("button", name="Close research center").evaluate("(e) => e.click()")
        page.locator(".desktop-menu-items > button").first.evaluate("(e) => e.click()")
        settings = page.locator(".app-settings-dialog[open]")
        settings.get_by_role("combobox", name="Theme").select_option(theme)
        settings.get_by_role("button", name="Close", exact=True).evaluate("(e) => e.click()")
        expect(settings).to_have_count(0)
        page.get_by_role("button", name="Research center", exact=True).evaluate("(e) => e.click()")
        panel.get_by_role("button", name="Company F10", exact=True).evaluate("(e) => e.click()")
    expect(page.locator("html")).to_have_attribute("data-theme", theme)
    panel = page.get_by_role("dialog", name="Research center")
    expect(panel.locator(".f10-kpi")).to_have_count(4, timeout=40000)
    chart = panel.get_by_role("group", name="Last 8 quarters: revenue, profit and YoY")
    expect(chart.locator("rect").first).to_be_attached()
    grid = panel.locator(".f10-overview-grid").evaluate("(e) => getComputedStyle(e).gridTemplateColumns.split(' ').length")
    assert grid == (1 if touch else 2)
    if touch:
        chart.scroll_into_view_if_needed()
        box = chart.bounding_box()
        cdp = page.context.new_cdp_session(page)
        x, y = box["x"] + box["width"] * .35, box["y"] + box["height"] * .40
        cdp.send("Input.dispatchTouchEvent", {"type": "touchStart", "touchPoints": [{"x": x, "y": y}]})
        readout = panel.locator(".f10-trend").first.locator(".f10-readout strong")
        expect(readout).to_be_visible()
        previous = readout.inner_text()
        cdp.send("Input.dispatchTouchEvent", {"type": "touchMove", "touchPoints": [{"x": x + 100, "y": y}]})
        cdp.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})
        expect(readout).not_to_have_text(previous)
    elif desktop:
        chart.evaluate("(e) => e.dispatchEvent(new KeyboardEvent('keydown', {key: 'ArrowRight', bubbles: true}))")
    else:
        chart.focus()
        page.keyboard.press("ArrowRight")
    expect(panel.locator(".f10-trend").first.locator(".f10-readout strong")).to_be_visible()
    if code == "LCID":
        expect(panel.get_by_text("N/A: loss", exact=True)).to_be_visible()
    card = panel.locator(".f10-kpi").first
    if desktop:
        card.evaluate("(e) => e.click()")
    else:
        card.click()
    expect(panel.get_by_role("heading", name="Revenue, profit and margins")).to_be_visible(timeout=24000)
    panel.get_by_label("Period", exact=True).select_option("ttm")
    expect(panel.get_by_role("heading", name="Revenue, profit and margins")).to_be_visible(timeout=24000)
    details = panel.get_by_text("View details", exact=True)
    if desktop:
        details.evaluate("(e) => e.click()")
    else:
        details.click()
    expect(panel.get_by_role("table")).to_be_visible()
    if code == "AAPL":
        period = panel.get_by_role("rowheader").first.inner_text()
        assert period.startswith("Fiscal period ")
        assert date.fromisoformat(period.rsplit(" ", 1)[-1]).weekday() == 5
    print(f"{market}:{code} · {theme} · {'Windows' if desktop else 'mobile' if touch else 'web'} passed", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("url", help="Local candidate base URL")
    parser.add_argument("--electron", help="Loopback DevTools URL for an isolated Windows client")
    args = parser.parse_args()
    if any(urlsplit(url).hostname not in {"127.0.0.1", "localhost"} for url in [args.url, args.electron] if url):
        parser.error("Use an isolated loopback preview")
    with sync_playwright() as playwright:
        if args.electron:
            browser = playwright.chromium.connect_over_cdp(args.electron)
            context = browser.contexts[0]
            page = context.pages[0]
            assert "trade-dashboard-desktop/1.0.1" in page.evaluate("navigator.userAgent")
            page.set_viewport_size({"width": 1440, "height": 860})
            cdp = context.new_cdp_session(page)
            cdp.send("Network.enable")
            cdp.send("Network.setCacheDisabled", {"cacheDisabled": True})
            cdp.send("Network.setBypassServiceWorker", {"bypass": True})
            for market, code in TARGETS:
                for theme in ("dark", "light"):
                    check(page, args.url.rstrip("/"), market, code, theme, desktop=True)
            return
        browser = playwright.chromium.launch()
        for market, code in TARGETS:
            for touch, theme in [(False, "dark"), (False, "light"), (True, "dark"), (True, "light")]:
                page = browser.new_page(viewport={"width": 390 if touch else 1440, "height": 860},
                                        has_touch=touch, is_mobile=touch, service_workers="block")
                errors = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                check(page, args.url.rstrip("/"), market, code, theme, touch=touch)
                assert not errors, errors
                page.close()


if __name__ == "__main__":
    main()
