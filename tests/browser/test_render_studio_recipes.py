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