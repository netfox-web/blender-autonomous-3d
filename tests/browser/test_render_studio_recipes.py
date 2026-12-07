"""Offline Playwright tests for /admin/render studio recipes (render-studio.js)."""

from __future__ import annotations

from typing import Any
from urllib.parse import urlparse

import re

import pytest
from playwright.sync_api import Page, Route, expect

from tests.browser.conftest import assert_markup_inert

pytestmark = pytest.mark.browser

INTEL_PATH = "/api/pages/render/recipe-intelligence"
PRESETS_PATH = "/api/pages/render/studio-presets"


def _path(url: str) -> str:
    return urlparse(url).path


def _goto_render(page: Page, base_url: str) -> None:
    page.goto(base_url + "/admin/render", wait_until="domcontentloaded")
    page.wait_for_selector("#rd-studio-refresh", timeout=20_000, state="attached")


def test_studio_recipes_status_badges_and_xss_safety(admin_page: Page, admin_server: dict[str, Any]) -> None:
    page = admin_page
    probe = '<img src=x onerror="window.__fox3dStudioXss=1">'
    recipes = [
        {
            "recipeId": "exp-1",
            "type": "MATERIAL",
            "version": 1,
            "status": "EXPERIMENTAL",
            "score": 0.2,
            "usageCount": 0,
            "successRate": 0.0,
            "tags": [probe],
            "compatibleCapabilities": [],
            "name": probe,
        },
        {
            "recipeId": "cand-1",
            "type": "PRODUCT",
            "version": 1,
            "status": "CANDIDATE",
            "score": 0.7,
            "usageCount": 1,
            "successRate": 1.0,
            "tags": [],
            "compatibleCapabilities": [],
            "name": "Candidate",
        },
        {
            "recipeId": "prod-1",
            "type": "SCENE",
            "version": 3,
            "status": "PRODUCTION",
            "score": 1.0,
            "usageCount": 99,
            "successRate": 0.95,
            "tags": [],
            "compatibleCapabilities": [],
            "name": "System scene",
        },
        {
            "recipeId": "mock-1",
            "type": "PRODUCT",
            "version": 1,
            "status": "MOCK",
            "score": 0.0,
            "usageCount": 0,
            "successRate": 0.0,
            "tags": [],
            "compatibleCapabilities": [],
            "name": "Mock row",
        },
    ]

    def handle(route: Route) -> None:
        path = _path(route.request.url)
        if route.request.method == "GET" and path == PRESETS_PATH:
            route.fulfill(
                json={
                    "scenes": ["WHITE_STUDIO"],
                    "cameras": ["HERO_SHOT"],
                    "lighting": ["SOFTBOX"],
                    "materials": {"plastic": {"roughness": 0.35}},
                }
            )
            return
        if route.request.method == "GET" and path == INTEL_PATH:
            route.fulfill(json={"items": recipes, "total": len(recipes), "limit": 50, "offset": 0})
            return
        route.continue_()

    page.route("**/*", handle)
    _goto_render(page, admin_server["base_url"])
    page.click("#rd-studio-refresh")
    page.wait_for_selector("#rd-studio-table", timeout=10_000)

    row = page.locator("#rd-studio-body tr").first
    expect(row.locator(".st-experimental")).to_have_text("EXPERIMENTAL")

    assert_markup_inert(page, "__fox3dStudioXss")
    assert page.evaluate("() => window.__fox3dStudioXss") is None


