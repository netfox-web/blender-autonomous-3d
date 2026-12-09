"""Tenant-scoped portfolio outcome imports, engineering ranks, and substitution hints.

Imports stay on disk under the tenant directory. Engineering ranks are not written
into ``PortfolioFactory.rankings`` (``/api/portfolio/.../rankings``). Substitution
advice never drafts a purchase request or a receipt, and this module never
registers a ``LIVE_PROVIDER``.
"""

from __future__ import annotations

import csv
import io
import json
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

from fox3d.ids import new_id, stable_hash
from fox3d.infra import utcnow
from fox3d.inventory import atomic_write_json, read_json
from fox3d.rdloop import (
    DemandRegistryV2,
    evidence_weighted_rank,
    experiment_lineage,
    finite_margin,
    import_outcomes,
    rank_margin,
    substitution_candidates,
)
from fox3d.release import safe_tenant_filename
from fox3d.storelock import process_lock

ALLOWED_SOURCES = frozenset({"FIXTURE", "MANUAL", "IMPORTED"})
MAX_OUTCOME_BODY_BYTES = 256 * 1024
MAX_OUTCOME_ROWS = 200
_MAX_KEY_LEN = 200
_MAX_WINDOW_LEN = 80
_MAX_ID_LEN = 200


class OutcomeRejected(Exception):
    def __init__(self, status: int, detail: str) -> None:
        super().__init__(detail)
        self.status = status
        self.detail = detail


@dataclass(frozen=True)
class ParsedOutcome:
    idempotency_key: str
    source: str
    fmt: str
    text: str
    product_version: Any
    release_id: str | None
    recipe_id: str | None
    window: str
    fingerprint: str


def demand_view() -> dict[str, Any]:
    """Read the default registry. Do not register a live market provider."""
    signal = DemandRegistryV2().signal(kind="portfolio")
    label = signal.get("label")
    if label == "LIVE_PROVIDER":
        label = "UNAVAILABLE"
    return {
        "demandLabel": label,
        "market": "MARKET_UNVERIFIED",
        "demandReal": False,
        "liveProvider": False,
    }


def _media_type(content_type: str) -> str:
    return content_type.split(";", 1)[0].strip().lower()


def _reject_format() -> OutcomeRejected:
    return OutcomeRejected(422, "JSON 或 CSV 格式不正確")


def _require_source(value: Any) -> str:
    if not isinstance(value, str) or value not in ALLOWED_SOURCES:
        raise OutcomeRejected(422, "來源只允許 FIXTURE、MANUAL、IMPORTED")
    return value


