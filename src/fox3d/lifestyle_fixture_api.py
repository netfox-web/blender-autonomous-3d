"""Tenant-scoped, offline lifestyle fixture requests."""
from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

from fastapi import APIRouter, Body, Header, HTTPException, Query

from fox3d.content_factory import canonical_lifestyle_briefs
from fox3d.generative_gateway import FixtureCandidateAdapter, GenerativeRenderGateway
from fox3d.ids import new_id
from fox3d.portfolio_api import _require_body, _require_tenant, _tenant
from fox3d.product_truth import derive_canonical_expected_identity, validate_product_truth_render_pack

_LINEAGE_KEYS = ("artworkHash", "placementHash", "finalUvHash", "cameraRecipeHash", "sceneRecipeHash")
_PRODUCT_TRUTH_KEYS = ("ok", "acceptanceFailures", "aovs", "productTruthAovPackReady", "workerEvidence")


class LifestyleStore:
    def __init__(self, root: Any, platform: Any) -> None:
        self.platform = platform
        self.path = root / "lifestyle_fixtures.sqlite3"
        with sqlite3.connect(self.path) as db:
            db.execute("CREATE TABLE IF NOT EXISTS packs (tenant TEXT, id TEXT, data TEXT NOT NULL, PRIMARY KEY (tenant,id))")
            db.execute("CREATE TABLE IF NOT EXISTS pack_authority (tenant TEXT, id TEXT, data TEXT NOT NULL, PRIMARY KEY (tenant,id))")
            db.execute("CREATE TABLE IF NOT EXISTS requests (tenant TEXT, id TEXT, idem TEXT, pack TEXT, brief TEXT, data TEXT NOT NULL, PRIMARY KEY (tenant,id), UNIQUE (tenant,idem))")

    def save_pack(self, pack: dict[str, Any]) -> None:
        factory = self.platform.artwork
        placement = factory.placements.get(pack.get("placementId"))
        authority = None
        if placement and placement.get("tenantId") == pack.get("tenantId"):
            surface = factory.surfaces.get(placement.get("surfaceId"))
            artwork = factory.artworks.get(placement.get("artworkId"))
            if surface and artwork and all(row.get("tenantId") == pack.get("tenantId") for row in (surface, artwork)):
                authority = {"placement": placement, "surface": surface, "artwork": artwork}
        with sqlite3.connect(self.path) as db:
            db.execute("INSERT INTO packs VALUES (?,?,?)", (pack['tenantId'], pack['renderPackId'], json.dumps(pack)))
            db.execute("DELETE FROM pack_authority WHERE tenant=? AND id=?", (pack['tenantId'], pack['renderPackId']))
            if authority:
                db.execute("INSERT INTO pack_authority VALUES (?,?,?)", (pack['tenantId'], pack['renderPackId'], json.dumps(authority)))


def _authoritative_expected(platform: Any, pack: dict[str, Any]) -> dict[str, Any]:
    """Re-derive identity from the platform when the pack names a placement."""
    stored = pack.get("expectedIdentity")
    stored_identity = stored if isinstance(stored, dict) else {}
    placement_id = pack.get("placementId")
    if not isinstance(placement_id, str) or not placement_id.strip():
        return stored_identity
    raw_views = pack.get("views")
    views = raw_views if isinstance(raw_views, dict) else {}
    view_recipes: dict[str, Any] = {}
    for name, row in views.items():
        if isinstance(row, dict) and isinstance(row.get("cameraRecipe"), dict):
            view_recipes[str(name)] = row["cameraRecipe"]
    camera_recipe = pack.get("cameraRecipe")
    camera = camera_recipe if isinstance(camera_recipe, dict) and camera_recipe else None
    scene_recipe = pack.get("sceneRecipe")
    scene = scene_recipe if isinstance(scene_recipe, dict) and scene_recipe else None
    engineering_hash = pack.get("engineeringHash")
    engineering = {"engineeringHash": engineering_hash} if isinstance(engineering_hash, str) else None
    authority_platform = platform
    if placement_id not in platform.artwork.placements:
        with sqlite3.connect(platform.lifestyle_store.path) as db:
            row = db.execute("SELECT data FROM pack_authority WHERE tenant=? AND id=?",
                             (pack.get("tenantId"), pack.get("renderPackId"))).fetchone()
        if row:
            try:
                records = json.loads(row[0])
                placement, surface, artwork = (records[k] for k in ("placement", "surface", "artwork"))
                tenant = pack.get("tenantId")
                if (all(isinstance(r, dict) and r.get("tenantId") == tenant for r in (placement, surface, artwork))
                        and placement.get("placementId") == placement_id
                        and placement.get("surfaceId") == surface.get("surfaceId")
                        and placement.get("artworkId") == artwork.get("artworkId")):
                    factory = SimpleNamespace(placements={placement_id: placement},
                        surfaces={surface["surfaceId"]: surface}, artworks={artwork["artworkId"]: artwork},
                        applied_identity=platform.artwork.applied_identity)
                    authority_platform = SimpleNamespace(artwork=factory)
            except (KeyError, TypeError, ValueError):
                pass
    try:
        derived = derive_canonical_expected_identity(
            authority_platform,
            tenant_id=str(pack.get("tenantId") or ""),
            placement={"placementId": placement_id},
            engineering=engineering,
            camera=camera,
            scene=scene,
            view_recipes=view_recipes or None,
            strict=True,
        )
    except Exception:
        return {"canonicalAuthorityValid": False, "canonicalFailure": "authoritative_revalidation_failed"}
    if not isinstance(derived, dict):
        return {"canonicalAuthorityValid": False, "canonicalFailure": "authoritative_revalidation_failed"}
    return derived


