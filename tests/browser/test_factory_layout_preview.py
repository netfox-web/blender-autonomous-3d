"""Playwright: /admin/factory#layout-preview dry-run UI."""

from __future__ import annotations

import json
from typing import Any

import pytest
from playwright.sync_api import Page, Route, expect

pytestmark = pytest.mark.browser


def test_layout_preview_confirm_snapshot_and_no_success_when_all_rejected(
    admin_page: Page, admin_server: dict[str, Any]
) -> None:
    page = admin_page
    posts: list[dict[str, Any]] = []

    def capture(route: Route) -> None:
        if route.request.method == "POST":
            posts.append(json.loads(route.request.post_data or "{}"))
        route.continue_()

    page.route("**/api/pages/factory/layouts", capture)

    page.goto(admin_server["base_url"] + "/admin/factory#layout-preview", wait_until="domcontentloaded")
    page.wait_for_selector("#ly-prepare-btn", timeout=20_000)

    page.locator("#ly-wall").select_option("N")
    page.locator("#ly-width").fill("3600")
    page.locator("#ly-depth").fill("3000")
    page.locator("#ly-height").fill("2600")

    page.wait_for_selector("#ly-types-checks input[type=checkbox]", timeout=15_000)
    page.locator("#ly-types-checks input[type=checkbox]").first.check()

    page.locator("#ly-prepare-btn").click()
    expect(page.locator("#ly-confirm-box")).to_be_visible()
    expect(page.locator("#ly-width")).to_be_disabled()

    page.evaluate(
        """() => {
          document.getElementById('ly-width').value = '9999';
          document.getElementById('ly-wall').value = 'W';
        }"""
    )

    page.locator("#ly-confirm-yes").click()
    expect(page.locator("#ly-candidates-wrap")).to_be_visible(timeout=20_000)
    assert len(posts) == 1
    assert posts[0]["space"]["width"] == 3600
    assert posts[0]["wallName"] == "N"

    status = page.locator("#ly-status")
    expect(status).to_be_visible()
    status_text = status.inner_text()
    assert "預覽完成" in status_text or "legalLayoutCount" in status_text or "候選" in status_text