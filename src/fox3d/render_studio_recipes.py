"""Tenant-scoped studio recipe persistence + /api/pages/render studio endpoints."""

from __future__ import annotations

import json
import sqlite3
import threading
from collections.abc import Callable
from contextlib import closing
from dataclasses import asdict
from typing import Any

from fastapi import APIRouter, Body, Header, HTTPException, Query

from fox3d.ids import stable_hash
from fox3d.infra import RECIPE_LIFECYCLE, Recipe, RecipeRegistry
from fox3d.portfolio_api import _require_body, _require_tenant, _tenant
from fox3d.rd import HeuristicVisionProvider, VisionJudge
from fox3d.recipes import BlenderRecipeResearchAgent, RecipeIntelligence, _RESEARCH_PROMOTE_TARGETS
from fox3d.scene import STUDIO_PRESETS
from fox3d.storelock import FileLock
from fox3d.studio import CAMERA_RECIPES, LIGHTING_RECIPES, MATERIAL_BSDF

_MAX_FIELD_LEN = 200
_MAX_IMAGES = 8
_MAX_IMAGE_LEN = 512
_MAX_METADATA_KEYS = 32
_STUDIO_PRESET_SET = frozenset(STUDIO_PRESETS) | {"LUXURY_STUDIO"}
_CAMERA_SET = frozenset(CAMERA_RECIPES)
_LIGHTING_SET = frozenset(LIGHTING_RECIPES)
_PROMOTE_TARGETS = frozenset(_RESEARCH_PROMOTE_TARGETS)

_DB_LOCKS: dict[str, threading.Lock] = {}
_DB_GUARD = threading.Lock()
_OFFLINE_JUDGE = VisionJudge(HeuristicVisionProvider())


def _db_path(plat: Any) -> Any:
    from pathlib import Path

    folder = Path(plat.root) / "render_core"
    folder.mkdir(parents=True, exist_ok=True)
    return folder / "studio_recipes.sqlite3"


def _db_lock(db_path: Any) -> threading.Lock:
    key = str(db_path.resolve())
    with _DB_GUARD:
        lock = _DB_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _DB_LOCKS[key] = lock
        return lock


