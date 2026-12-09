"""Admin page /admin/factory: 工廠報價與改版＋商品研發產生."""

from __future__ import annotations

import math
from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, Header, HTTPException
from pydantic import ValidationError

from fox3d.admin_pages import page_response
from fox3d.manufacturing import (
    HardwareRegistry,
    build_cutting_manifest,
    build_drilling_manifest,
    edge_banding_edges,
    edge_banding_length_mm,
)
from fox3d.parametric import BOMEngine, CabinetSpec
from fox3d.safety import _positive_finite_dimension

_HOLE_LIMIT = 200
_CANDIDATE_STATE = "CANDIDATE"
_GEOMETRY_LIST_KEYS = (
    "doors",
    "windows",
    "columns",
    "beams",
    "outlets",
    "sockets",
    "keepOuts",
    "obstacles",
    "walls",
)
_SPACE_FLAT_KEYS = (
    "width",
    "depth",
    "height",
    "doors",
    "windows",
    "columns",
    "walls",
    "keepOuts",
    "outlets",
    "obstacles",
    "beams",
    "sockets",
)
_POSITIVE_NUMBER_KEYS = frozenset({"width", "height", "depth", "length", "thickness", "depthMm"})
_NON_NEGATIVE_NUMBER_KEYS = frozenset(
    {"sill", "startMm", "endMm", "z0", "z1", "x", "y", "gap", "minClearance", "keepOutExtraMm"}
)
_NON_FINITE_TOKENS = frozenset({"nan", "inf", "infinity", "+inf", "-inf", "+infinity", "-infinity"})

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


def _reject_number(value: Any, *, path: str, positive: bool) -> None:
    if isinstance(value, bool) or value is None or isinstance(value, (list, dict)):
        raise HTTPException(422, f"無效數值: {path}")
    if isinstance(value, str):
        if value.strip().lower() in _NON_FINITE_TOKENS:
            raise HTTPException(422, f"無效數值: {path}")
        try:
            number = float(value)
        except (TypeError, ValueError, OverflowError):
            raise HTTPException(422, f"無效數值: {path}") from None
    else:
        try:
            number = float(value)
        except (TypeError, ValueError, OverflowError):
            raise HTTPException(422, f"無效數值: {path}") from None
    if not math.isfinite(number) or (positive and number <= 0) or number < 0:
        raise HTTPException(422, f"無效數值: {path}")


def _validate_geometry_object(obj: Any, *, path: str) -> None:
    if not isinstance(obj, dict):
        raise HTTPException(422, f"欄位格式錯誤: {path}")
    for key, raw in obj.items():
        child = f"{path}.{key}"
        if key in _POSITIVE_NUMBER_KEYS and raw is not None:
            _reject_number(raw, path=child, positive=True)
        elif key in _NON_NEGATIVE_NUMBER_KEYS and raw is not None:
            _reject_number(raw, path=child, positive=False)
        elif key == "position" and raw is not None:
            if not isinstance(raw, list):
                raise HTTPException(422, f"欄位格式錯誤: {child}")
            for index, item in enumerate(raw):
                _reject_number(item, path=f"{child}[{index}]", positive=False)

    for lower, upper in (("startMm", "endMm"), ("z0", "z1")):
        if obj.get(lower) is not None and obj.get(upper) is not None:
            if float(obj[lower]) >= float(obj[upper]):
                raise HTTPException(422, f"無效區間: {path}.{lower}/{upper}")


def _validate_geometry_list(items: Any, *, path: str) -> None:
    if not isinstance(items, list):
        raise HTTPException(422, f"欄位格式錯誤: {path}")
    for index, item in enumerate(items):
        _validate_geometry_object(item, path=f"{path}[{index}]")


def _validate_request_geometry(payload: dict[str, Any], space_body: dict[str, Any] | None) -> None:
    sources: list[tuple[str, dict[str, Any]]] = [("", payload)]
    if isinstance(space_body, dict):
        sources.append(("space", space_body))
    for prefix, source in sources:
        for dim in ("width", "depth", "height"):
            if dim in source and source.get(dim) is not None:
                path = f"{prefix}.{dim}" if prefix else dim
                _reject_number(source.get(dim), path=path, positive=True)
        for key in ("gap", "minClearance"):
            if key in source and source.get(key) is not None:
                path = f"{prefix}.{key}" if prefix else key
                _reject_number(source.get(key), path=path, positive=False)
        for key in _GEOMETRY_LIST_KEYS:
            if key not in source or source.get(key) is None:
                continue
            path = f"{prefix}.{key}" if prefix else key
            _validate_geometry_list(source.get(key), path=path)
            if key in {"beams", "obstacles", "outlets", "sockets", "keepOuts"}:
                for item in source[key]:
                    if key == "obstacles" and item.get("kind") != "beam":
                        continue
                    beam = key in {"beams", "obstacles"}
                    default_z1 = (source.get("height") or 2600) if beam else (2600 if key == "keepOuts" else 400)
                    default_z0 = float(default_z1) - 300 if beam else (0 if key == "keepOuts" else 300)
                    z0 = item.get("z0") if item.get("z0") is not None else default_z0
                    z1 = item.get("z1") if item.get("z1") is not None else default_z1
                    if float(z0) >= float(z1):
                        raise HTTPException(422, f"無效區間: {path}.z0/z1")


