"""In-process adapters that mirror FoxStudio + Fleet Console contracts.

Production wires these protocols to Postgres/MinIO/HTTP. Tests and local
dev use the memory implementations. The engine never reimplements a second
scheduler — it *calls* these ports.
"""

from __future__ import annotations

import builtins
import copy
import os
import secrets
import threading
import time
import unicodedata
from contextlib import nullcontext
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fox3d.ids import new_id, sha256_bytes, stable_hash
from fox3d.jobs import JobStatus
from fox3d.render_store import RenderStore
from fox3d.storelock import FileLock

ALLOWED_TRANSITIONS: dict[str, frozenset[str]] = {
    "blocked": frozenset({"queued", "cancel_requested", "skipped", "expired"}),
    "queued": frozenset({"reserved", "leased", "cancel_requested", "expired", "blocked"}),
    "reserved": frozenset({"dispatched", "running", "retry_scheduled", "cancel_requested", "failed", "queued", "blocked"}),
    "dispatched": frozenset({"running", "retry_scheduled", "cancel_requested", "failed", "queued", "blocked"}),
    "leased": frozenset({"running", "reserved", "dispatched", "retry_scheduled", "cancel_requested", "failed", "queued"}),
    "running": frozenset(
        {
            "rendering",
            "uploading",
            "waiting_approval",
            "retry_scheduled",
            "cancel_requested",
            "failed",
            "succeeded",
            "completed",
            "blocked",
        }
    ),
    "rendering": frozenset(
        {"uploading", "retry_scheduled", "cancel_requested", "failed", "blocked", "completed"}
    ),
    "uploading": frozenset({"completed", "succeeded", "retry_scheduled", "cancel_requested", "failed"}),
    "waiting_approval": frozenset({"queued", "cancel_requested", "expired", "succeeded", "completed"}),
    "retry_scheduled": frozenset({"reserved", "leased", "queued", "cancel_requested", "expired"}),
    "cancel_requested": frozenset({"cancelled"}),
    "cancelled": frozenset(),
    "failed": frozenset(),
    "skipped": frozenset(),
    "succeeded": frozenset(),
    "completed": frozenset(),
    "expired": frozenset(),
}


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def retry_delay_seconds(attempt_count: int, *, base_seconds: float = 5.0, maximum_seconds: float = 300.0) -> float:
    """Same capped exponential as FoxStudio foxworker.backoff."""
    if attempt_count < 1:
        raise ValueError("attempt_count must be at least 1")
    return min(maximum_seconds, base_seconds * (2 ** (attempt_count - 1)))


class TransitionError(ValueError):
    pass


def transition(current: str, target: str) -> str:
    if target not in ALLOWED_TRANSITIONS.get(current, frozenset()):
        raise TransitionError(f"illegal job transition: {current} -> {target}")
    return target


# ---------------------------------------------------------------------------
# Compute / capability / model / recipe registries
# ---------------------------------------------------------------------------

class AdministrativeDisable(ValueError):
    """Drain cannot clear an administrative disable. Resume is the only way back."""


@dataclass
class ComputeNode:
    target_key: str
    name: str
    status: str = "offline"  # online|offline|draining|degraded|disabled
    capabilities: dict[str, Any] = field(default_factory=dict)
    telemetry: dict[str, Any] = field(default_factory=dict)
    last_heartbeat_at: datetime | None = None
    gpus: list[dict[str, Any]] = field(default_factory=list)
    reserved_vram_gb: float = 0.0
    # Set only by control("disable") and cleared only by control("resume").
    # Heartbeat offline uses status "offline" and does not set this flag.
    admin_disabled: bool = False
    owner_tenant: str | None = None


