"""Admin page /admin/factory: 工廠報價與改版＋商品研發產生."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, Header, HTTPException

from fox3d.admin_pages import page_response
from fox3d.safety import _positive_finite_dimension

FEATURES: dict[str, str] = {
    "factory": "/admin/factory",
    "product-rd": "/admin/factory#rd",
}

PRODUCT_TYPE_LABELS: dict[str, str] = {
    "WARDROBE": "衣櫃",
    "SHOE_CABINET": "鞋櫃",
    "TV_CABINET": "電視櫃",
    "BOOKCASE": "書櫃",
    "STORAGE_CABINET": "收納櫃",
    "DISPLAY_CABINET": "展示櫃",
    "KITCHEN_BASE": "廚下櫃（地櫃）",
    "KITCHEN_WALL": "廚房吊櫃",
}


def _require_tenant(x_tenant_id: str | None) -> str:
    if not x_tenant_id or not x_tenant_id.strip():
        raise HTTPException(400, "X-Tenant-Id required")
    return x_tenant_id.strip()


def _require_room_dimensions(space: dict[str, Any]) -> None:
    for key in ("width", "depth", "height"):
        if _positive_finite_dimension(space.get(key)) is None:
            raise HTTPException(422, f"無效尺寸: {key}")


def router(provider: Callable[[], Any]) -> APIRouter:
    r = APIRouter()

    @r.get("/admin/factory")
    def factory_page() -> Any:
        return page_response("factory")

    @r.get("/api/pages/factory/state")
    def factory_state(x_tenant_id: str | None = Header(default=None)) -> dict[str, Any]:
        tid = _require_tenant(x_tenant_id)
        plat = provider()
        fac = plat.factory

        product_types: list[dict[str, Any]] = []
        for code in fac.types.list():
            defaults = fac.types.defaults(code)
            product_types.append(
                {
                    **defaults,
                    "label": PRODUCT_TYPE_LABELS.get(code, code),
                }
            )

        spaces = [
            s.model_dump(mode="json")
            for s in fac.spaces.values()
            if getattr(s, "tenantId", None) == tid
        ]

        runs = [
            run
            for run in fac.runs.values()
            if run.get("tenantId") == tid
        ]

        quotes: list[dict[str, Any]] = []
        for run in runs:
            q = run.get("quote") or {}
            qid = q.get("quoteId")
            stored_q = fac.quotes.get(str(qid)) if qid else None
            base_q = dict(stored_q or q)
            if base_q:
                gate = run.get("gate") or {}
                space_info = run.get("space") or {}
                asm = run.get("assembly") or {}
                quotes.append(
                    {
                        **base_q,
                        "runId": run.get("runId"),
                        "gateStatus": gate.get("status") or "WAITING_APPROVAL",
                        "approvedActor": gate.get("actor"),
                        "liveMachineControl": bool(gate.get("liveMachineControl", False)),
                        "wallName": space_info.get("wallName") or "N",
                        "spaceWidth": space_info.get("width"),
                        "spaceDepth": space_info.get("depth"),
                        "spaceHeight": space_info.get("height"),
                        "cabinetCount": asm.get("cabinetCount") or len(asm.get("cabinets") or []),
                        "previewLabel": run.get("previewLabel") or "SKIPPED",
                    }
                )

        products: list[dict[str, Any]] = []
        tenant_product_ids: set[str] = set()
        for pid, rec in plat.parametrics.items():
            spec = rec.get("spec") or {}
            if spec.get("tenantId") != tid:
                continue
            tenant_product_ids.add(str(pid))
            q = rec.get("quote") or {}
            report = rec.get("report") or {}
            products.append(
                {
                    "productId": spec.get("productId") or pid,
                    "kind": spec.get("kind"),
                    "kindLabel": PRODUCT_TYPE_LABELS.get(str(spec.get("kind") or ""), str(spec.get("kind") or "")),
                    "width": spec.get("width"),
                    "height": spec.get("height"),
                    "depth": spec.get("depth"),
                    "boardThickness": spec.get("boardThickness") or spec.get("thickness") or 18,
                    "doorCount": spec.get("doorCount", 0),
                    "shelfCount": spec.get("shelfCount", 0),
                    "drawerCount": spec.get("drawerCount", 0),
                    "material": spec.get("material") or "WOOD_WHITE",
                    "openingStyle": spec.get("openingStyle") or "hinged",
                    "topFillerHeight": spec.get("topFillerHeight") or 0,
                    "sideFillerWidth": spec.get("sideFillerWidth") or 0,
                    "revision": spec.get("revision") or 1,
                    "parentProductId": spec.get("parentProductId") or rec.get("resizedFrom"),
                    "engineeringHash": rec.get("engineeringHash") or spec.get("engineeringHash"),
                    "reportOk": report.get("ok", True),
                    "estimatedCost": q.get("estimatedCost"),
                    "suggestedPrice": q.get("suggestedPrice"),
                }
            )

        revisions = [
            rev
            for rev in fac.revisions
            if rev.get("parentProductId") in tenant_product_ids
            or rev.get("childProductId") in tenant_product_ids
        ]

        probe_blocked = list(plat.probe.blocked) if getattr(plat, "probe", None) else []
        return {
            "tenantId": tid,
            "mockBlender": bool(plat.mock_blender),
            "probeBlocked": probe_blocked,
            "liveMachineControl": False,
            "productTypes": product_types,
            "spaces": spaces,
            "runs": runs,
            "quotes": quotes,
            "products": products,
            "revisions": revisions,
        }

    @r.post("/api/pages/factory/layouts")
    def factory_layout_preview(
        payload: dict[str, Any],
        x_tenant_id: str | None = Header(default=None),
    ) -> dict[str, Any]:
        tid = _require_tenant(x_tenant_id)
        fac = provider().factory
        space_id = payload.get("spaceId")
        if space_id is not None and not isinstance(space_id, str):
            raise HTTPException(422, "spaceId 必須是字串")

        raw_space = payload.get("space")
        space_body: dict[str, Any] | None
        if isinstance(raw_space, dict):
            space_body = raw_space
        elif space_id is None:
            space_body = {
                k: payload.get(k)
                for k in ("width", "depth", "height", "doors", "windows", "columns", "walls")
                if k in payload
            }
        else:
            space_body = None

        if space_id is None:
            if not isinstance(space_body, dict) or not space_body:
                raise HTTPException(422, "空間需要寬度與深度或 spaceId")
            if not space_body.get("walls"):
                _require_room_dimensions(space_body)

        types = payload.get("productTypes")
        choices = fac.types.list()
        if types is not None:
            if not isinstance(types, list):
                raise HTTPException(422, f"productTypes 可用值: {', '.join(sorted(choices))}")
            for item in types:
                if not isinstance(item, str) or item not in choices:
                    raise HTTPException(422, f"productTypes 可用值: {', '.join(sorted(choices))}")

        persist = bool(payload.get("persist"))
        gap_raw = payload.get("gap", 20)
        clearance_raw = payload.get("minClearance", 10)
        try:
            gap = float(gap_raw)  # type: ignore[arg-type]
            min_clearance = float(clearance_raw)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            raise HTTPException(422, "牆面配置欄位格式錯誤") from None
        try:
            return fac.preview_wall_layouts(
                tenant_id=tid,
                space_id=str(space_id) if space_id else None,
                space_payload=space_body,
                persist=persist,
                wall_name=str(payload.get("wallName") or "N"),
                product_types=types,
                gap=gap,
                min_clearance=min_clearance,
                symmetric=bool(payload.get("symmetric", True)),
            )
        except KeyError as exc:
            raise HTTPException(404, str(exc.args[0])) from exc
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        except TypeError:
            raise HTTPException(422, "牆面配置欄位格式錯誤") from None

    return r
