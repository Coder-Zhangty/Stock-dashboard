"""Real local backend and browser storage; public prices and authenticator are fixtures."""
import argparse
import re
from uuid import uuid4

from playwright.sync_api import expect, sync_playwright


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="http://localhost:8026")
    args = parser.parse_args()
    url = args.url.rstrip("/")
    email = f"qa-{uuid4().hex[:8]}@example.org"
    password = uuid4().hex
    credentials = {"email": email, "password": password}
    headers = {"X-Workspace-Request": "1"}
    stamp = 1_765_000_000_000
    layout = {
        "workspace_name": "QA desk", "version": 0, "layout_grid": "1x1",
        "panes": [{"pane_index": 0, "market": "US", "symbol": "NVDA", "timeframe": "1D"}],
    }
    offline = False

    def prices(route):
        if offline:
            return route.abort("internetdisconnected")
        route.fulfill(json={
            "market": "US", "symbol": "NVDA", "timeframe": "1D", "source": "milestone1_fixture",
            "volume_unit": "shares", "adjustment": "unadjusted",
            "bars": [{"timestamp": stamp + i * 86_400_000, "open": 100 + i, "high": 103 + i,
                      "low": 98 + i, "close": 102 + i, "volume": 1_000 + i} for i in range(85)],
        })

    def cloud(page):
        page.get_by_role("button", name="云工作区", exact=True).click()
        return page.get_by_role("dialog", name="云工作区")

    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        a = browser.new_context(locale="zh-CN", viewport={"width": 1440, "height": 1000})
        b = browser.new_context(locale="zh-CN", viewport={"width": 1440, "height": 1000})
        a.route("**/api/market/series?*", prices)
        b.route("**/api/market/series?*", lambda route: route.fulfill(json={
            "market": "US", "symbol": "NVDA", "timeframe": "1D", "source": "milestone1_fixture",
            "volume_unit": "shares", "adjustment": "unadjusted", "bars": [],
        }))
        registration = a.request.post(url + "/api/auth/register", data=credentials | {"name": "QA browser"})
        assert registration.ok, registration.status
        owner = registration.json()["user"]["id"]
        assert b.request.post(url + "/api/auth/login", data=credentials).ok
        assert a.request.put(url + "/api/cloud-workspace/layouts/default", headers=headers, data=layout).ok
        p, other = a.new_page(), b.new_page()
        errors = []
        p.on("pageerror", lambda error: errors.append(str(error)))
        other.on("pageerror", lambda error: errors.append(str(error)))
        p.goto(url)
        other.goto(url)
        p.wait_for_function("() => !!navigator.serviceWorker.controller")
        p.wait_for_function("async () => !!(await caches.match('/'))")
        expect(p.locator(".workspace-primary-canvas canvas").first).to_be_visible(timeout=30_000)
        d = cloud(p)
        expect(d.get_by_text("待同步操作: 0")).to_be_visible(timeout=20_000)
        expect(d.get_by_label("布局名称")).to_have_value("QA desk", timeout=20_000)
        p.keyboard.press("Escape")
        other_dialog = cloud(other)
        other_dialog.get_by_role("button", name="自选分组", exact=True).click()

        offline = True
        a.set_offline(True)
        p.get_by_role("button", name="趋势工具", exact=True).click()
        p.get_by_role("button", name="水平线", exact=True).click()
        bounds = p.locator(".workspace-primary-canvas canvas").first.bounding_box()
        p.mouse.click(bounds["x"] + bounds["width"] * .6, bounds["y"] + bounds["height"] * .4)
        d = cloud(p)
        d.get_by_label("布局名称").fill("离线布局")
        d.get_by_role("button", name="保存", exact=True).click()
        d.get_by_role("button", name="自选分组", exact=True).click()
        d.get_by_role("button", name="新建分组", exact=True).click()
        d.get_by_role("textbox", name="名称", exact=True).fill("离线研究")
        expect(d.get_by_text(re.compile(r"待同步操作: [2-9]"))).to_be_visible()
        p.keyboard.press("Escape")
        p.reload()
        expect(p.locator(".workspace-primary-canvas canvas").first).to_be_visible(timeout=20_000)
        d = cloud(p)
        expect(d.get_by_label("布局名称")).to_have_value("离线布局")
        d.get_by_role("button", name="自选分组", exact=True).click()
        expect(d.get_by_role("button", name=re.compile("离线研究"))).to_be_visible()
        expect(d.get_by_text(re.compile(r"待同步操作: [2-9]"))).to_be_visible()
        assert b.request.get(url + "/api/drawings?market=US&symbol=NVDA").json() == []

        assert b.request.put(url + "/api/cloud-workspace/layouts/default", headers=headers,
                             data=layout | {"version": 1, "red_up": True}).ok
        offline = False
        a.set_offline(False)
        expect(d.get_by_text("待同步操作: 0")).to_be_visible(timeout=25_000)
        expect(other_dialog.get_by_role("button", name=re.compile("离线研究"))).to_be_visible(timeout=25_000)
        assert len(b.request.get(url + "/api/drawings?market=US&symbol=NVDA").json()) == 1
        merged = b.request.get(url + "/api/cloud-workspace/layouts/default").json()
        assert merged["red_up"] and merged["workspace_name"] == "离线布局"
        print("offline reload, cached prices, durable drawing/watch group/layout, concurrent field merge and cross-device update: OK")

        cdp = a.new_cdp_session(p)
        cdp.send("WebAuthn.enable")
        cdp.send("WebAuthn.addVirtualAuthenticator", {"options": {"protocol": "ctap2", "transport": "internal",
                 "hasResidentKey": True, "hasUserVerification": True, "isUserVerified": True}})
        d.get_by_role("button", name="账号与设备", exact=True).click()
        with p.expect_response(lambda response: response.url.endswith("/api/auth/passkeys/register")) as registered:
            d.get_by_role("button", name="添加通行密钥", exact=True).click()
        assert registered.value.status == 204
        d.get_by_role("button", name="退出登录", exact=True).click()
        p.goto(url + "/?panel=ai")
        with p.expect_response(lambda response: response.url.endswith("/api/auth/passkeys/login")) as signed_in:
            p.get_by_role("button", name="使用通行密钥登录", exact=True).click()
        assert signed_in.value.status == 200
        assert signed_in.value.json()["user"]["id"] == owner
        assert not errors, errors
        print("WebAuthn registration and passwordless login with a virtual authenticator: OK")
        browser.close()


if __name__ == "__main__":
    main()
