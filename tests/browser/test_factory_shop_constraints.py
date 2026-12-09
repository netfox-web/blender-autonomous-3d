"""Playwright: factory shop packet and keep-out dry-run."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest
from playwright.sync_api import Page, Route, expect

from tests.browser.conftest import TENANT

pytestmark = pytest.mark.browser

XSS_MARK = '<img src=x onerror="window.__fox3dXss=1">'


def _flush(page: Page) -> None:
    page.evaluate(
        """() => new Promise((resolve) => {
            let left = 4;
            const hop = () => {
                const channel = new MessageChannel();
                channel.port1.onmessage = () => {
                    if (--left > 0) hop();
                    else resolve(true);
                };
                channel.port2.postMessage(null);
            };
            hop();
        })"""
    )


def test_shop_packet_confirm_locks_snapshot_and_stays_candidate(
    admin_page: Page, admin_server: dict[str, Any]
) -> None:
    page = admin_page
    run_id = next(iter(admin_server["platform"].factory.runs))
    page.goto(admin_server["base_url"] + "/admin/factory#shop-packet", wait_until="domcontentloaded")
    page.wait_for_selector("#sh-runs-tbody tr", timeout=20_000)
    expect(page.locator("#sh-runs-tbody")).to_contain_text(run_id)

    page.evaluate("() => { document.getElementById('sh-confirm').returnValue = 'ok'; }")
    page.locator("#sh-runs-tbody button").first.click()
    expect(page.locator("#sh-run-id")).to_have_value(run_id)
    page.locator("#sh-prepare-btn").click()
    expect(page.locator("#sh-confirm")).to_be_visible()
    assert page.evaluate("() => document.getElementById('sh-confirm').returnValue") == ""
    expect(page.locator("#sh-run-id")).to_be_disabled()
    page.evaluate("() => { document.getElementById('sh-run-id').value = 'changed-after-snapshot'; }")
    page.locator("#sh-confirm-yes").click()

    status = page.locator("#sh-status")
    expect(status).to_be_visible(timeout=20_000)
    expect(status).to_contain_text("製造候選")
    expect(status).to_have_attribute("data-machine", "candidate")
    expect(page.locator("#sh-summary")).to_contain_text("孔數")
    text = page.locator("#shop-packet").inner_text()
    assert "可上機" not in text
    assert "LIVE_CNC" not in text
    _flush(page)
    assert page.evaluate("() => window.__fox3dXss || 0") == 0


def test_shop_packet_network_error_recovers_and_blocked_is_not_ready(admin_page: Page, admin_server: dict[str, Any]) -> None:
    page = admin_page
    run_id = next(iter(admin_server["platform"].factory.runs))
    page.goto(admin_server["base_url"] + "/admin/factory#shop-packet", wait_until="domcontentloaded")
    page.wait_for_selector("#sh-prepare-btn", timeout=20_000)
    page.locator("#sh-run-id").fill(run_id)

    def abort(route: Route) -> None:
        route.abort("failed")

    page.route("**/api/pages/factory/runs/**", abort)
    page.locator("#sh-prepare-btn").click()
    expect(page.locator("#sh-confirm")).to_be_visible()
    page.locator("#sh-confirm-yes").click()
    expect(page.locator("#sh-status")).to_contain_text("連線失敗", timeout=20_000)
    expect(page.locator("#sh-prepare-btn")).to_be_enabled()
    page.unroute("**/api/pages/factory/runs/**")

    def blocked(route: Route) -> None:
        route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps(
                {
                    "liveMachineControl": False,
                    "approvalState": "BLOCKED",
                    "machineReady": False,
                    "blocked": True,
                    "holeCount": 1,
                    "holeTotal": 1,
                    "boardCount": 1,
                    "panelCount": 1,
                    "truncated": False,
                    "previewLabel": "BLOCKED_NO_BLENDER",
                    "compatibilityIssues": [
                        {"code": "HW_HINGE_THICKNESS", "severity": "error", "message": XSS_MARK}
                    ],
                    "edgeBanding": [],
                    "edgeBandingLengthMm": 0,
                }
            ),
        )

    page.route("**/api/pages/factory/runs/**", blocked)
    page.locator("#sh-prepare-btn").click()
    assert page.evaluate("() => document.getElementById('sh-confirm').returnValue") == ""
    page.locator("#sh-confirm-yes").click()
    expect(page.locator("#sh-status")).to_have_attribute("data-machine", "blocked", timeout=20_000)
    expect(page.locator("#sh-status")).to_contain_text("禁止送機")
    expect(page.locator("#sh-issues-tbody")).to_contain_text("HW_HINGE_THICKNESS")
    expect(page.locator("#sh-issues-tbody")).to_contain_text(XSS_MARK)
    text = page.locator("#shop-packet").inner_text()
    assert "可上機" not in text
    _flush(page)
    assert page.evaluate("() => window.__fox3dXss || 0") == 0
    assert page.locator('img[src="x"]').count() == 0
    assert page.locator("[onerror]").count() == 0


def test_constraint_dry_run_snapshots_locks_and_rejects_overlap(
    admin_page: Page, admin_server: dict[str, Any]
) -> None:
    page = admin_page
    posts: list[dict[str, Any]] = []
    held: list[Route] = []

    def abort(route: Route) -> None:
        route.abort("failed")

    page.goto(admin_server["base_url"] + "/admin/factory#keep-outs", wait_until="domcontentloaded")
    page.wait_for_selector("#ct-prepare-btn", timeout=20_000)
    page.route("**/api/pages/factory/constraints", abort)
    page.evaluate("() => { document.getElementById('ct-confirm').returnValue = 'ok'; }")
    page.locator("#ct-prepare-btn").click()
    expect(page.locator("#ct-confirm")).to_be_visible()
    assert page.evaluate("() => document.getElementById('ct-confirm').returnValue") == ""
    expect(page.locator("#ct-width")).to_be_disabled()
    page.locator("#ct-confirm-yes").click()
    expect(page.locator("#ct-status")).to_contain_text("連線失敗", timeout=20_000)
    expect(page.locator("#ct-prepare-btn")).to_be_enabled()
    page.unroute("**/api/pages/factory/constraints")

    def hold(route: Route) -> None:
        if route.request.method == "POST":
            posts.append(json.loads(route.request.post_data or "{}"))
        held.append(route)

    page.locator("#ct-door-w").fill("3600")
    page.locator("#ct-door-x").fill("0")
    page.route("**/api/pages/factory/constraints", hold)
    page.locator("#ct-prepare-btn").click()
    expect(page.locator("#ct-door-w")).to_be_disabled()
    page.evaluate("() => { document.getElementById('ct-door-w').value = '111'; }")
    page.locator("#ct-confirm-yes").click()
    expect(page.locator("#ct-prepare-btn")).to_be_disabled()
    expect(page.locator("#ct-confirm-yes")).to_be_disabled()
    assert held
    held.pop().continue_()
    status = page.locator("#ct-status")
    expect(status).to_be_visible(timeout=20_000)
    expect(status).to_have_attribute("data-placeable", "no")
    expect(status).to_contain_text("禁區重疊")
    expect(page.locator("#ct-prepare-btn")).to_be_enabled()
    assert posts
    assert posts[0]["persist"] is False
    assert posts[0]["space"]["doors"][0]["width"] == 3600
    assert "windows" in posts[0]["space"]
    assert "columns" in posts[0]["space"]
    assert "beams" in posts[0]["space"]
    assert "outlets" in posts[0]["space"]
    assert "keepOuts" in posts[0]["space"]
    text = page.locator("#keep-outs").inner_text()
    assert "可擺" not in text
    assert "可上機" not in text
    assert page.locator('#ct-candidates-tbody tr[data-placeable="yes"]').count() == 0
    expect(page.locator("#ct-candidates-tbody")).to_contain_text("DOOR_COLLISION")


@pytest.mark.parametrize('kind,code', [('beam', 'BEAM_COLLISION'), ('out', 'OUTLET_COLLISION')])
def test_constraint_ui_blocks_full_wall_beam_and_outlet(admin_page: Page, admin_server: dict[str, Any], kind: str, code: str) -> None:
    page = admin_page
    page.goto(admin_server['base_url'] + '/admin/factory#keep-outs', wait_until='domcontentloaded')
    page.locator(f'#ct-{kind}-w').fill('3600')
    page.locator(f'#ct-{kind}-x').fill('0')
    if kind == 'beam':
        page.locator('#ct-beam-z').fill('100')
    else:
        page.locator('#ct-out-z0').fill('0')
        page.locator('#ct-out-z1').fill('400')
    page.locator('#ct-prepare-btn').click()
    page.locator('#ct-confirm-yes').click()
    expect(page.locator('#ct-status')).to_have_attribute('data-placeable', 'no')
    expect(page.locator('#ct-candidates-tbody')).to_contain_text(code)


def test_constraint_ui_rejects_reversed_interval(admin_page: Page, admin_server: dict[str, Any]) -> None:
    page = admin_page
    page.goto(admin_server['base_url'] + '/admin/factory#keep-outs', wait_until='domcontentloaded')
    page.locator('#ct-ko-start').fill('3000')
    page.locator('#ct-ko-end').fill('0')
    page.locator('#ct-prepare-btn').click()
    page.locator('#ct-confirm-yes').click()
    expect(page.locator('#ct-status')).to_contain_text('422')
    assert page.locator('#ct-candidates-tbody tr[data-placeable="yes"]').count() == 0


def test_shop_packet_holes_are_visible_and_safe(admin_page: Page, admin_server: dict[str, Any]) -> None:
    page = admin_page
    def packet(route: Route) -> None:
        route.fulfill(status=200, json={'holeCount': 201, 'holeTotal': 201, 'truncated': True,
            'holes': [{'cabinetId': 'cab-owned', 'productId': 'prod-owned', 'partId': XSS_MARK, 'face': 'left', 'x': 37, 'y': 40, 'diameter': 5, 'depth': 10, 'purpose': 'shelf_pin'}],
            'edgeBanding': [], 'compatibilityIssues': []})
    page.route('**/api/pages/factory/runs/**', packet)
    page.goto(admin_server['base_url'] + '/admin/factory#shop-packet', wait_until='domcontentloaded')
    page.locator('#sh-run-id').fill('example')
    page.locator('#sh-prepare-btn').click()
    page.locator('#sh-confirm-yes').click()
    expect(page.locator('#sh-holes-wrap thead')).to_contain_text('櫃體')
    expect(page.locator('#sh-holes-tbody')).to_contain_text('cab-owned')
    expect(page.locator('#sh-holes-tbody')).to_contain_text(XSS_MARK)
    expect(page.locator('#sh-holes-tbody')).to_contain_text('37')
    expect(page.locator('#sh-holes-tbody')).to_contain_text('shelf_pin')
    expect(page.locator('#sh-holes-note')).to_contain_text('顯示前 1 筆，總數 201')
    assert page.locator('#sh-holes-tbody img').count() == 0


def _wait_state_reads(page: Page, tenant: str, count: int) -> Any:
    """Wait until the page has read this tenant's factory state `count` times."""
    seen = {"n": 0}

    def matched(response: Any) -> bool:
        if response.request.method != "GET" or "/api/pages/factory/state" not in response.url or not response.ok:
            return False
        if response.request.headers.get("x-tenant-id") != tenant:
            return False
        seen["n"] += 1
        return seen["n"] >= count

    return page.expect_response(matched, timeout=20_000)


