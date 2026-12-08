"""HTTP API tests for studio recipe persistence and /api/pages/render studio routes."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Lock
from typing import Any

import pytest
from fastapi.testclient import TestClient

from fox3d.api import create_app
from fox3d.infra import Recipe
from fox3d.platform import Platform
from fox3d.render_studio_recipes import ensure_hydrated, record_render_recipe_usage
from fox3d.studio import MaterialEngine

TENANT_A = "tenant-a"
TENANT_B = "tenant-b"
H_A = {"X-Tenant-Id": TENANT_A}
H_B = {"X-Tenant-Id": TENANT_B}

PRESETS = "/api/pages/render/studio-presets"
COMPILE = "/api/pages/render/studio-compile"
MATERIAL = "/api/pages/render/material-suggestions"
INTEL = "/api/pages/render/recipe-intelligence"
RESEARCH = "/api/pages/render/recipe-research/idle"


def _create_twin(platform: Platform, *, tenant: str = TENANT_A, sku: str = "SQ-STU-1") -> dict[str, Any]:
    return platform.create_twin(
        {
            "tenantId": tenant,
            "sku": sku,
            "dimensions": {"width": 600, "height": 900, "depth": 400},
        }
    )


def test_studio_presets_lists_catalog(platform: Platform) -> None:
    client = TestClient(create_app(platform))
    res = client.get(PRESETS)
    assert res.status_code == 200
    body = res.json()
    assert "WHITE_STUDIO" in body["scenes"]
    assert "HERO_SHOT" in body["cameras"]
    assert "SOFTBOX" in body["lighting"]
    assert "plastic" in body["materials"]


def test_studio_compile_validates_presets_and_twin_tenant(platform: Platform) -> None:
    twin_a = _create_twin(platform, tenant=TENANT_A)
    client = TestClient(create_app(platform))

    bad = client.post(
        COMPILE,
        headers=H_A,
        json={"twinId": twin_a["twinId"], "studio": "NOPE", "camera": "HERO_SHOT", "lighting": "SOFTBOX"},
    )
    assert bad.status_code == 422

    missing = client.post(COMPILE, headers=H_B, json={"twinId": twin_a["twinId"]})
    assert missing.status_code == 404

    ok = client.post(
        COMPILE,
        headers=H_A,
        json={"twinId": twin_a["twinId"], "studio": "WHITE_STUDIO", "camera": "HERO_SHOT", "lighting": "SOFTBOX"},
    )
    assert ok.status_code == 200
    body = ok.json()
    assert "sceneGraph" in body and "dsl" in body
    assert body["dsl"]["scene"] == "WHITE_STUDIO"


def test_material_suggestions_idempotent_and_concurrent(
    platform: Platform,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    twin = _create_twin(platform)
    client = TestClient(create_app(platform))
    payload = {
        "twinId": twin["twinId"],
        "images": ["https://example.invalid/a.png"],
        "metadata": {"hint": "matte"},
        "idempotencyKey": "mat-once",
    }

    calls = 0
    call_lock = Lock()
    orig_suggest = MaterialEngine.suggest

    def counted_suggest(self: MaterialEngine, **kwargs: Any) -> dict[str, Any]:
        nonlocal calls
        with call_lock:
            calls += 1
        return orig_suggest(self, **kwargs)

    monkeypatch.setattr(MaterialEngine, "suggest", counted_suggest)

    with ThreadPoolExecutor(max_workers=4) as pool:
        responses = list(pool.map(lambda _: client.post(MATERIAL, headers=H_A, json=payload), range(4)))

    assert all(r.status_code == 200 for r in responses), [r.text for r in responses]
    first = responses[0].json()
    assert all(r.json() == first for r in responses)
    assert calls == 1
    assert first["overwroteTwin"] is False
    assert first["status"] == "EXPERIMENTAL"

    conflict = client.post(
        MATERIAL,
        headers=H_A,
        json={**payload, "images": ["https://example.invalid/other.png"]},
    )
    assert conflict.status_code == 409


def test_material_suggestions_honor_material_hint(platform: Platform) -> None:
    twin = _create_twin(platform, sku="SQ-GLASS-HINT")
    client = TestClient(create_app(platform))
    created = client.post(
        MATERIAL,
        headers=H_A,
        json={
            "twinId": twin["twinId"],
            "images": [],
            "metadata": {"materialHint": "glass"},
            "idempotencyKey": "glass-hint-1",
        },
    )
    assert created.status_code == 200
    body = created.json()
    assert body["suggested"] == "glass"


def test_render_recorded_usage_survives_registry_refresh(platform: Platform) -> None:
    twin = _create_twin(platform, sku="SQ-USAGE-REFRESH")
    client = TestClient(create_app(platform))
    created = client.post(
        MATERIAL,
        headers=H_A,
        json={
            "twinId": twin["twinId"],
            "images": [],
            "metadata": {},
            "idempotencyKey": "usage-refresh-1",
        },
    )
    assert created.status_code == 200
    recipe_id = created.json()["recipeId"]

    platform.recipes.record_usage(recipe_id, success=True)
    intel = client.get(INTEL, headers=H_A, params={"limit": 100})
    assert intel.status_code == 200
    row = next(r for r in intel.json()["items"] if r["recipeId"] == recipe_id)
    assert row["usageCount"] == 1


def test_render_recorded_usage_persists_across_restart(platform: Platform) -> None:
    twin = _create_twin(platform, sku="SQ-USAGE-RESTART")
    client = TestClient(create_app(platform))
    created = client.post(
        MATERIAL,
        headers=H_A,
        json={
            "twinId": twin["twinId"],
            "images": [],
            "metadata": {},
            "idempotencyKey": "usage-restart-1",
        },
    )
    recipe_id = created.json()["recipeId"]
    record_render_recipe_usage(platform, TENANT_A, recipe_id, success=True, job_id="job-1")

    restarted = Platform(root=platform.root, mock_blender=True)
    restarted_client = TestClient(create_app(restarted))
    row = next(
        r
        for r in restarted_client.get(INTEL, headers=H_A, params={"limit": 100}).json()["items"]
        if r["recipeId"] == recipe_id
    )
    assert row["usageCount"] == 1


def test_material_suggestions_persist_across_restart(platform: Platform) -> None:
    twin = _create_twin(platform, sku="SQ-PERSIST-MAT")
    client = TestClient(create_app(platform))
    created = client.post(
        MATERIAL,
        headers=H_A,
        json={
            "twinId": twin["twinId"],
            "images": [],
            "metadata": {},
            "idempotencyKey": "persist-mat-1",
        },
    )
    assert created.status_code == 200
    recipe_id = created.json()["recipeId"]

    restarted = Platform(root=platform.root, mock_blender=True)
    restarted_client = TestClient(create_app(restarted))
    listed = restarted_client.get(INTEL, headers=H_A, params={"type": "MATERIAL", "status": "EXPERIMENTAL"})
    assert listed.status_code == 200
    ids = {item["recipeId"] for item in listed.json()["items"]}
    assert recipe_id in ids


def test_recipe_intelligence_filters_and_cross_tenant_hidden(platform: Platform) -> None:
    twin = _create_twin(platform, tenant=TENANT_A)
    client = TestClient(create_app(platform))
    created = client.post(
        MATERIAL,
        headers=H_A,
        json={"twinId": twin["twinId"], "images": [], "metadata": {}, "idempotencyKey": "intel-1"},
    )
    recipe_id = created.json()["recipeId"]

    other = client.get(INTEL, headers=H_B)
    assert recipe_id not in {r["recipeId"] for r in other.json()["items"]}

    filtered = client.get(INTEL, headers=H_A, params={"type": "MATERIAL", "status": "EXPERIMENTAL", "limit": 5})
    assert any(r["recipeId"] == recipe_id for r in filtered.json()["items"])
    assert client.get(INTEL, headers=H_A, params={"limit": 0}).status_code == 422


def test_research_idle_blocked_when_gpu_busy_and_idempotent(platform: Platform) -> None:
    client = TestClient(create_app(platform))
    blocked = client.post(
        RESEARCH,
        headers=H_A,
        json={"gpuIdle": False, "idempotencyKey": "idle-blocked"},
    )
    assert blocked.status_code == 200
    body = blocked.json()
    assert body["status"] == "BLOCKED"
    assert body["createdCount"] == 0

    idle = client.post(RESEARCH, headers=H_A, json={"gpuIdle": True, "idempotencyKey": "idle-once"})
    assert idle.status_code == 200
    first = idle.json()
    assert first["status"] == "OK"
    assert first["createdCount"] > 0

    replay = client.post(RESEARCH, headers=H_A, json={"gpuIdle": True, "idempotencyKey": "idle-once"})
    assert replay.json() == first

    again_blocked = client.post(RESEARCH, headers=H_A, json={"gpuIdle": False, "idempotencyKey": "idle-blocked-2"})
    assert again_blocked.json()["status"] == "BLOCKED"


def test_promote_rules_and_usage_idempotency(platform: Platform) -> None:
    twin = _create_twin(platform)
    client = TestClient(create_app(platform))
    created = client.post(
        MATERIAL,
        headers=H_A,
        json={"twinId": twin["twinId"], "images": [], "metadata": {}, "idempotencyKey": "promote-mat"},
    )
    recipe_id = created.json()["recipeId"]

    system_prod = next(
        r
        for r in platform.recipes.find(tenant_id=TENANT_A)
        if r.tenant_id == "system" and r.status == "PRODUCTION"
    )
    deny_system = client.post(
        f"/api/pages/render/recipe-research/{system_prod.recipe_id}/promote",
        headers=H_A,
        json={"to": "APPROVED"},
    )
    assert deny_system.status_code == 403

    deny_prod_target = client.post(
        f"/api/pages/render/recipe-research/{recipe_id}/promote",
        headers=H_A,
        json={"to": "PRODUCTION"},
    )
    assert deny_prod_target.status_code == 422

    approved = client.post(
        f"/api/pages/render/recipe-research/{recipe_id}/promote",
        headers=H_A,
        json={"to": "APPROVED"},
    )
    assert approved.status_code == 200
    assert approved.json()["status"] == "APPROVED"

    downgrade = client.post(
        f"/api/pages/render/recipe-research/{recipe_id}/promote",
        headers=H_A,
        json={"to": "CANDIDATE"},
    )
    assert downgrade.status_code == 422

    cross = client.post(
        f"/api/pages/render/recipe-research/{recipe_id}/promote",
        headers=H_B,
        json={"to": "CANDIDATE"},
    )
    assert cross.status_code == 404

    usage_url = f"/api/pages/render/recipe-intelligence/{recipe_id}/usage"
    u1 = client.post(usage_url, headers=H_A, json={"idempotencyKey": "u-1", "success": True})
    u2 = client.post(usage_url, headers=H_A, json={"idempotencyKey": "u-1", "success": True})
    assert u1.status_code == 200 and u2.status_code == 200
    assert u1.json()["usageCount"] == u2.json()["usageCount"] == 1
    assert u2.json()["idempotentReplay"] is True


def test_system_production_recipes_not_overwritten_on_hydrate(tmp_path: Path) -> None:
    root = tmp_path / "data"
    plat = Platform(root=root, mock_blender=True)
    system_scene = plat.recipes.get("scene:WHITE_STUDIO")
    assert system_scene is not None
    original_version = system_scene.version

    db_path = root / "render_core" / "studio_recipes.sqlite3"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    import sqlite3

    malicious = Recipe(
        recipe_id="scene:WHITE_STUDIO",
        recipe_key="WHITE_STUDIO",
        recipe_type="SCENE",
        status="EXPERIMENTAL",
        tenant_id="system",
        name="evil",
        configuration={},
    )
    with sqlite3.connect(db_path) as db:
        from fox3d.render_studio_recipes import _ensure_schema, _recipe_to_json

        _ensure_schema(db)
        db.execute(
            "INSERT INTO tenant_recipes (tenant, recipe_id, data) VALUES (?, ?, ?)",
            ("system", malicious.recipe_id, _recipe_to_json(malicious)),
        )
        db.commit()

    ensure_hydrated(plat)
    after = plat.recipes.get("scene:WHITE_STUDIO")
    assert after is not None
    assert after.status == "PRODUCTION"
    assert after.version == original_version


def test_malformed_bodies_return_422(platform: Platform) -> None:
    client = TestClient(create_app(platform))
    material_bodies: list[Any] = [
        None,
        [],
        {},
        {"twinId": "x"},
        {"twinId": "x", "idempotencyKey": ""},
        {"twinId": "x", "idempotencyKey": "k", "images": "bad"},
    ]
    research_bodies: list[Any] = [None, [], {}, {"idempotencyKey": ""}, {"gpuIdle": "yes", "idempotencyKey": "k"}]
    for body in material_bodies:
        assert client.post(MATERIAL, headers=H_A, json=body).status_code == 422
    for body in research_bodies:
        assert client.post(RESEARCH, headers=H_A, json=body).status_code == 422


def test_openapi_registers_studio_routes(platform: Platform) -> None:
    paths = set(create_app(platform).openapi()["paths"].keys())
    for path in (
        PRESETS,
        COMPILE,
        MATERIAL,
        INTEL,
        RESEARCH,
        "/api/pages/render/recipe-research/{recipe_id}/promote",
        "/api/pages/render/recipe-intelligence/{recipe_id}/usage",
    ):
        assert path in paths

def test_independent_workers_refresh_creation_promotion_and_usage(platform: Platform) -> None:
    other = Platform(root=platform.root, mock_blender=True)
    a = TestClient(create_app(platform))
    b = TestClient(create_app(other))
    assert b.get(INTEL, headers=H_A).status_code == 200
    created = a.post(RESEARCH, headers=H_A, json={"gpuIdle": True, "idempotencyKey": "worker-create"})
    assert created.status_code == 200
    rid = created.json()["created"][0]["recipeId"]
    assert rid in {r["recipeId"] for r in b.get(INTEL, headers=H_A, params={"limit": 100}).json()["items"]}
    assert rid not in {r["recipeId"] for r in b.get(INTEL, headers=H_B, params={"limit": 100}).json()["items"]}
    promote = f"/api/pages/render/recipe-research/{rid}/promote"
    assert b.post(promote, headers=H_B, json={"to": "APPROVED"}).status_code == 404
    assert a.post(promote, headers=H_A, json={"to": "APPROVED"}).status_code == 200
    assert b.post(promote, headers=H_A, json={"to": "CANDIDATE"}).status_code == 422
    usage = f"{INTEL}/{rid}/usage"
    for client, key in ((a, "use-a"), (b, "use-b")):
        assert client.post(usage, headers=H_A, json={"idempotencyKey": key, "success": True}).status_code == 200
    replay = a.post(usage, headers=H_A, json={"idempotencyKey": "use-a", "success": True}).json()
    assert replay["usageCount"] == 2
    assert replay["idempotentReplay"] is True
    row = next(r for r in b.get(INTEL, headers=H_A, params={"limit": 100}).json()["items"] if r["recipeId"] == rid)
    assert row["status"] == "APPROVED"
    assert row["tenantId"] == TENANT_A
    assert row["usageCount"] == 2


def _worker_recipe_action(root: str, action: str, recipe_id: str, result: Any) -> None:
    client = TestClient(create_app(Platform(root=Path(root), mock_blender=True)))
    if action == "create":
        response = client.post(RESEARCH, headers=H_A, json={"gpuIdle": True, "idempotencyKey": "process-create"})
        result.put((response.status_code, response.json()["created"][0]["recipeId"]))
    elif action == "promote":
        response = client.post(f"/api/pages/render/recipe-research/{recipe_id}/promote", headers=H_A, json={"to": "APPROVED"})
        result.put((response.status_code, ""))
    else:
        response = client.post(f"{INTEL}/{recipe_id}/usage", headers=H_A, json={"idempotencyKey": action, "success": True})
        result.put((response.status_code, ""))


def test_recipe_updates_across_processes(platform: Platform) -> None:
    import multiprocessing

    ctx = multiprocessing.get_context("spawn")
    client = TestClient(create_app(platform))
    assert client.get(INTEL, headers=H_A).status_code == 200

    def run(action: str, rid: str = "") -> tuple[int, str]:
        result = ctx.Queue()
        process = ctx.Process(target=_worker_recipe_action, args=(str(platform.root), action, rid, result))
        process.start()
        process.join()
        assert process.exitcode == 0
        return result.get()

    status, rid = run("create")
    assert status == 200
    assert rid in {r["recipeId"] for r in client.get(INTEL, headers=H_A, params={"limit": 100}).json()["items"]}
    assert run("promote", rid)[0] == 200
    assert run("process-use", rid)[0] == 200
    usage = client.post(f"{INTEL}/{rid}/usage", headers=H_A, json={"idempotencyKey": "parent-use", "success": True})
    assert usage.json()["usageCount"] == 2
    assert client.post(f"/api/pages/render/recipe-research/{rid}/promote", headers=H_A, json={"to": "CANDIDATE"}).status_code == 422


def test_render_usage_tenant_restart_and_concurrent_workers(platform: Platform) -> None:
    twin = _create_twin(platform, tenant=TENANT_B, sku="RENDER-USAGE")
    client = TestClient(create_app(platform))
    response = client.post(MATERIAL, headers=H_B, json={
        "twinId": twin["twinId"], "images": [], "metadata": {}, "idempotencyKey": "render-usage"
    })
    assert response.status_code == 200
    recipe_id = response.json()["recipeId"]
    workers = [Platform(root=platform.root, mock_blender=True) for _ in range(3)]
    # The first worker has not hydrated its registry since restart.
    foreign = workers[0].execute_job(workers[0].submit_job({
        "tenantId": TENANT_A, "jobType": "BLENDER_PREVIEW", "recipeId": recipe_id,
    }))
    assert foreign["status"] in {"succeeded", "completed"}
    owned = workers[1].execute_job(workers[1].submit_job({
        "tenantId": TENANT_B, "jobType": "BLENDER_PREVIEW", "recipeId": recipe_id,
    }))
    assert owned["status"] in {"succeeded", "completed"}
    # Preload stale copies, then promote from a different instance.
    for worker in workers:
        ensure_hydrated(worker)
    promoted = client.post(f"/api/pages/render/recipe-research/{recipe_id}/promote", headers=H_B, json={"to": "CANDIDATE"})
    assert promoted.status_code == 200, promoted.text
    with ThreadPoolExecutor(max_workers=3) as pool:
        list(pool.map(lambda i: record_render_recipe_usage(
            workers[i], TENANT_B, recipe_id, success=True, job_id=f"parallel-{i}"
        ), range(3)))
    record_render_recipe_usage(workers[0], TENANT_B, recipe_id, success=True, job_id="parallel-0")
    record_render_recipe_usage(workers[2], TENANT_B, recipe_id, success=False, job_id="sequential")
    fresh = Platform(root=platform.root, mock_blender=True)
    ensure_hydrated(fresh)
    recipe = fresh.recipes.get(recipe_id)
    assert recipe is not None
    assert (recipe.usage_count, recipe.success_count, recipe.status) == (5, 4, "CANDIDATE")


def test_render_usage_database_failure_finishes_and_releases(platform: Platform, monkeypatch: pytest.MonkeyPatch) -> None:
    import sqlite3
    import fox3d.render_studio_recipes as studio_recipes

    def fail(*args: Any, **kwargs: Any) -> None:
        raise sqlite3.OperationalError("simulated write failure")

    released: list[str] = []
    original_release = platform._release

    def release(job: dict[str, Any]) -> None:
        released.append(job["jobId"])
        original_release(job)

    twin = _create_twin(platform, sku="FAIL-RECIPE")
    client = TestClient(create_app(platform))
    created = client.post(MATERIAL, headers=H_A, json={
        "twinId": twin["twinId"], "images": [], "metadata": {}, "idempotencyKey": "fail-write"
    })
    assert created.status_code == 200
    recipe_id = created.json()["recipeId"]
    monkeypatch.setattr(studio_recipes, "_persist_recipe", fail)
    monkeypatch.setattr(platform, "_release", release)
    job = platform.submit_job({"tenantId": TENANT_A, "jobType": "BLENDER_PREVIEW", "recipeId": recipe_id})
    result = platform.execute_job(job)
    assert result["status"] in {"succeeded", "completed"}
    saved = platform.queue.get(job["jobId"])
    assert saved is not None
    assert saved["status"] in {"succeeded", "completed"}
    assert released == [job["jobId"]]
    assert result["output"]
    monkeypatch.undo()
    record_render_recipe_usage(platform, TENANT_A, recipe_id, success=True, job_id=job["jobId"])
    ensure_hydrated(platform)
    recipe = platform.recipes.get(recipe_id)
    assert recipe is not None and recipe.usage_count == 1


def test_system_recipe_usage_remains_available(platform: Platform) -> None:
    recipe = next(r for r in platform.recipes.find(tenant_id=TENANT_A) if r.tenant_id == "system")
    initial = recipe.usage_count
    record_render_recipe_usage(platform, TENANT_A, recipe.recipe_id, success=True, job_id="system-job")
    record_render_recipe_usage(platform, TENANT_A, recipe.recipe_id, success=True, job_id="system-job")
    assert recipe.usage_count == initial + 1


def test_in_memory_tenant_recipe_render_usage_accounted(platform: Platform) -> None:
    """Recipes registered only in plat.recipes still get render usage when not yet persisted."""
    recipe = Recipe(
        recipe_id="material:in-memory-only",
        recipe_key="in.memory",
        recipe_type="MATERIAL",
        tenant_id=TENANT_A,
        configuration={},
        name="In memory",
    )
    platform.recipes.upsert(recipe)
    record_render_recipe_usage(platform, TENANT_A, recipe.recipe_id, success=True, job_id="mem-job-1")
    record_render_recipe_usage(platform, TENANT_A, recipe.recipe_id, success=False, job_id="mem-job-2")
    record_render_recipe_usage(platform, TENANT_A, recipe.recipe_id, success=True, job_id="mem-job-1")
    current = platform.recipes.get(recipe.recipe_id)
    assert current is not None and (current.usage_count, current.success_count) == (2, 1)

    record_render_recipe_usage(platform, TENANT_B, recipe.recipe_id, success=True, job_id="foreign-job")
    current = platform.recipes.get(recipe.recipe_id)
    assert current is not None and current.usage_count == 2


def test_in_memory_recipe_usage_shared_and_restored(platform: Platform) -> None:
    def register(worker: Platform) -> Recipe:
        recipe = Recipe(
            recipe_id="material:shared-memory", recipe_key="shared.memory",
            recipe_type="MATERIAL", tenant_id=TENANT_A,
        )
        worker.recipes.upsert(recipe)
        return recipe

    other = Platform(root=platform.root, mock_blender=True)
    register(platform)
    register(other)
    record_render_recipe_usage(platform, TENANT_A, "material:shared-memory", success=True, job_id="one")
    record_render_recipe_usage(other, TENANT_A, "material:shared-memory", success=False, job_id="one")
    current = other.recipes.get("material:shared-memory")
    assert current is not None and (current.usage_count, current.success_count) == (1, 1)
    record_render_recipe_usage(other, TENANT_A, "material:shared-memory", success=False, job_id="two")
    ensure_hydrated(platform)
    current = platform.recipes.get("material:shared-memory")
    assert current is not None and (current.usage_count, current.success_count) == (2, 1)

    restarted = Platform(root=platform.root, mock_blender=True)
    register(restarted)
    record_render_recipe_usage(restarted, TENANT_A, "material:shared-memory", success=True, job_id="two")
    current = restarted.recipes.get("material:shared-memory")
    assert current is not None and (current.usage_count, current.success_count) == (2, 1)
    record_render_recipe_usage(restarted, TENANT_B, "material:shared-memory", success=True, job_id="foreign")
    ensure_hydrated(restarted)
    current = restarted.recipes.get("material:shared-memory")
    assert current is not None and (current.usage_count, current.success_count) == (2, 1)


def test_in_memory_recipe_usage_rolls_back_marker_on_write_failure(
    platform: Platform, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import sqlite3
    import fox3d.render_studio_recipes as studio_recipes

    recipe = Recipe(recipe_id="material:rollback", recipe_key="rollback", recipe_type="MATERIAL", tenant_id=TENANT_A)
    platform.recipes.upsert(recipe)
    original = studio_recipes._persist_recipe

    def fail(db: Any, recipe: Recipe) -> None:
        raise sqlite3.OperationalError("simulated write failure")

    monkeypatch.setattr(studio_recipes, "_persist_recipe", fail)
    with pytest.raises(sqlite3.OperationalError):
        record_render_recipe_usage(platform, TENANT_A, recipe.recipe_id, success=True, job_id="retry")
    assert (recipe.usage_count, recipe.success_count) == (0, 0)
    monkeypatch.setattr(studio_recipes, "_persist_recipe", original)
    record_render_recipe_usage(platform, TENANT_A, recipe.recipe_id, success=True, job_id="retry")
    current = platform.recipes.get(recipe.recipe_id)
    assert current is not None and (current.usage_count, current.success_count) == (1, 1)


def test_in_memory_recipe_concurrent_first_job_is_counted_once(platform: Platform) -> None:
    workers = [platform, Platform(root=platform.root, mock_blender=True)]
    for worker in workers:
        worker.recipes.upsert(Recipe(
            recipe_id="material:concurrent-memory", recipe_key="concurrent.memory",
            recipe_type="MATERIAL", tenant_id=TENANT_A,
        ))
    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(lambda worker: record_render_recipe_usage(
            worker, TENANT_A, "material:concurrent-memory", success=True, job_id="same-job"
        ), workers))
    for worker in workers:
        ensure_hydrated(worker)
        recipe = worker.recipes.get("material:concurrent-memory")
        assert recipe is not None and (recipe.usage_count, recipe.success_count) == (1, 1)
