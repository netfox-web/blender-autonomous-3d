"""System page, feature registration, governance summary and local node control."""

from __future__ import annotations

import os
import socket
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pytest
from fastapi.testclient import TestClient

from fox3d.admin_pages.system import FEATURES
from fox3d.api import create_app
from fox3d.capabilities import BLENDER_PREVIEW
from fox3d.ops import LineageRecord

HEADERS = {"X-Tenant-Id": "sonaqueen-home"}
SECRET_PATH = "/opt/fox3d-secret-host/blender"
SECRET_HOST = "should-not-leak-host"
SIGNATURE_MARKER = "SIGNATURE_MARKER_SHOULD_NOT_LEAK"


def _client(platform):  # noqa: ANN001
    return TestClient(create_app(platform))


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
    js = client.get("/admin/pages/assets/system.js").text
    for banned in ("innerHTML", "insertAdjacentHTML", "outerHTML", "document.write"):
        assert banned not in js
    assert "dialog.returnValue = '';\n    dialog.showModal();" in js
    assert "textContent" in js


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
    for raw, own, foreign in (
        (left.text, job_a["jobId"], job_b["jobId"]),
        (right.text, job_b["jobId"], job_a["jobId"]),
        (empty.text, "", job_a["jobId"]),
    ):
        if own:
            assert own not in raw
        assert foreign not in raw
        assert job_b["jobId"] not in empty.text
        assert SECRET_PATH not in raw
        assert SECRET_HOST not in raw
        assert SIGNATURE_MARKER not in raw
        assert "fox3d-builtin" not in raw
        assert str(platform.root) not in raw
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
    listed = next(node for node in body_a["nodes"] if node["targetKey"] == "5080-1")
    assert listed["status"] == "online"
    assert listed["truth"] == "MOCK"
    assert "binary" not in listed and "hostname" not in listed
    assert SECRET_PATH not in str(listed)
    script = next(item for item in body_a["scripts"] if item["name"] == "experimental.py")
    assert script["signatureStatus"] == "SIGNED"
    assert isinstance(script["sha256"], str) and len(script["sha256"]) == 64 and script["sha256"] != "REDACTED"
    assert script["status"] == "EXPERIMENTAL"
    assert "deny_all" in script["networkRestrictions"]
    assert script["resourceLimits"]["cpuSeconds"] == 120
    assert "signature" not in script
    builtin = next(item for item in body_a["scripts"] if item["name"] == "blender_job.py")
    assert builtin["signatureStatus"] == "SIGNED"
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
    created = platform.register_node(target_key="missing-node", name="later", detected={"blender": True, "gpuCount": 0})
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
        {**body, "action": "resume", "reason": "back"},
        headers={"X-Tenant-Id": "other-home"},
    )
    assert other.status_code == 200
    assert other.json()["status"] == "online"
    assert other.json()["killed"] is False
    assert calls == {"control": 2, "drain": 1}
    assert platform.compute.get("5080-1").status == "online"
    again = _control(client, "5080-1", body)
    assert again.status_code == 200
    assert again.json()["replayed"] is True
    assert calls == {"control": 2, "drain": 1}

    disabled = _control(
        client,
        "5090-1",
        {"action": "disable", "reason": "hold", "confirm": True, "idempotencyKey": "disable-once"},
    )
    assert disabled.status_code == 200
    assert disabled.json()["status"] == "offline"
    assert disabled.json()["killed"] is False
    assert platform.compute.get("5090-1").status == "offline"
    resumed = _control(
        client,
        "5090-1",
        {"action": "resume", "reason": "hold", "confirm": True, "idempotencyKey": "resume-once"},
    )
    assert resumed.status_code == 200
    assert resumed.json()["status"] == "online"
    assert calls["drain"] == 1
