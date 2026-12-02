"""Playwright coverage for issue #1023: product-models.js & golden-product.js safe DOM,
truth badges, MOCK/BLOCKED/download consistency, confirm dialogs, failure handling, and tenant headers.
"""

from __future__ import annotations

import json
import re
from typing import Any
from urllib.parse import quote, urlparse

import httpx
import pytest
from playwright.sync_api import Page, Route, expect

pytestmark = pytest.mark.browser

XSS_PAYLOAD = '"><img src=x onerror="window.__fox3dXss=1" data-injected="1">'
ATTR_PAYLOAD = '" autofocus onfocus="window.__fox3dXss=1" data-injected="1'
GEN_PAYLOAD = 'gen"><img src=x onerror=window.__fox3dXss=2>'


def _path(url: str) -> str:
    return urlparse(url).path


def _assert_inert(page: Page) -> None:
    assert page.evaluate("() => window.__fox3dXss || 0") == 0
    assert page.locator('img[src="x"]').count() == 0
    assert page.locator("[onerror]").count() == 0
    assert page.locator("[data-injected]").count() == 0


def _wait_shell(page: Page) -> None:
    page.wait_for_selector(".fx-side", timeout=20_000)
    page.wait_for_function(
        "() => window.fox3dShell && typeof window.fox3dShell.data === 'function' && window.fox3dShell.data()",
        timeout=20_000,
    )


def _cabinet_draft(name: str, *, variants: list[dict[str, Any]] | None = None) -> dict[str, Any]:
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
        "dimensionEvidence": "Synthetic fixture mm",
        "structureEvidence": "Single column three openings",
        "notes": "",
        "variants": variants if variants is not None else [],
        "printFaces": [],
    }