def _ensure_schema(db: sqlite3.Connection) -> None:
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS tenant_recipes (
            tenant TEXT NOT NULL,
            recipe_id TEXT NOT NULL,
            data TEXT NOT NULL,
            PRIMARY KEY (tenant, recipe_id)
        )
        """
    )
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS studio_idempotency (
            tenant TEXT NOT NULL,
            scope TEXT NOT NULL,
            idem TEXT NOT NULL,
            fingerprint TEXT NOT NULL,
            payload TEXT NOT NULL,
            PRIMARY KEY (tenant, scope, idem)
        )
        """
    )
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS recipe_usage_idempotency (
            tenant TEXT NOT NULL,
            recipe_id TEXT NOT NULL,
            idem TEXT NOT NULL,
            success INTEGER NOT NULL,
            applied_at TEXT NOT NULL,
            PRIMARY KEY (tenant, recipe_id, idem)
        )
        """
    )


def _recipe_from_dict(data: dict[str, Any]) -> Recipe:
    return Recipe(
        recipe_id=str(data["recipe_id"]),
        recipe_key=str(data["recipe_key"]),
        recipe_type=str(data["recipe_type"]),
        version=int(data.get("version") or 1),
        status=str(data.get("status") or "EXPERIMENTAL"),
        tenant_id=str(data.get("tenant_id") or "system"),
        configuration=dict(data.get("configuration") or {}),
        score=float(data.get("score") or 0.0),
        usage_count=int(data.get("usage_count") or 0),
        success_count=int(data.get("success_count") or 0),
        tags=list(data.get("tags") or []),
        compatible_capabilities=list(data.get("compatible_capabilities") or []),
        name=str(data.get("name") or ""),
    )


def _recipe_to_json(recipe: Recipe) -> str:
    return json.dumps(asdict(recipe), ensure_ascii=False)


def _merge_usage_counters(registry: RecipeRegistry, recipe: Recipe) -> Recipe:
    """Keep in-memory render/API usage tallies when SQLite refresh loads older rows."""
    existing = registry.get(recipe.recipe_id)
    if not existing:
        return recipe
    if existing.usage_count > recipe.usage_count:
        recipe.usage_count = existing.usage_count
    if existing.success_count > recipe.success_count:
        recipe.success_count = existing.success_count
    return recipe


def _safe_upsert_registry(registry: RecipeRegistry, recipe: Recipe) -> None:
    if recipe.tenant_id == "system":
        return
    existing = registry.get(recipe.recipe_id)
    if existing and existing.tenant_id == "system" and existing.status == "PRODUCTION":
        return
    recipe = _merge_usage_counters(registry, recipe)
    try:
        version = recipe.version
        registry.upsert(recipe)
        recipe.version = version
    except ValueError:
        return


def _persist_recipe(db: sqlite3.Connection, recipe: Recipe) -> None:
    if recipe.tenant_id == "system":
        return
    db.execute(
        """
        INSERT INTO tenant_recipes (tenant, recipe_id, data) VALUES (?, ?, ?)
        ON CONFLICT(tenant, recipe_id) DO UPDATE SET data = excluded.data
        """,
        (recipe.tenant_id, recipe.recipe_id, _recipe_to_json(recipe)),
    )


def _refresh_registry(db: sqlite3.Connection, plat: Any) -> None:
    for row in db.execute("SELECT data FROM tenant_recipes"):
        try:
            parsed = json.loads(str(row[0]))
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, dict):
            _safe_upsert_registry(plat.recipes, _recipe_from_dict(parsed))


def ensure_hydrated(plat: Any) -> None:
    db_path = _db_path(plat)
    with _db_lock(db_path), FileLock(db_path.with_suffix(".lock")):
        with closing(sqlite3.connect(db_path, timeout=30)) as db:
            _ensure_schema(db)
            db.commit()
            _refresh_registry(db, plat)


def record_render_recipe_usage(
    plat: Any, tenant_id: str, recipe_id: str, *, success: bool, job_id: str
) -> None:
    """Apply a job's usage once to the latest tenant-owned persisted recipe."""
    db_path = _db_path(plat)
    with _db_lock(db_path), FileLock(db_path.with_suffix(".lock")):
        with closing(sqlite3.connect(db_path, timeout=30)) as db:
            _ensure_schema(db)
            db.execute("""
                CREATE TABLE IF NOT EXISTS render_recipe_usage (
                    tenant TEXT NOT NULL, recipe_id TEXT NOT NULL, job_id TEXT NOT NULL,
                    PRIMARY KEY (tenant, recipe_id, job_id)
                )
            """)
            db.commit()
            with db:
                db.execute("BEGIN IMMEDIATE")
                row = db.execute(
                    "SELECT data FROM tenant_recipes WHERE tenant = ? AND recipe_id = ?",
                    (tenant_id, recipe_id),
                ).fetchone()
                if row is None:
                    registry_recipe = plat.recipes.get(recipe_id)
                    if not registry_recipe or registry_recipe.tenant_id not in {"system", tenant_id}:
                        return
                    if registry_recipe.tenant_id == "system":
                        inserted = db.execute(
                            "INSERT OR IGNORE INTO render_recipe_usage VALUES (?, ?, ?)",
                            (tenant_id, recipe_id, job_id),
                        )
                        if inserted.rowcount:
                            plat.recipes.record_usage(recipe_id, success=success)
                        return
                    # Snapshot the tenant recipe so the job marker and counters commit together.
                    recipe = _recipe_from_dict(asdict(registry_recipe))
                else:
                    recipe = _recipe_from_dict(json.loads(row[0]))
                    if recipe.tenant_id != tenant_id or recipe.recipe_id != recipe_id:
                        return
                inserted = db.execute(
                    "INSERT OR IGNORE INTO render_recipe_usage VALUES (?, ?, ?)",
                    (tenant_id, recipe_id, job_id),
                )
                if inserted.rowcount:
                    recipe.usage_count += 1
                    recipe.success_count += int(success)
                    _persist_recipe(db, recipe)
            existing = plat.recipes.get(recipe_id)
            if existing and existing.tenant_id == tenant_id:
                existing.usage_count = max(existing.usage_count, recipe.usage_count)
                existing.success_count = max(existing.success_count, recipe.success_count)
            _safe_upsert_registry(plat.recipes, recipe)


