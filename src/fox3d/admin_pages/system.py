"""System health, host discovery, and local compute governance page."""

from __future__ import annotations

import hmac
import json
import re
import secrets
import threading
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from fastapi import APIRouter, Body, Depends, FastAPI, Header, HTTPException, Request, Response
from fastapi.responses import HTMLResponse

from fox3d.admin_pages import page_response
from fox3d.capabilities import FINAL_RENDER_CAPABILITIES, PREVIEW_CAPABILITIES, VIDEO_CAPABILITIES
from fox3d.infra import AdministrativeDisable, validate_tenant_id
from fox3d.local_admin import LOCAL_ADMIN_TENANT

# Session cookie for the local console. The value is a process secret, not an identity claim.
SYSTEM_ADMIN_COOKIE = "fox3d_system_admin"
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1"})
_AUTH_REQUIRED = "需要經驗證的管理員身分"

FEATURES = {"system": "/admin/system"}

_ACTIONS = frozenset({"drain", "resume", "disable"})
_MAX_TEXT = 200
_BOOKS_GUARD = threading.Lock()

# Capability fields safe to show. Host binaries, hostnames and device ids stay off the wire.
_CAPABILITY_KEYS = (
    "blender",
    "cycles",
    "eevee",
    "cuda",
    "optix",
    "gpu",
    "gpuCount",
    "vramGb",
    "driver",
    "acceptsCpuJobs",
    "kind",
    "realBlender",
    "realGPU",
    "realCycles",
    "realOptix",
    "mock",
    "discoverySource",
)


def _require_tenant(x_tenant_id: str | None) -> str:
    try:
        return validate_tenant_id(x_tenant_id or "")
    except ValueError as exc:
        raise HTTPException(400, "X-Tenant-Id 無效") from exc


@dataclass(frozen=True)
class SystemPrincipal:
    """Identity supplied by a trusted authentication integration, never by request headers."""

    tenant_id: str
    is_admin: bool


class LocalAdminAuthProvider:
    """Process-local session for the administrator at this machine.

    ``create_app`` installs one provider per process. A request is accepted
    only when its ASGI peer and HTTP Host are local and it presents this
    process's session cookie. ``X-Tenant-Id``, ``Authorization``, ``X-Forwarded-For``
    and every other header are ignored here. The principal tenant is
    ``LOCAL_ADMIN_TENANT``, which also owns detected host nodes.

    The cookie is minted in memory and is lost on restart. Do not place an
    unauthenticated reverse proxy on loopback in front of this process: the
    peer address would be the proxy, and every proxied caller would look local.
    """

    def __init__(self) -> None:
        self._token = secrets.token_urlsafe(32)

    def __repr__(self) -> str:
        return "LocalAdminAuthProvider(session=minted)"

    def issue(self, request: Request, response: Response) -> None:
        if not _is_local_request(request):
            return
        response.headers["Cache-Control"] = "no-store"
        response.set_cookie(
            SYSTEM_ADMIN_COOKIE,
            self._token,
            httponly=True,
            samesite="strict",
            path="/api/pages/system",
            secure=False,
        )

    def principal(self, request: Request) -> SystemPrincipal:
        if not _is_local_request(request) or not self._cookie_ok(request):
            raise HTTPException(401, _AUTH_REQUIRED)
        return SystemPrincipal(LOCAL_ADMIN_TENANT, True)

    def _cookie_ok(self, request: Request) -> bool:
        presented = request.cookies.get(SYSTEM_ADMIN_COOKIE)
        expected = self._token
        # compare_digest() on str requires ASCII and raises TypeError otherwise.
        # A quoted cookie of the same character length (43 octal "\351" escapes)
        # decodes to non-ASCII text; that malformed credential must be a 401.
        if not isinstance(presented, str) or not presented.isascii() or len(presented) != len(expected):
            return False
        return hmac.compare_digest(presented.encode("ascii"), expected.encode("ascii"))


def install_system_auth(app: FastAPI) -> LocalAdminAuthProvider:
    """Install the shipped administrator provider. Call once from application startup."""
    provider = LocalAdminAuthProvider()
    app.state.system_auth = provider
    return provider