def test_product_models_hostile_fields_status_downloads_and_confirm_dialogs(
    admin_page: Page, admin_server: dict[str, Any]
) -> None:
    base = admin_server["base_url"]
    tenant = "sonaqueen-home"
    with httpx.Client(base_url=base, headers={"X-Tenant-Id": tenant}, timeout=30.0) as client:
        created = client.post(
            "/api/product-models",
            json={
                "expectedRevision": 0,
                "draft": _cabinet_draft(
                    XSS_PAYLOAD,
                    variants=[
                        {"sku": "SKU-KEEP", "artworkAssetId": "", "note": XSS_PAYLOAD},
                        {"sku": XSS_PAYLOAD, "artworkAssetId": "", "note": "remove-me"},
                    ],
                ),
            },
        )
        assert created.status_code == 201, created.text
        model = created.json()
    mid = model["id"]

    preview_mode = {"kind": "partial_files"}
    preview_posts: list[Route] = []
    seen_post_headers: list[tuple[str, dict[str, Any]]] = []

    def intercept(route: Route) -> None:
        req = route.request
        path = _path(req.url)
        if req.method == "GET" and path == "/api/product-models":
            resp = route.fetch()
            data = resp.json()
            data["categoryTree"] = [
                {"id": ATTR_PAYLOAD, "label": XSS_PAYLOAD},
                *(data.get("categoryTree") or []),
            ]
            for row in data.get("items", []):
                if row["id"] == mid:
                    row["classification"] = {"categoryId": ATTR_PAYLOAD, "path": [XSS_PAYLOAD], "revision": 0}
                    row["readiness"]["assumptions"] = [XSS_PAYLOAD]
            route.fulfill(response=resp, json=data)
            return
        if req.method == "GET" and path == "/api/product-models/assets":
            route.fulfill(
                json={
                    "roles": {"UNCLASSIFIED": "待分類", "ARTWORK": XSS_PAYLOAD},
                    "items": [
                        {
                            "id": ATTR_PAYLOAD,
                            "name": XSS_PAYLOAD,
                            "provenance": {"type": "NAS_PRODUCT_CATALOG", "relativePath": XSS_PAYLOAD},
                            "info": {"type": "IMAGE", "pages": [{}]},
                            "usage": {
                                "role": "ARTWORK",
                                "label": XSS_PAYLOAD,
                                "note": XSS_PAYLOAD,
                                "revision": 1,
                                "canUseForModel": True,
                                "canUseForPrint": True,
                            },
                        }
                    ],
                    "total": 1,
                    "offset": 0,
                    "limit": 100,
                    "skipped": 0,
                }
            )
            return
        if req.method == "GET" and path == f"/api/product-models/{mid}":
            resp = route.fetch()
            data = resp.json()
            data["draft"]["printFaces"] = [
                {
                    "name": XSS_PAYLOAD,
                    "widthMm": 380,
                    "heightMm": 270,
                    "bleedMm": 3,
                    "evidence": XSS_PAYLOAD,
                    "originNote": XSS_PAYLOAD,
                }
            ]
            data["readiness"]["assumptions"] = [XSS_PAYLOAD, "僅供幾何預覽，不可製造放行"]
            route.fulfill(response=resp, json=data)
            return
        if req.method == "GET" and path == f"/api/product-models/{mid}/preview":
            if preview_mode["kind"] == "mock":
                route.fulfill(
                    json={
                        "state": "succeeded",
                        "generated": True,
                        "stale": False,
                        "generationId": GEN_PAYLOAD,
                        "renderInfo": {"realBlender": False, "usedMock": True},
                        "assets": {"png": True, "blend": True, "glb": True, "geometry": True},
                    }
                )
                return
            route.fulfill(
                json={
                    "state": "succeeded",
                    "generated": True,
                    "stale": False,
                    "generationId": GEN_PAYLOAD,
                    "renderInfo": {"realBlender": True, "usedMock": False},
                    "assets": {"png": True, "blend": True, "glb": False, "geometry": True},
                    "spec": {},
                }
            )
            return
        if req.method == "POST" and path == f"/api/product-models/{mid}/preview":
            seen_post_headers.append(
                (req.headers.get("x-tenant-id", ""), json.loads(req.post_data or "{}"))
            )
            preview_posts.append(route)
            return
        route.fallback()

    page = admin_page
    page.add_init_script("window.mountRecipeViewer = () => () => {};")
    page.route("**/api/product-models**", intercept)
    page.goto(f"{base}/admin/recipes/models", wait_until="domcontentloaded")
    _wait_shell(page)
    expect(page.locator("#notice")).to_contain_text("從左側分類找模型", timeout=30_000)

    # Category tree & model list render hostile strings safely via textContent.
    expect(page.locator("#category-tree")).to_contain_text(XSS_PAYLOAD)
    model_btn = page.locator("#masters button, #generated-masters button").filter(has_text=XSS_PAYLOAD).first
    expect(model_btn).to_be_visible()
    model_btn.click()

    expect(page.locator('#master-form input[name="name"]')).to_have_value(XSS_PAYLOAD)
    expect(page.locator("#assumptions")).to_contain_text(XSS_PAYLOAD)
    expect(page.locator(".variant-sku").nth(1)).to_have_value(XSS_PAYLOAD)
    expect(page.locator('.face input[data-key="name"]').first).to_have_value(XSS_PAYLOAD)
    art_opt = page.locator(".variant-art").first.locator("option").nth(1)
    assert art_opt.get_attribute("value") == ATTR_PAYLOAD
    expect(art_opt).to_contain_text(XSS_PAYLOAD)

    # Partial API assets (glb=False) only expose png, blend, geometry download links, encoded safely.
    downloads = page.locator("#downloads a")
    expect(downloads).to_have_count(3)
    encoded_gen = quote(GEN_PAYLOAD, safe="").replace("%20", "+")
    for idx, fmt in enumerate(("png", "blend", "geometry")):
        expect(downloads.nth(idx)).to_have_attribute(
            "href", re.compile(rf"/files/{fmt}\?.*generation={re.escape(encoded_gen)}")
        )
    assert "製造放行" in page.locator("#render-state").inner_text()

    # MOCK status must never render download links or success styling.
    preview_mode["kind"] = "mock"
    page.locator("#status").click()
    expect(page.locator("#render-state")).to_contain_text("MOCK")
    expect(page.locator("#render-state")).to_have_class(re.compile(r"\berror\b"))
    expect(page.locator("#downloads a")).to_have_count(0)
    assert page.locator("#render-image").is_hidden()

    # Variant delete requires confirm dialog: snapshot, lock inputs, reset returnValue, Escape safe.
    expect(page.locator("#variants .variant")).to_have_count(2)
    page.locator("#variants .variant").nth(1).locator(".remove-variant").click()
    dialog = page.locator("#model-confirm-dialog")
    expect(dialog).to_be_visible()
    assert page.evaluate("() => document.getElementById('model-confirm-dialog').returnValue") == ""
    expect(page.locator("#model-confirm-summary")).to_contain_text(XSS_PAYLOAD)
    assert page.locator("#save").is_disabled()
    assert page.locator("#tenant").is_disabled()

    # Cancel keeps variant intact.
    page.locator("#model-confirm-cancel").click()
    expect(dialog).to_be_hidden()
    expect(page.locator("#variants .variant")).to_have_count(2)

    # Re-open and confirm removal of the second variant.
    page.locator("#variants .variant").nth(1).locator(".remove-variant").click()
    expect(dialog).to_be_visible()
    page.locator("#model-confirm-ok").click()
    expect(dialog).to_be_hidden()
    expect(page.locator("#variants .variant")).to_have_count(1)
    expect(page.locator(".variant-sku").first).to_have_value("SKU-KEEP")

    # Immediately open delete dialog on remaining variant: returnValue MUST be reset to '' so Escape will not delete it!
    page.locator("#variants .variant").first.locator(".remove-variant").click()
    expect(dialog).to_be_visible()
    assert page.evaluate("() => document.getElementById('model-confirm-dialog').returnValue") == ""
    page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()
    expect(page.locator("#variants .variant")).to_have_count(1)

    # Re-select clean saved model, accept assumptions, trigger render via confirm dialog, and test generation failure.
    page.evaluate("() => { window.confirm = () => true; }")
    model_btn.click()
    expect(page.locator("#accept")).to_be_enabled()
    page.locator("#accept").check()
    expect(page.locator("#generate")).to_be_enabled()
    page.locator("#generate").click()
    expect(dialog).to_be_visible()
    assert page.evaluate("() => document.getElementById('model-confirm-dialog').returnValue") == ""
    expect(page.locator("#model-confirm-details")).to_contain_text(XSS_PAYLOAD)
    assert page.locator("#generate").is_disabled()

    # Mutate #tenant while dialog is open; snapshotted tenant must still be sent.
    page.evaluate("() => { document.getElementById('tenant').value = 'mutated-after-open'; }")
    page.locator("#model-confirm-ok").click()
    page.wait_for_function("() => document.getElementById('model-confirm-ok').disabled")
    assert len(preview_posts) == 1
    assert seen_post_headers[0][0] == tenant
    assert seen_post_headers[0][1]["assumptionsAccepted"] is True

    # Fulfill with 503 generation failure; error must show, form must remain intact.
    preview_posts[0].fulfill(status=503, json={"detail": "真實 Blender 不可用（測試）"})
    expect(dialog).to_be_hidden()
    expect(page.locator("#notice")).to_have_class("error")
    expect(page.locator("#notice")).to_contain_text("真實 Blender 不可用")
    expect(page.locator("#render-state")).to_have_class(re.compile(r"\berror\b"))
    expect(page.locator("#render-state")).to_contain_text("生成失敗")
    expect(page.locator('#master-form input[name="name"]')).to_have_value(XSS_PAYLOAD)
    page.evaluate("() => { document.getElementById('tenant').value = 'sonaqueen-home'; }")
    _assert_inert(page)


