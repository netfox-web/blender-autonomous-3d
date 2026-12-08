"""XSS regression for /admin/recipes/scenes (scene tabs + batch gallery).

Completed and failed batches are offline fixtures. The test does not wait for a live
Blender batch to finish.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import pytest
from playwright.sync_api import Page, Route, expect

from tests.browser.conftest import XSS_PROBE, XSS_STRING, assert_markup_inert

pytestmark = pytest.mark.browser

SCENE_ID = "scene-xss-offline"
BATCH_OK = "batch-xss-ok"
BATCH_FAIL = "batch-xss-fail"


def _scene() -> dict[str, Any]:
    return {
        "id": SCENE_ID,
        "name": XSS_STRING,
        "category": f"{XSS_PROBE}-scene-category",
        "builtin": False,
        "roomWidthM": 5.0,
        "roomDepthM": 3.8,
        "roomHeightM": 2.9,
        "wallColorHex": "#d0c8b8",
        "sideWallColorHex": "#b8c0b8",
        "floorColorHex": "#7a5c3e",
        "lightingPreset": "NORDIC_BRIGHT",
        "productPose": {"x": -0.2, "y": 1.05, "z": 0.0, "rotationDeg": 0.0},
        "props": [
            {
                "id": "p1",
                "type": "DESK",
                "label": XSS_PROBE,
                "x": 1.1,
                "y": 0.9,
                "z": 0.0,
                "widthM": 1.3,
                "depthM": 0.6,
                "heightM": 0.75,
            }
        ],
    }


def _item(*, state: str, error: str | None) -> dict[str, Any]:
    return {
        "itemId": f"item-{state}",
        "index": 1,
        "state": state,
        "sceneId": SCENE_ID,
        "sceneName": XSS_STRING,
        "themeLabel": XSS_STRING,
        "viewLabel": "正面",
        "error": error,
        "stage": "done",
    }


def _batch(batch_id: str, *, state: str, created_at: str, item_state: str, error: str | None) -> dict[str, Any]:
    succeeded = 1 if state == "completed" else 0
    failed = 0 if succeeded else 1
    return {
        "batchId": batch_id,
        "state": state,
        "completed": 1,
        "total": 1,
        "succeeded": succeeded,
        "failed": failed,
        "createdAt": created_at,
        "cabinetName": XSS_STRING,
        "cabinetSku": XSS_PROBE,
        "items": [_item(state=item_state, error=error)],
    }


COMPLETED = _batch(
    BATCH_OK,
    state="completed",
    created_at="2099-01-02T00:00:00Z",
    item_state="succeeded",
    error=None,
)
FAILED = _batch(
    BATCH_FAIL,
    state="failed",
    created_at="2099-01-01T00:00:00Z",
    item_state="failed",
    error=XSS_STRING,
)
FIXTURES = {BATCH_OK: COMPLETED, BATCH_FAIL: FAILED}


def _install_offline_scene(page: Page) -> None:
    def overview(route: Route) -> None:
        if route.request.method != "GET":
            route.fallback()
            return
        response = route.fetch()
        data = response.json()
        scenes = data.get("scenes")
        data["scenes"] = [*(scenes if isinstance(scenes, list) else []), _scene()]
        batches = data.get("batches")
        data["batches"] = [COMPLETED, FAILED, *(batches if isinstance(batches, list) else [])]
        route.fulfill(response=response, json=data)

    def batches(route: Route) -> None:
        if route.request.method != "GET":
            route.fallback()
            return
        path = urlparse(route.request.url).path.rstrip("/")
        if path == "/api/ecommerce-scenes/batches":
            route.fulfill(json={"items": [COMPLETED, FAILED], "total": 2, "skipped": 0})
            return
        prefix = "/api/ecommerce-scenes/batches/"
        if path.startswith(prefix):
            batch_id = path[len(prefix):].split("/", 1)[0]
            fixture = FIXTURES.get(batch_id)
            if fixture is not None:
                route.fulfill(json=fixture)
                return
        route.fallback()

    page.route("**/api/ecommerce-scenes/overview", overview)
    page.route("**/api/ecommerce-scenes/batches**", batches)


@pytest.mark.parametrize("width", [400, 1440])
def test_scene_studio_xss_payload_renders_as_text(
    admin_page: Page,
    admin_server: dict[str, Any],
    width: int,
    tmp_path: Path,
) -> None:
    page = admin_page
    page.set_viewport_size({"width": width, "height": 900})
    _install_offline_scene(page)
    page.goto(admin_server["base_url"] + "/admin/recipes/scenes", wait_until="domcontentloaded")
    # The tab handler is bound during initialization after the overview arrives.
    page.wait_for_selector("#scene-tabs .scene-card", state="attached", timeout=30_000)
    page.locator('.wf-tab-btn[data-tab="tab-scene"]').click()
    scene_card = page.locator("#scene-tabs .scene-card").filter(has_text=XSS_PROBE).first
    scene_card.wait_for(timeout=30_000)
    scene_card.click()
    assert XSS_PROBE in scene_card.inner_text()
    assert_markup_inert(page)

    page.locator('.wf-tab-btn[data-tab="tab-matrix"]').click()
    page.wait_for_selector("#blender-gallery .gallery-card", timeout=30_000)
    gallery = page.locator("#blender-gallery")
    assert XSS_PROBE in gallery.inner_text()
    picker = page.locator("#batch-picker")
    picker.wait_for()
    assert XSS_PROBE in picker.inner_text()
    expect(gallery.locator(".gallery-card").first).to_contain_text("完成")

    page.wait_for_function(
        "(batchId) => [...document.querySelectorAll('#batch-picker option')].some((option) => option.value === batchId)",
        arg=BATCH_FAIL,
    )
    picker.select_option(BATCH_FAIL)
    expect(gallery).to_contain_text("失敗：", timeout=15_000)
    failed_card = gallery.locator(".gallery-card").first
    assert XSS_PROBE in (failed_card.inner_text() or "")
    # Escaped text keeps the word "onerror" but must not become a real element.
    assert failed_card.locator("img").count() == 0
    assert "<img" not in (failed_card.inner_html() or "").lower()
    expect(page.locator("#blender-batch-status")).to_contain_text("失敗")

    body = page.inner_text("body")
    assert XSS_PROBE in body
    assert_markup_inert(page)

    output = Path(os.environ.get("FOX3D_XSS_SCREENSHOTS", tmp_path))
    output.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=str(output / f"scene-studio-{width}.png"), full_page=True)
    assert page.evaluate("document.documentElement.scrollWidth") <= width + 2
