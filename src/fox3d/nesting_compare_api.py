"""Tenant-scoped deterministic material conservation and nesting comparisons."""
from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from fox3d.ids import stable_hash
from fox3d.infra import validate_tenant_id
from fox3d.inventory import atomic_write_json, read_json
from fox3d.manufacturing import NestingEngine
from fox3d.nesting_v3 import NestingV3, cut_sequence_manifest, parts_from_simple_panels, score_layout
from fox3d.storelock import FileLock


class Panel(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    length: float = Field(ge=1, le=5000, strict=True)
    width: float = Field(ge=1, le=5000, strict=True)
    quantity: int = Field(default=1, ge=1, le=64, strict=True)
    partId: str | None = Field(default=None, max_length=100)
    grain: Literal["none", "length", "width"] = "none"


class Sheet(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    length: float = Field(ge=1, le=5000, strict=True)
    width: float = Field(ge=1, le=5000, strict=True)
    thickness: float = Field(ge=1, le=5000, strict=True)
    grain: Literal["none", "length", "width"] = "none"


class Comparison(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    panels: list[Panel] = Field(min_length=1, max_length=64)
    sheet: Sheet
    kerfMm: float = Field(default=4, ge=0, le=5000, strict=True)
    seed: str = Field(default="comparison", min_length=1, max_length=100)
    objective: Literal["multi", "reusable_offcut"] = "multi"
    idempotencyKey: str = Field(min_length=1, max_length=200, pattern=r"\S")
    tenantId: str | None = None

    @model_validator(mode="after")
    def limit_parts(self) -> Comparison:
        if sum(p.quantity for p in self.panels) > 64:
            raise ValueError("at most 64 panels")
        return self


def _tenant(value: str | None) -> str:
    try:
        return validate_tenant_id(value or "")
    except ValueError as exc:
        raise HTTPException(400, "X-Tenant-Id 無效") from exc


def _summary(layout: dict[str, Any], *, baseline: bool) -> dict[str, Any]:
    sequence = cut_sequence_manifest(layout)
    layout = {**layout, "cutCount": sequence["cutCount"]}
    return {**{key: layout.get(key) for key in ("sheetCount", "trueWasteRatio", "nestingHash", "cutCount", "sheets", "unplaceable")},
            "fallbackToBaseline": False if baseline else layout.get("fallbackToBaseline", False),
            "scored": score_layout(layout) if baseline else layout["scored"]}


def comparison_router(provider: Callable[[], Any]) -> APIRouter:
    router = APIRouter()

    @router.get("/api/materials/conservation")
    def conservation(x_tenant_id: str | None = Header(default=None)) -> dict[str, Any]:
        return dict(provider().lots.conservation_ok(tenant_id=_tenant(x_tenant_id)))

    @router.get("/api/nesting/comparisons")
    def list_comparisons(x_tenant_id: str | None = Header(default=None)) -> dict[str, Any]:
        tid = _tenant(x_tenant_id)
        root = Path(provider().root) / "nesting_comparisons" / stable_hash(tid)
        with FileLock(root / ".lock"):
            items = (read_json(root / "records.json") if (root / "records.json").exists() else [])
        return {"items": items}

    @router.post("/api/nesting/comparisons")
    def compare(payload: dict[str, Any], x_tenant_id: str | None = Header(default=None)) -> dict[str, Any]:
        try:
            body = Comparison.model_validate(payload)
        except ValidationError as exc:
            raise HTTPException(422, "比較資料格式錯誤") from exc
        tid = _tenant(x_tenant_id)
        if body.tenantId not in (None, "", tid):
            raise HTTPException(403, "body tenantId does not match X-Tenant-Id")
        root = Path(provider().root) / "nesting_comparisons" / stable_hash(tid)
        request_hash = stable_hash(body.model_dump(exclude={"tenantId", "idempotencyKey"}))
        with FileLock(root / ".lock"):
            records = (read_json(root / "records.json") if (root / "records.json").exists() else [])
            for record in records:
                if record["idempotencyKey"] == body.idempotencyKey:
                    if record["requestHash"] != request_hash:
                        raise HTTPException(409, "idempotencyKey 已用於不同請求")
                    return dict(record)
            sheet = body.sheet.model_dump()
            config = {"seed": body.seed, "objective": body.objective, "strategies": ["guillotine_baseline", "best_fit_decreasing"],
                      "sortModes": ["max_side", "area", "min_side", "width", "seed"], "maxCandidates": 8,
                      "sheet": sheet, "kerfMm": body.kerfMm, "trimMm": 10.0}
            parts = parts_from_simple_panels([p.model_dump() for p in body.panels])
            engine = NestingEngine()
            kwargs = {"sheet": sheet, "thickness": sheet["thickness"], "kerf_mm": body.kerfMm, "trim_mm": 10.0, "seed": body.seed}
            base = engine.nest_parts(parts, **kwargs)
            v3 = NestingV3(engine, max_candidates=8, max_seconds=None).nest_parts(parts, objective=body.objective, **kwargs)
            result = {"idempotencyKey": body.idempotencyKey, "requestHash": request_hash, "configHash": stable_hash(config),
                      "baseline": _summary(base, baseline=True), "v3": _summary(v3, baseline=False),
                      "candidatesEvaluated": v3["candidatesEvaluated"], "liveMachineControl": False, "notCamDriver": True}
            records.append(result)
            atomic_write_json(root / "records.json", records)
            return result

    return router
