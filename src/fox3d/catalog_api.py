"""Tenant-scoped durable catalog drafts derived from engineering records."""
from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Body, Header, HTTPException

from fox3d.ids import new_id
from fox3d.inventory import read_json
from fox3d.portfolio_api import _require_body, _require_tenant, _tenant
from fox3d.publish import CatalogRelease, ar_export_boundary, assembly_asset_pack, publication_package, web3d_manifest


class TenantCatalog:
    def __init__(self, root: Path) -> None:
        self.path = root / "catalog.sqlite3"
        with sqlite3.connect(self.path) as db:
            db.execute("CREATE TABLE IF NOT EXISTS catalog (tenant TEXT PRIMARY KEY, data TEXT NOT NULL)")

    @contextmanager
    def transaction(self, tenant: str) -> Iterator[tuple[CatalogRelease, dict[str, Any]]]:
        with sqlite3.connect(self.path, timeout=30) as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT data FROM catalog WHERE tenant = ?", (tenant,)).fetchone()
            data = json.loads(row[0]) if row else {"skus": {}, "releases": {}, "keys": {}}
            catalog = CatalogRelease()
            catalog.skus = data["skus"]
            catalog.releases = data["releases"]
            yield catalog, data["keys"]
            db.execute("INSERT OR REPLACE INTO catalog (tenant, data) VALUES (?, ?)",
                       (tenant, json.dumps(data, ensure_ascii=False)))


