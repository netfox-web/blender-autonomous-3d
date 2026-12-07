"""Tenant-scoped commerce content packs from an offline Product Truth fixture.

The request path calls ``run_phase_841_scenario`` only while Blender is mocked,
then ``build_commerce_asset_pack`` and ``qa_commerce_pack``. It does not read the
acceptance-JSON branch of ``run_product_content_scenario``. A real Blender
platform is stored as BLOCKED and never reaches ``execute_job``.
"""
from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Body, Header, HTTPException, Query

from fox3d.content_factory import REQUIRED_COMMERCE_VIEW_ROLES, build_commerce_asset_pack, qa_commerce_pack
from fox3d.ids import new_id
from fox3d.portfolio_api import _require_body, _tenant
from fox3d.product_truth import run_phase_841_scenario

_KEY_MAX = 200
_EVIDENCE_COMMIT = "uncommitted"
_MOCK_EDGE = 64
_MOCK_SAMPLES = 8
_PRODUCTION_FLAGS = ("commercialAssetProductionReady", "liveGenerativeCommerceReady", "globalProductionReady")


class CommerceContentStore:
    def __init__(self, root: Path) -> None:
        self.path = Path(root) / "commerce_content.sqlite3"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self.path) as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS requests ("
                "tenant TEXT NOT NULL, id TEXT NOT NULL, idem TEXT NOT NULL, data TEXT NOT NULL, "
                "PRIMARY KEY (tenant, id), UNIQUE (tenant, idem))"
            )


def _store(plat: Any) -> CommerceContentStore:
    current = getattr(plat, "commerce_content_store", None)
    if isinstance(current, CommerceContentStore) and current.path.parent == Path(plat.root):
        return current
    store = CommerceContentStore(Path(plat.root))
    plat.commerce_content_store = store
    return store


def _idempotency_key(body: dict[str, Any]) -> str:
    if set(body) != {"idempotencyKey"}:
        raise HTTPException(422, "請求欄位無效")
    raw = body.get("idempotencyKey")
    if not isinstance(raw, str) or raw != raw.strip() or not raw or len(raw) > _KEY_MAX:
        raise HTTPException(422, "請求欄位無效")
    if any(ord(ch) < 32 for ch in raw):
        raise HTTPException(422, "請求欄位無效")
    return raw


def _load_row(raw: str) -> dict[str, Any]:
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise HTTPException(404, "找不到請求") from exc
    if not isinstance(data, dict):
        raise HTTPException(404, "找不到請求")
    return data


def _view_rows(pack: dict[str, Any], *, blocked: bool) -> list[dict[str, str]]:
    raw_views = pack.get("views")
    views = raw_views if isinstance(raw_views, dict) else {}
    rows: list[dict[str, str]] = []
    for role in REQUIRED_COMMERCE_VIEW_ROLES:
        view = views.get(role)
        if not isinstance(view, dict):
            continue
        if blocked:
            label = "BLOCKED"
        else:
            label = "MOCK" if view.get("truthLabel") == "MOCK" or view.get("usedMock") is True else "BLOCKED"
        rows.append({"viewRole": role, "truthLabel": label})
    return rows


def _public(request_id: str, *, status: str, qa_status: str, approved: bool, truth_label: str,
            views: list[dict[str, str]], content_pack_id: str | None, render_pack_id: str | None) -> dict[str, Any]:
    body: dict[str, Any] = {
        "requestId": request_id,
        "status": status,
        "qaStatus": qa_status,
        "approved": approved,
        "truthLabel": truth_label,
        "views": views,
        "contentPackId": content_pack_id,
        "renderPackId": render_pack_id,
    }
    for flag in _PRODUCTION_FLAGS:
        body[flag] = False
    return body


def _blocked(request_id: str, *, qa_status: str = "BLOCKED") -> dict[str, Any]:
    return _public(
        request_id,
        status="BLOCKED",
        qa_status=qa_status,
        approved=False,
        truth_label="BLOCKED",
        views=[],
        content_pack_id=None,
        render_pack_id=None,
    )


def _authority(pack: dict[str, Any], generation_id: str) -> dict[str, Any]:
    raw_aovs = pack.get("aovs")
    aovs = raw_aovs if isinstance(raw_aovs, dict) else {}
    raw_product = aovs.get("product_mask")
    raw_artwork = aovs.get("artwork_mask")
    product_mask = raw_product if isinstance(raw_product, dict) else {}
    artwork_mask = raw_artwork if isinstance(raw_artwork, dict) else {}
    used_mock = pack.get("usedMock") is True
    return {
        "acceptanceGenerationId": generation_id,
        "renderPackId": pack.get("renderPackId"),
        "evidenceCodeCommit": _EVIDENCE_COMMIT,
        "tenantId": pack.get("tenantId"),
        "productId": pack.get("productId"),
        "version": pack.get("version"),
        "engineeringHash": pack.get("engineeringHash"),
        "placementHash": pack.get("placementHash"),
        "finalUvHash": pack.get("finalUvHash"),
        "productMaskSha256": product_mask.get("sha256"),
        "artworkMaskSha256": artwork_mask.get("sha256"),
        "usedMock": used_mock,
        "workingTreeClean": True,
        "label": "FIXTURE/MOCK" if used_mock else "REAL_LOGIC",
    }