def test_studio_research_blocked_not_shown_as_success(admin_page: Page, admin_server: dict[str, Any]) -> None:
    page = admin_page

    def handle(route: Route) -> None:
        path = _path(route.request.url)
        if route.request.method == "GET" and path == PRESETS_PATH:
            route.fulfill(
                json={"scenes": ["WHITE_STUDIO"], "cameras": ["HERO_SHOT"], "lighting": ["SOFTBOX"], "materials": {}}
            )
            return
        if route.request.method == "GET" and path == INTEL_PATH:
            route.fulfill(json={"items": [], "total": 0, "limit": 50, "offset": 0})
            return
        if route.request.method == "POST" and path == "/api/pages/render/recipe-research/idle":
            route.fulfill(
                json={
                    "status": "BLOCKED",
                    "truthLabel": "BLOCKED",
                    "blockedReason": "GPU_NOT_IDLE",
                    "created": [],
                    "createdCount": 0,
                }
            )
            return
        route.continue_()

    page.route("**/*", handle)
    _goto_render(page, admin_server["base_url"])

    page.locator("#rd-form-research").evaluate(
        "(form) => { const d = form.closest('details'); if (d) d.open = true; }"
    )
    page.locator("#rd-studio-gpu-idle").set_checked(False)
    page.locator("#rd-studio-research-idem").fill("blocked-ui-1")
    page.locator("#rd-form-research").evaluate("(form) => form.requestSubmit()")

    page.wait_for_selector("#rd-confirm-studio[open]", timeout=5000)
    page.locator("#rd-confirm-studio-yes").click()

    status = page.locator("#rd-studio-status")
    expect(status).to_have_class(re.compile(r"\bblocked\b"))
    expect(status).to_contain_text("GPU_NOT_IDLE")
    expect(status).not_to_contain_text("離線研究完成")


def test_studio_confirm_dialog_resets_return_value(admin_page: Page, admin_server: dict[str, Any]) -> None:
    page = admin_page

    def handle(route: Route) -> None:
        path = _path(route.request.url)
        if route.request.method == "GET" and path in {PRESETS_PATH, INTEL_PATH}:
            if path == PRESETS_PATH:
                route.fulfill(json={"scenes": ["WHITE_STUDIO"], "cameras": ["HERO_SHOT"], "lighting": ["SOFTBOX"], "materials": {}})
            else:
                route.fulfill(json={"items": [], "total": 0, "limit": 50, "offset": 0})
            return
        route.continue_()

    page.route("**/*", handle)
    _goto_render(page, admin_server["base_url"])

    page.evaluate(
        """() => {
      const d = document.getElementById('rd-confirm-studio');
      d.returnValue = '';
      d.showModal();
      d.returnValue = 'stale';
    }"""
    )
    page.locator("#rd-confirm-studio-no").click()
    cleared = page.evaluate("() => document.getElementById('rd-confirm-studio').returnValue")
    assert cleared == ''

