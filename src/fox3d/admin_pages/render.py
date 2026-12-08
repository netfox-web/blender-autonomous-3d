"""Admin page: 3D render jobs, digital twins, and media plans."""

from __future__ import annotations

import json
import sqlite3
import threading
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from fastapi import APIRouter, Body, Header, HTTPException, Query

from fox3d.admin_pages import page_response
from fox3d.ids import new_id, stable_hash
from fox3d.infra import safe_path_component, utcnow
from fox3d.portfolio_api import _require_body, _require_tenant, _tenant
from fox3d.storelock import FileLock

FEATURES = {"jobs": "/admin/render", "twins": "/admin/render#twins"}

MEDIA_PLAN_KINDS: tuple[str, ...] = ("SYNTHETIC_DATASET", "AR_STUB", "ASSEMBLY_PLAN")
_MEDIA_PLAN_KIND_SET = frozenset(MEDIA_PLAN_KINDS)
_MAX_FIELD_LEN = 200
_MAX_FRAMES = 32
_MAX_COMPONENTS = 64

_PLAN_LOCKS: dict[Path, threading.Lock] = {}
_PLAN_LOCKS_GUARD = threading.Lock()


def _plan_lock(db_path: Path) -> threading.Lock:
    key = db_path.resolve()
    with _PLAN_LOCKS_GUARD:
        lock = _PLAN_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _PLAN_LOCKS[key] = lock
        return lock


def _media_plans_db_path(plat: Any) -> Path:
    folder = Path(plat.root) / "render_core"
    folder.mkdir(parents=True, exist_ok=True)
    return folder / "media_plans.sqlite3"