def test_product_models_save_network_error_preserves_filled_form(
    admin_page: Page, admin_server: dict[str, Any]
) -> None:
    base = admin_server["base_url"]
    page = admin_page
    save_keys: list[str | None] = []

    def fail_save(route: Route) -> None:
        if route.request.method == "POST" and _path(route.request.url) == "/api/product-models":
            payload = json.loads(route.request.post_data or "{}")
            save_keys.append(payload.get("idempotencyKey"))
            route.abort("failed")
            return
        route.fallback()

    page.add_init_script("window.mountRecipeViewer = () => () => {};")
    page.route("**/api/product-models**", fail_save)
    page.goto(f"{base}/admin/recipes/models", wait_until="domcontentloaded")
    _wait_shell(page)
    expect(page.locator("#notice")).to_contain_text("從左側分類找模型", timeout=30_000)

    page.locator("#new").click()
    page.locator('#master-form input[name="name"]').fill("未儲存斷線測試櫃")
    page.locator('#master-form select[name="family"]').select_option("cabinet")
    page.locator('#master-form select[name="geometry"]').select_option("OPEN_CABINET")
    page.locator('#master-form input[name="widthMm"]').fill("520")
    page.locator("#add-variant").click()
    page.locator(".variant-sku").first.fill("KEEP-SKU-NETERR")
    page.locator("#add-face").click()
    page.locator('.face input[data-key="name"]').first.fill("第一片門正面")
    page.locator('.face input[data-key="widthMm"]').first.fill("480")
    page.locator('.face input[data-key="heightMm"]').first.fill("300")
    page.locator('.face input[data-key="evidence"]').first.fill("實測紀錄")

    page.locator("#master-form").evaluate("form => form.requestSubmit()")
    expect(page.locator("#notice")).to_have_class("error")
    assert "模型資料已儲存" not in page.locator("#notice").inner_text()
    expect(page.locator("#save")).to_be_enabled()
    # Every filled field, variant, and face remains intact after network failure, and retry reuses idempotencyKey.
    expect(page.locator('#master-form input[name="name"]')).to_have_value("未儲存斷線測試櫃")
    expect(page.locator('#master-form input[name="widthMm"]')).to_have_value("520")
    expect(page.locator(".variant-sku").first).to_have_value("KEEP-SKU-NETERR")
    expect(page.locator('.face input[data-key="name"]').first).to_have_value("第一片門正面")
    page.locator("#master-form").evaluate("form => form.requestSubmit()")
    expect(page.locator("#save")).to_be_enabled()
    assert len(save_keys) == 2 and save_keys[0] and save_keys[0] == save_keys[1]