def _absorb_beams(space: dict[str, Any]) -> dict[str, Any]:
    copied = dict(space)
    beams = copied.pop("beams", None)
    if beams is None:
        return copied
    if not isinstance(beams, list):
        raise HTTPException(422, "欄位格式錯誤: beams")
    existing = copied.get("obstacles")
    if existing is None:
        current: list[Any] = []
    elif isinstance(existing, list):
        current = existing
    else:
        raise HTTPException(422, "欄位格式錯誤: obstacles")
    obstacles: list[dict[str, Any]] = []
    for item in current:
        if not isinstance(item, dict):
            raise HTTPException(422, "欄位格式錯誤: obstacles")
        obstacles.append(dict(item))
    for beam in beams:
        if not isinstance(beam, dict):
            raise HTTPException(422, "欄位格式錯誤: beams")
        item = dict(beam)
        item.setdefault("kind", "beam")
        obstacles.append(item)
    copied["obstacles"] = obstacles
    return copied


def _named_rect_walls(space: dict[str, Any]) -> dict[str, Any]:
    """Give a dimension-only room stable wall ids so keep-outs can name N/E/S/W."""
    if space.get("walls"):
        return space
    width = float(space["width"])
    depth = float(space["depth"])
    height = float(space["height"])
    named = dict(space)
    named["walls"] = [
        {"wallId": "N", "name": "N", "length": width, "height": height, "origin": [0.0, depth, 0.0], "direction": [1.0, 0.0]},
        {"wallId": "E", "name": "E", "length": depth, "height": height, "origin": [width, depth, 0.0], "direction": [0.0, -1.0]},
        {"wallId": "S", "name": "S", "length": width, "height": height, "origin": [width, 0.0, 0.0], "direction": [-1.0, 0.0]},
        {"wallId": "W", "name": "W", "length": depth, "height": height, "origin": [0.0, 0.0, 0.0], "direction": [0.0, 1.0]},
    ]
    return named


def _wall_name(payload: dict[str, Any]) -> str:
    raw = payload.get("wallName", "N")
    if raw is None or raw == "":
        return "N"
    if not isinstance(raw, str) or not raw.strip():
        raise HTTPException(422, "未知牆名")
    return raw.strip()


def _finite_mm(value: Any) -> float:
    if isinstance(value, bool) or value is None:
        return 0.0
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return 0.0
    if not math.isfinite(number):
        return 0.0
    return number


def _quantity(value: Any) -> int:
    number = _finite_mm(value)
    if number < 1:
        return 1
    return int(number)


def _lines_for_cabinet(run: dict[str, Any], cabinet: dict[str, Any]) -> list[dict[str, Any]]:
    raw_spec = cabinet.get("spec")
    spec: dict[str, Any] = raw_spec if isinstance(raw_spec, dict) else {}
    product_id = str(spec.get("productId") or "")
    cabinet_id = str(cabinet.get("cabinetId") or product_id)
    owners = {token for token in (cabinet_id, product_id) if token}
    matched: list[dict[str, Any]] = []
    unscoped: list[dict[str, Any]] = []
    raw_bom = run.get("bom")
    bom_map: dict[str, Any] = raw_bom if isinstance(raw_bom, dict) else {}
    raw_lines = bom_map.get("lines") or []
    for line in raw_lines:
        if not isinstance(line, dict):
            continue
        owner = line.get("cabinetId")
        if owner is None or owner == "":
            unscoped.append(dict(line))
            continue
        if str(owner) in owners:
            matched.append(dict(line))
    if matched:
        return matched
    cabinets = (run.get("assembly") or {}).get("cabinets") or []
    if unscoped and isinstance(cabinets, list) and len(cabinets) == 1:
        return unscoped
    return []


