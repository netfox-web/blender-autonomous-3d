"""Tenant-scoped, persistent print placement checks; no job is dispatched."""
from __future__ import annotations

import json
import sqlite3
from typing import Any, Literal
from uuid import uuid4

from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from fox3d import print_assets
from fox3d.artwork import ArtworkError, _fit_rect, derive_printable_surfaces, effective_dpi, evaluate_placement_policy
from fox3d.ids import stable_hash
from fox3d.packv2 import artwork_preflight
from fox3d.recipe_3d import build_recipe_spec
from fox3d.recipe_workbench import RecipeWorkbench


class Check(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True, allow_inf_nan=False)
    idempotencyKey: str = Field(min_length=1, max_length=200, pattern=r'^\S(?:.*\S)?$')
    assetId: str = Field(pattern=r'^[a-f0-9]{64}$')
    widthMm: float = Field(gt=0, le=5000)
    heightMm: float = Field(gt=0, le=5000)
    fit: Literal['CONTAIN', 'COVER']
    sku: str | None = Field(default=None, min_length=1, max_length=120)


def _request_fingerprint(body: Check) -> str:
    return stable_hash({
        'assetId': body.assetId,
        'widthMm': body.widthMm,
        'heightMm': body.heightMm,
        'fit': body.fit,
        'sku': body.sku,
    })


def preflight_router(provider):
    router = APIRouter(prefix='/api/print-workspace/preflight')

    @router.post('/checks')
    def check(body: Check, x_tenant_id: str | None = Header(None)):
        root = provider().root
        try:
            workspace = print_assets.workspace(root, x_tenant_id)
        except ValueError as exc:
            raise HTTPException(422, '請提供有效工作區') from exc
        assert x_tenant_id is not None
        workspace.mkdir(parents=True, exist_ok=True)
        # SQLite's write transaction serializes separate threads and processes, including
        # the expensive evaluation. A replay returns the original stored result.
        fingerprint = _request_fingerprint(body)
        with sqlite3.connect(workspace / 'preflight.sqlite3', timeout=30) as con:
            con.execute(
                'CREATE TABLE IF NOT EXISTS checks (key TEXT PRIMARY KEY, fingerprint TEXT, result TEXT NOT NULL)'
            )
            if 'fingerprint' not in {r[1] for r in con.execute('PRAGMA table_info(checks)')}:
                try:
                    con.execute('ALTER TABLE checks ADD COLUMN fingerprint TEXT')
                except sqlite3.OperationalError:
                    pass
            con.execute('BEGIN IMMEDIATE')
            row = con.execute(
                'SELECT fingerprint, result FROM checks WHERE key=?', (body.idempotencyKey,)
            ).fetchone()
            if row:
                stored_fp, stored_result = row[0], row[1]
                if stored_fp and stored_fp != fingerprint:
                    raise HTTPException(409, '冪等鍵已用於不同請求')
                return json.loads(stored_result)
            try:
                meta, _ = print_assets.asset(root, x_tenant_id, body.assetId)
                surface: dict[str, Any] = {'widthMm': body.widthMm, 'heightMm': body.heightMm, 'keepOuts': []}
                source = 'REQUEST'
                if body.sku:
                    store = RecipeWorkbench(root)
                    # Supplier references are shared; require an actual tenant draft.
                    with store.connection() as recipes:
                        recipe = store._read(recipes, x_tenant_id, body.sku)
                    if recipe is None:
                        raise KeyError('recipe')
                    draft = json.loads(recipe['payload'])
                    spec = build_recipe_spec(draft, tenant_id=x_tenant_id)
                    spec['engineeringHash'] = spec['previewHash']
                    # Recipe sizes are XYZ metres; cut-list length/width are sorted.
                    # Surface derivation expects door X/Z and top X/Y in millimetres.
                    for part in spec['components']:
                        if part['role'] == 'door':
                            part['width'], part['length'] = part['size'][0] * 1000, part['size'][2] * 1000
                        elif part['role'] == 'top':
                            part['length'], part['width'] = part['size'][0] * 1000, part['size'][1] * 1000
                    surfaces = derive_printable_surfaces(spec, tenant_id=x_tenant_id)
                    surface = next((s for s in surfaces if '門' in s['objectName']), surfaces[0])
                    source = 'RECIPE'
                page = meta['info']['pages'][0]
                pw, ph = page.get('widthPx'), page.get('heightPx')
                # PDF dimensions establish aspect ratio only, never a fabricated raster DPI.
                aw, ah = (pw, ph) if pw and ph else (page.get('widthMm'), page.get('heightMm'))
                if meta['info']['type'] == 'PDF' and page.get('rotation') in (90, 270):
                    aw, ah = ah, aw
                placed = _fit_rect(box_w=surface['widthMm'], box_h=surface['heightMm'],
                                   art_w_px=aw, art_h_px=ah, fit=body.fit, anchor='CENTER')
                dpi = effective_dpi(pw, placed['widthMm'], ph, placed['heightMm'])
                policy = evaluate_placement_policy(surface, placed, dpi=dpi, protected=[placed])
                path = workspace / 'assets' / body.assetId / 'original.bin'
                preflight = artwork_preflight(path)
                result = {'id': str(uuid4()), 'assetId': body.assetId, 'surfaceSource': source,
                          'surface': surface, 'placement': placed, **policy,
                          'printReady': bool(policy['printReady'] and preflight['ok']),
                          'artworkPreflight': preflight, 'physicalPrintValidated': False}
                con.execute(
                    'INSERT INTO checks (key, fingerprint, result) VALUES (?, ?, ?)',
                    (body.idempotencyKey, fingerprint, json.dumps(result)),
                )
                return result
            except (print_assets.NotFoundError, KeyError) as exc:
                raise HTTPException(404, '找不到指定資料') from exc
            except (ArtworkError, ValueError, OSError, TypeError, IndexError) as exc:
                raise HTTPException(422, '資料格式無效或無法讀取') from exc
    return router
