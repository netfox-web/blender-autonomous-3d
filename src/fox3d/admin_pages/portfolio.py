"""Admin page: KD SKU portfolio planning, plus tenant outcome imports."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, NoReturn

import anyio
from fastapi import APIRouter, Body, Header, HTTPException, Query, Request

from fox3d.admin_pages import page_response
from fox3d.portfolio_api import _require_body, _require_tenant, _tenant
from fox3d.portfolio_outcomes import (
    MAX_OUTCOME_BODY_BYTES,
    OutcomeRejected,
    PortfolioOutcomeBook,
    parse_outcome_upload,
)

FEATURES = {"portfolio": "/admin/portfolio"}


def _book(provider: Callable[[], Any]) -> PortfolioOutcomeBook:
    return PortfolioOutcomeBook(provider().root)


def _raise_rejected(exc: OutcomeRejected) -> NoReturn:
    raise HTTPException(exc.status, exc.detail) from exc


def router(provider: Callable[[], Any]) -> APIRouter:
    r = APIRouter()

    @r.get("/admin/portfolio")
    def portfolio_page() -> Any:
        return page_response("portfolio")

    @r.post("/api/pages/portfolio/outcomes")
    async def post_outcomes(
        request: Request,
        idempotencyKey: str | None = Query(default=None),
        source: str | None = Query(default=None),
        window: str | None = Query(default=None),
        productVersion: str | None = Query(default=None),
        releaseId: str | None = Query(default=None),
        recipeId: str | None = Query(default=None),
        x_tenant_id: str | None = Header(default=None),
    ) -> dict[str, Any]:
        tid = _tenant(x_tenant_id)
        raw = bytearray()
        async for chunk in request.stream():
            raw.extend(chunk)
            if len(raw) > MAX_OUTCOME_BODY_BYTES:
                raise HTTPException(413, "匯入內容超過大小上限")
        try:
            parsed = parse_outcome_upload(
                content_type=request.headers.get("content-type") or "",
                raw=bytes(raw),
                header_tenant=tid,
                query_key=idempotencyKey,
                query_source=source,
                query_window=window,
                query_product_version=productVersion,
                query_release_id=releaseId,
                query_recipe_id=recipeId,
            )
            book = _book(provider)
            # File lock and import run off the event loop so concurrent requests can queue.
            return await anyio.to_thread.run_sync(book.import_batch, tid, parsed)
        except OutcomeRejected as exc:
            _raise_rejected(exc)

    @r.get("/api/pages/portfolio/outcomes")
    def list_outcomes(
        offset: int = Query(default=0, ge=0),
        limit: int = Query(default=50, ge=1, le=100),
        x_tenant_id: str | None = Header(default=None),
    ) -> dict[str, Any]:
        tid = _tenant(x_tenant_id)
        try:
            return _book(provider).list_outcomes(tid, offset=offset, limit=limit)
        except OutcomeRejected as exc:
            _raise_rejected(exc)

    @r.get("/api/pages/portfolio/outcomes/{import_id}")
    def get_outcome(import_id: str, x_tenant_id: str | None = Header(default=None)) -> dict[str, Any]:
        tid = _tenant(x_tenant_id)
        try:
            return _book(provider).get_outcome(tid, import_id)
        except OutcomeRejected as exc:
            _raise_rejected(exc)

    @r.post("/api/pages/portfolio/rankings")
    def post_ranking(
        payload: Any = Body(default=None),
        x_tenant_id: str | None = Header(default=None),
    ) -> dict[str, Any]:
        body = _require_body(payload)
        tid = _require_tenant(x_tenant_id, body)
        portfolio_id = body.get("portfolioId")
        if portfolio_id is None or portfolio_id == "":
            selected: str | None = None
        elif isinstance(portfolio_id, str) and portfolio_id.strip():
            selected = portfolio_id.strip()
        else:
            raise HTTPException(422, "portfolioId 須為字串")
        try:
            # Reads candidates already stored for this tenant. Does not call PortfolioFactory.rank,
            # so nothing is written to /api/portfolio/.../rankings.
            return _book(provider).rank(provider(), tid, selected)
        except OutcomeRejected as exc:
            _raise_rejected(exc)

    @r.get("/api/pages/portfolio/rankings/{ranking_id}")
    def get_ranking(ranking_id: str, x_tenant_id: str | None = Header(default=None)) -> dict[str, Any]:
        tid = _tenant(x_tenant_id)
        try:
            return _book(provider).get_ranking(tid, ranking_id)
        except OutcomeRejected as exc:
            _raise_rejected(exc)

    @r.post("/api/pages/portfolio/substitutions")
    def post_substitutions(
        payload: Any = Body(default=None),
        x_tenant_id: str | None = Header(default=None),
    ) -> dict[str, Any]:
        body = _require_body(payload)
        tid = _require_tenant(x_tenant_id, body)
        try:
            return _book(provider).substitutions(provider(), tid, body)
        except OutcomeRejected as exc:
            _raise_rejected(exc)

    return r