def test_shop_run_list_follows_tenant_and_run_refresh(admin_page: Page, admin_server: dict[str, Any]) -> None:
    page = admin_page
    seeded = next(iter(admin_server["platform"].factory.runs))
    page.goto(admin_server["base_url"] + "/admin/factory#shop-packet", wait_until="domcontentloaded")
    page.wait_for_selector("#sh-runs-tbody tr", timeout=20_000)
    expect(page.locator("#sh-runs-tbody")).to_contain_text(seeded)

    page.locator("#sh-runs-tbody button").first.click()
    page.locator("#sh-prepare-btn").click()
    page.locator("#sh-confirm-yes").click()
    expect(page.locator("#sh-holes-wrap")).to_be_visible(timeout=20_000)
    expect(page.locator("#sh-run-id")).to_have_value(seeded)

    other = "tenant-shop-empty"
    page.locator("#fc-tenant").fill(other)
    expect(page.locator("#sh-runs-tbody")).not_to_contain_text(seeded)
    expect(page.locator("#sh-runs-empty")).to_contain_text("清單載入中")
    expect(page.locator("#sh-holes-wrap")).to_be_hidden()
    expect(page.locator("#sh-run-id")).to_have_value("")
    with _wait_state_reads(page, other, 2):
        page.locator("#fc-tenant").dispatch_event("change")
    _flush(page)
    expect(page.locator("#sh-runs-tbody")).not_to_contain_text(seeded)
    expect(page.locator("#sh-runs-wrap")).to_be_hidden()
    expect(page.locator("#sh-runs-empty")).to_contain_text("尚無排櫃紀錄")
    expect(page.locator("#sh-holes-wrap")).to_be_hidden()
    expect(page.locator("#sh-summary")).to_be_hidden()
    expect(page.locator("#sh-run-id")).to_have_value("")

    with _wait_state_reads(page, TENANT, 2):
        page.locator("#fc-tenant").fill(TENANT)
        page.locator("#fc-tenant").dispatch_event("change")
    _flush(page)
    expect(page.locator("#sh-runs-tbody")).to_contain_text(seeded)

    created = httpx.post(
        admin_server["base_url"] + "/api/factory/run",
        headers={"X-Tenant-Id": TENANT},
        json={
            "space": {"width": 3600, "depth": 3000, "height": 2600},
            "wallName": "N",
            "productTypes": ["STORAGE_CABINET"],
            "render": False,
        },
        timeout=60.0,
    )
    assert created.status_code == 200
    new_id = created.json()["runId"]
    assert new_id != seeded
    with _wait_state_reads(page, TENANT, 2):
        page.locator("#fc-reload").click()
    _flush(page)
    expect(page.locator("#sh-runs-tbody")).to_contain_text(new_id)
    expect(page.locator("#sh-runs-tbody")).to_contain_text(seeded)
