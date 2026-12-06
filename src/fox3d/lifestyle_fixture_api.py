"""Tenant-scoped, offline lifestyle fixture requests."""
from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, Body, Header, HTTPException, Query

from fox3d.content_factory import canonical_lifestyle_briefs
from fox3d.generative_gateway import FixtureCandidateAdapter, GenerativeRenderGateway
from fox3d.ids import new_id
from fox3d.portfolio_api import _require_body, _require_tenant, _tenant


class LifestyleStore:
    def __init__(self, root: Any) -> None:
        self.path = root / "lifestyle_fixtures.sqlite3"
        with sqlite3.connect(self.path) as db:
            db.execute("CREATE TABLE IF NOT EXISTS packs (tenant TEXT, id TEXT, data TEXT NOT NULL, PRIMARY KEY (tenant,id))")
            db.execute("CREATE TABLE IF NOT EXISTS requests (tenant TEXT, id TEXT, idem TEXT, pack TEXT, brief TEXT, data TEXT NOT NULL, PRIMARY KEY (tenant,id), UNIQUE (tenant,idem))")

    def save_pack(self, pack: dict[str, Any]) -> None:
        with sqlite3.connect(self.path) as db:
            db.execute("INSERT INTO packs VALUES (?,?,?)", (pack['tenantId'], pack['renderPackId'], json.dumps(pack)))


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
        store = provider().lifestyle_store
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
            expected = pack.get("expectedIdentity") or {}
            if (pack.get("tenantId") != tenant or pack.get("renderPackId") != pack_id
                    or not pack.get("engineeringHash") or expected.get("canonicalAuthorityValid") is False
                    or expected.get("engineeringHash") != pack.get("engineeringHash")
                    or any(expected.get(k) is not None and expected[k] != pack.get(k)
                           for k in ("artworkHash", "placementHash", "finalUvHash", "cameraRecipeHash", "sceneRecipeHash"))):
                raise HTTPException(409, "來源 lineage 無效")
            request_id = new_id()
            gateway = GenerativeRenderGateway(provider(), fixture_adapter=FixtureCandidateAdapter())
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
