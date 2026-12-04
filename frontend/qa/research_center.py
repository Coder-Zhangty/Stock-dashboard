"""Smoke-test the live-source research UI against an isolated same-origin backend."""
import argparse
import re
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright


def check(page, url, *, desktop):
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.add_init_script("localStorage.setItem('aurora-locale','en-US')")
    page.goto(f"{url}/?view=chart&market=CN&symbol=600519{'&desktop=1' if desktop else ''}", wait_until="domcontentloaded")
    button = page.get_by_role("button", name="Research center", exact=True)
    expect(button).to_be_visible(timeout=20000)
    plot = page.locator(".workspace-primary-canvas")
    expect(plot).to_be_visible()
    button.click()
    dialog = page.get_by_role("dialog", name="Research center")
    expect(dialog).to_be_visible()
    expect(dialog.locator(".f10-kpi").first).to_contain_text("Revenue", timeout=20000)
    dialog.get_by_role("button", name="Financials", exact=True).click()
    expect(dialog.get_by_role("heading", name="Revenue, profit and margins")).to_be_visible(timeout=12000)
    dialog.get_by_label("Statement", exact=True).select_option("cash_flow")
    expect(dialog.get_by_role("heading", name="Cash flow and free cash flow")).to_be_visible(timeout=12000)
    dialog.get_by_label("Period", exact=True).select_option("annual")
    dialog.get_by_text("View details", exact=True).click(timeout=12000)
    expect(dialog.get_by_role("table").first).to_be_visible(timeout=12000)
    dialog.get_by_role("button", name="Filings", exact=True).click()
    dialog.locator(".f10-filing-toggle").first.click(timeout=12000)
    expect(dialog.get_by_role("link", name="Read original filing")).to_have_attribute("href", re.compile(r"https://pdf\.dfcfw\.com/.+"), timeout=12000)
    dialog.get_by_role("button", name="Peer comparison").click()
    dialog.get_by_role("button", name="Add peer").click()
    search = page.locator("dialog.workspace-symbol-dialog[open] input[role=combobox]")
    expect(search).to_be_visible()
    search.fill("601318")
    page.keyboard.press("Escape")
    expect(dialog).to_be_visible()
    dialog.get_by_role("button", name="Event calendar", exact=True).click()
    expect(dialog.get_by_label("Time zone")).to_be_visible()
    dialog.get_by_label("Time zone").select_option("America/New_York")
    expect(dialog.get_by_label("Time zone")).to_have_value("America/New_York")
    dialog.get_by_role("button", name="Cross-market screener", exact=True).click()
    dialog.get_by_role("button", name="Run screen").click()
    expect(dialog.get_by_text("Matched / universe / excluded / unavailable", exact=False)).to_be_visible(timeout=12000)
    dialog.get_by_role("button", name="Macro and industries", exact=True).click()
    expect(dialog.get_by_text("Consumer prices (seasonally adjusted)", exact=True)).to_be_visible(timeout=12000)
    dialog.get_by_role("button", name="Close research center").click()
    expect(dialog).to_have_count(0)
    expect(plot).to_be_visible()
    if errors:
        raise AssertionError(errors)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="http://127.0.0.1:8063")
    parser.add_argument("--electron", help="DevTools endpoint of an isolated test instance of the Windows package")
    args = parser.parse_args()
    base = args.url.rstrip("/")
    if urlsplit(base).hostname not in {"127.0.0.1", "localhost"}:
        parser.error("Use an isolated loopback backend")
    with sync_playwright() as playwright:
        if not args.electron:
            browser = playwright.chromium.launch()
            for width, theme in ((1280, "dark"), (420, "light")):
                page = browser.new_page(viewport={"width": width, "height": 820}, service_workers="block")
                page.add_init_script(f"localStorage.setItem('trade-dashboard:web-theme','{theme}')")
                check(page, base, desktop=False)
                expect(page.locator("html")).to_have_attribute("data-theme", theme)
                page.close()
                print(f"Web: {width}px {theme} passed", flush=True)
            browser.close()
            return
        if urlsplit(args.electron).hostname not in {"127.0.0.1", "localhost"}:
            parser.error("Use an isolated loopback DevTools endpoint")
        browser = playwright.chromium.connect_over_cdp(args.electron)
        page = browser.contexts[0].pages[0]
        if "trade-dashboard-desktop/1.0.1" not in page.evaluate("navigator.userAgent"):
            raise AssertionError("Expected the packaged Windows 1.0.1 client")
        check(page, base, desktop=True)
        print("Packaged Windows 1.0.1: isolated backend UI passed", flush=True)


if __name__ == "__main__":
    main()
