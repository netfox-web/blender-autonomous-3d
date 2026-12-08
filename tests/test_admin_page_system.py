"""System page, feature registration, governance summary and local node control."""

from __future__ import annotations

import os
import socket
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI, Header, HTTPException
from fastapi.testclient import TestClient
from starlette.requests import Request

from fox3d.admin_pages.system import (
    FEATURES,
    SYSTEM_ADMIN_COOKIE,
    LocalAdminAuthProvider,
    SystemPrincipal,
    authenticated_system_principal,
    router as system_router,
)
from fox3d.local_admin import LOCAL_ADMIN_TENANT
from fox3d.api import create_app
from fox3d.blender import HostProbe
from fox3d.capabilities import BLENDER_PREVIEW
from fox3d.infra import AdministrativeDisable, ComputeNode
from fox3d.ops import LineageRecord

HEADERS = {"X-Tenant-Id": "sonaqueen-home"}
SECRET_PATH = "/opt/fox3d-secret-host/blender"
SECRET_HOST = "should-not-leak-host"
SIGNATURE_MARKER = "SIGNATURE_MARKER_SHOULD_NOT_LEAK"


def _client(platform):  # noqa: ANN001
    """Tenant-switching test double. The shipped provider is covered separately."""
    app = create_app(platform)

    def test_identity(x_tenant_id: str | None = Header(default=None)) -> SystemPrincipal:
        # Test-only identity provider; production never trusts this header.
        from fox3d.admin_pages.system import _require_tenant

        return SystemPrincipal(_require_tenant(x_tenant_id), True)

    app.dependency_overrides[authenticated_system_principal] = test_identity
    return TestClient(app)


def _control(client: TestClient, target: str, body: Any, headers: dict[str, str] | None = HEADERS):
    return client.post(f"/api/pages/system/nodes/{target}/control", headers=headers, json=body)


def test_system_page_and_apis(platform):  # noqa: ANN001, ANN201
    client = _client(platform)
    page = client.get("/admin/system")
    assert page.status_code == 200
    for heading in ("功能路由覆蓋統計", "算力節點與優雅排空控制", "腳本簽章與沙箱安全邊界"):
        assert heading in page.text
    assert 'id="node-dialog"' in page.text
    for asset in ("fox3d-shell.css", "fox3d-shell.js", "system.css", "system.js"):
        assert asset in page.text
    for asset in ("system.css", "system.js"):
        assert client.get(f"/admin/pages/assets/{asset}").status_code == 200
    assert FEATURES == {"system": "/admin/system"}
    for path in ("/health", "/api/probe", "/api/admin/features", "/docs", "/redoc", "/openapi.json"):
        assert client.get(path, headers=HEADERS).status_code == 200
    index = client.get("/api/admin/features", headers=HEADERS).json()
    system = next(feature for feature in index["features"] if feature["id"] == "system")
    assert system["kind"] == "page"
    assert system["href"] == "/admin/system"
    paths = {route["path"] for route in system["routes"]}
    assert "/api/pages/system/governance" in paths
    assert "/api/pages/system/nodes/{target_key}/control" in paths
    assert isinstance(index["unclaimed"], list)
    js = client.get("/admin/pages/assets/system.js").text.replace("\r\n", "\n")
    for banned in ("innerHTML", "insertAdjacentHTML", "outerHTML", "document.write"):
        assert banned not in js
    assert "dialog.returnValue = '';\n    dialog.showModal();" in js
    assert "textContent" in js
    assert "僅有簽章欄位／未驗證" in js
    assert "newControlKey" in js
    assert "local-${action}-${node.targetKey}" not in js


def _lineage(tenant: str, job_id: str, path: str) -> LineageRecord:
    return LineageRecord(
        lineage_id=f"lin-{tenant}",
        tenant_id=tenant,
        source_asset=None,
        digital_twin_version=None,
        recipe_version=None,
        job_id=job_id,
        worker_id=None,
        gpu=None,
        blender_version="mock-4.2",
        ai_model=None,
        prompt=None,
        seed=None,
        output={"beauty": path},
    )