class ComputeRegistry:
    def __init__(self) -> None:
        self._nodes: dict[str, ComputeNode] = {}
        self._lock = threading.Lock()

    def upsert_heartbeat(self, node: ComputeNode) -> ComputeNode:
        with self._lock:
            existing = self._nodes.get(node.target_key)
            if existing is not None:
                # Ownership is fixed at first registration. A heartbeat or a later
                # register_node must not transfer the node to another tenant.
                if existing.owner_tenant is not None:
                    node.owner_tenant = existing.owner_tenant
                if existing.admin_disabled:
                    # Administrative disable outranks heartbeat online and re-registration.
                    node.admin_disabled = True
                    node.status = "disabled"
                elif existing.status in {"draining", "degraded"} and node.status == "online":
                    # Drain stays until an explicit resume (FoxStudio 0041).
                    node.status = existing.status
            node.last_heartbeat_at = utcnow()
            self._nodes[node.target_key] = node
            return node

    def get(self, target_key: str) -> ComputeNode | None:
        return self._nodes.get(target_key)

    def all(self) -> list[ComputeNode]:
        return list(self._nodes.values())

    def control(self, target_key: str, action: str, reason: str = "") -> ComputeNode:
        with self._lock:
            node = self._nodes[target_key]
            previous = "disabled" if node.admin_disabled else node.status
            if action == "drain":
                if node.admin_disabled:
                    raise AdministrativeDisable("administratively disabled")
                node.status = "draining"
            elif action == "disable":
                node.admin_disabled = True
                node.status = "disabled"
            elif action == "resume":
                node.admin_disabled = False
                node.status = "online"
            else:
                raise ValueError(f"unknown compute control: {action}")
            node.telemetry = {
                **node.telemetry,
                "lastControl": action,
                "reason": reason,
                "previousStatus": previous,
            }
            return node

    def touch_heartbeats(self) -> None:
        """Refresh liveness for already-registered nodes without a full re-probe.

        In production a separate worker process re-heartbeats continuously; this
        package's scheduler and local worker share one process, so the platform
        touches its own nodes right before placement instead of going stale.
        """
        now = utcnow()
        for node in self._nodes.values():
            if node.last_heartbeat_at is not None:
                node.last_heartbeat_at = now

    def mark_offline_stale(self, *, max_age_seconds: float = 60.0) -> list[str]:
        now = utcnow()
        recovered: list[str] = []
        with self._lock:
            for node in self._nodes.values():
                if node.admin_disabled:
                    node.status = "disabled"
                    continue
                if node.last_heartbeat_at is None:
                    continue
                age = (now - node.last_heartbeat_at).total_seconds()
                if age > max_age_seconds and node.status == "online":
                    node.status = "offline"
                    recovered.append(node.target_key)
        return recovered


class CapabilityRegistry:
    def __init__(self) -> None:
        self._by_node: dict[str, set[str]] = {}

    def declare(self, target_key: str, capabilities: list[str]) -> None:
        self._by_node[target_key] = set(capabilities)

    def nodes_with(self, capability: str) -> list[str]:
        return [key for key, caps in self._by_node.items() if capability in caps]


@dataclass
class ModelRecord:
    model_key: str
    kind: str
    provider: str
    version: str = "1"
    status: str = "active"
    metadata: dict[str, Any] = field(default_factory=dict)


class ModelRegistry:
    def __init__(self) -> None:
        self._models: dict[str, ModelRecord] = {}

    def register(self, model: ModelRecord) -> ModelRecord:
        self._models[model.model_key] = model
        return model

    def get(self, model_key: str) -> ModelRecord | None:
        return self._models.get(model_key)


RECIPE_TYPES = (
    "SCENE",
    "CAMERA",
    "LIGHTING",
    "MATERIAL",
    "ANIMATION",
    "PRODUCT",
    "FURNITURE",
    "PACKAGING",
    "RETAIL",
)

RECIPE_LIFECYCLE = ("EXPERIMENTAL", "CANDIDATE", "APPROVED", "PRODUCTION")


@dataclass
class Recipe:
    recipe_id: str
    recipe_key: str
    recipe_type: str
    version: int = 1
    status: str = "EXPERIMENTAL"
    tenant_id: str = "system"
    configuration: dict[str, Any] = field(default_factory=dict)
    score: float = 0.0
    usage_count: int = 0
    success_count: int = 0
    tags: list[str] = field(default_factory=list)
    compatible_capabilities: list[str] = field(default_factory=list)
    name: str = ""

    @property
    def success_rate(self) -> float:
        if self.usage_count == 0:
            return 0.0
        return self.success_count / self.usage_count