def _outcome(qa: Any, pack: dict[str, Any], upstream: dict[str, Any], request_id: str) -> dict[str, Any]:
    record = qa if isinstance(qa, dict) else {}
    decision = record.get("decision")
    decision_text = decision if isinstance(decision, str) and decision else "REJECT_COMMERCE_QA"
    approved = record.get("ok") is True and decision_text == "APPROVED_FOR_ASSET_REVIEW"
    if decision_text == "REJECT_COMMERCE_QA":
        approved = False
    blocked = not approved
    content_pack_id = pack.get("contentPackId") if isinstance(pack.get("contentPackId"), str) else None
    render_pack_id = upstream.get("renderPackId") if isinstance(upstream.get("renderPackId"), str) else None
    return _public(
        request_id,
        status="BLOCKED" if blocked else "FIXTURE",
        qa_status=decision_text,
        approved=approved,
        truth_label="BLOCKED" if blocked else "MOCK",
        views=_view_rows(pack, blocked=blocked),
        content_pack_id=content_pack_id,
        render_pack_id=render_pack_id,
    )


def _produce(plat: Any, request_id: str, tenant: str) -> dict[str, Any]:
    truth = run_phase_841_scenario(plat, tenant_id=tenant, evidence_code_commit=_EVIDENCE_COMMIT)
    if not isinstance(truth, dict):
        raise HTTPException(409, "內容包產生失敗")
    raw_pack = truth.get("pack")
    frozen = truth.get("frozenAuthorityContext")
    engineering = frozen.get("engineering") if isinstance(frozen, dict) else None
    if not isinstance(raw_pack, dict) or not isinstance(engineering, dict):
        raise HTTPException(409, "內容包產生失敗")
    upstream = dict(raw_pack)
    generation_id = new_id()
    authority = _authority(upstream, generation_id)
    upstream["sourceAcceptanceGenerationId"] = generation_id
    upstream["acceptanceGenerationId"] = generation_id
    upstream["sourceAcceptanceAuthority"] = authority
    pack = build_commerce_asset_pack(
        plat,
        product_truth_pack=upstream,
        engineering=engineering,
        width=_MOCK_EDGE,
        height=_MOCK_EDGE,
        samples=_MOCK_SAMPLES,
        evidence_code_commit=_EVIDENCE_COMMIT,
    )
    if not isinstance(pack, dict):
        raise HTTPException(409, "內容包產生失敗")
    qa = qa_commerce_pack(pack, engineering, upstream, plat, product_truth_authority=authority)
    return _outcome(qa, pack, upstream, request_id)


def commerce_content_router(provider: Callable[[], Any]) -> APIRouter:
    router = APIRouter(prefix="/api/readiness/commerce-packs")

    @router.post("/requests")
    def create(payload: Any = Body(default=None), x_tenant_id: str | None = Header(default=None)) -> dict[str, Any]:
        body = _require_body(payload)
        if not body and payload is None:
            raise HTTPException(422, "請求欄位無效")
        tenant = _tenant(x_tenant_id)
        key = _idempotency_key(body)
        plat = provider()
        store = _store(plat)
        with sqlite3.connect(store.path, timeout=120) as db:
            db.execute("BEGIN IMMEDIATE")
            prev = db.execute("SELECT data FROM requests WHERE tenant=? AND idem=?", (tenant, key)).fetchone()
            if prev:
                return _load_row(str(prev[0]))
            request_id = new_id()
            if getattr(plat, "mock_blender", False) is not True:
                out = _blocked(request_id)
            else:
                try:
                    out = _produce(plat, request_id, tenant)
                except HTTPException:
                    raise
                except Exception:
                    raise HTTPException(409, "內容包產生失敗") from None
            db.execute(
                "INSERT INTO requests (tenant, id, idem, data) VALUES (?,?,?,?)",
                (tenant, request_id, key, json.dumps(out, ensure_ascii=False)),
            )
            return out

    @router.get("/requests")
    def list_requests(
        x_tenant_id: str | None = Header(default=None),
        limit: int = Query(20, ge=1, le=100),
        offset: int = Query(0, ge=0),
    ) -> dict[str, Any]:
        tenant = _tenant(x_tenant_id)
        with sqlite3.connect(_store(provider()).path, timeout=120) as db:
            rows = db.execute(
                "SELECT data FROM requests WHERE tenant=? ORDER BY rowid DESC LIMIT ? OFFSET ?",
                (tenant, limit, offset),
            ).fetchall()
        return {"items": [_load_row(str(row[0])) for row in rows], "limit": limit, "offset": offset}

    @router.get("/requests/{request_id}")
    def get_request(request_id: str, x_tenant_id: str | None = Header(default=None)) -> dict[str, Any]:
        tenant = _tenant(x_tenant_id)
        with sqlite3.connect(_store(provider()).path, timeout=120) as db:
            row = db.execute("SELECT data FROM requests WHERE tenant=? AND id=?", (tenant, request_id)).fetchone()
        if not row:
            raise HTTPException(404, "找不到請求")
        return _load_row(str(row[0]))

    return router