def test_governance_is_tenant_scoped_and_hides_host_secrets(platform):  # noqa: ANN001
    job_a = platform.submit_job({"tenantId": "gov-a", "jobType": "BLENDER_PREVIEW"})
    job_b = platform.submit_job({"tenantId": "gov-b", "jobType": "BLENDER_PREVIEW"})
    platform.lineage.record(_lineage("gov-a", job_a["jobId"], SECRET_PATH))
    platform.lineage.record(_lineage("gov-b", job_b["jobId"], SECRET_PATH + "-b"))
    platform.operations.open_review(
        "render QA exhausted retries",
        {"jobId": job_a["jobId"], "failures": ["black_frame"], "hostPath": SECRET_PATH},
    )
    platform.operations.open_review(
        "render QA exhausted retries",
        {"jobId": job_b["jobId"], "failures": ["black_frame"], "hostPath": SECRET_PATH + "-b"},
    )
    platform.operations.open_review("render QA exhausted retries", {"jobId": "missing-job", "hostPath": SECRET_PATH})
    platform.scripts.register(
        name="experimental.py",
        source=b"print('governance')\n",
        signature=SIGNATURE_MARKER,
        allow_production=False,
    )
    platform.scripts.register(
        name="forged.py",
        source=b"print('forged')\n",
        signature="forged-not-verified",
        allow_production=False,
    )
    platform.scripts.register(
        name="blank.py",
        source=b"print('blank')\n",
        signature="",
        allow_production=False,
    )
    platform.scripts.register(
        name="marker.py",
        source=b"print('marker')\n",
        signature="unsigned",
        allow_production=False,
    )
    node = platform.compute.get("5080-1")
    assert node is not None
    node.capabilities["binary"] = SECRET_PATH
    node.capabilities["hostname"] = SECRET_HOST
    node.telemetry["workdir"] = SECRET_PATH
    client = _client(platform)
    assert client.get("/api/pages/system/governance").status_code == 400
    left = client.get("/api/pages/system/governance", headers={"X-Tenant-Id": "gov-a"})
    right = client.get("/api/pages/system/governance", headers={"X-Tenant-Id": "gov-b"})
    assert left.status_code == 200 and right.status_code == 200
    body_a = left.json()
    body_b = right.json()
    assert body_a["renderQa"] == {"pendingCount": 1, "lineageCount": 1}
    assert body_b["renderQa"] == {"pendingCount": 1, "lineageCount": 1}
    assert body_a["tenantId"] == "gov-a" and body_b["tenantId"] == "gov-b"
    empty = client.get("/api/pages/system/governance", headers={"X-Tenant-Id": "gov-empty"})
    assert empty.status_code == 200
    assert empty.json()["renderQa"] == {"pendingCount": 0, "lineageCount": 0}
    owner = client.get("/api/pages/system/governance", headers=HEADERS)
    assert owner.status_code == 200
    body_owner = owner.json()
    for raw, own, foreign in (
        (left.text, job_a["jobId"], job_b["jobId"]),
        (right.text, job_b["jobId"], job_a["jobId"]),
        (empty.text, "", job_a["jobId"]),
        (owner.text, "", job_a["jobId"]),
    ):
        if own:
            assert own not in raw
        assert foreign not in raw
        assert job_b["jobId"] not in empty.text
        assert SECRET_PATH not in raw
        assert SECRET_HOST not in raw
        assert SIGNATURE_MARKER not in raw
        assert "fox3d-builtin" not in raw
        assert "forged-not-verified" not in raw
        assert str(platform.root) not in raw
    assert "5080-1" not in left.text and "5080-1" not in right.text
    assert job_b["jobId"] not in owner.text
    assert body_a["labels"]["osSandbox"] == "PARTIAL"
    assert body_a["labels"]["liveCnc"] is False
    assert "PARTIAL" in body_a["labels"]["note"]
    assert body_a["labels"]["note"] != "REDACTED"
    assert body_a["labels"]["fleet"] == "MOCK"
    assert body_a["labels"]["clusterControl"] == "UNAVAILABLE"
    assert body_a["hardening"]["osSandbox"] == "PARTIAL"
    assert body_a["hardening"]["liveCnc"] is False
    assert body_a["sandbox"]["osSandbox"] == "PARTIAL"
    assert any(
        item["name"] == "PATH_GUARD_ONLY" and item["status"] == "PARTIAL" and item["osJail"] is False
        for item in body_a["sandbox"]["backends"]
    )
    blocked = [item for item in body_a["sandbox"]["backends"] if item["name"] == "CONTAINER"]
    assert blocked and blocked[0]["status"] == "BLOCKED" and blocked[0]["osJail"] is False
    assert body_a["gpuPolicy"]["pinForbidden"] is True
    preview = next(lane for lane in body_a["gpuPolicy"]["lanes"] if lane["lane"] == "blender_preview")
    assert BLENDER_PREVIEW in preview["jobTypes"]
    assert all(item["targetKey"] != "5080-1" for item in body_a["nodes"])
    assert all(item["targetKey"] != "5080-1" for item in body_b["nodes"])
    listed = next(node for node in body_owner["nodes"] if node["targetKey"] == "5080-1")
    assert listed["status"] == "online"
    assert listed["truth"] == "MOCK"
    assert "binary" not in listed and "hostname" not in listed
    assert SECRET_PATH not in str(listed)
    script = next(item for item in body_a["scripts"] if item["name"] == "experimental.py")
    assert script["signatureStatus"] == "UNVERIFIED"
    assert isinstance(script["sha256"], str) and len(script["sha256"]) == 64 and script["sha256"] != "REDACTED"
    assert script["status"] == "EXPERIMENTAL"
    assert "deny_all" in script["networkRestrictions"]
    assert script["resourceLimits"]["cpuSeconds"] == 120
    assert "signature" not in script
    forged = next(item for item in body_a["scripts"] if item["name"] == "forged.py")
    assert forged["signatureStatus"] == "UNVERIFIED"
    assert next(item for item in body_a["scripts"] if item["name"] == "blank.py")["signatureStatus"] == "UNSIGNED"
    assert next(item for item in body_a["scripts"] if item["name"] == "marker.py")["signatureStatus"] == "UNSIGNED"
    assert all(item["signatureStatus"] != "SIGNED" for item in body_a["scripts"])
    builtin = next(item for item in body_a["scripts"] if item["name"] == "blender_job.py")
    assert builtin["signatureStatus"] == "UNVERIFIED"
    assert builtin["allowlist"] is True


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"action": "drain"},
        {"action": "drain", "reason": "because", "confirm": True},
        {"action": "drain", "reason": "because", "idempotencyKey": "missing-confirm"},
        {"action": "drain", "reason": "because", "confirm": False, "idempotencyKey": "confirm-false"},
        {"action": "drain", "reason": "because", "confirm": "true", "idempotencyKey": "confirm-string"},
        {"action": "kill", "reason": "because", "confirm": True, "idempotencyKey": "bad-action"},
        {"action": "drain", "reason": "", "confirm": True, "idempotencyKey": "empty-reason"},
        {"action": "drain", "reason": "because", "confirm": True, "idempotencyKey": ""},
        {"action": "drain", "reason": "x" * 201, "confirm": True, "idempotencyKey": "long-reason"},
        {"action": [], "reason": "because", "confirm": True, "idempotencyKey": "action-list"},
        {"action": {}, "reason": "because", "confirm": True, "idempotencyKey": "action-object"},
        {"action": 1, "reason": "because", "confirm": True, "idempotencyKey": "action-number"},
        {"action": True, "reason": "because", "confirm": True, "idempotencyKey": "action-bool"},
    ],
)
def test_node_control_rejects_incomplete_input(platform, body: dict[str, Any]):  # noqa: ANN001
    client = _client(platform)
    response = _control(client, "5080-1", body)
    assert response.status_code == 422
    assert platform.compute.get("5080-1").status == "online"