def catalog_router(provider: Callable[[], Any]) -> APIRouter:
    router = APIRouter(prefix="/api/readiness/catalog")

    def source_record(tid: str, source: str, sid: str) -> dict[str, Any]:
        platform = provider()
        if source == "kd":
            for rec in platform.kd.list_candidates(tenant_id=tid):
                if rec.get("productId") == sid:
                    return rec  # type: ignore[no-any-return]
        if source == "factory":
            platform.factory._sync_from_disk()
            run = platform.factory.runs.get(sid)
            if not run or run.get("tenantId") != tid:
                raise HTTPException(404, "找不到來源")
            gate = run.get("gate") or {}
            if gate.get("status") != "APPROVED":
                raise HTTPException(404, "尚未核准方案")
            assembly = run.get("assembly") or {}
            lineage = run.get("lineage") or {}
            eng_hash = assembly.get("assemblyHash") or (lineage.get("furniture") or {}).get("assemblyHash")
            return {
                "tenantId": tid,
                "runId": sid,
                "engineeringHash": eng_hash,
                "family": "FACTORY_ASSEMBLY",
                "spec": {"revision": 1},
                "bom": run.get("bom"),
            }
        if source == "portfolio":
            payload = read_json(platform.portfolio._path()) or {}
            portfolio_rec = next((row for row in payload.get("candidates", [])
                        if isinstance(row, dict) and row.get("candidateId") == sid), None)
            if not portfolio_rec or portfolio_rec.get("tenantId") != tid:
                raise HTTPException(404, "找不到來源")
            out: dict[str, Any] = dict(portfolio_rec)
            sku_part = portfolio_rec.get("sku")
            if isinstance(sku_part, dict) and sku_part.get("bom"):
                out["bom"] = sku_part["bom"]
            product_id = portfolio_rec.get("productId")
            if isinstance(product_id, str):
                kd_rec = next(
                    (row for row in platform.kd.list_candidates(tenant_id=tid) if row.get("productId") == product_id),
                    None,
                )
                if kd_rec:
                    for key in ("instructions", "instructionsV2", "partLabels", "assemblyGraph"):
                        if key in kd_rec:
                            out[key] = kd_rec[key]
            return out
        item_sources = {"retail": platform.retail_fixtures, "acrylic": platform.acrylic, "packaging": platform.packaging}
        if source in item_sources:
            factory = item_sources[source]
            factory._sync_tenant(tid)
            rec = factory.items.get(sid)
            if rec and rec.get("tenantId") == tid:
                return rec  # type: ignore[no-any-return]
        raise HTTPException(404, "找不到來源")

    def string(body: dict[str, Any], key: str) -> str:
        value = body.get(key)
        if not isinstance(value, str) or not value.strip() or len(value) > 200:
            raise HTTPException(422, f"{key} 無效")
        return value.strip()

    @router.post("/skus")
    def create_sku(payload: Any = Body(default=None), x_tenant_id: str | None = Header(default=None)) -> dict[str, Any]:
        body = _require_body(payload)
        tid = _require_tenant(x_tenant_id, body)
        source, sid = string(body, "source"), string(body, "sourceId")
        if source not in ("kd", "retail", "acrylic", "packaging", "factory", "portfolio"):
            raise HTTPException(422, "source 無效")
        rec = source_record(tid, source, sid)
        eng_hash = rec.get("engineeringHash") or (rec.get("engineering") or {}).get("engineeringHash")
        version = rec.get("spec", {}).get("revision") if isinstance(rec.get("spec"), dict) else 1
        with provider().tenant_catalog.transaction(tid) as (catalog, _):
            existing = next((s for s in catalog.skus.values() if s["source"] == source and s["sourceId"] == sid), None)
            if existing:
                if existing["engineeringHash"] != eng_hash:
                    raise HTTPException(409, "工程版本已變更")
                return existing
            sku = {"skuId": new_id(), "source": source, "sourceId": sid, "engineeringHash": eng_hash,
                   "family": rec.get("family") or source, "version": version, "status": "DRAFT"}
            catalog.skus[sku["skuId"]] = sku
            return sku

    @router.get("/skus")
    def list_skus(x_tenant_id: str | None = Header(default=None)) -> dict[str, Any]:
        with provider().tenant_catalog.transaction(_tenant(x_tenant_id)) as (catalog, _):
            return {"items": list(catalog.skus.values())}

    @router.get("/skus/{sku_id}")
    def get_sku(sku_id: str, x_tenant_id: str | None = Header(default=None)) -> dict[str, Any]:
        with provider().tenant_catalog.transaction(_tenant(x_tenant_id)) as (catalog, _):
            sku = catalog.skus.get(sku_id)
            if sku is None:
                raise HTTPException(404, "找不到 SKU")
            return sku

    @router.get("/skus/{sku_id}/publication")
    def publication(sku_id: str, x_tenant_id: str | None = Header(default=None)) -> dict[str, Any]:
        tid = _tenant(x_tenant_id)
        sku = get_sku(sku_id, tid)
        rec = source_record(tid, sku["source"], sku["sourceId"])
        current_hash = rec.get("engineeringHash") or (rec.get("engineering") or {}).get("engineeringHash")
        if current_hash != sku["engineeringHash"]:
            raise HTTPException(409, "工程版本已變更")
        # Pass only known engineering data; no user paths or artifacts are opened.
        safe: dict[str, Any] = {k: rec[k] for k in ("spec", "engineeringHash", "bom", "bomHash", "parts", "instructions", "instructionsV2", "partLabels") if k in rec}
        safe["engineeringHash"] = sku["engineeringHash"]
        pack = publication_package(safe, family=sku["family"])
        result = {"label": "DRAFT", "liveMachineControl": False, "publication": pack,
                  "web3d": {**web3d_manifest(twin={}, glb=None), "label": "STUB"},
                  "ar": ar_export_boundary(None)}
        if safe.get("instructions") or safe.get("instructionsV2"):
            result["assembly"] = {**assembly_asset_pack(safe), "label": "PARTIAL"}
        return result

    @router.post("/releases")
    def create_release(payload: Any = Body(default=None), x_tenant_id: str | None = Header(default=None)) -> dict[str, Any]:
        body = _require_body(payload)
        tid = _require_tenant(x_tenant_id, body)
        name, key = string(body, "name"), string(body, "idempotencyKey")
        ids = body.get("skuIds")
        if not isinstance(ids, list) or not 1 <= len(ids) <= 100 or any(not isinstance(i, str) or not i.strip() or len(i) > 200 for i in ids):
            raise HTTPException(422, "skuIds 無效")
        with provider().tenant_catalog.transaction(tid) as (catalog, keys):
            if any(i not in catalog.skus for i in ids):
                raise HTTPException(404, "找不到 SKU")
            if key in keys:
                entry = keys[key]
                if entry["name"] != name or entry["skuIds"] != ids:
                    raise HTTPException(409, "idempotencyKey 已使用")
                return catalog.releases[entry["releaseId"]]
            rec = catalog.release(name=name, sku_ids=ids)
            keys[key] = {"releaseId": rec["releaseId"], "name": name, "skuIds": ids}
            return rec

    @router.get("/releases")
    def list_releases(x_tenant_id: str | None = Header(default=None)) -> dict[str, Any]:
        with provider().tenant_catalog.transaction(_tenant(x_tenant_id)) as (catalog, _):
            return {"items": list(catalog.releases.values())}

    @router.get("/releases/{release_id}")
    def get_release(release_id: str, x_tenant_id: str | None = Header(default=None)) -> dict[str, Any]:
        with provider().tenant_catalog.transaction(_tenant(x_tenant_id)) as (catalog, _):
            rec = catalog.releases.get(release_id)
            if rec is None:
                raise HTTPException(404, "找不到發行")
            return rec

    @router.post("/releases/{release_id}/supersede")
    def supersede(release_id: str, payload: Any = Body(default=None), x_tenant_id: str | None = Header(default=None)) -> dict[str, Any]:
        body = _require_body(payload)
        tid = _require_tenant(x_tenant_id, body)
        successor = string(body, "successor")
        with provider().tenant_catalog.transaction(tid) as (catalog, _):
            try:
                return catalog.supersede(release_id, successor=successor)
            except KeyError as exc:
                raise HTTPException(404, "找不到發行") from exc
            except ValueError as exc:
                raise HTTPException(409, "無法取代發行") from exc

    return router
