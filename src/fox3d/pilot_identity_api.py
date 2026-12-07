"""Tenant-scoped manual operator and shift API."""
from __future__ import annotations

from collections.abc import Callable
from contextlib import nullcontext
from types import SimpleNamespace
from typing import Any

from fastapi import APIRouter, Body, Header, HTTPException

from fox3d.ids import stable_hash
from fox3d.mfg_release import ManufacturingReleaseService
from fox3d.workorder import WorkOrderService
from fox3d.infra import validate_tenant_id
from fox3d.storelock import process_lock
from fox3d.traveler import build_traveler_packet, store_traveler


def _tenant(value: str | None) -> str:
    try:
        return validate_tenant_id(value or "")
    except ValueError:
        raise HTTPException(400, "X-Tenant-Id 無效") from None


def _body(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise HTTPException(422, "請求內容須為 JSON 物件")
    return value


def _text(body: dict[str, Any], field: str, limit: int = 200) -> str:
    value = body.get(field)
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise HTTPException(422, f"{field} 格式錯誤")
    return value.strip()


def pilot_identity_router(provider: Callable[[], Any]) -> APIRouter:
    router = APIRouter()

    @router.get('/api/pilot/operator/operators')
    def operators(x_tenant_id: str | None = Header(default=None)) -> dict[str, Any]:
        tid = _tenant(x_tenant_id)
        service = provider().pilot.identity
        with service._lock:
            return {"items": [dict(o) for o in service.operators.values() if o['tenantId'] == tid]}

    @router.post('/api/pilot/operator/operators')
    def register(payload: Any = Body(default=None), x_tenant_id: str | None = Header(default=None)) -> dict[str, Any]:
        tid = _tenant(x_tenant_id)
        body = _body(payload)
        name = _text(body, 'displayName', 120)
        key = _text(body, 'idempotencyKey')
        caps = body.get('capabilities', [])
        if not isinstance(caps, list) or len(caps) > 100 or any(
            not isinstance(c, str) or not c.strip() or len(c) > 120 for c in caps
        ):
            raise HTTPException(422, 'capabilities 格式錯誤')
        service = provider().pilot.identity
        oid = 'op-' + stable_hash([tid, key])
        with service._lock:
            existing = service.operators.get(oid)
            if existing:
                if existing['displayName'] != name or existing['capabilities'] != caps:
                    raise HTTPException(409, 'idempotencyKey 衝突')
                return dict(existing)
            return dict(service.register_operator(tenant_id=tid, display_name=name, capabilities=caps, operator_id=oid))

    @router.get('/api/pilot/operator/operators/{operator_id}')
    def operator(operator_id: str, x_tenant_id: str | None = Header(default=None)) -> dict[str, Any]:
        tid = _tenant(x_tenant_id)
        try:
            return dict(provider().pilot.identity.get_operator(operator_id, tenant_id=tid))
        except (KeyError, PermissionError):
            raise HTTPException(404, '找不到作業員') from None

    @router.post('/api/pilot/operator/operators/{operator_id}/enabled')
    def enabled(operator_id: str, payload: Any = Body(default=None),
                x_tenant_id: str | None = Header(default=None)) -> dict[str, Any]:
        tid = _tenant(x_tenant_id)
        body = _body(payload)
        if not isinstance(body.get('enabled'), bool):
            raise HTTPException(422, 'enabled 格式錯誤')
        try:
            return dict(provider().pilot.identity.set_enabled(operator_id, tenant_id=tid, enabled=body['enabled']))
        except (KeyError, PermissionError):
            raise HTTPException(404, '找不到作業員') from None

    @router.get('/api/pilot/operator/shifts')
    def shifts(x_tenant_id: str | None = Header(default=None)) -> dict[str, Any]:
        tid = _tenant(x_tenant_id)
        service = provider().pilot.identity
        with service._lock:
            return {'items': [dict(s) for s in service.shifts.values() if s['tenantId'] == tid]}

    @router.post('/api/pilot/operator/shifts')
    def open_shift(payload: Any = Body(default=None), x_tenant_id: str | None = Header(default=None)) -> dict[str, Any]:
        tid = _tenant(x_tenant_id)
        body = _body(payload)
        oid = _text(body, 'operatorId')
        station = _text(body, 'stationId')
        key = _text(body, 'idempotencyKey')
        sid = 'shift-' + stable_hash([tid, key])
        service = provider().pilot.identity
        with service._lock:
            existing = service.shifts.get(sid)
            if existing:
                if existing['operatorId'] != oid or existing['stationId'] != station or existing['status'] == 'CLOSED':
                    raise HTTPException(409, '班次已關閉或冪等鍵衝突')
                return dict(existing)
            try:
                op = service.get_operator(oid, tenant_id=tid)
            except (KeyError, PermissionError):
                raise HTTPException(404, '找不到作業員') from None
            if not op['enabled']:
                raise HTTPException(409, '作業員已停用')
            return dict(service.open_shift(tenant_id=tid, operator_id=oid, station_id=station, shift_id=sid))

    @router.post('/api/pilot/operator/shifts/{shift_id}/close')
    def close_shift(shift_id: str, payload: Any = Body(default=None),
                    x_tenant_id: str | None = Header(default=None)) -> dict[str, Any]:
        tid = _tenant(x_tenant_id)
        oid = _text(_body(payload), 'operatorId')
        service = provider().pilot.identity
        with service._lock:
            try:
                shift = service.get_shift(shift_id, tenant_id=tid)
                service.get_operator(oid, tenant_id=tid)
            except (KeyError, PermissionError):
                raise HTTPException(404, '找不到班次或作業員') from None
            if shift['operatorId'] != oid:
                raise HTTPException(409, '班次與作業員不符')
            return dict(service.close_shift(shift_id, tenant_id=tid, operator_id=oid))

    @router.get('/api/pilot/work-orders/{work_order_id}/traveler')
    def traveler(work_order_id: str, x_tenant_id: str | None = Header(default=None)) -> dict[str, Any]:
        tid = _tenant(x_tenant_id)
        try:
            return build_traveler_packet(provider().pilot, tenant_id=tid, work_order_id=work_order_id)
        except (KeyError, PermissionError):
            raise HTTPException(404, '找不到工單') from None

    @router.post('/api/pilot/work-orders/{work_order_id}/traveler/publish')
    def publish_traveler(work_order_id: str, payload: Any = Body(default=None),
                         x_tenant_id: str | None = Header(default=None)) -> dict[str, Any]:
        tid = _tenant(x_tenant_id)
        key = _text(_body(payload), 'idempotencyKey')
        pilot = provider().pilot
        asset_id = 'traveler-' + stable_hash([tid, work_order_id, key])
        # Serialize across threads and processes with workorder/release source writes.
        release_lock = pilot.releases.storage_lock() if pilot.releases is not None else nullcontext()
        workorder_lock = pilot.workorders.storage_lock()
        publish_lock = process_lock(pilot.platform.root / "traveler-publish.lock")
        with pilot.identity._lock, release_lock, workorder_lock, publish_lock:
            try:
                # Read independent snapshots: reloading the shared services would discard
                # unrelated in-memory changes in this worker.
                current = SimpleNamespace(
                    workorders=WorkOrderService(root=pilot.workorders.root) if pilot.workorders.root else pilot.workorders,
                    releases=(
                        ManufacturingReleaseService(root=pilot.releases.root)
                        if pilot.releases is not None and pilot.releases.root
                        else pilot.releases
                    ),
                )
                packet = build_traveler_packet(current, tenant_id=tid, work_order_id=work_order_id)
                if not packet['valid'] or packet['state'] in {'BLOCKED', 'CANCELLED', 'REJECTED'}:
                    raise HTTPException(409, '工單已過期或遭封鎖')
                try:
                    asset = pilot.platform.dam.get(asset_id, tenant_id=tid)
                except KeyError:
                    stored = store_traveler(pilot, packet, asset_id=asset_id)
                    if stored['dam'] is None:
                        raise HTTPException(503, '無法儲存工單')
                    asset = pilot.platform.dam.get(asset_id, tenant_id=tid)
            except (KeyError, PermissionError):
                raise HTTPException(404, '找不到工單') from None
        return {'assetId': asset.asset_id, 'sha256': asset.sha256,
                'downloadUrl': '/api/assets/' + asset.asset_id}

    return router