def test_node_control_requires_tenant_and_unknown_node_is_404(platform, monkeypatch: pytest.MonkeyPatch):  # noqa: ANN001
    client = _client(platform)
    body = {"action": "drain", "reason": "maintenance", "confirm": True, "idempotencyKey": "missing-node"}
    assert _control(client, "5080-1", body, headers=None).status_code == 400
    assert _control(client, "5080-1", body, headers={"X-Tenant-Id": "a/b"}).status_code == 400
    assert _control(client, "5080-1", [], headers=HEADERS).status_code == 422
    mismatch = _control(client, "5080-1", {**body, "tenantId": "other-tenant"})
    assert mismatch.status_code == 403
    assert platform.compute.get("5080-1").status == "online"

    def boom(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("node control must stay in memory")

    monkeypatch.setattr(os, "kill", boom)
    monkeypatch.setattr(socket, "create_connection", boom)
    missing = _control(client, "missing-node", body)
    assert missing.status_code == 404
    assert "Traceback" not in missing.text
    created = platform.register_node(
        target_key="missing-node",
        name="later",
        detected={"blender": True, "gpuCount": 0},
        owner_tenant="sonaqueen-home",
    )
    assert created.status == "online"
    found = _control(client, "missing-node", body)
    assert found.status_code == 200
    assert found.json()["killed"] is False
    assert found.json()["status"] == "draining"
    assert found.json()["scope"] == "local-memory"
    assert found.json()["liveCnc"] is False
    assert platform.compute.get("missing-node").status == "draining"


def test_node_control_is_idempotent_isolated_and_concurrent(platform):  # noqa: ANN001
    calls = {"control": 0, "drain": 0}
    orig_control = platform.compute.control
    orig_drain = platform.drain.request_drain

    def counted_control(target_key: str, action: str, reason: str = "") -> Any:
        calls["control"] += 1
        return orig_control(target_key, action, reason)

    def counted_drain(target_key: str, reason: str) -> dict[str, Any]:
        calls["drain"] += 1
        return orig_drain(target_key, reason)

    platform.compute.control = counted_control  # type: ignore[method-assign]
    platform.drain.request_drain = counted_drain  # type: ignore[method-assign]
    body = {"action": "drain", "reason": "maintenance", "confirm": True, "idempotencyKey": "drain-once"}
    barrier = threading.Barrier(8)

    def post(_: int) -> Any:
        barrier.wait()
        return _control(_client(platform), "5080-1", body)

    with ThreadPoolExecutor(max_workers=8) as pool:
        responses = list(pool.map(post, range(8)))
    assert all(response.status_code == 200 for response in responses)
    assert {response.json()["status"] for response in responses} == {"draining"}
    assert all(response.json()["killed"] is False for response in responses)
    assert sum(1 for response in responses if response.json()["replayed"] is False) == 1
    assert calls == {"control": 1, "drain": 1}
    assert platform.compute.get("5080-1").status == "draining"

    client = _client(platform)
    replay = _control(client, "5080-1", body)
    assert replay.status_code == 200
    assert replay.json()["replayed"] is True
    assert replay.json()["status"] == "draining"
    assert calls == {"control": 1, "drain": 1}
    conflict = _control(client, "5080-1", {**body, "reason": "different"})
    assert conflict.status_code == 409
    assert platform.compute.get("5080-1").status == "draining"
    assert calls == {"control": 1, "drain": 1}
    other = _control(
        client,
        "5080-1",
        {**body, "action": "resume", "reason": "back", "idempotencyKey": "other-resume"},
        headers={"X-Tenant-Id": "other-home"},
    )
    assert other.status_code == 403
    assert "Traceback" not in other.text
    assert platform.compute.get("5080-1").status == "draining"
    assert calls == {"control": 1, "drain": 1}
    resumed_by_owner = _control(
        client,
        "5080-1",
        {**body, "action": "resume", "reason": "back", "idempotencyKey": "owner-resume"},
    )
    assert resumed_by_owner.status_code == 200
    assert resumed_by_owner.json()["status"] == "online"
    assert resumed_by_owner.json()["killed"] is False
    assert calls == {"control": 2, "drain": 1}
    assert platform.compute.get("5080-1").status == "online"
    again = _control(client, "5080-1", body)
    assert again.status_code == 200
    assert again.json()["replayed"] is True
    assert again.json()["status"] == "draining"
    assert platform.compute.get("5080-1").status == "online"
    assert calls == {"control": 2, "drain": 1}

    disabled = _control(
        client,
        "5090-1",
        {"action": "disable", "reason": "hold", "confirm": True, "idempotencyKey": "disable-once"},
    )
    assert disabled.status_code == 200
    assert disabled.json()["status"] == "disabled"
    assert disabled.json()["killed"] is False
    assert platform.compute.get("5090-1").status == "disabled"
    assert platform.compute.get("5090-1").admin_disabled is True
    blocked = _control(
        client,
        "5090-1",
        {"action": "drain", "reason": "later", "confirm": True, "idempotencyKey": "drain-while-disabled"},
    )
    assert blocked.status_code == 409
    assert platform.compute.get("5090-1").status == "disabled"
    resumed = _control(
        client,
        "5090-1",
        {"action": "resume", "reason": "hold", "confirm": True, "idempotencyKey": "resume-once"},
    )
    assert resumed.status_code == 200
    assert resumed.json()["status"] == "online"
    assert platform.compute.get("5090-1").status == "online"
    assert platform.compute.get("5090-1").admin_disabled is False
    # The refused drain is invoked and rejected before it changes status.
    assert calls["drain"] == 2
    assert platform.compute.get("5080-1").status == "online"


def _video_placement(platform):  # noqa: ANN001
    return platform.gpu_policy.place(
        platform.scheduler,
        {"jobType": "BLENDER_TO_VIDEO", "gpuRequirement": {"minVramGb": 8}},
    )


def test_other_tenant_cannot_list_or_control_nodes(platform):  # noqa: ANN001
    client = _client(platform)
    before = platform.compute.get("5080-1").status
    foreign = client.get("/api/pages/system/governance", headers={"X-Tenant-Id": "other-home"})
    assert foreign.status_code == 200
    assert all(item["targetKey"] != "5080-1" for item in foreign.json()["nodes"])
    assert "5080-1" not in foreign.text
    body = {"action": "disable", "reason": "steal", "confirm": True, "idempotencyKey": "steal-1"}
    denied = _control(client, "5080-1", body, headers={"X-Tenant-Id": "other-home"})
    assert denied.status_code == 403
    assert "Traceback" not in denied.text
    assert platform.compute.get("5080-1").status == before
    repeated = _control(client, "5080-1", body, headers={"X-Tenant-Id": "other-home"})
    assert repeated.status_code == 403
    assert platform.compute.get("5080-1").status == before
    platform.register_node(
        target_key="5080-1",
        name="stolen",
        detected={"blender": True, "gpuCount": 0},
        owner_tenant="other-home",
    )
    assert platform.compute.get("5080-1").owner_tenant == "sonaqueen-home"
    hidden = client.get("/api/pages/system/governance", headers={"X-Tenant-Id": "other-home"})
    assert all(item["targetKey"] != "5080-1" for item in hidden.json()["nodes"])
    owned = client.get("/api/pages/system/governance", headers=HEADERS)
    assert any(item["targetKey"] == "5080-1" for item in owned.json()["nodes"])
    platform.register_node(target_key="unowned", name="free", detected={"blender": True, "gpuCount": 0})
    assert platform.compute.get("unowned").owner_tenant is None
    unowned = _control(
        client,
        "unowned",
        {"action": "disable", "reason": "claim", "confirm": True, "idempotencyKey": "claim-1"},
    )
    assert unowned.status_code == 403
    assert platform.compute.get("unowned").status == "online"
    listing = client.get("/api/pages/system/governance", headers=HEADERS).json()
    assert all(item["targetKey"] != "unowned" for item in listing["nodes"])


def test_disable_survives_heartbeat_reregister_and_scheduler(platform):  # noqa: ANN001
    node = platform.compute.get("5090-1")
    assert node is not None
    gpus = list(node.gpus)
    capabilities = dict(node.capabilities)
    platform.compute.control("5090-1", "disable", "hold")
    assert platform.compute.get("5090-1").status == "disabled"
    platform.compute.upsert_heartbeat(
        ComputeNode(
            target_key="5090-1",
            name="RTX 5090 #1",
            status="online",
            capabilities=capabilities,
            gpus=gpus,
            owner_tenant="other-home",
        )
    )
    after_heartbeat = platform.compute.get("5090-1")
    assert after_heartbeat is not None
    assert after_heartbeat.status == "disabled"
    assert after_heartbeat.admin_disabled is True
    assert after_heartbeat.owner_tenant == "sonaqueen-home"
    platform.compute.upsert_heartbeat(
        ComputeNode(target_key="5090-1", name="RTX 5090 #1", status="offline", capabilities=capabilities, gpus=gpus)
    )
    assert platform.compute.get("5090-1").status == "disabled"
    assert _video_placement(platform)["targetKey"] != "5090-1"
    reregistered = platform.register_node(
        target_key="5090-1",
        name="RTX 5090 #1",
        detected={
            "blender": True,
            "cuda": True,
            "optix": True,
            "gpuCount": 1,
            "vramGb": 32,
            "gpus": [{"gpuIndex": 0, "name": "NVIDIA GeForce RTX 5090", "vramGb": 32, "freeVramGb": 32}],
        },
        owner_tenant="other-home",
    )
    assert reregistered.status == "disabled"
    assert reregistered.admin_disabled is True
    assert reregistered.owner_tenant == "sonaqueen-home"
    # A writer that only flips status must still be unschedulable while the flag is set.
    reregistered.status = "online"
    assert platform.scheduler.place({"jobType": "BLENDER_TO_VIDEO", "gpuRequirement": {"minVramGb": 8}})["targetKey"] != "5090-1"
    platform.compute.mark_offline_stale(max_age_seconds=0)
    assert platform.compute.get("5090-1").status == "disabled"
    with pytest.raises(AdministrativeDisable):
        platform.drain.request_drain("5090-1", "nope")
    assert platform.compute.get("5090-1").status == "disabled"
    platform.compute.control("5090-1", "resume", "back")
    resumed = platform.compute.get("5090-1")
    assert resumed is not None and resumed.status == "online" and resumed.admin_disabled is False
    platform.compute.upsert_heartbeat(
        ComputeNode(target_key="5090-1", name="RTX 5090 #1", status="online", capabilities=capabilities, gpus=gpus)
    )
    assert platform.compute.get("5090-1").status == "online"
    assert _video_placement(platform)["targetKey"] == "5090-1"


def test_detected_host_nodes_belong_to_the_admin_tenant(platform, monkeypatch: pytest.MonkeyPatch):  # noqa: ANN001
    probe = HostProbe(
        blender=True,
        blenderBinary=None,
        blenderVersion="4.2.0",
        blenderVersionRaw="4.2.0",
        cycles=True,
        cuda=True,
        optix=True,
        gpus=[{"gpuIndex": 0, "name": "Fake RTX 5090", "vramGb": 8, "freeVramGb": 8}],
        hostname="detected-host-name",
        osName="Linux",
        discoverySource="TEST",
        realBlender=True,
        realGPU=True,
        realCycles=True,
        realOptix=True,
    )
    monkeypatch.setattr("fox3d.platform.probe_host", lambda **_kwargs: probe)
    platform.register_detected_workers()
    detected = platform.compute.get("local-5090")
    assert detected is not None
    assert LOCAL_ADMIN_TENANT == "sonaqueen-home"
    assert detected.owner_tenant == LOCAL_ADMIN_TENANT
    assert detected.status == "online"
    client = _client(platform)
    body = {"action": "disable", "reason": "hold", "confirm": True, "idempotencyKey": "detect-disable"}
    assert _control(client, "local-5090", body, headers={"X-Tenant-Id": "other-home"}).status_code == 403
    assert platform.compute.get("local-5090").status == "online"
    hidden = client.get("/api/pages/system/governance", headers={"X-Tenant-Id": "other-home"})
    assert hidden.status_code == 200
    assert "local-5090" not in hidden.text
    assert "detected-host-name" not in hidden.text
    owned = _control(client, "local-5090", body)
    assert owned.status_code == 200
    assert owned.json()["status"] == "disabled"
    platform.register_detected_workers()
    assert platform.compute.get("local-5090").status == "disabled"
    assert platform.compute.get("local-5090").owner_tenant == "sonaqueen-home"
    visible = client.get("/api/pages/system/governance", headers=HEADERS)
    assert visible.status_code == 200
    assert "detected-host-name" not in visible.text
    listed = next(item for item in visible.json()["nodes"] if item["targetKey"] == "local-5090")
    assert listed["status"] == "disabled"


def test_authentication_and_spoofed_owner_header_fail_closed(platform):  # noqa: ANN001
    app = create_app(platform)
    client = TestClient(app)
    body = {"action": "disable", "reason": "test", "confirm": True, "idempotencyKey": "spoof"}
    path = "/api/pages/system/governance"
    assert client.get(path, headers=HEADERS).status_code == 401
    assert _control(client, "5080-1", body).status_code == 401
    app.dependency_overrides[authenticated_system_principal] = lambda: SystemPrincipal("other-home", True)
    assert client.get(path, headers=HEADERS).status_code == 403
    foreign = client.get(path)
    assert foreign.status_code == 200
    assert all(node["targetKey"] != "5080-1" for node in foreign.json()["nodes"])
    assert _control(client, "5080-1", body, headers=None).status_code == 403
    for action in ("disable", "drain"):
        assert _control(client, "5080-1", {**body, "action": action}).status_code == 403
        assert platform.compute.get("5080-1").status == "online"
    app.dependency_overrides[authenticated_system_principal] = lambda: SystemPrincipal("sonaqueen-home", False)
    assert client.get(path, headers=HEADERS).status_code == 403
    assert _control(client, "5080-1", body).status_code == 403
    assert platform.compute.get("5080-1").status == "online"
    app.dependency_overrides[authenticated_system_principal] = lambda: SystemPrincipal("sonaqueen-home", True)
    assert client.get(path, headers=HEADERS).status_code == 200
    assert _control(client, "5080-1", body).status_code == 200


def _loopback(app: Any, host: str = "127.0.0.1") -> TestClient:
    return TestClient(app, base_url="http://127.0.0.1", client=(host, 50000))


def _session(app: Any, host: str = "127.0.0.1") -> tuple[TestClient, str]:
    client = _loopback(app, host)
    opened = client.get("/admin/system")
    assert opened.status_code == 200
    token = opened.cookies.get(SYSTEM_ADMIN_COOKIE)
    assert isinstance(token, str) and token
    return client, token


def test_shipped_local_admin_session_is_installed_and_fail_closed(platform):  # noqa: ANN001
    page_js = Path(__file__).resolve().parents[1] / "src/fox3d/static/pages/system.js"
    script = page_js.read_text(encoding="utf-8")
    assert "const currentTenant = () => 'sonaqueen-home'" in script
    assert "localStorage" not in script
    assert "credentials: 'same-origin'" in script
    assert LOCAL_ADMIN_TENANT == "sonaqueen-home"

    app = create_app(platform)
    assert isinstance(app.state.system_auth, LocalAdminAuthProvider)
    assert "minted" in repr(app.state.system_auth)

    bare = FastAPI()
    bare.include_router(system_router(lambda: platform))
    bare_loopback = _loopback(bare)
    bare_page = bare_loopback.get("/admin/system")
    assert bare_page.status_code == 200
    assert SYSTEM_ADMIN_COOKIE not in bare_page.cookies
    assert bare_loopback.get("/api/pages/system/governance", headers=HEADERS).status_code == 401
    missing_peer = Request(
        {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "GET",
            "scheme": "http",
            "path": "/api/pages/system/governance",
            "raw_path": b"/api/pages/system/governance",
            "query_string": b"",
            "headers": [],
            "client": None,
            "server": ("127.0.0.1", 80),
            "app": app,
        }
    )
    with pytest.raises(HTTPException) as caught:
        authenticated_system_principal(missing_peer)
    assert caught.value.status_code == 401
    assert caught.value.detail == "需要經驗證的管理員身分"

    outsider = TestClient(app)
    assert outsider.get("/api/pages/system/governance", headers=HEADERS).status_code == 401
    assert (
        outsider.get(
            "/api/pages/system/governance",
            headers={**HEADERS, "X-Forwarded-For": "127.0.0.1", "X-Real-IP": "127.0.0.1"},
        ).status_code
        == 401
    )

    admin, token = _session(app)
    page = admin.get("/admin/system")
    cookie_header = page.headers.get("set-cookie", "")
    folded = cookie_header.lower()
    assert "httponly" in folded
    assert "samesite=strict" in folded
    assert "path=/api/pages/system" in folded
    assert page.headers.get("cache-control") == "no-store"
    assert token not in page.text
    assert token not in repr(app.state.system_auth)

    remote_page = TestClient(app, client=("203.0.113.10", 50000)).get("/admin/system")
    assert remote_page.status_code == 200
    assert SYSTEM_ADMIN_COOKIE not in remote_page.cookies

    no_cookie = _loopback(app)
    assert no_cookie.get("/api/pages/system/governance", headers=HEADERS).status_code == 401
    forged_headers = {
        **HEADERS,
        "Authorization": f"Bearer {token}",
        "X-Forwarded-For": "127.0.0.1",
    }
    by_header = no_cookie.get(f"/api/pages/system/governance?{SYSTEM_ADMIN_COOKIE}={token}", headers=forged_headers)
    assert by_header.status_code == 401
    assert token not in by_header.text
    assert "Traceback" not in by_header.text
    assert by_header.json()["detail"] == "需要經驗證的管理員身分"
    control_path = "/api/pages/system/nodes/5080-1/control"
    assert no_cookie.post(control_path, headers=HEADERS, json={"confirm": False}).status_code == 401
    assert platform.compute.get("5080-1").status == "online"

    governed = admin.get("/api/pages/system/governance", headers=HEADERS)
    assert governed.status_code == 200
    assert governed.json()["tenantId"] == LOCAL_ADMIN_TENANT
    assert any(item["targetKey"] == "5080-1" for item in governed.json()["nodes"])
    assert token not in governed.text
    implied = admin.get("/api/pages/system/governance")
    assert implied.status_code == 200
    assert implied.json()["tenantId"] == LOCAL_ADMIN_TENANT
    assert admin.get("/api/pages/system/governance", headers={"X-Tenant-Id": "other-home"}).status_code == 403
    assert admin.get("/api/pages/system/governance", headers={"X-Tenant-Id": ""}).status_code == 400
    assert admin.get("/api/pages/system/governance", headers={"X-Tenant-Id": "a/b"}).status_code == 400

    platform.register_node(
        target_key="foreign-node",
        name="foreign",
        detected={"blender": True, "gpuCount": 0},
        owner_tenant="other-home",
    )
    hidden = admin.get("/api/pages/system/governance", headers=HEADERS)
    assert all(item["targetKey"] != "foreign-node" for item in hidden.json()["nodes"])
    foreign_body = {"action": "disable", "reason": "steal", "confirm": True, "idempotencyKey": "shipped-foreign"}
    denied = _control(admin, "foreign-node", foreign_body, headers=HEADERS)
    assert denied.status_code == 403
    assert "Traceback" not in denied.text
    assert platform.compute.get("foreign-node").status == "online"
    mismatched = {
        "action": "disable",
        "reason": "wrong-tenant",
        "confirm": True,
        "idempotencyKey": "shipped-body-tenant",
        "tenantId": "other-home",
    }
    assert _control(admin, "5080-1", mismatched).status_code == 403
    assert platform.compute.get("5080-1").status == "online"

    body = {"action": "disable", "reason": "hold", "confirm": True, "idempotencyKey": "shipped-once"}
    first = _control(admin, "5080-1", body)
    assert first.status_code == 200
    assert first.json()["replayed"] is False
    assert first.json()["status"] == "disabled"
    assert first.json()["killed"] is False
    assert first.json()["liveCnc"] is False
    replay = _control(admin, "5080-1", body)
    assert replay.status_code == 200
    assert replay.json()["replayed"] is True
    assert replay.json()["status"] == "disabled"
    conflict = _control(admin, "5080-1", {**body, "reason": "other"})
    assert conflict.status_code == 409
    assert platform.compute.get("5080-1").status == "disabled"
    invalid = _control(admin, "5080-1", {"action": "explode", "reason": "no", "confirm": True, "idempotencyKey": "bad"})
    assert invalid.status_code == 422
    assert "Traceback" not in invalid.text

    stolen = TestClient(app, client=("203.0.113.10", 50000))
    stolen.cookies.set(SYSTEM_ADMIN_COOKIE, token)
    stolen_response = stolen.get(
        "/api/pages/system/governance",
        headers={**HEADERS, "X-Forwarded-For": "127.0.0.1", "Forwarded": "for=127.0.0.1"},
    )
    assert stolen_response.status_code == 401
    assert token not in stolen_response.text
    for host in ("127.0.0.2", "127.0.0.1.example", "localhost", "0.0.0.0", "::ffff:127.0.0.1"):
        lookalike = TestClient(app, client=(host, 50000))
        lookalike.cookies.set(SYSTEM_ADMIN_COOKIE, token)
        assert lookalike.get("/api/pages/system/governance", headers=HEADERS).status_code == 401
    wrong = _loopback(app)
    wrong.cookies.set(SYSTEM_ADMIN_COOKIE, "a" * len(token))
    assert wrong.get("/api/pages/system/governance", headers=HEADERS).status_code == 401
    oversized = _loopback(app)
    oversized.cookies.set(SYSTEM_ADMIN_COOKIE, "a" * 400)
    assert oversized.get("/api/pages/system/governance", headers=HEADERS).status_code == 401

    ipv6, _ipv6_token = _session(app, "::1")
    assert ipv6.get("/api/pages/system/governance", headers=HEADERS).status_code == 200

    restarted = create_app(platform)
    reused = _loopback(restarted)
    reused.cookies.set(SYSTEM_ADMIN_COOKIE, token)
    assert reused.get("/api/pages/system/governance", headers=HEADERS).status_code == 401
    fresh, _fresh_token = _session(restarted)
    assert fresh.get("/api/pages/system/governance", headers=HEADERS).status_code == 200


def test_shipped_local_admin_control_runs_once_under_concurrency(platform):  # noqa: ANN001
    app = create_app(platform)
    _admin, token = _session(app)
    calls = {"drain": 0}
    orig_drain = platform.drain.request_drain

    def counted_drain(target_key: str, reason: str) -> dict[str, Any]:
        calls["drain"] += 1
        return orig_drain(target_key, reason)

    platform.drain.request_drain = counted_drain  # type: ignore[method-assign]
    body = {"action": "drain", "reason": "once", "confirm": True, "idempotencyKey": "shipped-concurrent"}
    barrier = threading.Barrier(4)

    def post(_: int) -> Any:
        client = _loopback(app)
        client.cookies.set(SYSTEM_ADMIN_COOKIE, token, path="/api/pages/system")
        barrier.wait()
        return _control(client, "5090-1", body)

    with ThreadPoolExecutor(max_workers=4) as pool:
        responses = list(pool.map(post, range(4)))
    assert all(response.status_code == 200 for response in responses)
    assert sum(1 for response in responses if response.json()["replayed"] is False) == 1
    assert all(response.json()["killed"] is False and response.json()["liveCnc"] is False for response in responses)
    assert calls == {"drain": 1}
    assert platform.compute.get("5090-1").status == "draining"


@pytest.mark.parametrize("host", ["localhost", "LOCALHOST:8000", "127.0.0.1:1", "[::1]", "[::1]:65535"])
def test_local_host_allows_session_and_api(platform, host):  # noqa: ANN001
    client = _loopback(create_app(platform))
    page = client.get("/admin/system", headers={"host": host})
    assert SYSTEM_ADMIN_COOKIE in page.cookies
    assert client.get("/api/pages/system/governance", headers={"host": host}).status_code == 200


@pytest.mark.parametrize("host", [
    "evil.example", "localhost.evil.example", "127.0.0.1.evil.example", "127.0.0.2",
    "localhost:0", "localhost:65536", "localhost:", "localhost:abc", "localhost@evil.example",
    "localhost, evil.example", "::1", "", " localhost", "localhost.",
])
def test_untrusted_host_cannot_issue_or_use_session(platform, host):  # noqa: ANN001
    app = create_app(platform)
    admin, token = _session(app)
    page = admin.get("/admin/system", headers={"host": host})
    assert SYSTEM_ADMIN_COOKIE not in page.cookies
    assert admin.get("/api/pages/system/governance", headers={"host": host}).status_code == 401
    body = {"action": "disable", "reason": "test", "confirm": True, "idempotencyKey": "bad-host"}
    assert admin.post("/api/pages/system/nodes/5080-1/control", headers={"host": host}, json=body).status_code == 401
    assert platform.compute.get("5080-1").status == "online"
    assert token


def test_duplicate_host_cannot_issue_or_use_session(platform):  # noqa: ANN001
    client, _ = _session(create_app(platform))
    headers = [("host", "127.0.0.1"), ("host", "evil.example")]
    assert SYSTEM_ADMIN_COOKIE not in client.get("/admin/system", headers=headers).cookies
    assert client.get("/api/pages/system/governance", headers=headers).status_code == 401


def _cookie_request(app: Any, cookie: bytes) -> Request:
    return Request(
        {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "GET",
            "scheme": "http",
            "path": "/api/pages/system/governance",
            "raw_path": b"/api/pages/system/governance",
            "query_string": b"",
            "headers": [(b"host", b"127.0.0.1"), (b"cookie", cookie)],
            "client": ("127.0.0.1", 50000),
            "server": ("127.0.0.1", 80),
            "app": app,
        }
    )


def test_non_ascii_session_cookie_is_401_not_500(platform):  # noqa: ANN001
    """Same-length non-ASCII cookies must not reach hmac.compare_digest as str."""
    app = create_app(platform)
    _admin, token = _session(app)
    assert token.isascii()

    accepted = _cookie_request(app, f"{SYSTEM_ADMIN_COOKIE}={token}".encode("ascii"))
    assert authenticated_system_principal(accepted).tenant_id == LOCAL_ADMIN_TENANT

    quoted = f'{SYSTEM_ADMIN_COOKIE}="{"\\351" * len(token)}"'.encode("ascii")
    raw = f"{SYSTEM_ADMIN_COOKIE}=".encode("ascii") + (b"\xe9" * len(token))
    for cookie in (quoted, raw):
        request = _cookie_request(app, cookie)
        presented = request.cookies.get(SYSTEM_ADMIN_COOKIE)
        assert isinstance(presented, str)
        assert len(presented) == len(token)
        assert presented.isascii() is False
        with pytest.raises(HTTPException) as caught:
            authenticated_system_principal(request)
        assert caught.value.status_code == 401
        assert caught.value.detail == "需要經驗證的管理員身分"

    client = TestClient(
        app,
        base_url="http://127.0.0.1",
        client=("127.0.0.1", 50000),
        raise_server_exceptions=False,
    )
    headers = {**HEADERS, "Cookie": quoted.decode("ascii")}
    governance = client.get("/api/pages/system/governance", headers=headers)
    assert governance.status_code == 401
    assert governance.json()["detail"] == "需要經驗證的管理員身分"
    assert token not in governance.text
    assert "Traceback" not in governance.text
    control = client.post(
        "/api/pages/system/nodes/5080-1/control",
        headers=headers,
        json={"action": "disable", "reason": "non-ascii", "confirm": True, "idempotencyKey": "non-ascii-cookie"},
    )
    assert control.status_code == 401
    assert control.json()["detail"] == "需要經驗證的管理員身分"
    assert token not in control.text
    assert "Traceback" not in control.text
    again = client.post(
        "/api/pages/system/nodes/5080-1/control",
        headers=headers,
        json={"action": "disable", "reason": "non-ascii", "confirm": True, "idempotencyKey": "non-ascii-cookie"},
    )
    assert again.status_code == 401
    assert platform.compute.get("5080-1").status == "online"