def _edge_piece(line: dict[str, Any], cabinet_id: str) -> dict[str, Any]:
    role = str(line.get("partType") or line.get("role") or "")
    raw_edges = line.get("edgeBandingEdges")
    edges = dict(raw_edges) if isinstance(raw_edges, dict) else edge_banding_edges(role)
    per = edge_banding_length_mm(_finite_mm(line.get("length")), _finite_mm(line.get("width")), edges)
    qty = _quantity(line.get("quantity"))
    return {
        "cabinetId": cabinet_id,
        "partId": str(line.get("partId") or line.get("partName") or ""),
        "partName": str(line.get("partName") or ""),
        "role": role,
        "lengthMm": round(per, 2),
        "quantity": qty,
        "totalMm": round(per * qty, 2),
        "edges": edges,
    }


def _shop_packet(run: dict[str, Any]) -> dict[str, Any]:
    """Recompute shop detail from the stored spec and BOM. Does not mutate the run."""
    cabinets_in = (run.get("assembly") or {}).get("cabinets") or []
    if not isinstance(cabinets_in, list):
        raise HTTPException(422, "排櫃紀錄缺少櫃體規格")

    registry = HardwareRegistry()
    holes: list[dict[str, Any]] = []
    panel_count = 0
    board_count = 0
    issues: list[dict[str, Any]] = []
    pieces: list[dict[str, Any]] = []
    cabinet_rows: list[dict[str, Any]] = []

    for cabinet in cabinets_in:
        if not isinstance(cabinet, dict):
            raise HTTPException(422, "排櫃紀錄缺少櫃體規格")
        spec_raw = cabinet.get("spec")
        if not isinstance(spec_raw, dict):
            raise HTTPException(422, "排櫃紀錄缺少櫃體規格")
        try:
            spec = CabinetSpec.model_validate(spec_raw)
        except ValidationError:
            raise HTTPException(422, "排櫃紀錄的櫃體規格無法讀取") from None
        lines = _lines_for_cabinet(run, cabinet)
        if lines:
            bom: dict[str, Any] = {"productId": spec.productId, "lines": lines}
        else:
            bom = BOMEngine().build(spec)
            lines = [dict(line) for line in (bom.get("lines") or []) if isinstance(line, dict)]
        drilling = build_drilling_manifest(spec, bom)
        cutting = build_cutting_manifest(spec, bom)
        assigned = registry.assign(spec)
        compat = registry.compatibility(spec)
        cabinet_id = str(cabinet.get("cabinetId") or spec.productId)
        product_id = str(spec.productId)
        hole_dumps: list[dict[str, Any]] = []
        for hole in drilling.holes:
            dumped = hole.model_dump(mode="json")
            dumped["cabinetId"] = cabinet_id
            dumped["productId"] = product_id
            hole_dumps.append(dumped)
        holes.extend(hole_dumps)
        panels = cutting.panels
        panel_count += len(panels)
        piece_boards = sum(int(panel.quantity) for panel in panels)
        board_count += piece_boards
        for issue in compat:
            issues.append({**issue, "cabinetId": cabinet_id})
        for line in lines:
            if line.get("hardware"):
                continue
            pieces.append(_edge_piece(line, cabinet_id))
        cabinet_rows.append(
            {
                "cabinetId": cabinet_id,
                "productId": spec.productId,
                "holeCount": len(hole_dumps),
                "panelCount": len(panels),
                "boardCount": piece_boards,
                "hardware": assigned,
                "compatibility": compat,
                "drillingHash": drilling.manifest_hash(),
                "cuttingHash": cutting.manifest_hash(),
            }
        )

    hole_total = len(holes)
    raw_quote = run.get("quote")
    quote: dict[str, Any] = raw_quote if isinstance(raw_quote, dict) else {}
    blocked = any(str(issue.get("severity") or "").lower() == "error" for issue in issues)
    return {
        "runId": run.get("runId"),
        "tenantId": run.get("tenantId"),
        "liveMachineControl": False,
        "approvalState": _CANDIDATE_STATE,
        "machineReady": False,
        "blocked": blocked,
        "quoteHash": quote.get("quoteHash") or "",
        "holeCount": hole_total,
        "holeTotal": hole_total,
        "truncated": hole_total > _HOLE_LIMIT,
        "holes": holes[:_HOLE_LIMIT],
        "panelCount": panel_count,
        "boardCount": board_count,
        "compatibilityIssues": issues,
        "edgeBanding": pieces,
        "edgeBandingLengthMm": round(sum(float(piece["totalMm"]) for piece in pieces), 2),
        "cabinets": cabinet_rows,
    }