def _is_loopback(request: Request) -> bool:
    client = request.client
    if client is None:
        return False
    host = client.host
    return isinstance(host, str) and host in _LOOPBACK_HOSTS


def _is_local_request(request: Request) -> bool:
    # Inspect raw headers: duplicate Host fields must never be resolved by a proxy
    # or a framework using a different interpretation from this provider.
    hosts = [value for name, value in request.scope.get("headers", []) if name.lower() == b"host"]
    if len(hosts) != 1:
        return False
    match = re.fullmatch(rb"(?:localhost|127\.0\.0\.1|\[::1\])(?::([0-9]{1,5}))?", hosts[0], re.IGNORECASE)
    if match is None:
        return False
    port = match.group(1)
    return _is_loopback(request) and (port is None or 1 <= int(port) <= 65535)


def authenticated_system_principal(request: Request) -> SystemPrincipal:
    """Fail closed unless application startup installed the local admin provider."""
    provider = getattr(request.app.state, "system_auth", None)
    if not isinstance(provider, LocalAdminAuthProvider):
        raise HTTPException(401, _AUTH_REQUIRED)
    return provider.principal(request)


def _authorized_tenant(principal: SystemPrincipal, header: str | None) -> str:
    if not isinstance(principal, SystemPrincipal) or principal.is_admin is not True:
        raise HTTPException(403, "需要管理員權限")
    try:
        tenant = validate_tenant_id(principal.tenant_id)
    except (ValueError, TypeError):
        raise HTTPException(403, "無效的已驗證身分") from None
    if header is not None and _require_tenant(header) != tenant:
        raise HTTPException(403, "租戶與已驗證身分不符")
    return tenant