def test_golden_truth_rows_dna_mock_and_confirm_generate_failure(
    admin_page: Page, admin_server: dict[str, Any]
) -> None:
    base = admin_server["base_url"]
    page = admin_page
    generate_posts: list[Route] = []
    seen_generate: list[tuple[str, str, dict[str, Any]]] = []
    status_mode = {"kind": "idle"}

    def intercept(route: Route) -> None:
        req = route.request
        path = _path(req.url)
        if req.method == "GET" and path == "/api/recipe-library/golden":
            resp = route.fetch()
            data = resp.json()
            data["versions"].append({"id": ATTR_PAYLOAD, "label": XSS_PAYLOAD, "truth": "FIXTURE"})
            route.fulfill(response=resp, json=data)
            return
        if req.method == "GET" and path.endswith("/plan"):
            if "FIXTURE_MASTER_V1" in req.url:
                resp = route.fetch()
                data = resp.json()
                data["blenderAvailable"] = True
                data["golden"]["spec"]["components"].append(
                    {"componentId": "xss", "partName": XSS_PAYLOAD, "role": "door", "sizeMm": [XSS_PAYLOAD, 15, 276]}
                )
                route.fulfill(response=resp, json=data)
                return
            route.fallback()
            return
        if req.method == "GET" and path.endswith("/status"):
            if status_mode["kind"] == "mock":
                route.fulfill(
                    json={
                        "state": "succeeded",
                        "generated": True,
                        "stale": False,
                        "generationId": GEN_PAYLOAD,
                        "renderInfo": {"realBlender": False, "usedMock": True},
                    }
                )
                return
            if status_mode["kind"] == "partial_verified":
                route.fulfill(
                    json={
                        "state": "succeeded",
                        "generated": True,
                        "stale": False,
                        "generationId": GEN_PAYLOAD,
                        "renderInfo": {"realBlender": True, "usedMock": False, "blenderVersion": XSS_PAYLOAD, "device": XSS_PAYLOAD},
                        "manifest": {
                            "artworkTruth": "FIXTURE",
                            "engineeringHash": XSS_PAYLOAD,
                            "package": {"artworkHash": XSS_PAYLOAD},
                            "files": {
                                "beauty.png": {},
                                "front-closed.png": {},
                                "model.glb": {},
                                "door_1-production-trim.png": {},
                            },
                        },
                    }
                )
                return
            route.fallback()
            return
        if req.method == "POST" and path.endswith("/generate"):
            seen_generate.append(
                (req.headers.get("x-tenant-id", ""), path, json.loads(req.post_data or "{}"))
            )
            generate_posts.append(route)
            return
        route.fallback()

    page.add_init_script("window.mountRecipeViewer = () => () => {};")
    page.route("**/api/**", intercept)
    page.goto(f"{base}/admin/recipes/golden", wait_until="domcontentloaded")
    _wait_shell(page)

    # Default version is HISTORICAL_PENDING: truth row & DNA summary show BLOCKED and NO manufacturing release.
    expect(page.locator('#truth .truth-row[data-truth="BLOCKED"]')).to_have_count(2)
    expect(page.locator('#truth .truth-row[data-truth="MOCK"]')).to_have_count(1)
    expect(page.locator("#dna-summary")).to_contain_text("BLOCKED")
    expect(page.locator("#dna-summary")).to_contain_text("製造放行: NO (未放行)")
    page.locator("#accept").check()
    expect(page.locator("#generate")).to_be_disabled()

    # Switch to FIXTURE_MASTER_V1 (where our route exposes blenderAvailable=True & XSS board row).
    page.locator("#version").select_option("FIXTURE_MASTER_V1")
    expect(page.locator('#truth .truth-row[data-truth="FIXTURE"]')).to_have_count(1)
    expect(page.locator("#boards table")).to_contain_text(XSS_PAYLOAD)
    expect(page.locator("#dna-summary")).to_contain_text("PREVIEW_FIXTURE")
    expect(page.locator("#dna-summary")).to_contain_text("預覽: YES · 製造放行: NO (未放行)")

    # MOCK status hides downloads and never claims REAL Blender render.
    status_mode["kind"] = "mock"
    page.locator("#sku").dispatch_event("change")
    expect(page.locator("#progress")).to_contain_text("MOCK")
    expect(page.locator("#progress")).to_have_class(re.compile(r"\bwarn\b"))
    expect(page.locator("#results a")).to_have_count(0)

    # Verified status renders exact subset of views/downloads matching manifest.files with encoded generationId.
    status_mode["kind"] = "partial_verified"
    page.locator("#sku").dispatch_event("change")
    expect(page.locator("#results .golden-views img")).to_have_count(2)  # beauty.png + front-closed.png
    expect(page.locator("#results .golden-downloads a")).to_have_count(3)  # png + glb + manifest (blend omitted)
    expect(page.locator("#lineage")).to_contain_text(XSS_PAYLOAD)
    expect(page.locator("#lineage")).to_contain_text("未製造放行")
    encoded_gen = quote(GEN_PAYLOAD, safe="").replace("%20", "+")
    expect(page.locator("#results .golden-downloads a").first).to_have_attribute(
        "href", re.compile(rf"generation={re.escape(encoded_gen)}")
    )

    # Triggering render opens confirm dialog, resets returnValue, snapshots inputs, locks controls, handles 503 failure.
    status_mode["kind"] = "idle"
    page.locator("#sku").dispatch_event("change")
    expect(page.locator("#accept")).to_be_enabled()
    page.locator("#accept").check()
    expect(page.locator("#generate")).to_be_enabled()

    dialog = page.locator("#golden-confirm-dialog")
    page.locator("#generate").click()
    expect(dialog).to_be_visible()
    assert page.evaluate("() => document.getElementById('golden-confirm-dialog').returnValue") == ""
    assert page.locator("#sku").is_disabled()
    assert page.locator("#version").is_disabled()
    assert page.locator("#tenant").is_disabled()

    # Cancel sends zero POSTs.
    page.locator("#golden-confirm-cancel").click()
    expect(dialog).to_be_hidden()
    assert generate_posts == []

    # Re-open, mutate DOM behind dialog, confirm -> single POST with snapshotted tenant & version.
    selected_sku = page.locator("#sku").input_value()
    page.locator("#generate").click()
    expect(dialog).to_be_visible()
    assert page.evaluate("() => document.getElementById('golden-confirm-dialog').returnValue") == ""
    page.evaluate(
        """() => {
          document.getElementById('tenant').value = 'hijacked-tenant';
          document.getElementById('version').value = 'HISTORICAL_PENDING';
        }"""
    )
    page.locator("#golden-confirm-ok").click()
    page.wait_for_function("() => document.getElementById('golden-confirm-ok').disabled")
    assert len(generate_posts) == 1
    assert seen_generate[0][0] == "sonaqueen-home"
    assert seen_generate[0][1].endswith(f"/{selected_sku}/generate")
    assert seen_generate[0][2]["version"] == "FIXTURE_MASTER_V1"
    assert seen_generate[0][2]["assumptionsAccepted"] is True

    # Fulfill with 503 failure: must show error (never success), unlock controls.
    generate_posts[0].fulfill(status=503, json={"detail": "真實 Blender 不可用"})
    expect(dialog).to_be_hidden()
    expect(page.locator("#notice")).to_have_class("error")
    expect(page.locator("#progress")).to_have_class(re.compile(r"\berror\b"))
    expect(page.locator("#progress")).to_contain_text("生成失敗")
    expect(page.locator("#sku")).to_have_value(selected_sku)
    _assert_inert(page)


