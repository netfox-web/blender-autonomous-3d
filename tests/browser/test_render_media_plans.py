"""Offline Playwright tests for /admin/render media plans (render-media.js)."""

from __future__ import annotations

import json
import re
from typing import Any
from urllib.parse import urlparse

import pytest
from playwright.sync_api import Page, Route, expect

from tests.browser.conftest import TENANT, assert_markup_inert

pytestmark = pytest.mark.browser

BASE_PATH = "/api/pages/render/media-plans"


def _path(url: str) -> str:
    return urlparse(url).path


def _goto_render(page: Page, base_url: str) -> None:
    page.goto(base_url + "/admin/render", wait_until="domcontentloaded")
    page.wait_for_selector("#rd-media-submit", timeout=20_000, state="attached")


def _click_anyway(page: Page, element_id: str) -> None:
    page.evaluate(
        """(id) => {
          const el = document.getElementById(id);
          el.dispatchEvent(new MouseEvent('click', { bubbles: true, cancelable: true }));
        }""",
        element_id,
    )


def test_media_plans_distinct_truth_labels_and_xss_safety(admin_page: Page, admin_server: dict[str, Any]) -> None:
    page = admin_page
    probe = '<img src=x onerror="window.__fox3dXss=1">'
    plans = [
        {
            "planId": "plan-mock-1",
            "tenantId": TENANT,
            "twinId": "twin-1",
            "sku": "SKU-MOCK",
            "kind": "SYNTHETIC_DATASET",
            "status": "MOCK",
            "truthLabel": "MOCK",
            "videoGenerated": False,
            "createdAt": "2026-12-07T01:00:00",
            "result": {"manifestAssetId": "man-1", "truthLabel": "MOCK"},
        },
        {
            "planId": "plan-stub-1",
            "tenantId": TENANT,
            "twinId": "twin-2",
            "sku": "SKU-STUB",
            "kind": "AR_STUB",
            "status": "STUB",
            "truthLabel": "STUB",
            "usdzReserved": True,
            "videoGenerated": False,
            "createdAt": "2026-12-07T01:01:00",
            "result": {"glbAssetId": "glb-1", "usdzReserved": True, "truthLabel": "STUB"},
        },
        {
            "planId": "plan-plan-1",
            "tenantId": TENANT,
            "twinId": "twin-3",
            "sku": "SKU-PLAN",
            "kind": "ASSEMBLY_PLAN",
            "status": "PLAN",
            "truthLabel": "PLAN",
            "videoGenerated": False,
            "createdAt": "2026-12-07T01:02:00",
            "result": {"assembly": [{"part": "frame", "order": 0}], "truthLabel": "PLAN"},
        },
        {
            "planId": "plan-blocked-1",
            "tenantId": TENANT,
            "twinId": "twin-4",
            "sku": f"SKU-BLK-{probe}",
            "kind": "SYNTHETIC_DATASET",
            "status": "BLOCKED",
            "truthLabel": "BLOCKED",
            "blockedReason": f"BLOCKED_MOCK_BLENDER_REQUIRED {probe}",
            "error": "BLOCKED_MOCK_BLENDER_REQUIRED",
            "videoGenerated": False,
            "createdAt": "2026-12-07T01:03:00",
            "result": None,
        },
    ]
    by_id = {p["planId"]: p for p in plans}

    def handle(route: Route) -> None:
        path = _path(route.request.url)
        if route.request.method == "GET" and path == BASE_PATH:
            route.fulfill(json={"items": plans, "total": len(plans), "limit": 50, "offset": 0})
            return
        if route.request.method == "GET" and path.startswith(BASE_PATH + "/"):
            pid = path.rsplit("/", 1)[-1]
            if pid in by_id:
                route.fulfill(json=by_id[pid])
                return
        route.continue_()

    page.route(re.compile(re.escape(BASE_PATH) + r"(?:/[^/]+)?(?:\?.*)?$"), handle)
    _goto_render(page, admin_server["base_url"])

    table = page.locator("#rd-media-table")
    expect(table).to_be_visible()

    # All four truth labels must render with separate badge classes and data-truth values.
    expect(page.locator('#rd-media-body span.st-mock[data-truth="MOCK"]')).to_have_text("MOCK")
    expect(page.locator('#rd-media-body span.st-stub[data-truth="STUB"]')).to_have_text("STUB")
    expect(page.locator('#rd-media-body span.st-plan[data-truth="PLAN"]')).to_have_text("PLAN")
    expect(page.locator('#rd-media-body span.st-blocked[data-truth="BLOCKED"]')).to_have_text("BLOCKED")

    # Click BLOCKED row and verify XSS payload stays text and status is blocked (not success).
    page.locator('#rd-media-body tr[data-plan="plan-blocked-1"]').click()
    expect(page.locator("#rd-media-detail-meta")).to_be_visible()
    expect(page.locator('#rd-media-detail-meta span.st-blocked[data-truth="BLOCKED"]')).to_have_text("BLOCKED")
    expect(page.locator("#rd-media-detail-meta")).to_contain_text("BLOCKED_MOCK_BLENDER_REQUIRED")
    assert "blocked" in (page.locator("#rd-media-status").get_attribute("class") or "")
    assert_markup_inert(page)

    # Click STUB row and verify USDZ reserved text.
    page.locator('#rd-media-body tr[data-plan="plan-stub-1"]').click()
    expect(page.locator('#rd-media-detail-meta span.st-stub[data-truth="STUB"]')).to_have_text("STUB")
    expect(page.locator("#rd-media-detail-meta")).to_contain_text("USDZ 預留：是")

    # Click PLAN row and verify no-video plan summary.
    page.locator('#rd-media-body tr[data-plan="plan-plan-1"]').click()
    expect(page.locator('#rd-media-detail-meta span.st-plan[data-truth="PLAN"]')).to_have_text("PLAN")
    expect(page.locator("#rd-media-detail-meta")).to_contain_text("不產生影片")


