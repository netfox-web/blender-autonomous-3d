"""Offline panel: snapshotted confirm, text-only QA, recoverable network failure."""
import json

import pytest
from playwright.sync_api import Route, expect

pytestmark = pytest.mark.browser

XSS = '<img src=x onerror="alert(1)">'


def _item(role: str, *, rejected: bool) -> dict:
    return {
        "requestId": "req-reject" if rejected else "req-mock",
        "status": "BLOCKED" if rejected else "FIXTURE",
        "qaStatus": "REJECT_COMMERCE_QA" if rejected else "APPROVED_FOR_ASSET_REVIEW",
        "approved": not rejected,
        "truthLabel": "BLOCKED" if rejected else "MOCK",
        "views": [{"viewRole": role, "truthLabel": "MOCK"}],
        "contentPackId": None,
        "renderPackId": None,
        "commercialAssetProductionReady": True,
        "liveGenerativeCommerceReady": True,
        "globalProductionReady": True,
    }


def test_commerce_panel_renders_text_and_locks_snapshot(admin_page, admin_server):
    page = admin_page
    posted = []

    def handle(route: Route) -> None:
        if route.request.method == "POST":
            posted.append((route.request.post_data_json, route.request.headers["x-tenant-id"]))
            route.fulfill(status=200, json=_item("FRONT_OPEN", rejected=False))
            return
        route.fulfill(status=200, json={"items": [
            _item(XSS, rejected=True),
            _item("FRONT_OPEN", rejected=False),
        ], "limit": 20, "offset": 0})

    page.route("**/api/readiness/commerce-packs/requests**", handle)
    page.set_viewport_size({"width": 400, "height": 800})
    page.goto(admin_server["base_url"] + "/admin/readiness")
    panel = page.locator("#commerce-packs")
    expect(panel.locator("#cp-list")).to_contain_text("REJECT_COMMERCE_QA")
    expect(panel.locator("#cp-list")).to_contain_text(XSS)
    expect(panel.locator("#cp-list")).to_contain_text("BLOCKED")
    expect(panel.locator("#cp-list")).to_contain_text("FRONT_OPEN MOCK")
    expect(panel.locator("#cp-list")).to_contain_text("未就緒")
    assert panel.locator("img").count() == 0
    assert "核准" not in panel.locator("#cp-list").inner_text()
    page.locator("#cp-key").fill("original")
    page.locator("#cp-submit").click()
    expect(page.locator("#cp-dialog")).to_be_visible()
    assert page.locator("#cp-key").is_disabled()
    assert "original" in page.locator("#cp-snap").inner_text()
    page.locator("#rd-tenant").evaluate("el => { el.value = 'changed'; }")
    page.locator("#cp-key").evaluate("el => { el.value = 'changed'; }")
    page.locator("#cp-confirm").click()
    page.locator("#cp-dialog").wait_for(state="hidden")
    assert posted == [({"idempotencyKey": "original"}, "sonaqueen-home")]
    expect(page.locator("#cp-status")).to_contain_text("MOCK")
    expect(page.locator("#cp-status")).to_contain_text("未就緒")
    assert "核准" not in page.locator("#cp-status").inner_text()
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")


def test_commerce_post_disables_confirm_until_the_request_finishes(admin_page, admin_server):
    page = admin_page
    pending: list[Route] = []

    def handle(route: Route) -> None:
        if route.request.method == "POST":
            pending.append(route)
            return
        route.fulfill(status=200, json={"items": [], "limit": 20, "offset": 0})

    page.route("**/api/readiness/commerce-packs/requests**", handle)
    page.goto(admin_server["base_url"] + "/admin/readiness#commerce-packs")
    page.locator("#cp-key").fill("held")
    page.locator("#cp-submit").click()
    page.locator("#cp-confirm").click()
    page.wait_for_function(
        """() => {
          const confirm = document.getElementById('cp-confirm');
          const cancel = document.getElementById('cp-cancel');
          return !!(confirm && confirm.disabled && cancel && cancel.disabled);
        }"""
    )
    assert len(pending) == 1
    page.evaluate(
        """() => {
          document.getElementById('cp-confirm').dispatchEvent(
            new MouseEvent('click', { bubbles: true, cancelable: true }));
        }"""
    )
    assert len(pending) == 1
    pending[0].fulfill(
        status=200,
        content_type="application/json",
        body=json.dumps(_item("FRONT_CLOSED", rejected=True)),
    )
    page.wait_for_function("() => !document.getElementById('cp-confirm').disabled")
    text = page.locator("#cp-status").inner_text()
    assert "REJECT_COMMERCE_QA" in text and "BLOCKED" in text and "核准" not in text


def test_commerce_network_failure_keeps_the_dialog_usable(admin_page, admin_server):
    page = admin_page

    def handle(route: Route) -> None:
        if route.request.method == "POST":
            route.abort()
            return
        route.fulfill(status=200, json={"items": [], "limit": 20, "offset": 0})

    page.route("**/api/readiness/commerce-packs/requests**", handle)
    page.goto(admin_server["base_url"] + "/admin/readiness#commerce-packs")
    page.locator("#cp-key").fill("net")
    page.locator("#cp-submit").click()
    page.locator("#cp-confirm").click()
    expect(page.locator("#cp-error")).to_contain_text("失敗")
    expect(page.locator("#cp-dialog")).to_be_visible()
    expect(page.locator("#cp-confirm")).to_be_enabled()
    expect(page.locator("#cp-status")).to_contain_text("操作失敗")