def test_tenant_header_propagation_and_cross_tenant_404_across_workbenches(
    browser_instance, admin_server: dict[str, Any]
) -> None:
    base = admin_server["base_url"]
    with httpx.Client(base_url=base, timeout=30.0) as client:
        res_a = client.post(
            "/api/product-models",
            headers={"X-Tenant-Id": "tenant-alpha"},
            json={"expectedRevision": 0, "draft": _cabinet_draft("Alpha 專屬母版")},
        )
        res_b = client.post(
            "/api/product-models",
            headers={"X-Tenant-Id": "tenant-beta"},
            json={"expectedRevision": 0, "draft": _cabinet_draft("Beta 專屬母版")},
        )
        assert res_a.status_code == 201 and res_b.status_code == 201
        alpha_id = res_a.json()["id"]
        beta_id = res_b.json()["id"]
        # Cross-tenant GET must return 404.
        assert client.get(f"/api/product-models/{beta_id}", headers={"X-Tenant-Id": "tenant-alpha"}).status_code == 404
        assert client.get(f"/api/product-models/{alpha_id}", headers={"X-Tenant-Id": "tenant-beta"}).status_code == 404

    context = browser_instance.new_context(locale="zh-TW", viewport={"width": 1280, "height": 900})
    context.add_init_script(
        "if (!sessionStorage.getItem('__seededTenant')) { localStorage.setItem('fox3d.tenant', 'tenant-alpha'); sessionStorage.setItem('__seededTenant', '1'); }"
    )
    page = context.new_page()
    page.add_init_script("window.mountRecipeViewer = () => () => {};")
    seen_model_tenants: list[str] = []
    seen_golden_tenants: list[str] = []

    def track_headers(request) -> None:  # noqa: ANN001
        path = _path(request.url)
        if path.startswith("/api/product-models"):
            seen_model_tenants.append(request.headers.get("x-tenant-id", ""))
        elif path.startswith("/api/recipe-library/golden/") or path.startswith("/api/product-dna/"):
            seen_golden_tenants.append(request.headers.get("x-tenant-id", ""))

    page.on("request", track_headers)
    try:
        page.goto(f"{base}/admin/recipes/models", wait_until="domcontentloaded")
        _wait_shell(page)
        expect(page.locator("#tenant")).to_have_value("tenant-alpha")
        expect(page.locator("#masters")).to_contain_text("Alpha 專屬母版", timeout=20_000)
        assert "Beta 專屬母版" not in page.locator("#masters").inner_text()
        assert seen_model_tenants and set(seen_model_tenants) == {"tenant-alpha"}

        # Switch tenant via #tenant control to tenant-beta.
        seen_model_tenants.clear()
        page.locator("#tenant").fill("tenant-beta")
        page.locator("#tenant").dispatch_event("change")
        expect(page.locator("#masters")).to_contain_text("Beta 專屬母版", timeout=20_000)
        assert "Alpha 專屬母版" not in page.locator("#masters").inner_text()
        assert page.evaluate("() => localStorage.getItem('fox3d.tenant')") == "tenant-beta"
        assert seen_model_tenants and set(seen_model_tenants) == {"tenant-beta"}

        # Navigate to /admin/recipes/golden: must inherit tenant-beta and isolate Product DNA export!
        page.goto(f"{base}/admin/recipes/golden", wait_until="domcontentloaded")
        _wait_shell(page)
        expect(page.locator("#tenant")).to_have_value("tenant-beta")
        page.locator("#version").select_option("FIXTURE_MASTER_V1")
        with page.expect_response(
            lambda r: r.request.method == "POST" and _path(r.url) == "/api/product-dna/v1/exports"
        ) as exp_resp:
            page.locator("#dna-export-btn").click()
        export_data = exp_resp.value.json()
        export_id = export_data["exportId"]
        assert export_data["tenantId"] == "tenant-beta"
        assert seen_golden_tenants and set(seen_golden_tenants) == {"tenant-beta"}

        with httpx.Client(base_url=base, timeout=30.0) as client:
            assert (
                client.get(
                    f"/api/product-dna/v1/exports/{export_id}",
                    headers={"X-Tenant-Id": "tenant-alpha"},
                ).status_code
                == 404
            )
    finally:
        context.close()


