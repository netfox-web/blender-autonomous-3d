"""Tenant-scoped KD production planning endpoints."""
from __future__ import annotations

from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, Body, Header, HTTPException, Query

from fox3d.portfolio_api import _require_body, _require_tenant, _tenant


def kd_production_router(provider: Callable[[], Any]) -> APIRouter:
    router = APIRouter(prefix="/api/kd")

    def candidate(tid: str, cid: str) -> dict[str, Any]:
        for rec in provider().kd.list_candidates(tenant_id=tid):
            if rec.get("productId") == cid:
                return rec  # type: ignore[no-any-return]
        raise HTTPException(404, "找不到候選")

    @router.post("/production-batches")
    def create_batch(payload: Any = Body(default=None), x_tenant_id: str | None = Header(default=None)) -> dict[str, Any]:
        body = _require_body(payload)
        tid = _require_tenant(x_tenant_id, body)
        items, key = body.get("items"), body.get("idempotencyKey")
        if not isinstance(key, str) or not key.strip() or len(key) > 200:
            raise HTTPException(422, "idempotencyKey 無效")
        if not isinstance(items, list) or not 1 <= len(items) <= 100:
            raise HTTPException(422, "items 無效")
        for item in items:
            if (not isinstance(item, dict) or not isinstance(item.get("skuId"), str)
                    or not item["skuId"].strip() or type(item.get("qty")) is not int
                    or not 1 <= item["qty"] <= 500):
                raise HTTPException(422, "items 無效")
        if sum(item["qty"] for item in items) > 500:
            raise HTTPException(422, "數量超過上限")
        kd = provider().kd
        with kd._locked_store():
            kd._sync_tenant(tid)
            for batch in kd.list_batches(tenant_id=tid):
                if batch.get("idempotencyKey") == key:
                    if batch.get("requestItems") != items:
                        raise HTTPException(409, "idempotencyKey 已使用")
                    return batch  # type: ignore[no-any-return]
            recs = [candidate(tid, item["skuId"]) for item in items]
            with kd.batch_write(tenant_id=tid):
                batch = kd.production_batch(recs, [item["qty"] for item in items], tenant_id=tid)
                batch["idempotencyKey"] = key
                batch["requestItems"] = items
            return batch  # type: ignore[no-any-return]

    @router.get("/production-batches")
    def list_batches(offset: int = Query(0, ge=0), limit: int = Query(100, ge=1, le=100), x_tenant_id: str | None = Header(default=None)) -> dict[str, Any]:
        rows = provider().kd.list_batches(tenant_id=_tenant(x_tenant_id))
        return {"items": rows[offset:offset + limit], "total": len(rows), "offset": offset, "limit": limit}

    @router.get("/production-batches/{batch_id}")
    def get_batch(batch_id: str, x_tenant_id: str | None = Header(default=None)) -> dict[str, Any]:
        for batch in provider().kd.list_batches(tenant_id=_tenant(x_tenant_id)):
            if batch.get("batchId") == batch_id:
                return batch  # type: ignore[no-any-return]
        raise HTTPException(404, "找不到批次")

    @router.get("/candidates/{candidate_id}/quantity-breaks")
    def breaks(candidate_id: str, q: str = Query(...), x_tenant_id: str | None = Header(default=None)) -> dict[str, Any]:
        parts = q.split(",")
        if not 1 <= len(parts) <= 6 or any(len(p) > 3 or not p.isascii() or not p.isdigit() or not 1 <= int(p) <= 500 for p in parts):
            raise HTTPException(422, "q 無效")
        rec = candidate(_tenant(x_tenant_id), candidate_id)
        return {"items": provider().kd.quantity_breaks(rec, tuple(int(p) for p in parts)), "source": "ESTIMATED"}

    def capacity(kd: Any, tid: str, needed: int) -> None:
        rows = kd.list_candidates(tenant_id=tid)
        used = sum(not kd._is_approved_candidate(tid, kd._candidate_id(rec), rec) for rec in rows)
        if used + needed > kd.max_unapproved_per_tenant:
            raise HTTPException(409, "候選數量已達上限")

    @router.post("/reverse-rd")
    def reverse(payload: Any = Body(default=None), x_tenant_id: str | None = Header(default=None)) -> dict[str, Any]:
        body = _require_body(payload)
        tid = _require_tenant(x_tenant_id, body)
        for name in ("sheets", "remnants", "lots"):
            if name in body and (not isinstance(body[name], list) or not all(isinstance(x, dict) for x in body[name])):
                raise HTTPException(422, "輸入無效")
        for rem in body.get("remnants", []):
            if any(type(rem.get(k)) not in (int, float) or not 0 < rem[k] <= 10000 for k in ("w", "h")):
                raise HTTPException(422, "餘料尺寸無效")
        kd = provider().kd
        with kd._locked_store():
            capacity(kd, tid, 5)
            result = provider().physical.reverse_rd(tenant_id=tid, sheets=body.get("sheets"), remnants=body.get("remnants"), lots=body.get("lots"))
        result["demand"] = "MOCK"
        return result  # type: ignore[no-any-return]

    @router.post("/optimized-board")
    def optimized(payload: Any = Body(default=None), x_tenant_id: str | None = Header(default=None)) -> dict[str, Any]:
        body = _require_body(payload)
        tid = _require_tenant(x_tenant_id, body)
        count = body.get("count", 10)
        if type(count) is not int or not 1 <= count <= 10:
            raise HTTPException(422, "count 無效")
        kd = provider().kd
        with kd._locked_store():
            capacity(kd, tid, 2 * count)
            result = provider().physical.kd_optimized_board(tenant_id=tid, count=count)
        result["market"] = "MARKET_UNVERIFIED"
        return result  # type: ignore[no-any-return]

    @router.post("/candidates/{candidate_id}/ecommerce-assets")
    def assets(candidate_id: str, payload: Any = Body(default=None), x_tenant_id: str | None = Header(default=None)) -> dict[str, Any]:
        tid = _require_tenant(x_tenant_id, _require_body(payload))
        candidate(tid, candidate_id)
        try:
            result = provider().kd.ecommerce_assets(tenant_id=tid, product_id=candidate_id)
        except (KeyError, PermissionError) as exc:
            raise HTTPException(404, "找不到候選") from exc
        jobs = [(result.get(name) or {}).get("job") or {} for name in ("hero", "exploded")]
        result["renderLabel"] = "MOCK" if any(job.get("usedMock") for job in jobs) else "PARTIAL"
        return result  # type: ignore[no-any-return]

    return router