class RecipeRegistry:
    """Adapter over FoxStudio production_recipes — same versioning semantics."""

    def __init__(self) -> None:
        self._items: dict[str, Recipe] = {}

    def upsert(self, recipe: Recipe) -> Recipe:
        existing = self._items.get(recipe.recipe_id)
        if existing and existing.status == "PRODUCTION" and recipe.status == "PRODUCTION":
            # Research must never clobber a production recipe in place.
            raise ValueError("cannot overwrite PRODUCTION recipe; promote a new version")
        if existing and existing.recipe_key == recipe.recipe_key and existing.tenant_id == recipe.tenant_id:
            recipe.version = existing.version + 1
        self._items[recipe.recipe_id] = recipe
        return recipe

    def get(self, recipe_id: str) -> Recipe | None:
        return self._items.get(recipe_id)

    def find(self, *, tenant_id: str, recipe_type: str | None = None, status: str | None = None) -> list[Recipe]:
        out = []
        for recipe in self._items.values():
            if recipe.tenant_id not in {tenant_id, "system"}:
                continue
            if recipe_type and recipe.recipe_type != recipe_type:
                continue
            if status and recipe.status != status:
                continue
            out.append(recipe)
        return out

    def promote(self, recipe_id: str, to_status: str) -> Recipe:
        recipe = self._items[recipe_id]
        if recipe.status not in RECIPE_LIFECYCLE:
            raise ValueError(f"unknown recipe status: {recipe.status}")
        if to_status not in RECIPE_LIFECYCLE:
            raise ValueError(f"unknown recipe status: {to_status}")
        idx = RECIPE_LIFECYCLE.index(recipe.status)
        target = RECIPE_LIFECYCLE.index(to_status)
        if target < idx:
            raise ValueError("recipe lifecycle is forward-only")
        recipe.status = to_status
        return recipe

    def record_usage(self, recipe_id: str, *, success: bool) -> None:
        recipe = self._items.get(recipe_id)
        if not recipe:
            return
        recipe.usage_count += 1
        if success:
            recipe.success_count += 1


# ---------------------------------------------------------------------------
# DAM / tenant / operations / AI gateway
# ---------------------------------------------------------------------------

@dataclass
class DamObject:
    asset_id: str
    tenant_id: str
    kind: str
    path: str
    sha256: str
    metadata: dict[str, Any] = field(default_factory=dict)
    version: int = 1


# Reserved namespace for encoded path components. Safe names that already use
# this prefix are escaped so they cannot share a filename with an encoded
# value (``../x`` encodes as ``enc~+2e2e2f78``; a long unsafe SKU encodes as
# ``enc~=`` plus a lowercase SHA-256 digest).
_PATH_ENCODING_PREFIX = "enc~"
# Sits outside the base64url alphabet and is not "~". Legacy files are
# ``enc~`` plus base64url, and escaped literals are ``enc~~...``; neither
# case-folds onto ``enc~+`` plus lowercase hex.
_CASE_STABLE_MARK = "+"
# Outside base64url, "~", and "+". Digest names are ``enc~=`` plus lowercase
# SHA-256, so they cannot case-fold onto reversible hex, legacy base64url,
# or an escaped ``enc~~`` literal.
_DIGEST_MARK = "="
# Common single-component limit (Linux NAME_MAX / Windows filename component).
_FILENAME_MAX_BYTES = 255
# ``new_id()`` is a 36-character UUID. The 32-character asset id that already
# overflows under hex is shorter, so the UUID is the tighter budget. DAM stores
# ``{asset_id}_{component}.glb``.
_DAM_ASSET_ID_BUDGET = 36
_DAM_SEPARATOR_BUDGET = 1
_DAM_EXTENSION_BUDGET = len(".glb")
_MAX_ENCODED_COMPONENT_BYTES = (
    _FILENAME_MAX_BYTES
    - _DAM_ASSET_ID_BUDGET
    - _DAM_SEPARATOR_BUDGET
    - _DAM_EXTENSION_BUDGET
)


def _validate_path_component(value: str) -> None:
    if not value or value in {".", ".."} or any(
        c in "/\\" or unicodedata.category(c) == "Cc" for c in value
    ):
        raise ValueError("invalid path component")