def test_media_plan_confirm_snapshot_and_inflight_post_lock(admin_page: Page, admin_server: dict[str, Any]) -> None:
    page = admin_page
    pending: list[Route] = []
    seen: list[dict[str, Any]] = []

    def handle(route: Route) -> None:
        if route.request.method == "GET":
            route.fulfill(json={"items": [], "total": 0, "limit": 50, "offset": 0})
            return
        if route.request.method == "POST":
            seen.append(
                {
                    "body": json.loads(route.request.post_data or "{}"),
                    "tenant": route.request.headers.get("x-tenant-id"),
                }
            )
            pending.append(route)
            return
        route.continue_()

    page.route(re.compile(re.escape(BASE_PATH) + r"(?:\?.*)?$"), handle)
    _goto_render(page, admin_server["base_url"])

    page.locator("#rd-media-twin").fill("twin-snap-01")
    page.locator("#rd-media-kind").select_option("AR_STUB")
    page.locator("#rd-media-idem").fill("idem-snap-01")
    page.locator("#rd-media-submit").click()

    dialog = page.locator("#rd-confirm-media")
    expect(dialog).to_be_visible()
    expect(page.locator("#rd-media-twin")).to_be_disabled()
    expect(page.locator("#rd-media-kind")).to_be_disabled()
    expect(page.locator("#rd-media-idem")).to_be_disabled()
    expect(page.locator("#rd-media-submit")).to_be_disabled()
    expect(page.locator("#rd-tenant")).to_be_disabled()

    snap_text = page.locator("#rd-confirm-media-snap").inner_text()
    assert "twin-snap-01" in snap_text
    assert "AR_STUB" in snap_text
    assert "idem-snap-01" in snap_text
    assert TENANT in snap_text

    # Mutate inputs while dialog is open; POST must still use the original snapshot.
    page.evaluate(
        """() => {
          document.getElementById('rd-media-twin').value = 'mutated-twin';
          document.getElementById('rd-media-kind').value = 'ASSEMBLY_PLAN';
          document.getElementById('rd-media-idem').value = 'mutated-idem';
          document.getElementById('rd-tenant').value = 'mutated-tenant';
        }"""
    )

    page.locator("#rd-confirm-media-yes").click()
    page.wait_for_function(
        """() => {
          const btn = document.getElementById('rd-media-submit');
          const yes = document.getElementById('rd-confirm-media-yes');
          return !!(btn && btn.disabled && yes && yes.disabled);
        }"""
    )
    assert len(pending) == 1

    # Synthetic clicks during in-flight POST must not send a duplicate request.
    _click_anyway(page, "rd-media-submit")
    _click_anyway(page, "rd-confirm-media-yes")
    assert len(pending) == 1

    pending[0].fulfill(
        json={
            "planId": "plan-ar-snap",
            "tenantId": TENANT,
            "twinId": "twin-snap-01",
            "sku": "SQ-SNAP",
            "kind": "AR_STUB",
            "idempotencyKey": "idem-snap-01",
            "status": "STUB",
            "truthLabel": "STUB",
            "usdzReserved": True,
            "videoGenerated": False,
            "result": {"usdzReserved": True, "truthLabel": "STUB"},
        }
    )

    expect(page.locator("#rd-media-submit")).to_be_enabled()
    expect(page.locator("#rd-confirm-media-yes")).to_be_enabled()
    expect(page.locator("#rd-media-status")).to_contain_text("STUB")
    expect(page.locator("#rd-media-status")).to_contain_text("usdzReserved=true")

    assert len(seen) == 1
    assert seen[0]["tenant"] == TENANT
    assert seen[0]["body"] == {
        "twinId": "twin-snap-01",
        "kind": "AR_STUB",
        "idempotencyKey": "idem-snap-01",
    }
    assert "tenantId" not in seen[0]["body"]