def test_product_models_tenant_switch_clears_form_and_ignores_stale_model_get(
    browser_instance, admin_server: dict[str, Any]
) -> None:
    base = admin_server["base_url"]
    with httpx.Client(base_url=base, timeout=30.0) as client:
        alpha = client.post(
            "/api/product-models",
            headers={"X-Tenant-Id": "tenant-alpha"},
            json={"expectedRevision": 0, "draft": _cabinet_draft("Alpha 滯留測試")},
        )
        assert alpha.status_code == 201
        alpha_id = alpha.json()["id"]
        client.post(
            "/api/product-models",
            headers={"X-Tenant-Id": "tenant-beta"},
            json={"expectedRevision": 0, "draft": _cabinet_draft("Beta 空白驗證")},
        )

    context = browser_instance.new_context(locale="zh-TW", viewport={"width": 1280, "height": 900})
    context.add_init_script(
        "if (!sessionStorage.getItem('__seededTenant')) { localStorage.setItem('fox3d.tenant', 'tenant-alpha'); sessionStorage.setItem('__seededTenant', '1'); }"
    )
    page = context.new_page()
    page.add_init_script("window.mountRecipeViewer = () => () => {};")
    held_detail: list[Route] = []
    block_detail = {"on": False}

    def intercept(route: Route) -> None:
        path = _path(route.request.url)
        if block_detail["on"] and route.request.method == "GET" and path == f"/api/product-models/{alpha_id}":
            held_detail.append(route)
            return
        route.fallback()

    page.route("**/api/product-models**", intercept)
    page.expose_function("__heldDetailCount", lambda: len(held_detail))
    try:
        page.goto(f"{base}/admin/recipes/models", wait_until="domcontentloaded")
        _wait_shell(page)
        expect(page.get_by_role("button", name=re.compile("Alpha 滯留測試"))).to_be_visible(timeout=20_000)
        block_detail["on"] = True
        model_btn = page.get_by_role("button", name=re.compile("Alpha 滯留測試"))
        with page.expect_request(
            lambda r: r.method == "GET" and _path(r.url) == f"/api/product-models/{alpha_id}",
            timeout=10_000,
        ):
            model_btn.click()
        page.wait_for_function("async () => (await window.__heldDetailCount()) > 0", timeout=10_000)

        page.locator("#tenant").fill("tenant-beta")
        page.locator("#tenant").dispatch_event("change")
        expect(page.locator('#master-form input[name="name"]')).to_have_value("", timeout=5_000)
        expect(page.locator("#save")).to_be_disabled()

        held_detail[0].fulfill(
            json={
                "id": alpha_id,
                "revision": 1,
                "inputHash": "stale-hash",
                "draft": _cabinet_draft("Alpha 滯留測試"),
                "readiness": {"previewReady": True, "assumptions": []},
            }
        )
        expect(page.locator('#master-form input[name="name"]')).to_have_value("")
        expect(page.locator("#revision")).to_contain_text("新模型資料", timeout=5_000)
        expect(page.locator("#masters")).to_contain_text("Beta 空白驗證", timeout=20_000)
        assert "Alpha 滯留測試" not in page.locator("#masters").inner_text()
    finally:
        context.close()