def _reject_windows_path_component(value: str) -> None:
    """Raise when ``value`` is unsafe as a Windows filename, even with an extension.

    Colons are drive or alternate-data-stream syntax, and reserved device names
    stay reserved after a suffix such as ``.glb`` or ``.txt`` is appended.
    """
    device = value.split(".", 1)[0].rstrip(" .").upper()
    reserved = {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"}
    reserved.update(f"{prefix}{number}" for prefix in ("COM", "LPT")
                    for number in "123456789¹²³")
    if (any(c in '<>:"|?*' for c in value)
            or value.endswith((" ", ".")) or device in reserved):
        raise ValueError("invalid Windows path component")


def _escape_encoding_prefix(value: str) -> str | None:
    """Escape a literal ``enc~`` prefix, in any case, by doubling the tilde.

    ``enc~Li4veA`` becomes ``enc~~Li4veA`` and ``ENC~Li4veA`` becomes
    ``ENC~~Li4veA``. Encoded names stay ``enc~+`` plus lowercase hex, or
    ``enc~=`` plus a lowercase digest. Neither form contains ``~``, so the
    escaped form cannot match an encoded name even on a case-insensitive
    volume. Names outside the namespace are left unchanged.
    """
    prefix = _PATH_ENCODING_PREFIX
    if value[:len(prefix)].lower() != prefix:
        return None
    escaped = f"{value[:len(prefix)]}~{value[len(prefix):]}"
    _validate_path_component(escaped)
    _reject_windows_path_component(escaped)
    return escaped


def _encode_unsafe_path_component(value: str) -> str:
    """Encode ``value`` so distinct strings stay distinct after case folding.

    Base64url keeps case, so ``a/a`` (``enc~YS9h``) and ``a/G`` (``enc~YS9H``)
    are one filename on a case-insensitive volume. Lowercase hex uses only
    ``0-9a-f``. The ``+`` marker keeps that name off legacy base64url files
    and off the escaped ``enc~~`` form.

    Hex doubles the UTF-8 length. DAM stores ``{asset_id}_{component}.glb``,
    so a long SKU would pass 255 bytes and ``TwinStore.create`` would raise
    ``ENAMETOOLONG``. Those values use ``enc~=`` plus a lowercase SHA-256
    digest, which stays inside the budget and still has no case pair.
    """
    raw = value.encode("utf-8")
    prefix = _PATH_ENCODING_PREFIX
    reversible_len = len(prefix) + len(_CASE_STABLE_MARK) + 2 * len(raw)
    if reversible_len <= _MAX_ENCODED_COMPONENT_BYTES:
        stem = f"{prefix}{_CASE_STABLE_MARK}{raw.hex()}"
    else:
        stem = f"{prefix}{_DIGEST_MARK}{sha256_bytes(raw)}"
    _validate_path_component(stem)
    _reject_windows_path_component(stem)
    return stem


def safe_path_component(value: str) -> str:
    """Encode arbitrary user text as one filesystem path component.

    Names that are already one safe component are preserved, so existing
    export filenames stay valid. Unsafe text is lowercase-hex encoded under
    the ``enc~+`` prefix when that still leaves room for DAM's asset id and
    ``.glb``. Longer unsafe text uses ``enc~=`` plus a lowercase SHA-256
    digest. Both forms stay unique when the volume ignores case. A safe name
    that already begins with ``enc~`` is escaped instead of passed through,
    which keeps the mapping one-to-one.
    """
    try:
        _validate_path_component(value)
        _reject_windows_path_component(value)
        escaped = _escape_encoding_prefix(value)
        component = value if escaped is None else escaped
        if len(component.encode("utf-8")) > _MAX_ENCODED_COMPONENT_BYTES:
            # A safe name too long for ``{uuid}_{component}.glb`` would raise
            # ENAMETOOLONG at write time; store it under the digest form.
            return f"{_PATH_ENCODING_PREFIX}{_DIGEST_MARK}{sha256_bytes(value.encode('utf-8'))}"
        return component
    except ValueError:
        return _encode_unsafe_path_component(value)


def validate_tenant_id(tenant_id: str) -> str:
    _validate_path_component(tenant_id)
    if tenant_id != tenant_id.strip() or len(tenant_id) > 120 or tenant_id == "system":
        raise ValueError("invalid tenant ID")
    return tenant_id


class DAM:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.root.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._index: dict[str, DamObject] = {}
        self._store = RenderStore(root.parent / "render_core" / "assets")
        for record in self._store.read_all():
            obj = self._load_record(record)
            if obj is not None:
                self._index[obj.asset_id] = obj

    def _load_record(self, record: dict[str, Any]) -> DamObject | None:
        try:
            obj = DamObject(**record)
        except TypeError:
            return None
        if (
            not isinstance(obj.asset_id, str)
            or not isinstance(obj.tenant_id, str)
            or not isinstance(obj.kind, str)
            or not isinstance(obj.path, str)
            or not isinstance(obj.sha256, str)
            or not isinstance(obj.metadata, dict)
            or type(obj.version) is not int
        ):
            return None
        try:
            validate_tenant_id(obj.tenant_id)
            _validate_path_component(obj.kind)
            _validate_path_component(obj.asset_id)
            path = Path(obj.path)
            root_resolved = self.root.resolve()
            tenant_dir = root_resolved / obj.tenant_id
            expected_dir = tenant_dir / obj.kind
            if path.is_symlink() or tenant_dir.is_symlink() or expected_dir.is_symlink():
                return None
            resolved = path.resolve()
            if (
                not resolved.is_relative_to(root_resolved)
                or resolved.parent != expected_dir
                or not resolved.name.startswith(f"{obj.asset_id}_")
                or not resolved.is_file()
                or sha256_bytes(resolved.read_bytes()) != obj.sha256
            ):
                return None
        except (OSError, ValueError):
            return None
        return obj

    def put(
        self,
        *,
        tenant_id: str,
        kind: str,
        name: str,
        data: bytes,
        metadata: dict[str, Any] | None = None,
        asset_id: str | None = None,
    ) -> DamObject:
        validate_tenant_id(tenant_id)
        _validate_path_component(kind)
        _validate_path_component(name)
        asset_id = asset_id or new_id()
        _validate_path_component(asset_id)
        rel = Path(tenant_id) / kind / f"{asset_id}_{name}"
        dest = self.root / rel
        root_resolved = self.root.resolve()
        tenant_dir = root_resolved / tenant_id
        expected_dir = tenant_dir / kind
        if not dest.resolve().is_relative_to(root_resolved) or tenant_dir.is_symlink():
            raise ValueError("DAM path escapes root")
        dest.parent.mkdir(parents=True, exist_ok=True)
        if (
            tenant_dir.is_symlink()
            or expected_dir.is_symlink()
            or dest.is_symlink()
            or dest.resolve().parent != expected_dir
            or not dest.resolve().is_relative_to(root_resolved)
        ):
            raise ValueError("DAM path escapes root")
        temp = dest.with_name(f".dam.{secrets.token_hex(8)}.tmp")
        try:
            temp.write_bytes(data)
            os.replace(temp, dest)
        finally:
            if temp.exists():
                temp.unlink(missing_ok=True)
        obj = DamObject(
            asset_id=asset_id,
            tenant_id=tenant_id,
            kind=kind,
            path=str(dest),
            sha256=sha256_bytes(data),
            metadata=metadata or {},
        )
        self._store.write(tenant_id, asset_id, asdict(obj))
        with self._lock:
            self._index[asset_id] = obj
        return obj

    def get(self, asset_id: str, *, tenant_id: str) -> DamObject:
        validate_tenant_id(tenant_id)
        with self._lock:
            obj = self._index.get(asset_id)
            if obj is None:
                record = self._store.read(tenant_id, asset_id)
                if record is not None:
                    loaded = self._load_record(record)
                    if loaded is not None and loaded.asset_id == asset_id and loaded.tenant_id == tenant_id:
                        self._index[asset_id] = loaded
                        obj = loaded
            if obj is None:
                raise KeyError(asset_id)
            if obj.tenant_id != tenant_id:
                raise PermissionError("tenant isolation: asset leakage blocked")
            return obj

    def get_unchecked(self, asset_id: str) -> DamObject:
        with self._lock:
            return self._index[asset_id]

    def list(self, *, tenant_id: str, kind: str | None = None) -> list[DamObject]:
        validate_tenant_id(tenant_id)
        if kind is not None:
            _validate_path_component(kind)
        with self._lock:
            return [
                obj
                for obj in self._index.values()
                if obj.tenant_id == tenant_id and (kind is None or obj.kind == kind)
            ]


class TenantRegistry:
    def __init__(self) -> None:
        self._tenants: dict[str, dict[str, Any]] = {}

    def ensure(self, tenant_id: str, name: str | None = None) -> dict[str, Any]:
        return self._tenants.setdefault(tenant_id, {"tenantId": tenant_id, "name": name or tenant_id, "status": "active"})

    def assert_access(self, tenant_id: str, resource_tenant_id: str) -> None:
        if tenant_id != resource_tenant_id:
            raise PermissionError("tenant isolation: cross-tenant access denied")


class Operations:
    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []
        self.reviews: list[dict[str, Any]] = []

    def emit(self, kind: str, payload: dict[str, Any]) -> None:
        self.events.append({"kind": kind, "at": utcnow().isoformat(), **payload})

    def open_review(self, reason: str, payload: dict[str, Any]) -> dict[str, Any]:
        item = {"reviewId": new_id(), "reason": reason, "status": "OPERATIONS_REVIEW", **payload}
        self.reviews.append(item)
        self.emit("operations.review", item)
        return item


class AIGateway:
    """Provider-neutral adapter port (FoxStudio ProviderAdapter shape)."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self._video_adapters: dict[str, Callable[..., dict[str, Any]]] = {}
        self._vision_adapters: dict[str, Callable[..., dict[str, Any]]] = {}

    def register_video_adapter(self, name: str, fn: Callable[..., dict[str, Any]]) -> None:
        self._video_adapters[name] = fn

    def register_vision_adapter(self, name: str, fn: Callable[..., dict[str, Any]]) -> None:
        self._vision_adapters[name] = fn

    def generate_video(self, *, adapter: str | None, request: dict[str, Any]) -> dict[str, Any]:
        name = adapter or next(iter(self._video_adapters), "mock")
        self.calls.append({"adapter": name, "request": request})
        fn = self._video_adapters.get(name)
        if fn:
            return fn(request)
        return {
            "provider": name,
            "status": "succeeded",
            "kind": "mock_video",
            "note": "No live video adapter bound; returning governed mock.",
            "output": {"duration": request.get("duration", 4), "fromKeyframes": True},
        }

    def suggest_materials(self, *, images: list[str], metadata: dict[str, Any]) -> dict[str, Any]:
        hint = str(metadata.get("category") or metadata.get("materialHint") or "plastic").lower()
        return {"suggested": hint, "confidence": 0.55, "images": images, "mustNotOverwriteTwin": True}


# ---------------------------------------------------------------------------
# Reservation + GPU scheduler adapter (does not replace Fleet scheduler)
# ---------------------------------------------------------------------------

@dataclass
class Reservation:
    reservation_id: str
    target_key: str
    gpu_index: int
    vram_gb: float
    job_id: str
    status: str = "held"  # held|released|draining


class ReservationBook:
    def __init__(self) -> None:
        self._held: dict[str, Reservation] = {}

    def hold(self, *, target_key: str, gpu_index: int, vram_gb: float, job_id: str) -> Reservation:
        res = Reservation(new_id(), target_key, gpu_index, vram_gb, job_id)
        self._held[res.reservation_id] = res
        return res

    def release(self, reservation_id: str) -> None:
        if reservation_id in self._held:
            self._held[reservation_id].status = "released"

    def for_job(self, job_id: str) -> list[Reservation]:
        return [r for r in self._held.values() if r.job_id == job_id and r.status == "held"]

    def held_vram(self, target_key: str) -> float:
        return sum(r.vram_gb for r in self._held.values() if r.target_key == target_key and r.status == "held")


class Scheduler:
    """Placement policy adapter. Fleet/FoxStudio still own dispatch."""

    def __init__(self, compute: ComputeRegistry, reservations: ReservationBook) -> None:
        self.compute = compute
        self.reservations = reservations

    def place(self, job: dict[str, Any]) -> dict[str, Any]:
        capability = str(job.get("jobType") or "")
        min_vram = float((job.get("gpuRequirement") or {}).get("minVramGb") or 0)
        prefer_video = capability in {"BLENDER_TO_VIDEO"} or str(job.get("lane") or "") == "ai_video"
        preview = capability in {"BLENDER_PREVIEW", "BLENDER_SCENE", "PARAMETRIC_3D", "ACRYLIC_PREVIEW", "PACKAGING_FOLD", "ACRYLIC_PRODUCT"}
        candidates: list[tuple[float, ComputeNode, dict[str, Any]]] = []
        for node in self.compute.all():
            if node.admin_disabled or node.status != "online":
                continue
            if not node.last_heartbeat_at:
                continue
            age = (utcnow() - node.last_heartbeat_at).total_seconds()
            if age > 45:
                continue
            gpus = node.gpus or [
                {
                    "gpuIndex": 0,
                    "name": node.capabilities.get("gpu") or node.name,
                    "vramGb": float(node.capabilities.get("vramGb") or 0),
                    "freeVramGb": float(node.capabilities.get("vramGb") or 0) - node.reserved_vram_gb,
                }
            ]
            for gpu in gpus:
                name = str(gpu.get("name") or "")
                free = float(gpu.get("freeVramGb") or gpu.get("vramGb") or 0)
                if free < min_vram:
                    continue
                score = free
                if prefer_video and "5090" in name:
                    score += 1000
                if preview and "5080" in name:
                    score += 400
                if preview and "5090" in name:
                    score -= 50  # do not steal 5090 for previews when other GPUs exist
                if node.status == "draining":
                    continue
                candidates.append((score, node, gpu))
        if not candidates:
            return {"decision": "NO_ELIGIBLE_TARGET", "targetKey": None, "reason": "NO_ELIGIBLE_TARGET"}
        candidates.sort(key=lambda item: item[0], reverse=True)
        _score, node, gpu = candidates[0]
        return {
            "decision": "atomic_capability_claim",
            "targetKey": node.target_key,
            "gpuIndex": gpu.get("gpuIndex", 0),
            "gpuName": gpu.get("name"),
            "selection": "adapter_over_existing_scheduler",
        }


# ---------------------------------------------------------------------------
# Queue (FoxStudio state machine, in-memory for this engine + tests)
# ---------------------------------------------------------------------------

class JobQueue:
    def __init__(self, root: Path | None = None) -> None:
        self._jobs: dict[str, dict[str, Any]] = {}
        self._lock = threading.RLock()
        self._store = RenderStore(root) if root else None
        if self._store:
            for job in self._store.read_all():
                self._jobs[job["jobId"]] = job

    def _save(self, job: dict[str, Any]) -> None:
        if self._store and job.get("tenantId"):
            self._store.write(job["tenantId"], job["jobId"], job)

    def _process_lock(self):
        return FileLock(self._store.root / ".queue.lock") if self._store else nullcontext()

    def _refresh(self) -> None:
        if self._store:
            for saved in self._store.read_all():
                current = self._jobs.get(saved["jobId"])
                if current is None:
                    self._jobs[saved["jobId"]] = saved
                else:
                    current.clear()
                    current.update(saved)

    def restore(self, job: dict[str, Any]) -> dict[str, Any]:
        """Reload a snapshot without resetting queue status (restart recovery)."""
        rec = dict(job)
        with self._lock, self._process_lock():
            self._refresh()
            if rec["jobId"] in self._jobs:
                return self._jobs[rec["jobId"]]
            self._jobs[rec["jobId"]] = rec
            self._save(rec)
        return rec

    def enqueue(self, job: dict[str, Any]) -> dict[str, Any]:
        job = dict(job)
        job.setdefault("status", "queued")
        job.setdefault("attemptCount", 0)
        job.setdefault("maxAttempts", 3)
        job.setdefault("progress", 0.0)
        job.setdefault("createdAt", utcnow().isoformat())
        with self._lock:
            self._jobs[job["jobId"]] = job
            self._save(job)
        return job

    def get(self, job_id: str) -> dict[str, Any] | None:
        return self._jobs.get(job_id)

    def get_fresh(self, job_id: str, *, tenant_id: str) -> dict[str, Any] | None:
        """Return an independent tenant-scoped snapshot of the latest saved job."""
        with self._lock:
            job = self._store.read(tenant_id, job_id) if self._store else self._jobs.get(job_id)
            if not isinstance(job, dict) or job.get("tenantId") != tenant_id or job.get("jobId") != job_id:
                return None
            return copy.deepcopy(job)

    def list(self, *, tenant_id: str | None = None) -> list[dict[str, Any]]:
        jobs = list(self._jobs.values())
        if tenant_id is not None:
            jobs = [j for j in jobs if j.get("tenantId") == tenant_id]
        return jobs

    def request_cancel(self, job_id: str) -> dict[str, Any]:
        with self._lock, self._process_lock():
            self._refresh()
            job = self._jobs[job_id]
            job["cancelRequested"] = True
            if job["status"] in {"queued", "retry_scheduled", "blocked"}:
                transition(job["status"], "cancel_requested")
                job["status"] = "cancel_requested"
                job["status"] = transition("cancel_requested", "cancelled")
                job["completedAt"] = utcnow().isoformat()
            elif job["status"] in {"leased", "reserved", "dispatched", "running", "rendering", "uploading", "waiting_approval"}:
                job["status"] = transition(job["status"], "cancel_requested")
            self._save(job)
            return job

    def heartbeat(self, job_id: str, progress: float | None = None) -> dict[str, Any]:
        with self._lock:
            job = self._jobs[job_id]
            job["heartbeatAt"] = utcnow().isoformat()
            if progress is not None:
                job["progress"] = progress
            self._save(job)
            return job

    def claim(
        self,
        owner: str,
        *,
        target_key: str | None = None,
        job_type: str | None = None,
        capability: str | None = None,
    ) -> dict[str, Any] | None:
        with self._lock, self._process_lock():
            self._refresh()
            for job in self._jobs.values():
                if job["status"] not in {"queued", "retry_scheduled"}:
                    continue
                if job_type and job.get("jobType") != job_type:
                    continue
                if capability and job.get("capability") != capability:
                    continue
                if job.get("cancelRequested"):
                    job["status"] = "cancelled"
                    continue
                if job["status"] == "queued":
                    job["status"] = transition("queued", "reserved")
                else:
                    job["status"] = transition("retry_scheduled", "reserved")
                job["leaseOwner"] = owner
                if target_key:
                    job["assignedComputeTargetKey"] = target_key
                job["startedAt"] = job.get("startedAt") or utcnow().isoformat()
                self._save(job)
                return job
        return None

    def set_status(self, job_id: str, status: JobStatus, **fields: Any) -> dict[str, Any]:
        with self._lock:
            job = self._jobs[job_id]
            job["status"] = transition(job["status"], status)
            job.update(fields)
            if status in {"succeeded", "completed", "failed", "cancelled", "expired", "blocked"}:
                job["completedAt"] = utcnow().isoformat()
            self._save(job)
            return job

    def recover_stale_leases(self, *, max_age_seconds: float = 30.0) -> builtins.list[str]:
        """Failed-job / worker-offline recovery for in-flight jobs whose worker is gone.

        Expired leases return to a claimable state (``queued``, or
        ``retry_scheduled`` for ``uploading``, which has no edge to ``queued``)
        until ``maxAttempts`` is used up, then become ``failed``. A stale
        ``cancel_requested`` job has no worker left to acknowledge the cancel,
        so it is finished as ``cancelled``. Returns the IDs of jobs put back
        to a claimable state.
        """
        now = utcnow()
        recovered: builtins.list[str] = []
        with self._lock:
            for job in self._jobs.values():
                status = job["status"]
                if status not in _STALE_RECOVERABLE_STATUSES:
                    continue
                beat = job.get("heartbeatAt") or job.get("startedAt")
                if not beat:
                    continue
                ts = datetime.fromisoformat(beat)
                if (now - ts).total_seconds() <= max_age_seconds:
                    continue
                if status == "cancel_requested":
                    job["status"] = transition(status, "cancelled")
                    job["leaseOwner"] = None
                    job["completedAt"] = now.isoformat()
                    job["error"] = "worker offline recovery: cancel completed"
                    self._save(job)
                    continue
                attempts = int(job.get("attemptCount") or 0) + 1
                job["attemptCount"] = attempts
                if attempts < int(job.get("maxAttempts") or 3):
                    job["status"] = "retry_scheduled" if status == "uploading" else "queued"
                    job["leaseOwner"] = None
                    job["error"] = "worker offline recovery: lease expired"
                    recovered.append(job["jobId"])
                else:
                    job["status"] = "failed"
                    job["error"] = "worker offline and retry exhausted"
                    job["completedAt"] = now.isoformat()
            for job in self._jobs.values():
                self._save(job)
        return recovered


_STALE_RECOVERABLE_STATUSES = frozenset(
    {"leased", "reserved", "dispatched", "running", "rendering", "uploading", "cancel_requested"}
)


def job_cache_key(job: dict[str, Any], *, blender_version: str) -> str:
    payload = {
        "assetHash": job.get("assetHash") or stable_hash(job.get("inputAssets")),
        "scene": job.get("scene"),
        "camera": job.get("camera"),
        "lighting": job.get("lighting"),
        "materials": job.get("materials"),
        "render": job.get("render"),
        "blenderVersion": blender_version,
        "recipeId": job.get("recipeId"),
        "mode": job.get("mode") or job.get("jobType"),
        "explode": job.get("explode"),
        "engineeringHash": stable_hash(job.get("engineering")) if job.get("engineering") else None,
        "spaceHash": stable_hash(job.get("space")) if job.get("space") else None,
        "acrylicHash": stable_hash(job.get("acrylic")) if job.get("acrylic") else None,
        "foldPreview": bool(job.get("foldPreview")),
        "packagingTemplate": job.get("packagingTemplate"),
        "dimensions": job.get("dimensions"),
    }
    return stable_hash(payload)


class Clock:
    """Injectable clock so timeout tests do not sleep for real."""

    def __init__(self) -> None:
        self._now = time.monotonic()

    def monotonic(self) -> float:
        return self._now

    def advance(self, seconds: float) -> None:
        self._now += seconds

    def sleep(self, seconds: float) -> None:
        self._now += seconds
