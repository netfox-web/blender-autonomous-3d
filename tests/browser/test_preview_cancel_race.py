"""Browser coverage for preview cancel races on product-models and recipe-library pages.

Poll intervals are the page's own timers (product-models 5000ms, recipe-library 2500ms).
Tests install Playwright's fake clock and release held responses in a fixed order, so a
slow host cannot skip a poll or apply a stale body before the assertion.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import urlparse

import httpx
import pytest
from playwright.sync_api import Page, Route, expect

from tests.browser.conftest import flush_macrotasks, wait_for_exposed_count

pytestmark = pytest.mark.browser

HEADERS = {"X-Tenant-Id": "sonaqueen-home"}
TASK_A = "browser-cancel-task-a"
TASK_B = "browser-cancel-task-b"
CLOCK = "2026-06-01T08:00:00Z"
# Keep these aligned with the page timers. run_for must reach them; it is not a sleep.
PRODUCT_POLL_MS = 5000
RECIPE_POLL_MS = 2500
STALE_MODEL = "STALE-MODEL-A"
CURRENT_MODEL = "CURRENT-MODEL-B"
STALE_RECIPE = "STALE-RECIPE-A"

FETCH_LOG = """
window.__fox3dSeen = [];
const __fox3dNativeFetch = window.fetch.bind(window);
window.fetch = async function (input, init) {
  const response = await __fox3dNativeFetch(input, init);
  const url = typeof input === 'string' ? input : (input && input.url) || '';
  let data = null;
  try { data = await response.clone().json(); } catch (e) { data = null; }
  window.__fox3dSeen.push({
    url,
    status: response.status,
    error: data && data.error,
    detail: data && data.detail,
    state: data && data.state,
  });
  return response;
};
"""


def _cabinet_draft(name: str) -> dict[str, Any]:
    return {
        "name": name,
        "family": "cabinet",
        "subtype": "open",
        "geometry": "OPEN_CABINET",
        "widthMm": 424.0,
        "depthMm": 295.0,
        "heightMm": 900.0,
        "panelMm": 15.0,
        "backMm": 3.0,
        "rows": 3,
        "dimensionEvidence": "Synthetic engineering fixture, mm",
        "structureEvidence": "Single column, equal openings, inset back",
    }


def _create_models(base_url: str, label: str) -> tuple[str, str, str, str]:
    tag = label.replace(" ", "-")
    with httpx.Client(base_url=base_url, headers=HEADERS, timeout=30.0) as client:
        a = client.post(
            "/api/product-models",
            json={"draft": _cabinet_draft(f"{tag}-A"), "expectedRevision": 0},
        ).json()
        b = client.post(
            "/api/product-models",
            json={"draft": _cabinet_draft(f"{tag}-B"), "expectedRevision": 0},
        ).json()
    return a["id"], b["id"], f"{tag}-A", f"{tag}-B"


def _running_preview(task_id: str, error: str | None = None) -> dict[str, Any]:
    return {
        "state": "running",
        "taskId": task_id,
        "generated": False,
        "stale": False,
        "error": error,
        "generationId": None,
    }


def _idle_preview() -> dict[str, Any]:
    return {
        "state": "idle",
        "taskId": None,
        "generated": False,
        "stale": False,
        "error": None,
        "generationId": None,
    }


def _failed_preview(error: str) -> dict[str, Any]:
    body = _idle_preview()
    body["state"] = "failed"
    body["error"] = error
    return body


def _running_recipe_status(task_id: str, *, progress: float = 0.0, error: str | None = None) -> dict[str, Any]:
    return {
        "state": "running",
        "taskId": task_id,
        "generated": False,
        "stale": False,
        "error": error,
        "progress": progress,
        "generationId": "gen-fixture",
        "sourceRevision": 1,
        "renderInfo": {"device": "Cycles"},
        "bom": {"lines": []},
    }


def _idle_recipe_status() -> dict[str, Any]:
    return {
        "state": "idle",
        "taskId": None,
        "generated": False,
        "stale": False,
        "error": None,
        "progress": 0,
        "generationId": None,
        "sourceRevision": 1,
        "renderInfo": None,
        "bom": {"lines": []},
    }


def _terminal_recipe_status(state: str) -> dict[str, Any]:
    generated = state == "succeeded"
    return {
        "state": state,
        "taskId": None,
        "generated": generated,
        "stale": False,
        "error": None,
        "progress": 1.0 if generated else 0.0,
        "generationId": "gen-fixture" if generated else None,
        "sourceRevision": 1,
        "renderInfo": {"device": "Cycles"} if generated else None,
        "bom": {"lines": []},
    }


def _recipe_plan() -> dict[str, Any]:
    return {
        "ready": True,
        "blenderAvailable": True,
        "revision": 1,
        "planHash": "fixture-hash",
        "assumptions": [],
        "spec": None,
    }


def _console_errors(page: Page) -> list[str]:
    errors = list(getattr(page, "_fox3d_console_errors", []))
    return [e for e in errors if "Failed to load resource" not in e and "favicon" not in e.lower()]


def _click_cancel(page: Page, selector: str = "#cancel") -> None:
    page.evaluate("(sel) => document.querySelector(sel)?.click()", selector)


def _arm_clock(page: Page) -> None:
    page.clock.install(time=CLOCK)
    page.add_init_script(FETCH_LOG)


def _seen(page: Page) -> int:
    return int(page.evaluate("() => (window.__fox3dSeen || []).length"))


def _wait_seen(
    page: Page,
    before: int,
    *,
    error: str | None = None,
    status: int | None = None,
    url_part: str | None = None,
    state: str | None = None,
) -> None:
    page.wait_for_function(
        """([before, error, status, urlPart, state]) => (window.__fox3dSeen || []).slice(before).some((row) => {
            if (!row) return false;
            if (error !== null && row.error !== error) return false;
            if (status !== null && row.status !== status) return false;
            if (urlPart !== null && !String(row.url).includes(urlPart)) return false;
            if (state !== null && row.state !== state) return false;
            return true;
        })""",
        arg=[before, error, status, url_part, state],
    )
    flush_macrotasks(page)


def _fulfill(page: Page, route: Route, body: dict[str, Any], status: int = 200) -> None:
    path = urlparse(route.request.url).path
    before = _seen(page)
    route.fulfill(status=status, json=body)
    marker = body.get("error")
    if isinstance(marker, str):
        _wait_seen(page, before, error=marker, status=status, url_part=path)
    else:
        _wait_seen(page, before, status=status, url_part=path)


def _open_models(page: Page, base: str, intercept: Any) -> None:
    _arm_clock(page)
    page.add_init_script("window.mountRecipeViewer = () => () => {};")
    page.route("**/api/product-models/**", intercept)
    page.goto(f"{base}/admin/recipes/models", wait_until="domcontentloaded")
    page.wait_for_selector("#masters button")


def _select_model(page: Page, name: str) -> None:
    page.locator("#masters button").filter(has_text=name).first.click()


def _assert_model(page: Page, name: str, render_text: str, *, cancel_enabled: bool) -> None:
    expect(page.locator("#master-form input[name=name]")).to_have_value(name)
    expect(page.locator("#render-state")).to_contain_text(render_text)
    if cancel_enabled:
        expect(page.locator("#cancel")).to_be_enabled()
    else:
        expect(page.locator("#cancel")).to_be_disabled()


def test_product_models_cancel_stays_locked_during_poll(admin_page: Page, admin_server: dict[str, Any]) -> None:
    base = admin_server["base_url"]
    model_a, _, name_a, _ = _create_models(base, "cancel-lock")
    pending: list[Route] = []
    polls = {"n": 0}

    def intercept(route: Route) -> None:
        path = urlparse(route.request.url).path
        if model_a in path and path.endswith("/preview") and route.request.method == "GET":
            polls["n"] += 1
            # The first body is the selection; later bodies are the interval poll.
            error = "POLL-STILL-LOCKED" if polls["n"] > 1 else None
            return route.fulfill(json=_running_preview(TASK_A, error))
        if model_a in path and path.endswith("/cancel") and route.request.method == "POST":
            pending.append(route)
            return
        return route.fallback()

    page = admin_page
    page.expose_function("__fox3dCancelHeld", lambda: len(pending))
    _open_models(page, base, intercept)
    _select_model(page, name_a)
    _assert_model(page, name_a, "Blender 生成中", cancel_enabled=True)
    _click_cancel(page)
    wait_for_exposed_count(page, "__fox3dCancelHeld", 1)
    expect(page.locator("#cancel")).to_be_disabled()
    before = _seen(page)
    page.clock.run_for(PRODUCT_POLL_MS)
    _wait_seen(page, before, url_part=f"/{model_a}/preview", error="POLL-STILL-LOCKED")
    expect(page.locator("#render-state")).to_contain_text("POLL-STILL-LOCKED")
    expect(page.locator("#cancel")).to_be_disabled()
    assert len(pending) == 1
    _fulfill(page, pending[0], {"taskId": TASK_A, "cancelRequested": True})
    _assert_model(page, name_a, "Blender 生成中", cancel_enabled=True)
    assert _console_errors(page) == []


def test_product_models_tracks_multiple_pending_cancellations(admin_page: Page, admin_server: dict[str, Any]) -> None:
    base = admin_server["base_url"]
    model_a, model_b, name_a, name_b = _create_models(base, "cancel-multiple")
    pending: dict[str, Route] = {}
    posts: list[str] = []
    polls = {"n": 0}

    def intercept(route: Route) -> None:
        path = urlparse(route.request.url).path
        mid = path.split("/")[-2]
        if mid in (model_a, model_b) and path.endswith("/preview") and route.request.method == "GET":
            error = None
            if mid == model_a:
                polls["n"] += 1
                if polls["n"] > 1:
                    error = "STILL-MODEL-A"
            return route.fulfill(json=_running_preview(TASK_A if mid == model_a else TASK_B, error))
        if mid in (model_a, model_b) and path.endswith("/cancel") and route.request.method == "POST":
            posts.append(mid)
            pending[mid] = route
            return
        return route.fallback()

    page = admin_page
    page.expose_function("__fox3dCancelPosts", lambda: len(posts))
    _open_models(page, base, intercept)
    for name in (name_a, name_b):
        _select_model(page, name)
        expect(page.locator("#cancel")).to_be_enabled()
        _click_cancel(page)
        expect(page.locator("#cancel")).to_be_disabled()
    wait_for_exposed_count(page, "__fox3dCancelPosts", 2)
    _select_model(page, name_a)
    _assert_model(page, name_a, "Blender 生成中", cancel_enabled=False)
    _click_cancel(page)
    assert posts == [model_a, model_b]
    before = _seen(page)
    pending[model_b].fulfill(json={"taskId": TASK_B, "cancelRequested": True})
    _wait_seen(page, before, url_part=f"/{model_b}/cancel", status=200)
    before = _seen(page)
    page.clock.run_for(PRODUCT_POLL_MS)
    _wait_seen(page, before, url_part=f"/{model_a}/preview", error="STILL-MODEL-A")
    _assert_model(page, name_a, "STILL-MODEL-A", cancel_enabled=False)
    _fulfill(page, pending[model_a], {"taskId": TASK_A, "cancelRequested": True})
    _assert_model(page, name_a, "Blender 生成中", cancel_enabled=True)
    assert _console_errors(page) == []


def test_product_models_failed_cancel_does_not_enable_other_model(admin_page: Page, admin_server: dict[str, Any]) -> None:
    base = admin_server["base_url"]
    model_a, model_b, name_a, name_b = _create_models(base, "cancel-race")
    pending: list[Route] = []

    def intercept(route: Route) -> None:
        path = urlparse(route.request.url).path
        if path.endswith("/preview") and route.request.method == "GET":
            mid = path.split("/")[-2]
            if mid == model_a:
                return route.fulfill(json=_running_preview(TASK_A))
            if mid == model_b:
                return route.fulfill(json=_failed_preview(CURRENT_MODEL))
        if model_a in path and path.endswith("/cancel") and route.request.method == "POST":
            pending.append(route)
            return
        return route.fallback()

    page = admin_page
    page.expose_function("__fox3dCancelHeld", lambda: len(pending))
    _open_models(page, base, intercept)
    _select_model(page, name_a)
    _assert_model(page, name_a, "Blender 生成中", cancel_enabled=True)
    _click_cancel(page)
    wait_for_exposed_count(page, "__fox3dCancelHeld", 1)
    expect(page.locator("#cancel")).to_be_disabled()
    _select_model(page, name_b)
    _assert_model(page, name_b, CURRENT_MODEL, cancel_enabled=False)
    before = _seen(page)
    pending[0].fulfill(status=400, json={"detail": "取消失敗（測試）"})
    _wait_seen(page, before, url_part=f"/{model_a}/cancel", status=400)
    _assert_model(page, name_b, CURRENT_MODEL, cancel_enabled=False)
    expect(page.locator("#render-state")).not_to_contain_text("Blender 生成中")
    assert _console_errors(page) == []


def test_product_models_stale_preview_does_not_overwrite_selected_model(
    admin_page: Page, admin_server: dict[str, Any]
) -> None:
    """A preview body that arrives after the operator switches models must not paint the new model."""
    base = admin_server["base_url"]
    model_a, model_b, name_a, name_b = _create_models(base, "stale-preview")
    held: dict[str, list[Route]] = {model_a: [], model_b: []}

    def intercept(route: Route) -> None:
        path = urlparse(route.request.url).path
        if path.endswith("/preview") and route.request.method == "GET":
            mid = path.split("/")[-2]
            if mid in held:
                held[mid].append(route)
                return
        return route.fallback()

    page = admin_page
    page.expose_function("__fox3dHeldA", lambda: len(held[model_a]))
    page.expose_function("__fox3dHeldB", lambda: len(held[model_b]))
    _open_models(page, base, intercept)
    _select_model(page, name_a)
    wait_for_exposed_count(page, "__fox3dHeldA", 1)
    _select_model(page, name_b)
    wait_for_exposed_count(page, "__fox3dHeldB", 1)
    _fulfill(page, held[model_b][0], _failed_preview(CURRENT_MODEL))
    _assert_model(page, name_b, CURRENT_MODEL, cancel_enabled=False)
    _fulfill(page, held[model_a][0], _running_preview(TASK_A, STALE_MODEL))
    _assert_model(page, name_b, CURRENT_MODEL, cancel_enabled=False)
    expect(page.locator("#render-state")).not_to_contain_text(STALE_MODEL)
    expect(page.locator("#render-state")).not_to_contain_text("Blender 生成中")
    assert _console_errors(page) == []


def _open_recipes(page: Page, base: str, intercept: Any) -> None:
    _arm_clock(page)
    page.add_init_script("window.mountRecipeViewer = () => () => {};")
    page.route("**/api/recipe-library/**", intercept)
    page.goto(f"{base}/admin/recipes", wait_until="domcontentloaded")
    page.wait_for_selector("#product-list [data-sku]")


def _open_recipe_3d(page: Page, sku: str) -> None:
    page.locator(f'[data-sku="{sku}"]').click()
    page.locator("#threed-tab").click()


def test_recipe_library_failed_cancel_after_product_switch(admin_page: Page, admin_server: dict[str, Any]) -> None:
    base = admin_server["base_url"]
    pending: list[Route] = []
    primary_sku = "LI-D40"
    other_sku = "MY-012"

    def intercept(route: Route) -> None:
        path = urlparse(route.request.url).path
        if path.endswith("/3d/status") and route.request.method == "GET":
            sku = path.split("/")[-3]
            if sku == primary_sku:
                return route.fulfill(json=_running_recipe_status(TASK_A))
            return route.fulfill(json=_idle_recipe_status())
        if path.endswith("/3d/plan") and route.request.method == "GET":
            return route.fulfill(json=_recipe_plan())
        if path.endswith("/3d/cancel") and route.request.method == "POST" and primary_sku in path:
            pending.append(route)
            return
        return route.fallback()

    page = admin_page
    page.expose_function("__fox3dCancelHeld", lambda: len(pending))
    _open_recipes(page, base, intercept)
    _open_recipe_3d(page, primary_sku)
    expect(page.locator("#cancel-preview")).to_be_enabled()
    _click_cancel(page, "#cancel-preview")
    wait_for_exposed_count(page, "__fox3dCancelHeld", 1)
    expect(page.locator("#cancel-preview")).to_be_disabled()
    _open_recipe_3d(page, other_sku)
    expect(page.locator(".sku-line")).to_contain_text(other_sku)
    expect(page.locator("#threed-stage")).to_contain_text("尚未生成")
    expect(page.locator("#cancel-preview")).to_have_count(0)
    before = _seen(page)
    pending[0].fulfill(status=400, json={"detail": "取消失敗（測試）"})
    _wait_seen(page, before, url_part=f"/{primary_sku}/3d/cancel", status=400)
    expect(page.locator(".sku-line")).to_contain_text(other_sku)
    expect(page.locator("#threed-stage")).to_contain_text("尚未生成")
    expect(page.locator("#threed-stage")).not_to_contain_text("Blender 正在建立")
    expect(page.locator("#cancel-preview")).to_have_count(0)
    assert _console_errors(page) == []


def test_recipe_library_failed_cancel_after_poll_rerender(admin_page: Page, admin_server: dict[str, Any]) -> None:
    base = admin_server["base_url"]
    pending: list[Route] = []
    sku = "LI-D40"
    release_terminal = {"on": False}

    def intercept(route: Route) -> None:
        path = urlparse(route.request.url).path
        if path.endswith("/3d/status") and route.request.method == "GET":
            if release_terminal["on"]:
                return route.fulfill(json=_terminal_recipe_status("succeeded"))
            return route.fulfill(json=_running_recipe_status(TASK_A, progress=0.15))
        if path.endswith("/3d/plan") and route.request.method == "GET":
            return route.fulfill(json=_recipe_plan())
        if path.endswith("/3d/cancel") and route.request.method == "POST":
            pending.append(route)
            return
        return route.fallback()

    page = admin_page
    page.expose_function("__fox3dCancelHeld", lambda: len(pending))
    _open_recipes(page, base, intercept)
    _open_recipe_3d(page, sku)
    expect(page.locator("#cancel-preview")).to_be_enabled()
    _click_cancel(page, "#cancel-preview")
    wait_for_exposed_count(page, "__fox3dCancelHeld", 1)
    expect(page.locator("#cancel-preview")).to_be_disabled()
    release_terminal["on"] = True
    before = _seen(page)
    page.clock.run_for(RECIPE_POLL_MS)
    _wait_seen(page, before, url_part=f"/{sku}/3d/status", state="succeeded")
    expect(page.locator("#threed-stage")).to_contain_text("生成完成")
    expect(page.locator("#cancel-preview")).to_have_count(0)
    before = _seen(page)
    pending[0].fulfill(status=400, json={"detail": "取消失敗（測試）"})
    _wait_seen(page, before, url_part="/3d/cancel", status=400)
    expect(page.locator(".sku-line")).to_contain_text(sku)
    expect(page.locator("#threed-stage")).to_contain_text("生成完成")
    expect(page.locator("#cancel-preview")).to_have_count(0)
    assert _console_errors(page) == []


def test_recipe_library_stale_poll_does_not_overwrite_selected_product(
    admin_page: Page, admin_server: dict[str, Any]
) -> None:
    """Order is fixed: arm the poll, switch products while its body is held, then release the old body."""
    base = admin_server["base_url"]
    primary_sku = "LI-D40"
    other_sku = "MY-012"
    held: list[Route] = []
    hold_primary = {"on": False}

    def intercept(route: Route) -> None:
        path = urlparse(route.request.url).path
        if path.endswith("/3d/status") and route.request.method == "GET":
            sku = path.split("/")[-3]
            if sku == primary_sku and hold_primary["on"]:
                held.append(route)
                return
            if sku == primary_sku:
                return route.fulfill(json=_running_recipe_status(TASK_A))
            return route.fulfill(json=_idle_recipe_status())
        if path.endswith("/3d/plan") and route.request.method == "GET":
            return route.fulfill(json=_recipe_plan())
        return route.fallback()

    page = admin_page
    page.expose_function("__fox3dHeldPoll", lambda: len(held))
    _open_recipes(page, base, intercept)
    _open_recipe_3d(page, primary_sku)
    expect(page.locator("#cancel-preview")).to_be_enabled()
    hold_primary["on"] = True
    page.clock.run_for(RECIPE_POLL_MS)
    wait_for_exposed_count(page, "__fox3dHeldPoll", 1)
    _open_recipe_3d(page, other_sku)
    expect(page.locator(".sku-line")).to_contain_text(other_sku)
    expect(page.locator("#threed-stage")).to_contain_text("尚未生成")
    expect(page.locator("#cancel-preview")).to_have_count(0)
    # Progress must differ from the armed poll or the page skips re-render and a missing guard would not show.
    _fulfill(page, held[0], _running_recipe_status(TASK_A, progress=0.85, error=STALE_RECIPE))
    expect(page.locator(".sku-line")).to_contain_text(other_sku)
    expect(page.locator("#threed-stage")).to_contain_text("尚未生成")
    expect(page.locator("#threed-stage")).not_to_contain_text(STALE_RECIPE)
    expect(page.locator("#threed-stage")).not_to_contain_text("Blender 正在建立")
    expect(page.locator("#cancel-preview")).to_have_count(0)
    assert _console_errors(page) == []