def test_golden_plan_failure_and_delayed_response_clear_stale_dna(
    admin_page: Page, admin_server: dict[str, Any]
) -> None:
    base = admin_server["base_url"]
    page = admin_page
    held_plan: list[Route] = []
    hold_plan = {"on": False}
    fail_single_plan = {"on": False}
    stale_marker = "STALE-DNA-MARKER-FIXTURE"

    def intercept(route: Route) -> None:
        req = route.request
        path = _path(req.url)
        if hold_plan["on"] and req.method == "GET" and path.endswith("/plan"):
            held_plan.append(route)
            return
        if fail_single_plan["on"] and req.method == "GET" and path.endswith("/plan") and "FIXTURE_SINGLE_V1" in req.url:
            route.fulfill(status=503, json={"detail": "plan unavailable"})
            return
        if req.method == "GET" and "/twin" in path:
            route.fulfill(
                json={
                    "exportId": stale_marker,
                    "manifest": {"contentHash": "abcd", "twins": [{"sku": "fixture", "twinId": stale_marker}]},
                    "twin": {"sku": "fixture", "twinId": stale_marker},
                }
            )
            return
        route.fallback()

    page.add_init_script("window.mountRecipeViewer = () => () => {};")
    page.expose_function("__heldPlanCount", lambda: len(held_plan))
    page.route("**/api/**", intercept)
    page.goto(f"{base}/admin/recipes/golden", wait_until="domcontentloaded")
    _wait_shell(page)
    page.locator("#version").select_option("FIXTURE_MASTER_V1")
    expect(page.locator("#dna-summary")).to_contain_text("PREVIEW_FIXTURE", timeout=20_000)
    expect(page.locator("#dna-json")).to_contain_text(stale_marker)
    expect(page.locator("#dna-download-btn")).to_be_enabled()

    hold_plan["on"] = True
    page.locator("#version").select_option("FIXTURE_SINGLE_V1")
    expect(page.locator("#dna-download-btn")).to_be_disabled()
    expect(page.locator("#dna-json")).not_to_contain_text(stale_marker)
    page.wait_for_function("async () => (await window.__heldPlanCount()) > 0", timeout=10_000)

    page.locator("#version").select_option("FIXTURE_MASTER_V1")
    expect(page.locator("#dna-json")).not_to_contain_text(stale_marker)
    held_plan[0].fulfill(status=503, json={"detail": "stale single plan"})
    expect(page.locator("#dna-json")).not_to_contain_text("stale single plan")

    hold_plan["on"] = False
    fail_single_plan["on"] = True
    page.locator("#version").select_option("FIXTURE_SINGLE_V1")
    expect(page.locator("#notice")).to_have_class("error", timeout=10_000)
    expect(page.locator("#dna-download-btn")).to_be_disabled()
    expect(page.locator("#dna-json")).not_to_contain_text(stale_marker)
    expect(page.locator("#dna-json")).to_contain_text("無法載入配方")