def _layout_preview(fac: Any, tid: str, payload: dict[str, Any], *, allow_persist: bool) -> dict[str, Any]:
    space_id = payload.get("spaceId")
    if space_id is not None and not isinstance(space_id, str):
        raise HTTPException(422, "spaceId 必須是字串")

    if space_id is not None and (not space_id.strip() or "space" in payload or any(key in payload for key in _SPACE_FLAT_KEYS)):
        raise HTTPException(422, "spaceId 不可與空間資料同時使用")

    raw_space = payload.get("space")
    space_body: dict[str, Any] | None
    if isinstance(raw_space, dict):
        space_body = _absorb_beams(raw_space)
    elif space_id is None:
        flat = {key: payload.get(key) for key in _SPACE_FLAT_KEYS if key in payload}
        space_body = _absorb_beams(flat) if flat else None
    else:
        space_body = None

    _validate_request_geometry(payload, space_body)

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

    persist = bool(payload.get("persist")) if allow_persist else False
    gap_raw = payload.get("gap", 20)
    clearance_raw = payload.get("minClearance", 10)
    try:
        gap = float(gap_raw)  # type: ignore[arg-type]
        min_clearance = float(clearance_raw)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        raise HTTPException(422, "牆面配置欄位格式錯誤") from None
    if not math.isfinite(gap) or not math.isfinite(min_clearance) or gap < 0 or min_clearance < 0:
        raise HTTPException(422, "無效數值: gap")
    try:
        return fac.preview_wall_layouts(
            tenant_id=tid,
            space_id=str(space_id) if space_id else None,
            space_payload=space_body,
            persist=persist,
            wall_name=_wall_name(payload),
            product_types=types,
            gap=gap,
            min_clearance=min_clearance,
            symmetric=bool(payload.get("symmetric", True)),
        )
    except KeyError as exc:
        raise HTTPException(404, str(exc.args[0])) from exc
    except ValidationError:
        raise HTTPException(422, "牆面配置欄位格式錯誤") from None
    except ValueError as exc:
        message = str(exc)
        if message.startswith("unknown wall"):
            raise HTTPException(422, "未知牆名") from None
        raise HTTPException(422, message) from exc
    except TypeError:
        raise HTTPException(422, "牆面配置欄位格式錯誤") from None


def _stamp_dry_run(result: dict[str, Any]) -> dict[str, Any]:
    stamped = dict(result)
    stamped["dryRun"] = True
    stamped["persisted"] = False
    stamped["ephemeral"] = True
    stamped["liveMachineControl"] = False
    stamped["approvalState"] = _CANDIDATE_STATE
    stamped["machineReady"] = False
    return stamped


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

    @r.get("/api/pages/factory/runs/{run_id}/shop-packet")
    def factory_shop_packet(
        run_id: str,
        x_tenant_id: str | None = Header(default=None),
    ) -> dict[str, Any]:
        tid = _require_tenant(x_tenant_id)
        fac = provider().factory
        fac._sync_from_disk()
        run = fac.runs.get(run_id)
        if not isinstance(run, dict) or run.get("tenantId") != tid:
            raise HTTPException(404, "找不到排櫃紀錄")
        return _shop_packet(run)

    @r.post("/api/pages/factory/layouts")
    def factory_layout_preview(
        payload: dict[str, Any],
        x_tenant_id: str | None = Header(default=None),
    ) -> dict[str, Any]:
        tid = _require_tenant(x_tenant_id)
        return _layout_preview(provider().factory, tid, payload, allow_persist=True)

    @r.post("/api/pages/factory/constraints")
    def factory_constraint_preview(
        payload: dict[str, Any],
        x_tenant_id: str | None = Header(default=None),
    ) -> dict[str, Any]:
        """Dry-run doors, windows, columns, beams, outlets and keep-outs. Never persists."""
        tid = _require_tenant(x_tenant_id)
        if not isinstance(payload, dict):
            raise HTTPException(422, "欄位格式錯誤")
        raw_space = payload.get("space")
        space: dict[str, Any] = dict(raw_space) if isinstance(raw_space, dict) else {}
        for key in _SPACE_FLAT_KEYS:
            if key not in space and key in payload:
                space[key] = payload[key]
        body = dict(payload)
        if payload.get("spaceId") is None:
            if not space:
                raise HTTPException(422, "空間需要寬度與深度或 spaceId")
            _require_room_dimensions(space)
            space = _named_rect_walls(space)
            body["space"] = space
            for key in _SPACE_FLAT_KEYS:
                body.pop(key, None)
        body["persist"] = False
        result = _layout_preview(provider().factory, tid, body, allow_persist=False)
        return _stamp_dry_run(result)

    return r