def _require_key(value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        raise OutcomeRejected(422, "idempotencyKey 必填")
    text = value.strip()
    if len(text) > _MAX_KEY_LEN:
        raise OutcomeRejected(422, "idempotencyKey 過長")
    return text


def _require_window(value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        raise OutcomeRejected(422, "window 必填")
    text = value.strip()
    if len(text) > _MAX_WINDOW_LEN:
        raise OutcomeRejected(422, "window 過長")
    return text


def _optional_id(value: Any, name: str) -> str | None:
    if value is None or value == "":
        return None
    if not isinstance(value, str):
        raise OutcomeRejected(422, f"{name} 須為字串")
    text = value.strip()
    if not text:
        return None
    if len(text) > _MAX_ID_LEN:
        raise OutcomeRejected(422, f"{name} 過長")
    return text


def _optional_version(value: Any) -> Any:
    if value is None or value == "":
        return None
    if isinstance(value, bool) or isinstance(value, dict | list):
        raise OutcomeRejected(422, "productVersion 格式不正確")
    if isinstance(value, float) and not math.isfinite(value):
        raise OutcomeRejected(422, "productVersion 格式不正確")
    if isinstance(value, str):
        if len(value) > _MAX_WINDOW_LEN:
            raise OutcomeRejected(422, "productVersion 過長")
        return value
    if isinstance(value, int | float):
        return value
    raise OutcomeRejected(422, "productVersion 格式不正確")


def _decode(raw: bytes) -> str:
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise _reject_format() from exc


def _check_json_rows(text: str) -> str:
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        raise _reject_format() from exc
    parsed = payload.get("items") if isinstance(payload, dict) else payload
    if not isinstance(parsed, list):
        raise _reject_format()
    if len(parsed) > MAX_OUTCOME_ROWS:
        raise OutcomeRejected(422, "列數超過上限")
    for row in parsed:
        if not isinstance(row, dict):
            raise _reject_format()
    _require_margins(parsed)
    return json.dumps(parsed, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _check_csv_rows(text: str) -> str:
    if "\x00" in text:
        raise _reject_format()
    try:
        table = list(csv.reader(io.StringIO(text)))
    except csv.Error as exc:
        raise _reject_format() from exc
    if not table or not any(cell.strip() for cell in table[0]):
        raise _reject_format()
    data = table[1:]
    if data and data[-1] == []:
        data = data[:-1]
    width = len(table[0])
    for row in data:
        if len(row) != width:
            raise _reject_format()
    if len(data) > MAX_OUTCOME_ROWS:
        raise OutcomeRejected(422, "列數超過上限")
    try:
        records = list(csv.DictReader(io.StringIO(text)))
    except csv.Error as exc:
        raise _reject_format() from exc
    _require_margins(records)
    return text


def _finish(
    *,
    key: str,
    source: str,
    fmt: str,
    text: str,
    product_version: Any,
    release_id: str | None,
    recipe_id: str | None,
    window: str,
) -> ParsedOutcome:
    if fmt == "csv":
        canonical = _check_csv_rows(text)
    else:
        canonical = _check_json_rows(text)
        fmt = "json"
    fingerprint = stable_hash(
        {
            "source": source,
            "fmt": fmt,
            "text": canonical,
            "productVersion": product_version,
            "releaseId": release_id,
            "recipeId": recipe_id,
            "window": window,
        }
    )
    return ParsedOutcome(
        idempotency_key=key,
        source=source,
        fmt=fmt,
        text=canonical,
        product_version=product_version,
        release_id=release_id,
        recipe_id=recipe_id,
        window=window,
        fingerprint=fingerprint,
    )


def _from_mapping(body: dict[str, Any], *, header_tenant: str) -> ParsedOutcome:
    body_tid = body.get("tenantId")
    if body_tid is not None and body_tid != "":
        if not isinstance(body_tid, str):
            raise OutcomeRejected(422, "body tenantId must be a string")
        if body_tid != header_tenant:
            raise OutcomeRejected(403, "body tenantId does not match X-Tenant-Id")
    key = _require_key(body.get("idempotencyKey"))
    source = _require_source(body.get("source"))
    window = _require_window(body.get("window"))
    product_version = _optional_version(body.get("productVersion"))
    release_id = _optional_id(body.get("releaseId"), "releaseId")
    recipe_id = _optional_id(body.get("recipeId"), "recipeId")
    fmt = body.get("format")
    if fmt is not None and (not isinstance(fmt, str) or fmt not in {"json", "csv"}):
        raise OutcomeRejected(422, "format 只允許 json 或 csv")
    has_items = "items" in body
    has_text = "text" in body
    has_csv = "csv" in body
    has_json = "json" in body
    chosen = sum(1 for flag in (has_items, has_text, has_csv, has_json) if flag)
    if chosen != 1:
        raise OutcomeRejected(422, "請提供 JSON 或 CSV 其中一種內容")
    if has_items:
        if fmt == "csv":
            raise OutcomeRejected(422, "JSON 或 CSV 格式不正確")
        items = body.get("items")
        if not isinstance(items, list):
            raise _reject_format()
        try:
            text = json.dumps(items, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        except (TypeError, ValueError) as exc:
            raise _reject_format() from exc
        use_fmt = "json"
    elif has_csv:
        if not isinstance(body.get("csv"), str) or fmt == "json":
            raise _reject_format()
        text = body["csv"]
        use_fmt = "csv"
    elif has_json:
        if not isinstance(body.get("json"), str) or fmt == "csv":
            raise _reject_format()
        text = body["json"]
        use_fmt = "json"
    else:
        if not isinstance(body.get("text"), str):
            raise _reject_format()
        text = body["text"]
        use_fmt = "csv" if fmt == "csv" else "json"
    return _finish(
        key=key,
        source=source,
        fmt=use_fmt,
        text=text,
        product_version=product_version,
        release_id=release_id,
        recipe_id=recipe_id,
        window=window,
    )


def parse_outcome_upload(
    *,
    content_type: str,
    raw: bytes,
    header_tenant: str,
    query_key: str | None,
    query_source: str | None,
    query_window: str | None,
    query_product_version: str | None,
    query_release_id: str | None,
    query_recipe_id: str | None,
) -> ParsedOutcome:
    if not raw.strip():
        raise OutcomeRejected(422, "JSON 或 CSV 格式不正確")
    if _media_type(content_type) == "text/csv":
        return _finish(
            key=_require_key(query_key),
            source=_require_source(query_source),
            fmt="csv",
            text=_decode(raw),
            product_version=_optional_version(query_product_version),
            release_id=_optional_id(query_release_id, "releaseId"),
            recipe_id=_optional_id(query_recipe_id, "recipeId"),
            window=_require_window(query_window),
        )
    try:
        payload = json.loads(_decode(raw))
    except OutcomeRejected:
        raise
    except json.JSONDecodeError as exc:
        raise _reject_format() from exc
    if not isinstance(payload, dict):
        raise _reject_format()
    return _from_mapping(payload, header_tenant=header_tenant)


def _as_dict(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return cast(dict[str, Any], value)
    return {}


def _zero(value: Any) -> float:
    if isinstance(value, bool) or value is None:
        return 0.0
    if isinstance(value, int | float):
        number = float(value)
        return number if math.isfinite(number) else 0.0
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return 0.0
        try:
            number = float(text)
        except ValueError:
            return 0.0
        return number if math.isfinite(number) else 0.0
    return 0.0


def _metrics(rec: dict[str, Any]) -> dict[str, float]:
    dfm = _as_dict(rec.get("dfm"))
    commercial = _as_dict(rec.get("commercial"))
    sku = _as_dict(rec.get("sku"))
    nesting = _as_dict(sku.get("nesting"))
    util = dfm.get("utilization")
    if util is None:
        util = nesting.get("utilizationRatio")
    scrap = dfm.get("trueWasteRatio")
    if scrap is None:
        scrap = dfm.get("trueScrap")
    if scrap is None:
        scrap = nesting.get("trueWasteRatio")
    margin = commercial.get("grossMargin")
    if margin is None:
        margin = commercial.get("estimatedMargin")
    return {
        "materialUtilization": _zero(util),
        "trueScrap": _zero(scrap),
        "estimatedMargin": _zero(margin),
    }


def _version_token(value: Any) -> tuple[str, str] | None:
    if isinstance(value, bool) or value is None:
        return None
    number: float
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            number = float(text)
        except ValueError:
            return ("s", text)
    elif isinstance(value, int | float):
        number = float(value)
    else:
        return None
    if not math.isfinite(number):
        return None
    if number.is_integer():
        return ("n", str(int(number)))
    return ("n", format(number, ".12g"))


def _text_token(value: Any) -> tuple[str, str] | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    return ("s", text)


def _candidate_version(rec: dict[str, Any]) -> Any:
    spec_raw = rec.get("spec")
    spec: dict[str, Any] = spec_raw if isinstance(spec_raw, dict) else {}
    for value in (rec.get("productVersion"), spec.get("productVersion"), spec.get("revision")):
        if value is None or value == "":
            continue
        if _version_token(value) is None:
            continue
        return value
    return None


def _candidate_text(rec: dict[str, Any], *keys: str) -> str | None:
    for key in keys:
        token = _text_token(rec.get(key))
        if token is not None:
            return token[1]
    return None


_Lineage = tuple[tuple[str, str] | None, tuple[str, str] | None, tuple[str, str] | None, tuple[str, str] | None]


def _candidate_lineage(candidate: dict[str, Any]) -> _Lineage:
    return (
        _version_token(candidate.get("productVersion")),
        _text_token(candidate.get("releaseId")),
        _text_token(candidate.get("recipeId")),
        _text_token(candidate.get("window")),
    )


def _outcome_lineage(row: dict[str, Any]) -> _Lineage:
    lineage_raw = row.get("lineage")
    lineage: dict[str, Any] = lineage_raw if isinstance(lineage_raw, dict) else {}
    version = lineage.get("productVersion")
    if version is None or version == "":
        version = row.get("productVersion")
    release = lineage.get("publicationRelease")
    if _text_token(release) is None:
        release = row.get("releaseId")
    recipe = lineage.get("recipeId")
    window = lineage.get("outcomeWindow")
    if window is None or window == "":
        window = row.get("timeWindow")
    if window is None or window == "":
        window = row.get("window")
    return (_version_token(version), _text_token(release), _text_token(recipe), _text_token(window))


def _lineage_fits(candidate: _Lineage, outcome: _Lineage) -> bool:
    return all(wanted is None or wanted == found for wanted, found in zip(candidate, outcome, strict=True))


def _compatible_market_rows(candidate: dict[str, Any], outcomes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return one real outcome whose lineage fits the candidate.

    Dimensions the candidate specifies (productVersion, release, recipe, window) must
    match. Several lineages or margins for one SKU are a conflict and are not mixed,
    in either import order.
    """
    sku = str(candidate.get("productId") or candidate.get("skuId") or "")
    if not sku:
        return []
    wanted = _candidate_lineage(candidate)
    usable: list[dict[str, Any]] = []
    margins: list[float] = []
    for row in outcomes:
        if not isinstance(row, dict) or not row.get("realMarketData"):
            continue
        if str(row.get("skuId")) != sku:
            continue
        margin = rank_margin(row.get("margin"))
        if margin is None or not _lineage_fits(wanted, _outcome_lineage(row)):
            continue
        usable.append(row)
        margins.append(margin)
    if not usable:
        return []
    if len({_outcome_lineage(row) for row in usable}) != 1 or len(set(margins)) != 1:
        return []
    return [usable[0]]


_INELIGIBLE_RANK_STATES = frozenset({"REJECTED_DFM", "NEEDS_INPUT", "SUPERSEDED"})


def _rank_fields(value: Any) -> dict[str, Any] | None:
    """Object fields for the ranking gate. Missing is empty; any other shape is unreadable."""
    if not value:
        return {}
    if isinstance(value, dict):
        return cast(dict[str, Any], value)
    return None


def _engineering_eligible(rec: dict[str, Any]) -> bool:
    """Admit a row the same way PortfolioFactory.rank admits a competitive score.

    Rejected, needs-input, and superseded designs stay out, as do rows that are
    not engineering-valid, not conservation-valid, or marked with a stale cost.
    """
    dfm = _rank_fields(rec.get("dfm"))
    commercial = _rank_fields(rec.get("commercial"))
    if dfm is None or commercial is None:
        return False
    if rec.get("state") in _INELIGIBLE_RANK_STATES:
        return False
    if not dfm.get("engineeringOk") or not dfm.get("conservationOk"):
        return False
    if commercial.get("stale"):
        return False
    return True


def map_candidate(rec: dict[str, Any]) -> dict[str, Any]:
    metrics = _metrics(rec)
    product_id = rec.get("productId") if rec.get("productId") is not None else rec.get("skuId")
    sku = "" if product_id is None else str(product_id)
    mapped: dict[str, Any] = {
        "candidateId": rec.get("candidateId"),
        "productId": product_id,
        "skuId": sku,
        "kind": str(rec.get("kind") or ""),
        "materialUtilization": metrics["materialUtilization"],
        "trueScrap": metrics["trueScrap"],
        "estimatedMargin": metrics["estimatedMargin"],
    }
    version = _candidate_version(rec)
    if version is not None:
        mapped["productVersion"] = version
    release = _candidate_text(rec, "releaseId", "publicationRelease")
    if release is not None:
        mapped["releaseId"] = release
    recipe = _candidate_text(rec, "recipeId")
    if recipe is not None:
        mapped["recipeId"] = recipe
    window = _candidate_text(rec, "window", "timeWindow", "outcomeWindow")
    if window is not None:
        mapped["window"] = window
    return mapped


def _attach_lineage(
    rows: list[dict[str, Any]],
    *,
    product_version: Any,
    release_id: str | None,
    recipe_id: str | None,
    window: str,
) -> None:
    for row in rows:
        version = row.get("productVersion")
        if version is None or version == "":
            version = product_version
        row_window = row.get("timeWindow")
        if isinstance(row_window, str) and row_window.strip():
            used_window = row_window.strip()
        else:
            used_window = window
        row["lineage"] = experiment_lineage(
            product_version=version,
            release_id=release_id,
            recipe_id=recipe_id,
            window=used_window,
        )
        row["market"] = "MARKET_UNVERIFIED"
        row["demandReal"] = False


def _require_margins(rows: list[Any]) -> None:
    for row in rows:
        if not isinstance(row, dict) or "margin" not in row:
            continue
        value = row.get("margin")
        if value is None:
            continue
        if finite_margin(value) is None:
            raise OutcomeRejected(422, "margin 須為有限數字")


def _require_thickness(value: Any) -> float:
    if isinstance(value, bool) or value is None:
        raise OutcomeRejected(422, "thickness 須為數字")
    if isinstance(value, str):
        text = value.strip()
        try:
            number = float(text)
        except ValueError as exc:
            raise OutcomeRejected(422, "thickness 須為數字") from exc
    elif isinstance(value, int | float):
        number = float(value)
    else:
        raise OutcomeRejected(422, "thickness 須為數字")
    if not math.isfinite(number) or number < 0:
        raise OutcomeRejected(422, "thickness 須為數字")
    return number


class PortfolioOutcomeBook:
    def __init__(self, root: Path) -> None:
        self.root = Path(root)

    def _base(self) -> Path:
        base = self.root / "portfolio_outcomes"
        if base.is_symlink():
            raise OutcomeRejected(500, "結果帳無法寫入")
        base.mkdir(parents=True, exist_ok=True)
        return base

    def _folder(self, tenant_id: str) -> Path:
        base = self._base()
        folder = base / safe_tenant_filename(tenant_id)
        if folder.is_symlink():
            raise OutcomeRejected(500, "結果帳無法寫入")
        folder.mkdir(parents=True, exist_ok=True)
        if not folder.resolve().is_relative_to(base.resolve()):
            raise OutcomeRejected(500, "結果帳無法寫入")
        return folder

    def _path(self, tenant_id: str) -> Path:
        path = self._folder(tenant_id) / "outcomes.json"
        if path.is_symlink():
            raise OutcomeRejected(500, "結果帳無法讀取")
        return path

    def _lock(self, tenant_id: str) -> Any:
        return process_lock(self._folder(tenant_id) / "outcomes.lock")

    def _empty(self, tenant_id: str) -> dict[str, Any]:
        return {"tenantId": tenant_id, "outcomes": [], "rankings": [], "idem": {}}

    def _load(self, tenant_id: str) -> dict[str, Any]:
        path = self._path(tenant_id)
        try:
            payload = read_json(path)
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise OutcomeRejected(500, "結果帳無法讀取") from exc
        if payload is None:
            return self._empty(tenant_id)
        if not isinstance(payload, dict) or payload.get("tenantId") not in (None, tenant_id):
            raise OutcomeRejected(500, "結果帳無法讀取")
        outcomes = [row for row in payload.get("outcomes") or [] if isinstance(row, dict) and row.get("tenantId") == tenant_id]
        rankings = [row for row in payload.get("rankings") or [] if isinstance(row, dict) and row.get("tenantId") == tenant_id]
        idem_raw = _as_dict(payload.get("idem"))
        idem: dict[str, Any] = {}
        known = {str(row.get("importId")) for row in outcomes}
        for key, entry in idem_raw.items():
            if not isinstance(key, str) or not isinstance(entry, dict):
                continue
            import_id = entry.get("importId")
            fingerprint = entry.get("fingerprint")
            if isinstance(import_id, str) and import_id in known and isinstance(fingerprint, str):
                idem[key] = {"importId": import_id, "fingerprint": fingerprint}
        return {"tenantId": tenant_id, "outcomes": outcomes, "rankings": rankings, "idem": idem}

    def _save(self, tenant_id: str, payload: dict[str, Any]) -> None:
        try:
            atomic_write_json(self._path(tenant_id), payload)
        except OSError as exc:
            raise OutcomeRejected(500, "結果帳無法寫入") from exc

    def import_batch(self, tenant_id: str, parsed: ParsedOutcome) -> dict[str, Any]:
        with self._lock(tenant_id):
            store = self._load(tenant_id)
            existing = store["idem"].get(parsed.idempotency_key)
            if isinstance(existing, dict):
                if existing.get("fingerprint") != parsed.fingerprint:
                    raise OutcomeRejected(409, "idempotencyKey 已用於不同內容")
                found = self._outcome_by_id(store, str(existing.get("importId")))
                if found is None:
                    raise OutcomeRejected(409, "idempotencyKey 已用於不同內容")
                return found
            try:
                rows = import_outcomes(parsed.text, fmt=parsed.fmt, source=parsed.source)
            except ValueError as exc:
                raise _reject_format() from exc
            _require_margins(rows)
            if len(rows) > MAX_OUTCOME_ROWS:
                raise OutcomeRejected(422, "列數超過上限")
            _attach_lineage(
                rows,
                product_version=parsed.product_version,
                release_id=parsed.release_id,
                recipe_id=parsed.recipe_id,
                window=parsed.window,
            )
            view = demand_view()
            record: dict[str, Any] = {
                "importId": new_id(),
                "tenantId": tenant_id,
                "idempotencyKey": parsed.idempotency_key,
                "source": parsed.source,
                "format": parsed.fmt,
                "productVersion": parsed.product_version,
                "releaseId": parsed.release_id,
                "recipeId": parsed.recipe_id,
                "window": parsed.window,
                "rows": rows,
                "createdAt": utcnow().isoformat(),
                **view,
            }
            store["outcomes"].append(record)
            store["idem"][parsed.idempotency_key] = {
                "importId": record["importId"],
                "fingerprint": parsed.fingerprint,
            }
            self._save(tenant_id, store)
            return record

    def list_outcomes(self, tenant_id: str, *, offset: int, limit: int) -> dict[str, Any]:
        with self._lock(tenant_id):
            store = self._load(tenant_id)
        rows = sorted(store["outcomes"], key=lambda row: (str(row.get("createdAt") or ""), str(row.get("importId") or "")))
        view = demand_view()
        return {
            "items": rows[offset : offset + limit],
            "total": len(rows),
            "offset": offset,
            "limit": limit,
            **view,
        }

    def get_outcome(self, tenant_id: str, import_id: str) -> dict[str, Any]:
        with self._lock(tenant_id):
            store = self._load(tenant_id)
        found = self._outcome_by_id(store, import_id)
        if found is None:
            raise OutcomeRejected(404, "找不到匯入結果")
        return found

    @staticmethod
    def _outcome_by_id(store: dict[str, Any], import_id: str) -> dict[str, Any] | None:
        for row in store["outcomes"]:
            if row.get("importId") == import_id and isinstance(row, dict):
                return row
        return None

    def _flat_outcomes(self, store: dict[str, Any], tenant_id: str) -> list[dict[str, Any]]:
        flat: list[dict[str, Any]] = []
        for batch in store["outcomes"]:
            if batch.get("tenantId") != tenant_id or batch.get("source") not in ALLOWED_SOURCES:
                continue
            rows = batch.get("rows")
            if not isinstance(rows, list):
                continue
            for row in rows:
                if isinstance(row, dict):
                    flat.append(row)
        return flat

    def rank(self, platform: Any, tenant_id: str, portfolio_id: str | None) -> dict[str, Any]:
        factory = platform.portfolio
        candidates: list[dict[str, Any]] = []
        if portfolio_id:
            try:
                factory.get_intent(portfolio_id, tenant_id=tenant_id)
            except KeyError as exc:
                raise OutcomeRejected(404, "找不到組合") from exc
            except PermissionError as exc:
                raise OutcomeRejected(404, "找不到組合") from exc
        for rec in factory.candidates.values():
            if not isinstance(rec, dict) or rec.get("tenantId") != tenant_id:
                continue
            if portfolio_id and rec.get("portfolioId") != portfolio_id:
                continue
            if not _engineering_eligible(rec):
                continue
            candidates.append(map_candidate(rec))
        with self._lock(tenant_id):
            store = self._load(tenant_id)
            outcomes = self._flat_outcomes(store, tenant_id)
            ranked_rows: list[dict[str, Any]] = []
            for candidate in candidates:
                result = evidence_weighted_rank([candidate], _compatible_market_rows(candidate, outcomes))
                for row in result.get("ranked") or []:
                    if isinstance(row, dict):
                        ranked_rows.append(row)
            ranked_rows.sort(key=lambda row: (-(row.get("rankScore") or 0), str(row.get("kind") or "")))
            market_used = any(row.get("rankSource") == "ENGINEERING+MARKET" for row in ranked_rows)
            view = demand_view()
            record: dict[str, Any] = {
                "rankingId": new_id(),
                "tenantId": tenant_id,
                "portfolioId": portfolio_id,
                "ranked": ranked_rows,
                "marketUsed": market_used,
                "createdAt": utcnow().isoformat(),
                **view,
            }
            store["rankings"].append(record)
            self._save(tenant_id, store)
            return record

    def get_ranking(self, tenant_id: str, ranking_id: str) -> dict[str, Any]:
        with self._lock(tenant_id):
            store = self._load(tenant_id)
        for row in store["rankings"]:
            if row.get("rankingId") == ranking_id:
                return row
        raise OutcomeRejected(404, "找不到排名")

    def substitutions(self, platform: Any, tenant_id: str, body: dict[str, Any]) -> dict[str, Any]:
        if "tenantId" in body and body.get("tenantId") not in (None, "", tenant_id):
            raw_tid = body.get("tenantId")
            if not isinstance(raw_tid, str):
                raise OutcomeRejected(422, "body tenantId must be a string")
            raise OutcomeRejected(403, "body tenantId does not match X-Tenant-Id")
        thickness = _require_thickness(body.get("thickness"))
        material = body.get("material") if "material" in body else ""
        if material is None:
            material = ""
        if not isinstance(material, str):
            raise OutcomeRejected(422, "material 須為字串")
        if len(material) > _MAX_ID_LEN:
            raise OutcomeRejected(422, "material 過長")
        snapshots: list[dict[str, Any]] = []
        for lot in platform.lots.list(tenant_id=tenant_id):
            if not isinstance(lot, dict) or lot.get("tenantId") != tenant_id:
                continue
            cost = _as_dict(lot.get("configCostSnapshot"))
            snapshots.append(
                {
                    "snapshotId": lot.get("lotId"),
                    "thickness": lot.get("thickness"),
                    "price": cost.get("costPerSheet"),
                    "material": lot.get("material"),
                }
            )
        result = substitution_candidates({"thickness": thickness, "material": material}, snapshots)
        alternatives = result.get("alternatives")
        if isinstance(alternatives, list):
            for alt, snap in zip(alternatives, snapshots, strict=False):
                if isinstance(alt, dict):
                    alt["material"] = snap.get("material")
        result["tenantId"] = tenant_id
        result.update(demand_view())
        return result