def _source_rejected(platform: Any, pack: Any, tenant: str, pack_id: str) -> bool:
    """Reject a source whose lineage or product-truth evidence is not authoritative."""
    if not isinstance(pack, dict):
        return True
    raw_expected = pack.get("expectedIdentity")
    if raw_expected is not None and not isinstance(raw_expected, dict):
        return True
    expected = raw_expected or {}
    if (
        pack.get("tenantId") != tenant
        or pack.get("renderPackId") != pack_id
        or not pack.get("engineeringHash")
        or expected.get("canonicalAuthorityValid") is False
        or expected.get("engineeringHash") != pack.get("engineeringHash")
        or any(key in expected and (not expected[key] or expected[key] != pack.get(key)) for key in _LINEAGE_KEYS)
        or any(key in pack and not pack.get(key) for key in _LINEAGE_KEYS)
    ):
        return True
    if not any(key in pack for key in _PRODUCT_TRUTH_KEYS):
        return False
    if pack.get("ok") is not True:
        return True
    recorded = pack.get("acceptanceFailures")
    if not isinstance(recorded, list) or recorded:
        return True
    try:
        failures = validate_product_truth_render_pack(
            pack,
            expected_identity=_authoritative_expected(platform, pack),
            plat=platform,
        )
    except Exception:
        return True
    return bool(failures)


def lifestyle_router(provider: Callable[[], Any]) -> APIRouter:
    router = APIRouter(prefix="/api/readiness/lifestyle-fixtures")

    @router.post("/requests")
    def create(payload: Any = Body(default=None), x_tenant_id: str | None = Header(default=None)) -> dict[str, Any]:
        body = _require_body(payload)
        tenant = _require_tenant(x_tenant_id, body)
        values = [body.get(k) for k in ("renderPackId", "briefId", "idempotencyKey")]
        if any(not isinstance(v, str) or not v.strip() or len(v) > 200 for v in values):
            raise HTTPException(422, "請求欄位無效")
        pack_id, brief_id, key = (str(v).strip() for v in values)
        if brief_id not in canonical_lifestyle_briefs({}):
            raise HTTPException(422, "briefId 無效")
        plat = provider()
        store = plat.lifestyle_store
        with sqlite3.connect(store.path, timeout=30) as db:
            db.execute("BEGIN IMMEDIATE")
            prev = db.execute("SELECT pack,brief,data FROM requests WHERE tenant=? AND idem=?", (tenant, key)).fetchone()
            if prev:
                if prev[:2] != (pack_id, brief_id):
                    raise HTTPException(409, "idempotencyKey 已使用")
                return json.loads(prev[2])  # type: ignore[no-any-return]
            row = db.execute("SELECT data FROM packs WHERE tenant=? AND id=?", (tenant, pack_id)).fetchone()
            if not row:
                raise HTTPException(404, "找不到來源")
            pack = json.loads(row[0])
            if _source_rejected(plat, pack, tenant, pack_id):
                raise HTTPException(409, "來源證據或 lineage 不完整")
            request_id = new_id()
            gateway = GenerativeRenderGateway(plat, fixture_adapter=FixtureCandidateAdapter())
            result = gateway.generate_lifestyle_candidate(tenant_id=tenant, request_id=request_id, mode="IMAGE",
                brief=canonical_lifestyle_briefs(pack)[brief_id], pack=pack)
            artifacts = result.get("outputArtifacts") or []
            out = {"requestId": request_id, "renderPackId": pack_id, "briefId": brief_id,
                   "status": result.get("status", "BLOCKED"), "qaStatus": (result.get("qa") or {}).get("decision", "REJECT_MISSING_EVIDENCE"),
                   "candidateHash": artifacts[0].get("sha256") if artifacts else None,
                   "truthLabel": "FIXTURE/MOCK" if result.get("status") == "FIXTURE" else "BLOCKED",
                   "liveProviderReady": False, "liveH3MaxProviderReady": False, "commercialAssetProductionReady": False}
            db.execute("INSERT INTO requests VALUES (?,?,?,?,?,?)", (tenant, request_id, key, pack_id, brief_id, json.dumps(out)))
            return out

    @router.get("/requests")
    def list_requests(x_tenant_id: str | None = Header(default=None), limit: int = Query(20, ge=1, le=100), offset: int = Query(0, ge=0)) -> dict[str, Any]:
        tenant = _tenant(x_tenant_id)
        with sqlite3.connect(provider().lifestyle_store.path) as db:
            rows = db.execute("SELECT data FROM requests WHERE tenant=? ORDER BY rowid DESC LIMIT ? OFFSET ?", (tenant, limit, offset)).fetchall()
        return {"items": [json.loads(row[0]) for row in rows], "limit": limit, "offset": offset}

    @router.get("/requests/{request_id}")
    def get_request(request_id: str, x_tenant_id: str | None = Header(default=None)) -> dict[str, Any]:
        with sqlite3.connect(provider().lifestyle_store.path) as db:
            row = db.execute("SELECT data FROM requests WHERE tenant=? AND id=?", (_tenant(x_tenant_id), request_id)).fetchone()
        if not row:
            raise HTTPException(404, "找不到請求")
        return json.loads(row[0])  # type: ignore[no-any-return]

    return router