def test_tenant_switch_pagination_and_usage_retry(admin_page: Page, admin_server: dict[str, Any]) -> None:
    from urllib.parse import parse_qs

    page = admin_page
    calls: list[tuple[str, str]] = []
    requests: list[dict[str, Any]] = []
    rows = [{"recipeId": f"recipe-{i}", "type": "PRODUCT", "status": "EXPERIMENTAL", "tenantId": "tenant-b"} for i in range(105)]

    def handle(route: Route) -> None:
        req = route.request
        path = _path(req.url)
        if req.method == "GET" and path == PRESETS_PATH:
            route.fulfill(json={"scenes": ["WHITE_STUDIO"], "cameras": ["HERO_SHOT"], "lighting": ["SOFTBOX"]})
        elif req.method == "GET" and path == INTEL_PATH:
            tenant = req.headers.get("x-tenant-id", "")
            calls.append((tenant, req.url))
            offset = int(parse_qs(urlparse(req.url).query).get("offset", ["0"])[0])
            items = rows[offset:offset + 100] if tenant == "tenant-b" else []
            route.fulfill(json={"items": items, "total": len(rows) if tenant == "tenant-b" else 0})
        elif req.method == "POST" and path.endswith("/usage"):
            requests.append({"tenant": req.headers.get("x-tenant-id"), **(req.post_data_json or {})})
            if len(requests) == 1:
                route.abort()
            else:
                route.fulfill(json={"usageCount": len(requests) - 1})
        else:
            route.continue_()

    page.route("**/*", handle)
    _goto_render(page, admin_server["base_url"])
    page.evaluate("document.dispatchEvent(new CustomEvent('render-tenant-committed', {detail:'tenant-b'}))")
    row = page.locator('#rd-studio-body tr[data-recipe-id="recipe-104"]')
    expect(row).to_be_visible()
    assert any("offset=100" in url and tenant == "tenant-b" for tenant, url in calls)
    row.click()
    page.locator("#rd-studio-record-usage").click()
    expect(page.locator("#rd-confirm-studio-snap")).to_contain_text("tenant-b")
    page.evaluate("document.dispatchEvent(new CustomEvent('render-tenant-committed', {detail:'tenant-c'}))")
    expect(page.locator("#rd-confirm-studio")).not_to_have_attribute("open", "")
    assert requests == []
    page.evaluate("document.dispatchEvent(new CustomEvent('render-tenant-committed', {detail:'tenant-b'}))")
    expect(row).to_be_visible()
    row.click()
    for expected in ("連線失敗", "已記錄使用", "已記錄使用"):
        page.locator("#rd-studio-record-usage").click()
        page.locator("#rd-confirm-studio-yes").click()
        expect(page.locator("#rd-studio-status")).to_contain_text(expected)
    assert [r["tenant"] for r in requests] == ["tenant-b"] * 3
    assert requests[0]["idempotencyKey"] == requests[1]["idempotencyKey"]
    assert requests[1]["idempotencyKey"] != requests[2]["idempotencyKey"]
    page.evaluate("document.dispatchEvent(new CustomEvent('render-tenant-committed', {detail:'tenant-c'}))")
    expect(page.locator("#rd-studio-detail")).to_be_hidden()
    expect(page.locator("#rd-studio-body tr")).to_have_count(0)


def test_material_and_research_generate_new_keys_after_success(admin_page: Page, admin_server: dict[str, Any]) -> None:
    page = admin_page
    posts: dict[str, list[dict[str, Any]]] = {"material": [], "research": []}

    def handle(route: Route) -> None:
        req = route.request
        path = _path(req.url)
        if req.method == "GET" and path == PRESETS_PATH:
            route.fulfill(json={"scenes": ["WHITE_STUDIO"], "cameras": ["HERO_SHOT"], "lighting": ["SOFTBOX"]})
        elif req.method == "GET" and path == INTEL_PATH:
            route.fulfill(json={"items": [], "total": 0})
        elif req.method == "POST" and path.endswith("/material-suggestions"):
            posts["material"].append(req.post_data_json or {})
            route.fulfill(json={"recipeId": "material-new"})
        elif req.method == "POST" and path.endswith("/recipe-research/idle"):
            posts["research"].append(req.post_data_json or {})
            route.fulfill(json={"status": "OK", "createdCount": 1})
        else:
            route.continue_()

    page.route("**/*", handle)
    _goto_render(page, admin_server["base_url"])
    page.locator("#rd-form-material").evaluate("form => form.closest('details').open = true")
    for twin in ("twin-a", "twin-b"):
        page.locator("#rd-studio-material-twin").fill(twin)
        page.locator("#rd-form-material").evaluate("form => form.requestSubmit()")
        page.locator("#rd-confirm-studio-yes").click()
        expect(page.locator("#rd-studio-status")).to_contain_text("已建立實驗材質")
    page.locator("#rd-form-research").evaluate("form => form.closest('details').open = true")
    for _ in range(2):
        page.locator("#rd-form-research").evaluate("form => form.requestSubmit()")
        page.locator("#rd-confirm-studio-yes").click()
        expect(page.locator("#rd-studio-status")).to_contain_text("離線研究完成")
    for kind in ("material", "research"):
        assert len(posts[kind]) == 2
        assert posts[kind][0]["idempotencyKey"] != posts[kind][1]["idempotencyKey"]