def _require_body(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise HTTPException(422, "請求內容須為 JSON 物件")
    return payload


def _require_text(body: dict[str, Any], field: str) -> str:
    raw = body.get(field)
    if not isinstance(raw, str) or not raw.strip() or len(raw.strip()) > _MAX_TEXT:
        raise HTTPException(422, f"{field} 必填且須為 1 至 {_MAX_TEXT} 字的字串")
    return raw.strip()


def _node_status(node: Any) -> str:
    if getattr(node, "admin_disabled", False) or getattr(node, "status", None) == "disabled":
        return "disabled"
    status = getattr(node, "status", None)
    return status if isinstance(status, str) else "offline"


def _node_truth(node: Any, *, mock_blender: bool) -> str:
    status = _node_status(node)
    if status == "disabled":
        return "disabled"
    if status == "offline":
        return "offline"
    if status == "draining":
        return "draining"
    caps = node.capabilities if isinstance(node.capabilities, dict) else {}
    if mock_blender or caps.get("mock") is True or caps.get("discoverySource") == "MOCK":
        return "MOCK"
    listed = caps.get("capabilities")
    if not isinstance(listed, list) or not listed:
        return "UNAVAILABLE"
    return "PARTIAL"


def _node_view(node: Any, *, mock_blender: bool) -> dict[str, Any]:
    caps = node.capabilities if isinstance(node.capabilities, dict) else {}
    listed = caps.get("capabilities")
    capabilities = [item for item in listed if isinstance(item, str)] if isinstance(listed, list) else []
    public_caps = {key: caps.get(key) for key in _CAPABILITY_KEYS if key in caps}
    gpus: list[dict[str, Any]] = []
    for gpu in node.gpus or []:
        if not isinstance(gpu, dict):
            continue
        gpus.append(
            {
                "gpuIndex": gpu.get("gpuIndex", 0),
                "name": gpu.get("name"),
                "vramGb": gpu.get("vramGb"),
            }
        )
    return {
        "targetKey": node.target_key,
        "name": node.name,
        "status": _node_status(node),
        "truth": _node_truth(node, mock_blender=mock_blender),
        "capabilities": capabilities,
        "capabilityFlags": public_caps,
        "gpus": gpus,
    }


def _as_dict(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    return {}


def _signature_status(signature: Any) -> str:
    """A stored marker is not a verified signature.

    ``ScriptRegistry.authorize`` only rejects an empty string and ``unsigned``.
    It does not check a cryptographic signature or a trust source, and the
    built-in script uses the fixed marker ``fox3d-builtin``. Callers must not
    treat any other string as signed.
    """
    if isinstance(signature, str) and signature.strip() not in {"", "unsigned"}:
        return "UNVERIFIED"
    return "UNSIGNED"


def _script_view(rec: dict[str, Any]) -> dict[str, Any]:
    limits = _as_dict(rec.get("resourceLimits"))
    files = rec.get("filesystemRestrictions")
    network = rec.get("networkRestrictions")
    return {
        "name": rec.get("name"),
        "sha256": rec.get("sha256"),
        "signatureStatus": _signature_status(rec.get("signature")),
        "allowlist": bool(rec.get("allowlist")),
        "status": rec.get("status"),
        "sandbox": bool(rec.get("sandbox")),
        "resourceLimits": {
            "cpuSeconds": limits.get("cpuSeconds"),
            "memoryMb": limits.get("memoryMb"),
        },
        "filesystemRestrictions": [item for item in files if isinstance(item, str)] if isinstance(files, list) else [],
        "networkRestrictions": [item for item in network if isinstance(item, str)] if isinstance(network, list) else [],
    }


def _sandbox_view(plat: Any) -> dict[str, Any]:
    backends: list[dict[str, Any]] = []
    registry = getattr(plat, "sandbox", None)
    mapping = getattr(registry, "backends", None)
    if isinstance(mapping, dict):
        for name in sorted(mapping, key=str):
            backend = mapping[name]
            backends.append(
                {
                    "name": str(getattr(backend, "name", name)),
                    "status": str(getattr(backend, "status", "UNAVAILABLE")),
                    "osJail": False,
                }
            )
    return {
        "osSandbox": "PARTIAL",
        "liveCnc": False,
        "backends": backends,
        "note": "PATH_GUARD_ONLY 只檢查路徑，不是完整 OS 沙箱。CONTAINER 與 JOB_OBJECT 尚未接上。",
    }


def _hardening_view(plat: Any) -> dict[str, Any]:
    report = plat.hardening_report()
    if not isinstance(report, dict):
        report = {}
    public: dict[str, Any] = {}
    for key, value in report.items():
        if isinstance(value, str) and (_looks_secret(value) or value.startswith("/")):
            continue
        if isinstance(value, (str, bool, int, float)) or value is None:
            public[str(key)] = value
    public["osSandbox"] = "PARTIAL"
    public["liveCnc"] = False
    return public


def _looks_secret(value: str) -> bool:
    folded = value.lower()
    return "192.168.66" in folded or "proxmox" in folded or value.startswith("\\\\")


def _gpu_policy_view() -> dict[str, Any]:
    return {
        "pinForbidden": True,
        "lanes": [
            {"lane": "ai_video", "jobTypes": sorted(VIDEO_CAPABILITIES)},
            {"lane": "blender_preview", "jobTypes": sorted(PREVIEW_CAPABILITIES)},
            {"lane": "blender_final", "jobTypes": sorted(FINAL_RENDER_CAPABILITIES)},
            {"lane": "general", "jobTypes": []},
        ],
        "note": "本機記憶體排程策略，不把工作釘在某一張顯示卡，也不連線實體機群。",
    }


def _tenant_job_ids(plat: Any, tenant: str) -> set[str]:
    ids: set[str] = set()
    for job in plat.queue.list(tenant_id=tenant):
        job_id = job.get("jobId")
        if isinstance(job_id, str):
            ids.add(job_id)
    return ids


def _render_qa_view(plat: Any, tenant: str) -> dict[str, int]:
    own_jobs = _tenant_job_ids(plat, tenant)
    pending = 0
    for review in getattr(plat.operations, "reviews", []) or []:
        if not isinstance(review, dict):
            continue
        reason = str(review.get("reason") or "")
        if "QA" not in reason and not reason.startswith("render"):
            continue
        job_id = review.get("jobId")
        if isinstance(job_id, str) and job_id in own_jobs:
            pending += 1
    lineage = 0
    for row in getattr(plat.lineage, "_rows", []) or []:
        if getattr(row, "tenant_id", None) == tenant:
            lineage += 1
    return {"pendingCount": pending, "lineageCount": lineage}


def _banned_strings(plat: Any, tenant: str) -> tuple[str, ...]:
    banned: set[str] = set()
    root = getattr(plat, "root", None)
    if root is not None:
        text = str(root)
        if len(text) >= 4:
            banned.add(text)
    for job in plat.queue.list():
        if job.get("tenantId") == tenant:
            continue
        job_id = job.get("jobId")
        if isinstance(job_id, str) and job_id:
            banned.add(job_id)
    for row in getattr(plat.lineage, "_rows", []) or []:
        output = getattr(row, "output", None)
        _collect_secret_text(output, banned)
        if getattr(row, "tenant_id", None) != tenant:
            job_id = getattr(row, "job_id", None)
            if isinstance(job_id, str) and job_id:
                banned.add(job_id)
    for review in getattr(plat.operations, "reviews", []) or []:
        if isinstance(review, dict):
            _collect_secret_text(review, banned)
            job_id = review.get("jobId")
            if isinstance(job_id, str) and job_id not in _tenant_job_ids(plat, tenant):
                banned.add(job_id)
    for node in plat.compute.all():
        caps = node.capabilities if isinstance(getattr(node, "capabilities", None), dict) else {}
        for key in ("binary", "hostname", "blenderBinary", "gpuUuid"):
            value = caps.get(key)
            if isinstance(value, str) and len(value) >= 4:
                banned.add(value)
        telemetry = getattr(node, "telemetry", None)
        _collect_secret_text(telemetry, banned)
    return tuple(sorted(banned, key=len, reverse=True))


def _collect_secret_text(value: Any, banned: set[str]) -> None:
    if isinstance(value, str):
        if len(value) >= 4 and (value.startswith("/") or value.startswith("\\\\") or "\\" in value or "/" in value):
            banned.add(value)
        return
    if isinstance(value, dict):
        for item in value.values():
            _collect_secret_text(item, banned)
        return
    if isinstance(value, list | tuple):
        for item in value:
            _collect_secret_text(item, banned)


def _scrub(value: Any, banned: tuple[str, ...]) -> Any:
    if isinstance(value, str):
        for item in banned:
            if item and item in value:
                return "REDACTED"
        return value
    if isinstance(value, dict):
        return {str(key): _scrub(item, banned) for key, item in value.items()}
    if isinstance(value, list):
        return [_scrub(item, banned) for item in value]
    return value


def _governance(plat: Any, tenant: str) -> dict[str, Any]:
    mock = bool(getattr(plat, "mock_blender", False))
    nodes = [
        _node_view(node, mock_blender=mock)
        for node in plat.compute.all()
        if getattr(node, "owner_tenant", None) == tenant
    ]
    nodes.sort(key=lambda item: str(item["targetKey"]))
    scripts = [_script_view(rec) for rec in getattr(plat.scripts, "_scripts", {}).values() if isinstance(rec, dict)]
    scripts.sort(key=lambda item: str(item.get("name") or ""))
    fleet = "MOCK" if mock else ("PARTIAL" if nodes else "UNAVAILABLE")
    payload = {
        "tenantId": tenant,
        "labels": {
            "fleet": fleet,
            "osSandbox": "PARTIAL",
            "liveCnc": False,
            "clusterControl": "UNAVAILABLE",
            "note": "本機記憶體中的算力登記，不是正式機群。OS 沙箱為 PARTIAL，liveCnc 為 false，排空只改記憶體狀態，不會強制結束行程，也不連線外部機台。",
        },
        "nodes": nodes,
        "gpuPolicy": _gpu_policy_view(),
        "scripts": scripts,
        "sandbox": _sandbox_view(plat),
        "hardening": _hardening_view(plat),
        "renderQa": _render_qa_view(plat, tenant),
    }
    return _scrub(payload, _banned_strings(plat, tenant))


class _ControlBook:
    """Per-tenant idempotency for in-memory node control. Lost on process restart."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._seen: dict[tuple[str, str], tuple[str, dict[str, Any]]] = {}

    def run(self, tenant: str, idem: str, fingerprint: str, apply: Callable[[], dict[str, Any]]) -> dict[str, Any]:
        with self._lock:
            found = self._seen.get((tenant, idem))
            if found is not None:
                previous, body = found
                if previous != fingerprint:
                    raise HTTPException(409, "idempotencyKey 衝突")
                return {**body, "replayed": True}
            body = apply()
            stored = {**body, "replayed": False}
            self._seen[(tenant, idem)] = (fingerprint, stored)
            return dict(stored)


def _book(plat: Any) -> _ControlBook:
    with _BOOKS_GUARD:
        book = getattr(plat, "_system_node_control", None)
        if not isinstance(book, _ControlBook):
            book = _ControlBook()
            setattr(plat, "_system_node_control", book)
        return book


def _apply_control(plat: Any, target_key: str, action: str, reason: str, idem: str, tenant: str) -> dict[str, Any]:
    node = plat.compute.get(target_key)
    if node is None:
        raise HTTPException(404, "找不到算力節點")
    if getattr(node, "owner_tenant", None) != tenant:
        raise HTTPException(403, "無權控制此算力節點")
    previous = _node_status(node)
    try:
        if action == "drain":
            drained = plat.drain.request_drain(target_key, reason)
            status = str(drained.get("status") or "")
        else:
            updated = plat.compute.control(target_key, action, reason)
            status = _node_status(updated)
    except AdministrativeDisable as exc:
        raise HTTPException(409, "節點已管理性停用，須先恢復") from exc
    return {
        "targetKey": target_key,
        "action": action,
        "status": status,
        "previousStatus": previous,
        "reason": reason,
        "killed": False,
        "idempotencyKey": idem,
        "replayed": False,
        "scope": "local-memory",
        "liveCnc": False,
    }


def router(provider: Callable[[], Any]) -> APIRouter:
    r = APIRouter()

    @r.get("/admin/system", response_class=HTMLResponse)
    def system_page(request: Request) -> HTMLResponse:
        response = page_response("system")
        auth = getattr(request.app.state, "system_auth", None)
        if isinstance(auth, LocalAdminAuthProvider):
            auth.issue(request, response)
        return response

    @r.get("/api/pages/system/governance")
    def system_governance(
        principal: SystemPrincipal = Depends(authenticated_system_principal),
        x_tenant_id: str | None = Header(default=None),
    ) -> dict[str, Any]:
        tenant = _authorized_tenant(principal, x_tenant_id)
        return _governance(provider(), tenant)

    @r.post("/api/pages/system/nodes/{target_key}/control")
    def system_node_control(
        target_key: str,
        principal: SystemPrincipal = Depends(authenticated_system_principal),
        payload: Any = Body(default=None),
        x_tenant_id: str | None = Header(default=None),
    ) -> dict[str, Any]:
        tenant = _authorized_tenant(principal, x_tenant_id)
        body = _require_body(payload)
        body_tenant = body.get("tenantId")
        if body_tenant not in (None, ""):
            if not isinstance(body_tenant, str):
                raise HTTPException(422, "body tenantId must be a string")
            if body_tenant != tenant:
                raise HTTPException(403, "body tenantId does not match authenticated tenant")
        if body.get("confirm") is not True:
            raise HTTPException(422, "confirm 必須為 true")
        action = body.get("action")
        if not isinstance(action, str) or action not in _ACTIONS:
            raise HTTPException(422, "action 僅能為 drain、resume 或 disable")
        reason = _require_text(body, "reason")
        idem = _require_text(body, "idempotencyKey")
        if not isinstance(target_key, str) or not target_key.strip():
            raise HTTPException(404, "找不到算力節點")
        fingerprint = json.dumps(
            {"action": action, "reason": reason, "targetKey": target_key},
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        plat = provider()

        def apply() -> dict[str, Any]:
            return _apply_control(plat, target_key, action, reason, idem, tenant)

        return _book(plat).run(tenant, idem, fingerprint, apply)

    return r
