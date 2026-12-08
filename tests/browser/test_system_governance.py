"""Offline browser checks for /admin/system governance, drain confirm, and safe text."""

from __future__ import annotations

from typing import Any

import httpx
import pytest
from playwright.sync_api import Page, Route

from tests.browser.conftest import TENANT, XSS_PROBE, XSS_STRING, assert_markup_inert

pytestmark = pytest.mark.browser


def _gpu(name: str) -> dict[str, Any]:
    return {
        "blender": True,
        "blenderVersion": "mock-4.2",
        "cuda": True,
        "optix": True,
        "gpuCount": 1,
        "gpuName": name,
        "vramGb": 8,
        "driver": "mock",
        "mock": True,
        "discoverySource": "MOCK",
        "gpus": [{"gpuIndex": 0, "name": name, "vramGb": 8, "freeVramGb": 8}],
    }


def _open(page: Page, base: str) -> None:
    page.goto(base + "/admin/system", wait_until="domcontentloaded")
    page.wait_for_selector("#coverage", timeout=20_000)
    page.wait_for_selector("#node-dialog", state="attached", timeout=20_000)
    page.wait_for_function(
        """() => {
            const items = [...document.querySelectorAll('#coverage li.coverage-live')];
            return items.length === 24 && items.every((li) => /：([1-9]\\d*) 條路由/.test(li.textContent || ''));
        }""",
        timeout=20_000,
    )


def test_system_page_shows_route_coverage_and_truth_labels(admin_page: Page, admin_server: dict[str, Any]) -> None:
    page = admin_page
    _open(page, admin_server["base_url"])
    body = page.inner_text("body")
    for label in ("功能路由覆蓋統計", "算力節點與優雅排空控制", "腳本簽章與沙箱安全邊界", "MOCK", "PARTIAL", "UNAVAILABLE"):
        assert label in body
    sandbox = page.inner_text("#sandbox")
    assert "liveCnc" in sandbox and "false" in sandbox
    assert "PARTIAL" in sandbox
    assert "僅有簽章欄位／未驗證" in sandbox
    assert "SIGNED" not in sandbox
    assert page.locator("#coverage").inner_text().endswith("未認領路由：0") or "未認領路由：0" in page.locator("#coverage").inner_text()


def test_drain_dialog_snapshots_inputs_and_resets_return_value(admin_page: Page, admin_server: dict[str, Any]) -> None:
    page = admin_page
    base = admin_server["base_url"]
    _open(page, base)
    page.evaluate("() => { document.getElementById('node-dialog').returnValue = 'confirm'; }")
    page.locator("#node-reason").fill("keep-me")
    page.locator('button.node-action[data-target="5080-1"][data-action="drain"]').click()
    assert page.evaluate("() => document.getElementById('node-dialog').open") is True
    assert page.evaluate("() => document.getElementById('node-dialog').returnValue") == ""
    assert page.locator("#node-reason").is_disabled()
    assert "keep-me" in page.locator("#node-dialog-summary").inner_text()
    page.evaluate("() => { document.getElementById('node-reason').value = 'changed-after-snapshot'; }")
    with page.expect_request(lambda request: request.method == "POST" and request.url.endswith("/nodes/5080-1/control")) as posted:
        page.locator("#node-confirm").click()
    body = posted.value.post_data_json
    assert isinstance(body, dict)
    assert body["reason"] == "keep-me"
    assert body["action"] == "drain"
    assert body["confirm"] is True
    assert isinstance(body["idempotencyKey"], str) and body["idempotencyKey"]
    page.wait_for_function(
        """() => {
            const card = [...document.querySelectorAll('#nodes article')].find((node) => (node.textContent || '').includes('5080-1'));
            return !!card && (card.textContent || '').includes('draining');
        }""",
        timeout=20_000,
    )
    anonymous = httpx.post(
        f"{base}/api/pages/system/nodes/5080-1/control",
        headers={"X-Tenant-Id": "sonaqueen-home"},
        json=body,
    )
    assert anonymous.status_code == 401
    assert anonymous.json()["detail"] == "需要經驗證的管理員身分"
    assert "Traceback" not in anonymous.text
    with httpx.Client(base_url=base, timeout=30.0) as session:
        opened = session.get("/admin/system")
        assert opened.status_code == 200
        replay = session.post(
            "/api/pages/system/nodes/5080-1/control",
            headers={"X-Tenant-Id": "sonaqueen-home"},
            json=body,
        )
        assert replay.status_code == 200
        assert replay.json()["replayed"] is True
        assert replay.json()["killed"] is False
        conflict = session.post(
            "/api/pages/system/nodes/5080-1/control",
            headers={"X-Tenant-Id": "sonaqueen-home"},
            json={**body, "reason": "other-reason"},
        )
        assert conflict.status_code == 409
        missing = session.post(
            "/api/pages/system/nodes/no-such-node/control",
            headers={"X-Tenant-Id": "sonaqueen-home"},
            json={"action": "drain", "reason": "missing", "confirm": True, "idempotencyKey": "browser-missing"},
        )
        assert missing.status_code == 404
        invalid = session.post(
            "/api/pages/system/nodes/5090-1/control",
            headers={"X-Tenant-Id": "sonaqueen-home"},
            json={"action": "drain", "confirm": True},
        )
        assert invalid.status_code == 422


def test_drain_cancel_and_network_failure_do_not_stick(admin_page: Page, admin_server: dict[str, Any]) -> None:
    page = admin_page
    posts: list[Route] = []

    def count(route: Route) -> None:
        if route.request.method == "POST":
            posts.append(route)
        route.fallback()

    page.route("**/api/pages/system/nodes/**", count)
    _open(page, admin_server["base_url"])
    page.locator("#node-reason").fill("do-not-send")
    page.locator('button.node-action[data-target="5090-1"][data-action="resume"]').click()
    assert page.evaluate("() => document.getElementById('node-dialog').open") is True
    page.locator("#node-cancel").click()
    assert page.evaluate("() => document.getElementById('node-dialog').open") is False
    assert posts == []
    assert page.locator("#node-reason").is_enabled()

    def fail(route: Route) -> None:
        if route.request.method == "POST":
            route.abort("failed")
            return
        route.fallback()

    page.unroute("**/api/pages/system/nodes/**")
    page.route("**/api/pages/system/nodes/**", fail)
    page.locator("#node-reason").fill("will-fail")
    page.locator('button.node-action[data-target="5090-1"][data-action="disable"]').click()
    page.locator("#node-confirm").click()
    page.wait_for_function(
        """() => {
            const error = document.getElementById('node-dialog-error');
            const confirm = document.getElementById('node-confirm');
            return !!error && (error.textContent || '').includes('連線失敗') && !!confirm && !confirm.disabled;
        }""",
        timeout=20_000,
    )
    assert page.evaluate("() => document.getElementById('node-dialog').open") is True
    assert "成功" not in page.locator("#node-dialog-error").inner_text()


def test_node_name_xss_stays_text(admin_page: Page, admin_server: dict[str, Any]) -> None:
    platform = admin_server["platform"]
    platform.register_node(target_key="xss-node", name=XSS_STRING, detected=_gpu(XSS_STRING), owner_tenant=TENANT)
    page = admin_page
    _open(page, admin_server["base_url"])
    assert XSS_PROBE in page.inner_text("#nodes")
    assert_markup_inert(page)
    page.locator("#node-reason").fill(XSS_STRING)
    page.locator('button.node-action[data-target="xss-node"][data-action="drain"]').click()
    assert XSS_PROBE in page.locator("#node-dialog-summary").inner_text()
    assert_markup_inert(page)
    page.locator("#node-cancel").click()