def _require_nonempty_str(body: dict[str, Any], field: str) -> str:
    raw = body.get(field)
    if not isinstance(raw, str):
        raise HTTPException(422, f"{field} 必填")
    trimmed = raw.strip()
    if not trimmed or len(trimmed) > _MAX_FIELD_LEN:
        raise HTTPException(422, f"{field} 無效")
    return trimmed


def _parse_images(raw: Any) -> list[str]:
    if raw is None:
        return []
    if not isinstance(raw, list) or len(raw) > _MAX_IMAGES:
        raise HTTPException(422, "images 格式無效")
    out: list[str] = []
    for item in raw:
        if not isinstance(item, str) or not item.strip() or len(item) > _MAX_IMAGE_LEN:
            raise HTTPException(422, "images 格式無效")
        out.append(item.strip())
    return out


def _parse_metadata(raw: Any) -> dict[str, Any]:
    if raw is None:
        return {}
    if not isinstance(raw, dict) or len(raw) > _MAX_METADATA_KEYS:
        raise HTTPException(422, "metadata 格式無效")
    clean: dict[str, Any] = {}
    for key, value in raw.items():
        if not isinstance(key, str) or not key.strip() or len(key) > 80:
            raise HTTPException(422, "metadata 格式無效")
        if isinstance(value, (str, int, float, bool)) or value is None:
            clean[key.strip()] = value
        else:
            raise HTTPException(422, "metadata 格式無效")
    return clean


def _parse_gpu_idle(raw: Any) -> bool:
    if raw is None:
        return True
    if isinstance(raw, bool):
        return raw
    raise HTTPException(422, "gpuIdle 須為布林值")


def _parse_success(raw: Any) -> bool:
    if isinstance(raw, bool):
        return raw
    raise HTTPException(422, "success 須為布林值")


def _parse_optional_preset(body: dict[str, Any], field: str, default: str) -> str:
    raw = body.get(field)
    if raw is None:
        return default
    if not isinstance(raw, str):
        raise HTTPException(422, f"{field} 無效")
    value = raw.strip()
    if not value or len(value) > _MAX_FIELD_LEN:
        raise HTTPException(422, f"{field} 無效")
    return value


def _validate_studio_compile(studio: str, camera: str, lighting: str) -> None:
    if studio not in _STUDIO_PRESET_SET:
        raise HTTPException(422, "studio preset 無效")
    if camera not in _CAMERA_SET:
        raise HTTPException(422, "camera preset 無效")
    if lighting not in _LIGHTING_SET:
        raise HTTPException(422, "lighting preset 無效")


def _load_twin(plat: Any, tenant: str, twin_id: str) -> Any:
    try:
        return plat.twins.get(twin_id, tenant_id=tenant)
    except (KeyError, PermissionError):
        raise HTTPException(404, "找不到數位分身") from None


def _require_tenant_recipe(plat: Any, tenant: str, recipe_id: str) -> Recipe:
    recipe = plat.recipes.get(recipe_id.strip())
    if not recipe:
        raise HTTPException(404, "找不到 Recipe")
    rid = recipe_id.strip()
    if not rid or len(rid) > _MAX_FIELD_LEN:
        raise HTTPException(404, "找不到 Recipe")
    if recipe.tenant_id == "system":
        raise HTTPException(403, "無法變更 system Recipe")
    if recipe.tenant_id != tenant:
        raise HTTPException(404, "找不到 Recipe")
    return recipe