def _ensure_media_plans_schema(db: sqlite3.Connection) -> None:
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS media_plans (
            tenant TEXT NOT NULL,
            id TEXT NOT NULL,
            idem TEXT NOT NULL,
            twin_id TEXT NOT NULL,
            kind TEXT NOT NULL,
            fingerprint TEXT NOT NULL,
            data TEXT NOT NULL,
            PRIMARY KEY (tenant, id),
            UNIQUE (tenant, idem)
        )
        """
    )


def _validate_kind(raw: Any) -> str:
    if not isinstance(raw, str) or raw not in _MEDIA_PLAN_KIND_SET:
        raise HTTPException(422, "kind 無效")
    return raw


def _require_nonempty_str(body: dict[str, Any], field: str) -> str:
    raw = body.get(field)
    if not isinstance(raw, str):
        raise HTTPException(422, f"{field} 必填")
    trimmed = raw.strip()
    if not trimmed or len(trimmed) > _MAX_FIELD_LEN:
        raise HTTPException(422, f"{field} 無效")
    return trimmed


def _parse_frames(raw: Any) -> int:
    if raw is None:
        return 8
    if isinstance(raw, bool) or not isinstance(raw, int) or not (1 <= raw <= _MAX_FRAMES):
        raise HTTPException(422, f"frames 須為 1 至 {_MAX_FRAMES} 的整數")
    return raw


def _parse_components(raw: Any) -> list[dict[str, str]] | None:
    if raw is None:
        return None
    if not isinstance(raw, list) or len(raw) > _MAX_COMPONENTS:
        raise HTTPException(422, "components 格式無效")
    parsed: list[dict[str, str]] = []
    for item in raw:
        if not isinstance(item, dict):
            raise HTTPException(422, "components 格式無效")
        part_name = item.get("partName")
        if not isinstance(part_name, str) or not part_name.strip() or len(part_name.strip()) > 120:
            raise HTTPException(422, "components 零件名稱無效")
        parsed.append({"partName": part_name.strip()})
    return parsed


def _resolve_assembly_components(
    plat: Any,
    tenant: str,
    twin: Any,
    override: list[dict[str, str]] | None,
) -> list[dict[str, str]]:
    if override:
        return override
    meta = twin.productMetadata if isinstance(twin.productMetadata, dict) else {}
    raw_components = meta.get("components")
    if isinstance(raw_components, list):
        extracted: list[dict[str, str]] = []
        for item in raw_components[:_MAX_COMPONENTS]:
            if isinstance(item, dict) and isinstance(item.get("partName"), str) and item["partName"].strip():
                extracted.append({"partName": item["partName"].strip()})
            elif isinstance(item, str) and item.strip():
                extracted.append({"partName": item.strip()})
        if extracted:
            return extracted
    product_id = meta.get("productId")
    if isinstance(product_id, str) and product_id in plat.parametrics:
        rec = plat.parametrics.get(product_id)
        spec = rec.get("spec") if isinstance(rec, dict) else None
        if isinstance(spec, dict) and spec.get("tenantId") == tenant:
            spec_components = spec.get("components")
            if isinstance(spec_components, list):
                from_spec = [
                    {"partName": str(item["partName"]).strip()}
                    for item in spec_components[:_MAX_COMPONENTS]
                    if isinstance(item, dict) and isinstance(item.get("partName"), str) and item["partName"].strip()
                ]
                if from_spec:
                    return from_spec
    sku = str(twin.sku or "product").strip() or "product"
    return [{"partName": sku}]


def _blocked_plan_record(
    *,
    plan_id: str,
    tenant: str,
    twin: Any,
    kind: str,
    idem_key: str,
    reason: str,
    mock_blender: bool,
) -> dict[str, Any]:
    return {
        "planId": plan_id,
        "tenantId": tenant,
        "twinId": twin.twinId,
        "sku": twin.sku,
        "kind": kind,
        "idempotencyKey": idem_key,
        "status": "BLOCKED",
        "truthLabel": "BLOCKED",
        "blockedReason": reason,
        "error": reason,
        "mockBlender": mock_blender,
        "realBlender": False,
        "videoGenerated": False,
        "createdAt": utcnow().isoformat(),
        "result": None,
    }


def _execute_media_plan(
    plat: Any,
    *,
    plan_id: str,
    tenant: str,
    twin: Any,
    kind: str,
    idem_key: str,
    frames: int,
    components: list[dict[str, str]] | None,
) -> dict[str, Any]:
    if not bool(getattr(plat, "mock_blender", False)):
        return _blocked_plan_record(
            plan_id=plan_id,
            tenant=tenant,
            twin=twin,
            kind=kind,
            idem_key=idem_key,
            reason="BLOCKED_MOCK_BLENDER_REQUIRED",
            mock_blender=False,
        )

    created_at = utcnow().isoformat()

    if kind == "SYNTHETIC_DATASET":
        raw = plat.synthetic_dataset(tenant_id=tenant, twin_id=twin.twinId, frames=frames)
        job = raw.get("job") if isinstance(raw.get("job"), dict) else {}
        err = str(raw.get("error") or job.get("error") or "")
        job_status = str(job.get("status") or "").lower()
        if (
            raw.get("status") == "blocked"
            or job_status not in {"succeeded", "completed"}
            or err.startswith("BLOCKED_")
        ):
            return _blocked_plan_record(
                plan_id=plan_id,
                tenant=tenant,
                twin=twin,
                kind=kind,
                idem_key=idem_key,
                reason=err or f"BLOCKED_JOB_{job_status.upper() or 'FAILED'}",
                mock_blender=True,
            )
        manifest = raw.get("manifest") if isinstance(raw.get("manifest"), dict) else {}
        return {
            "planId": plan_id,
            "tenantId": tenant,
            "twinId": twin.twinId,
            "sku": twin.sku,
            "kind": kind,
            "idempotencyKey": idem_key,
            "status": "MOCK",
            "truthLabel": "MOCK",
            "mockBlender": True,
            "realBlender": False,
            "videoGenerated": False,
            "createdAt": created_at,
            "result": {
                "jobId": job.get("jobId") or manifest.get("jobId"),
                "jobStatus": job.get("status"),
                "discoverySource": job.get("discoverySource") or "MOCK",
                "frames": frames,
                "manifest": manifest,
                "manifestAssetId": manifest.get("manifestAssetId"),
                "truthLabel": "MOCK",
            },
        }

    if kind == "AR_STUB":
        work_root = Path(plat.root) / "work"
        work_root.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=work_root) as temp_dir:
            exported = plat.ar.export(twin.model_dump(mode="json"), Path(temp_dir))
            glb_path = Path(str(exported["glb"]))
            glb_bytes = glb_path.read_bytes()
            stored = plat.dam.put(
                tenant_id=tenant,
                kind="ar_stub",
                name=f"{safe_path_component(twin.sku or 'product')}.glb",
                data=glb_bytes,
                metadata={
                    "twinId": twin.twinId,
                    "planId": plan_id,
                    "truthLabel": "STUB",
                    "usdzReserved": True,
                },
            )
            lods = [
                {
                    "level": lod.get("level"),
                    "scale": lod.get("scale"),
                    "file": Path(str(lod.get("path") or "")).name,
                    "textureCompression": lod.get("textureCompression"),
                    "meshOptimization": bool(lod.get("meshOptimization", False)),
                }
                for lod in (exported.get("lod") or [])
                if isinstance(lod, dict)
            ]
        return {
            "planId": plan_id,
            "tenantId": tenant,
            "twinId": twin.twinId,
            "sku": twin.sku,
            "kind": kind,
            "idempotencyKey": idem_key,
            "status": "STUB",
            "truthLabel": "STUB",
            "usdzReserved": True,
            "mockBlender": True,
            "realBlender": False,
            "videoGenerated": False,
            "createdAt": created_at,
            "result": {
                "truthLabel": "STUB",
                "usdzReserved": bool(exported.get("usdzReserved", True)),
                "webFriendly": bool(exported.get("webFriendly", False)),
                "glbAssetId": stored.asset_id,
                "glbFile": glb_path.name,
                "gltfFile": Path(str(exported.get("gltf") or glb_path.with_suffix(".gltf"))).name,
                "lod": lods,
                "planned": exported.get("planned") or {},
            },
        }

    if kind == "ASSEMBLY_PLAN":
        resolved_components = _resolve_assembly_components(plat, tenant, twin, components)
        plan = plat.assembly.from_component_graph({"components": resolved_components})
        return {
            "planId": plan_id,
            "tenantId": tenant,
            "twinId": twin.twinId,
            "sku": twin.sku,
            "kind": kind,
            "idempotencyKey": idem_key,
            "status": "PLAN",
            "truthLabel": "PLAN",
            "mockBlender": True,
            "realBlender": False,
            "videoGenerated": False,
            "createdAt": created_at,
            "result": {
                "explode": plan.get("explode") or [],
                "assembly": plan.get("assembly") or [],
                "disassembly": plan.get("disassembly") or [],
                "uses": plan.get("uses") or [],
                "truthLabel": "PLAN",
            },
        }

    raise HTTPException(422, "kind 無效")


def _load_json_dict(raw: str) -> dict[str, Any]:
    parsed = json.loads(raw)
    if not isinstance(parsed, dict):
        raise HTTPException(500, "媒體計畫紀錄損毀")
    return parsed


def router(provider: Callable[[], Any]) -> APIRouter:
    router = APIRouter()

    @router.get("/admin/render")
    def render_admin_page() -> Any:
        return page_response("render")

    @router.get("/api/pages/render/twins")
    def list_twins(x_tenant_id: str | None = Header(default=None)) -> dict[str, Any]:
        tid = (x_tenant_id or "").strip()
        if not tid:
            raise HTTPException(400, "X-Tenant-Id required")
        plat = provider()
        items = [t.model_dump(mode="json") for t in plat.twins.list(tenant_id=tid)]
        return {"items": items}

    @router.post("/api/pages/render/media-plans")
    def create_media_plan(
        payload: Any = Body(default=None),
        x_tenant_id: str | None = Header(default=None),
    ) -> dict[str, Any]:
        body = _require_body(payload)
        tenant = _require_tenant(x_tenant_id, body)
        twin_id = _require_nonempty_str(body, "twinId")
        kind = _validate_kind(body.get("kind"))
        idem_key = _require_nonempty_str(body, "idempotencyKey")
        frames = _parse_frames(body.get("frames"))
        components = _parse_components(body.get("components"))

        fingerprint = stable_hash(
            {
                "twinId": twin_id,
                "kind": kind,
                "frames": frames if kind == "SYNTHETIC_DATASET" else None,
                "components": components if kind == "ASSEMBLY_PLAN" else None,
            }
        )

        plat = provider()
        db_path = _media_plans_db_path(plat)
        with _plan_lock(db_path), FileLock(db_path.with_suffix(".lock")):
            with closing(sqlite3.connect(db_path, timeout=30)) as db:
                _ensure_media_plans_schema(db)
                db.commit()
                with db:
                    db.execute("BEGIN IMMEDIATE")
                    prev = db.execute(
                        "SELECT twin_id, kind, fingerprint, data FROM media_plans WHERE tenant = ? AND idem = ?",
                        (tenant, idem_key),
                    ).fetchone()
                    if prev is not None:
                        if (prev[0], prev[1], prev[2]) != (twin_id, kind, fingerprint):
                            raise HTTPException(409, "idempotencyKey 已使用")
                        return _load_json_dict(str(prev[3]))

                    try:
                        twin = plat.twins.get(twin_id, tenant_id=tenant)
                    except (KeyError, PermissionError):
                        raise HTTPException(404, "找不到數位分身") from None

                    plan_id = new_id()
                    record = _execute_media_plan(
                        plat,
                        plan_id=plan_id,
                        tenant=tenant,
                        twin=twin,
                        kind=kind,
                        idem_key=idem_key,
                        frames=frames,
                        components=components,
                    )
                    db.execute(
                        """
                        INSERT INTO media_plans (tenant, id, idem, twin_id, kind, fingerprint, data)
                        VALUES (?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            tenant,
                            plan_id,
                            idem_key,
                            twin.twinId,
                            kind,
                            fingerprint,
                            json.dumps(record, ensure_ascii=False),
                        ),
                    )
                    return record

    @router.get("/api/pages/render/media-plans")
    def list_media_plans(
        x_tenant_id: str | None = Header(default=None),
        twin_id: str | None = Query(default=None, alias="twinId"),
        limit: int = Query(50, ge=1, le=100),
        offset: int = Query(0, ge=0),
    ) -> dict[str, Any]:
        tenant = _tenant(x_tenant_id)
        filtered_twin: str | None = None
        if twin_id is not None:
            filtered_twin = twin_id.strip()
            if not filtered_twin or len(filtered_twin) > _MAX_FIELD_LEN:
                raise HTTPException(422, "twinId 無效")
        plat = provider()
        db_path = _media_plans_db_path(plat)
        with _plan_lock(db_path), FileLock(db_path.with_suffix(".lock")):
            with closing(sqlite3.connect(db_path, timeout=30)) as db:
                with db:
                    _ensure_media_plans_schema(db)
                if filtered_twin is not None:
                    total_row = db.execute(
                        "SELECT COUNT(*) FROM media_plans WHERE tenant = ? AND twin_id = ?",
                        (tenant, filtered_twin),
                    ).fetchone()
                    rows = db.execute(
                        """
                        SELECT data FROM media_plans
                        WHERE tenant = ? AND twin_id = ?
                        ORDER BY rowid DESC LIMIT ? OFFSET ?
                        """,
                        (tenant, filtered_twin, limit, offset),
                    ).fetchall()
                else:
                    total_row = db.execute(
                        "SELECT COUNT(*) FROM media_plans WHERE tenant = ?",
                        (tenant,),
                    ).fetchone()
                    rows = db.execute(
                        """
                        SELECT data FROM media_plans
                        WHERE tenant = ?
                        ORDER BY rowid DESC LIMIT ? OFFSET ?
                        """,
                        (tenant, limit, offset),
                    ).fetchall()
        total = int(total_row[0]) if total_row else 0
        items = [_load_json_dict(str(row[0])) for row in rows]
        return {"items": items, "total": total, "limit": limit, "offset": offset}

    @router.get("/api/pages/render/media-plans/{plan_id}")
    def get_media_plan(
        plan_id: str,
        x_tenant_id: str | None = Header(default=None),
    ) -> dict[str, Any]:
        tenant = _tenant(x_tenant_id)
        pid = plan_id.strip()
        if not pid or len(pid) > _MAX_FIELD_LEN:
            raise HTTPException(404, "找不到媒體計畫")
        plat = provider()
        db_path = _media_plans_db_path(plat)
        with _plan_lock(db_path), FileLock(db_path.with_suffix(".lock")):
            with closing(sqlite3.connect(db_path, timeout=30)) as db:
                with db:
                    _ensure_media_plans_schema(db)
                row = db.execute(
                    "SELECT data FROM media_plans WHERE tenant = ? AND id = ?",
                    (tenant, pid),
                ).fetchone()
        if row is None:
            raise HTTPException(404, "找不到媒體計畫")
        return _load_json_dict(str(row[0]))

    from fox3d.render_studio_recipes import attach_studio_recipe_routes

    attach_studio_recipe_routes(router, provider)

    return router