def test_media_plan_blocked_and_network_error_handling_with_retry_key(
    admin_page: Page,
    admin_server: dict[str, Any],
) -> None:
    page = admin_page
    mode = {"step": 0}
    seen_keys: list[str] = []

    def handle(route: Route) -> None:
        if route.request.method == "GET":
            route.fulfill(json={"items": [], "total": 0, "limit": 50, "offset": 0})
            return
        if route.request.method == "POST":
            body = json.loads(route.request.post_data or "{}")
            seen_keys.append(str(body.get("idempotencyKey") or ""))
            mode["step"] += 1
            if mode["step"] == 1:
                route.abort("failed")
                return
            route.fulfill(
                json={
                    "planId": "plan-blk-01",
                    "tenantId": TENANT,
                    "twinId": body["twinId"],
                    "kind": body["kind"],
                    "status": "BLOCKED",
                    "truthLabel": "BLOCKED",
                    "blockedReason": "BLOCKED_MOCK_BLENDER_REQUIRED",
                    "error": "BLOCKED_MOCK_BLENDER_REQUIRED",
                    "result": None,
                }
            )
            return
        route.continue_()

    page.route(re.compile(re.escape(BASE_PATH) + r"(?:\?.*)?$"), handle)
    _goto_render(page, admin_server["base_url"])

    # Leave idempotencyKey blank so render-media.js generates & reuses key on retry.
    page.locator("#rd-media-twin").fill("twin-err-01")
    page.locator("#rd-media-kind").select_option("SYNTHETIC_DATASET")
    page.locator("#rd-media-submit").click()
    page.locator("#rd-confirm-media-yes").click()

    status = page.locator("#rd-media-status")
    expect(status).to_contain_text("連線失敗")
    assert "error" in (status.get_attribute("class") or "")
    expect(page.locator("#rd-media-submit")).to_be_enabled()

    # Retry same inputs -> reuses same auto-generated idempotencyKey, gets BLOCKED response.
    page.locator("#rd-media-submit").click()
    page.locator("#rd-confirm-media-yes").click()

    expect(status).to_contain_text("BLOCKED")
    assert "blocked" in (status.get_attribute("class") or "")
    status_text = status.inner_text()
    assert "完成" not in status_text and "成功" not in status_text
    expect(page.locator("#rd-media-submit")).to_be_enabled()
    assert len(seen_keys) == 2 and seen_keys[0] and seen_keys[0] == seen_keys[1]