def _intel_row(recipe: Recipe) -> dict[str, Any]:
    return {
        "recipeId": recipe.recipe_id,
        "type": recipe.recipe_type,
        "version": recipe.version,
        "status": recipe.status,
        "score": recipe.score,
        "usageCount": recipe.usage_count,
        "successRate": recipe.success_rate,
        "tags": recipe.tags,
        "compatibleCapabilities": recipe.compatible_capabilities,
        "tenantId": recipe.tenant_id,
        "name": recipe.name,
    }


def _with_db(plat: Any):
    db_path = _db_path(plat)
    return _db_lock(db_path), FileLock(db_path.with_suffix(".lock")), db_path


def attach_studio_recipe_routes(router: APIRouter, provider: Callable[[], Any]) -> None:
    @router.get("/api/pages/render/studio-presets")
    def studio_presets() -> dict[str, Any]:
        return {
            "scenes": list(STUDIO_PRESETS),
            "cameras": list(CAMERA_RECIPES),
            "lighting": list(LIGHTING_RECIPES),
            "materials": {name: dict(params) for name, params in MATERIAL_BSDF.items()},
        }

    @router.post("/api/pages/render/studio-compile")
    def studio_compile(
        payload: Any = Body(default=None),
        x_tenant_id: str | None = Header(default=None),
    ) -> dict[str, Any]:
        body = _require_body(payload)
        tenant = _require_tenant(x_tenant_id, body)
        twin_id = _require_nonempty_str(body, "twinId")
        studio = _parse_optional_preset(body, "studio", "WHITE_STUDIO")
        camera = _parse_optional_preset(body, "camera", "HERO_SHOT")
        lighting = _parse_optional_preset(body, "lighting", "SOFTBOX")
        _validate_studio_compile(studio, camera, lighting)
        plat = provider()
        ensure_hydrated(plat)
        twin = _load_twin(plat, tenant, twin_id)
        built = plat.studio.build(
            twin=twin.model_dump(mode="json"),
            studio=studio,
            camera=camera,
            lighting=lighting,
        )
        return {"sceneGraph": built["sceneGraph"], "dsl": built["dsl"]}

    @router.post("/api/pages/render/material-suggestions")
    def material_suggestions(
        payload: Any = Body(default=None),
        x_tenant_id: str | None = Header(default=None),
    ) -> dict[str, Any]:
        body = _require_body(payload)
        tenant = _require_tenant(x_tenant_id, body)
        twin_id = _require_nonempty_str(body, "twinId")
        idem_key = _require_nonempty_str(body, "idempotencyKey")
        images = _parse_images(body.get("images"))
        metadata = _parse_metadata(body.get("metadata"))

        fingerprint = stable_hash({"twinId": twin_id, "images": images, "metadata": metadata})
        plat = provider()
        ensure_hydrated(plat)
        _load_twin(plat, tenant, twin_id)

        lock, file_lock, path = _with_db(plat)
        scope = "material"
        with lock, file_lock:
            with closing(sqlite3.connect(path, timeout=30)) as db:
                _ensure_schema(db)
                db.commit()
                with db:
                    db.execute("BEGIN IMMEDIATE")
                    _refresh_registry(db, plat)
                    prev = db.execute(
                        "SELECT fingerprint, payload FROM studio_idempotency WHERE tenant = ? AND scope = ? AND idem = ?",
                        (tenant, scope, idem_key),
                    ).fetchone()
                    if prev is not None:
                        if str(prev[0]) != fingerprint:
                            raise HTTPException(409, "idempotencyKey 已使用")
                        return json.loads(str(prev[1]))

                    result = plat.materials.suggest(
                        tenant_id=tenant,
                        images=images,
                        metadata=metadata,
                        twin_id=twin_id,
                    )
                    recipe = plat.recipes.get(str(result["recipeId"]))
                    if recipe:
                        _persist_recipe(db, recipe)
                    payload_json = json.dumps(result, ensure_ascii=False)
                    db.execute(
                        """
                        INSERT INTO studio_idempotency (tenant, scope, idem, fingerprint, payload)
                        VALUES (?, ?, ?, ?, ?)
                        """,
                        (tenant, scope, idem_key, fingerprint, payload_json),
                    )
                    return result

    @router.get("/api/pages/render/recipe-intelligence")
    def recipe_intelligence(
        x_tenant_id: str | None = Header(default=None),
        status: str | None = Query(default=None),
        recipe_type: str | None = Query(default=None, alias="type"),
        limit: int = Query(50, ge=1, le=100),
        offset: int = Query(0, ge=0),
    ) -> dict[str, Any]:
        tenant = _tenant(x_tenant_id)
        if status is not None:
            status = status.strip()
            if not status or status not in RECIPE_LIFECYCLE:
                raise HTTPException(422, "status 無效")
        if recipe_type is not None:
            recipe_type = recipe_type.strip()
            if not recipe_type or len(recipe_type) > 80:
                raise HTTPException(422, "type 無效")
        plat = provider()
        lock, file_lock, path = _with_db(plat)
        with lock, file_lock:
            with closing(sqlite3.connect(path, timeout=30)) as db:
                _ensure_schema(db)
                db.commit()
                _refresh_registry(db, plat)
                rows = [_intel_row(recipe) for recipe in plat.recipes.find(tenant_id=tenant)]
                rows.sort(key=lambda row: row["recipeId"])
        if status:
            rows = [r for r in rows if r.get("status") == status]
        if recipe_type:
            rows = [r for r in rows if r.get("type") == recipe_type]
        total = len(rows)
        page = rows[offset : offset + limit]
        return {"items": page, "total": total, "limit": limit, "offset": offset}

    @router.post("/api/pages/render/recipe-research/idle")
    def recipe_research_idle(
        payload: Any = Body(default=None),
        x_tenant_id: str | None = Header(default=None),
    ) -> dict[str, Any]:
        body = _require_body(payload)
        tenant = _require_tenant(x_tenant_id, body)
        idem_key = _require_nonempty_str(body, "idempotencyKey")
        gpu_idle = _parse_gpu_idle(body.get("gpuIdle"))

        if not gpu_idle:
            return {
                "status": "BLOCKED",
                "truthLabel": "BLOCKED",
                "blockedReason": "GPU_NOT_IDLE",
                "created": [],
                "createdCount": 0,
            }

        fingerprint = stable_hash({"gpuIdle": True})
        plat = provider()
        ensure_hydrated(plat)
        lock, file_lock, path = _with_db(plat)
        scope = "research_idle"
        with lock, file_lock:
            with closing(sqlite3.connect(path, timeout=30)) as db:
                _ensure_schema(db)
                db.commit()
                with db:
                    db.execute("BEGIN IMMEDIATE")
                    _refresh_registry(db, plat)
                    prev = db.execute(
                        "SELECT fingerprint, payload FROM studio_idempotency WHERE tenant = ? AND scope = ? AND idem = ?",
                        (tenant, scope, idem_key),
                    ).fetchone()
                    if prev is not None:
                        if str(prev[0]) != fingerprint:
                            raise HTTPException(409, "idempotencyKey 已使用")
                        return json.loads(str(prev[1]))

                    agent = BlenderRecipeResearchAgent(plat.recipes, judge=_OFFLINE_JUDGE)
                    created = agent.research_idle(tenant_id=tenant, gpu_idle=True)
                    items = [_intel_row(r) for r in created]
                    for recipe in created:
                        _persist_recipe(db, recipe)
                    result = {
                        "status": "OK",
                        "truthLabel": "MOCK",
                        "created": items,
                        "createdCount": len(items),
                    }
                    db.execute(
                        """
                        INSERT INTO studio_idempotency (tenant, scope, idem, fingerprint, payload)
                        VALUES (?, ?, ?, ?, ?)
                        """,
                        (tenant, scope, idem_key, fingerprint, json.dumps(result, ensure_ascii=False)),
                    )
                    return result

    @router.post("/api/pages/render/recipe-research/{recipe_id}/promote")
    def recipe_research_promote(
        recipe_id: str,
        payload: Any = Body(default=None),
        x_tenant_id: str | None = Header(default=None),
    ) -> dict[str, Any]:
        body = _require_body(payload)
        tenant = _require_tenant(x_tenant_id, body)
        to_status = _require_nonempty_str(body, "to")
        if to_status not in _PROMOTE_TARGETS:
            raise HTTPException(422, "晉升目標無效")
        plat = provider()
        lock, file_lock, path = _with_db(plat)
        with lock, file_lock:
            with closing(sqlite3.connect(path, timeout=30)) as db:
                _ensure_schema(db)
                db.commit()
                with db:
                    db.execute("BEGIN IMMEDIATE")
                    _refresh_registry(db, plat)
                    recipe = _require_tenant_recipe(plat, tenant, recipe_id)
                    if recipe.status == "PRODUCTION":
                        raise HTTPException(403, "無法變更 PRODUCTION Recipe")
                    agent = BlenderRecipeResearchAgent(plat.recipes, judge=_OFFLINE_JUDGE)
                    try:
                        promoted = agent.promote_candidate(recipe.recipe_id, to=to_status)
                    except KeyError:
                        raise HTTPException(404, "找不到 Recipe") from None
                    except ValueError as exc:
                        msg = str(exc)
                        if "PRODUCTION" in msg:
                            raise HTTPException(403, "無法晉升至 PRODUCTION") from None
                        if "forward-only" in msg or "CANDIDATE or APPROVED" in msg:
                            raise HTTPException(422, "晉升路徑無效") from None
                        raise HTTPException(422, "晉升失敗") from None
                    _persist_recipe(db, promoted)
        return _intel_row(promoted)

    @router.post("/api/pages/render/recipe-intelligence/{recipe_id}/usage")
    def recipe_usage(
        recipe_id: str,
        payload: Any = Body(default=None),
        x_tenant_id: str | None = Header(default=None),
    ) -> dict[str, Any]:
        body = _require_body(payload)
        tenant = _require_tenant(x_tenant_id, body)
        idem_key = _require_nonempty_str(body, "idempotencyKey")
        success = _parse_success(body.get("success"))

        plat = provider()
        lock, file_lock, path = _with_db(plat)
        from fox3d.infra import utcnow

        with lock, file_lock:
            with closing(sqlite3.connect(path, timeout=30)) as db:
                _ensure_schema(db)
                db.commit()
                with db:
                    db.execute("BEGIN IMMEDIATE")
                    _refresh_registry(db, plat)
                    recipe = _require_tenant_recipe(plat, tenant, recipe_id)
                    prev = db.execute(
                        """
                        SELECT success FROM recipe_usage_idempotency
                        WHERE tenant = ? AND recipe_id = ? AND idem = ?
                        """,
                        (tenant, recipe.recipe_id, idem_key),
                    ).fetchone()
                    if prev is not None:
                        current = plat.recipes.get(recipe.recipe_id)
                        if not current:
                            raise HTTPException(404, "找不到 Recipe")
                        return {
                            "recipeId": current.recipe_id,
                            "usageCount": current.usage_count,
                            "successRate": current.success_rate,
                            "success": bool(prev[0]),
                            "idempotentReplay": True,
                        }

                    intel = RecipeIntelligence(plat.recipes)
                    intel.record(recipe.recipe_id, success=success)
                    current = plat.recipes.get(recipe.recipe_id)
                    if not current:
                        raise HTTPException(404, "找不到 Recipe")
                    _persist_recipe(db, current)
                    db.execute(
                        """
                        INSERT INTO recipe_usage_idempotency (tenant, recipe_id, idem, success, applied_at)
                        VALUES (?, ?, ?, ?, ?)
                        """,
                        (tenant, recipe.recipe_id, idem_key, int(success), str(utcnow())),
                    )
                    return {
                        "recipeId": current.recipe_id,
                        "usageCount": current.usage_count,
                        "successRate": current.success_rate,
                        "success": success,
                        "idempotentReplay": False,
                    }