def test_media_plan_live_mock_e2e_and_narrow_viewport(admin_page: Page, admin_server: dict[str, Any]) -> None:
    page = admin_page
    page.set_viewport_size({"width": 400, "height": 900})

    created = page.request.post(
        admin_server["base_url"] + "/api/digital-twins",
        headers={"X-Tenant-Id": TENANT},
        data={"sku": "SQ-PW-E2E", "dimensions": {"width": 500, "height": 800, "depth": 350}},
    )
    assert created.ok
    twin_id = created.json()["twinId"]

    _goto_render(page, admin_server["base_url"])
    page.locator("#rd-media-twin").fill(twin_id)
    page.locator("#rd-media-kind").select_option("ASSEMBLY_PLAN")
    page.locator("#rd-media-idem").fill("pw-e2e-asm-1")
    page.locator("#rd-media-submit").click()
    page.locator("#rd-confirm-media-yes").click()

    expect(page.locator("#rd-media-status")).to_contain_text("PLAN")
    expect(page.locator("#rd-media-table")).to_be_visible()
    expect(page.locator('#rd-media-body span.st-plan[data-truth="PLAN"]').first).to_have_text("PLAN")
    assert page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth + 2")
    assert not [e for e in getattr(page, "_fox3d_console_errors", []) if "favicon" not in e.lower()]


def test_media_plan_cancel_unlocks_and_tenant_switch_ignores_stale_list(
    admin_page: Page,
    admin_server: dict[str, Any],
) -> None:
    page = admin_page
    posts: list[Any] = []
    pending_get: list[Route] = []
    counts = {"tenant-a": 0}

    def handle(route: Route) -> None:
        req = route.request
        if req.method == "POST":
            posts.append(req.post_data_json)
            route.fulfill(json={"planId": "unused", "status": "PLAN", "truthLabel": "PLAN"})
            return
        tid = req.headers.get("x-tenant-id", "")
        if tid == "tenant-a":
            counts[tid] += 1
            if counts[tid] == 2:
                pending_get.append(route)
                return
        route.fulfill(
            json={
                "items": [
                    {
                        "planId": f"plan-{tid}",
                        "tenantId": tid,
                        "twinId": f"twin-{tid}",
                        "sku": f"SKU-{tid}",
                        "kind": "AR_STUB",
                        "status": "STUB",
                        "truthLabel": "STUB",
                        "usdzReserved": True,
                        "createdAt": "2026-12-07T02:00:00",
                    }
                ],
                "total": 1,
                "limit": 50,
                "offset": 0,
            }
        )

    page.route(re.compile(re.escape(BASE_PATH) + r"(?:\?.*)?$"), handle)
    _goto_render(page, admin_server["base_url"])

    # Cancel confirm dialog: inputs unlock and no POST is sent.
    page.locator("#rd-media-twin").fill("twin-cancel")
    page.locator("#rd-media-submit").click()
    expect(page.locator("#rd-confirm-media")).to_be_visible()
    expect(page.locator("#rd-media-twin")).to_be_disabled()
    page.locator("#rd-confirm-media-no").click()
    expect(page.locator("#rd-confirm-media")).not_to_be_visible()
    expect(page.locator("#rd-media-twin")).to_be_enabled()
    expect(page.locator("#rd-tenant")).to_be_enabled()
    assert posts == []

    # Switch to tenant-a, start a refresh that hangs, then switch to tenant-b before it finishes.
    page.locator("#rd-tenant").fill("tenant-a")
    page.locator("#rd-refresh-twins").click()
    expect(page.locator("#rd-media-body")).to_contain_text("SKU-tenant-a")

    page.locator("#rd-media-refresh").click()
    page.wait_for_function("() => document.getElementById('rd-media-loading') && !document.getElementById('rd-media-loading').hidden")
    assert len(pending_get) == 1

    page.locator("#rd-tenant").fill("tenant-b")
    page.locator("#rd-refresh-twins").click()
    expect(page.locator("#rd-media-body")).to_contain_text("SKU-tenant-b")

    # Fulfill stale tenant-a response late; it must not overwrite tenant-b rows.
    pending_get[0].fulfill(
        json={
            "items": [
                {
                    "planId": "stale-plan",
                    "tenantId": "tenant-a",
                    "twinId": "stale-twin",
                    "sku": "STALE-TENANT-A",
                    "kind": "MOCK",
                    "status": "MOCK",
                    "truthLabel": "MOCK",
                    "createdAt": "2026-12-07T02:00:00",
                }
            ],
            "total": 1,
            "limit": 50,
            "offset": 0,
        }
    )
    assert_markup_inert(page)
    body_text = page.locator("#rd-media-body").inner_text()
    assert "SKU-tenant-b" in body_text
    assert "STALE-TENANT-A" not in body_text
    assert "SKU-tenant-a" not in body_text
