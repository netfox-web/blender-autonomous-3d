"""HTTP API tests for /api/pages/render/media-plans (issue #1130)."""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Lock
from typing import Any

import pytest
from fastapi.testclient import TestClient

from fox3d.admin_pages import render as render_page
from fox3d.api import create_app
from fox3d.platform import Platform
from fox3d.twin import ProductDigitalTwin

BASE = "/api/pages/render/media-plans"
TENANT_A = "tenant-a"
TENANT_B = "tenant-b"
H_A = {"X-Tenant-Id": TENANT_A}
H_B = {"X-Tenant-Id": TENANT_B}


def _create_twin(
    platform: Platform,
    *,
    tenant: str = TENANT_A,
    sku: str = "SQ-MEDIA-001",
    metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "tenantId": tenant,
        "sku": sku,
        "dimensions": {"width": 600, "height": 900, "depth": 400},
    }
    if metadata is not None:
        payload["productMetadata"] = metadata
    return platform.create_twin(payload)


def test_synthetic_dataset_mock_idempotent_concurrent_no_duplicate_dam(
    platform: Platform,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    twin = _create_twin(platform, sku="SQ-SYN-1")
    client = TestClient(create_app(platform))

    calls = 0
    call_lock = Lock()
    original_synthetic = platform.synthetic_dataset

    def counted_synthetic(*, tenant_id: str, twin_id: str, frames: int = 8) -> dict[str, Any]:
        nonlocal calls
        with call_lock:
            calls += 1
        return original_synthetic(tenant_id=tenant_id, twin_id=twin_id, frames=frames)

    monkeypatch.setattr(platform, "synthetic_dataset", counted_synthetic)

    dam_before = len(platform.dam._index)
    payload = {
        "twinId": twin["twinId"],
        "kind": "SYNTHETIC_DATASET",
        "idempotencyKey": "syn-idem-once",
    }

    with ThreadPoolExecutor(max_workers=4) as pool:
        responses = list(pool.map(lambda _: client.post(BASE, headers=H_A, json=payload), range(4)))

    assert all(r.status_code == 200 for r in responses), [r.text for r in responses]
    first = responses[0].json()
    assert all(r.json() == first for r in responses)
    assert calls == 1

    dam_after_first = len(platform.dam._index)
    assert dam_after_first > dam_before

    # Sequential replay must return identical plan without extra DAM writes.
    replay = client.post(BASE, headers=H_A, json=payload)
    assert replay.status_code == 200
    assert replay.json() == first
    assert calls == 1
    assert len(platform.dam._index) == dam_after_first

    assert first["status"] == "MOCK"
    assert first["truthLabel"] == "MOCK"
    assert first["mockBlender"] is True
    assert first["realBlender"] is False
    assert first["videoGenerated"] is False
    assert "doorOpenReal" not in first
    assert "REAL" not in json.dumps(first)
    assert first["result"]["manifest"]["manifestAssetId"]
    assert first["result"]["manifest"]["aovLabel"] == "MOCK"

    # Reusing the same idempotencyKey with a different kind/twin must fail with 409 and not write DAM.
    conflict = client.post(BASE, headers=H_A, json={**payload, "kind": "AR_STUB"})
    assert conflict.status_code == 409
    assert len(platform.dam._index) == dam_after_first


def test_ar_stub_uses_ar_exporter_marks_stub_usdz_reserved_and_is_idempotent(
    platform: Platform,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    twin = _create_twin(platform, sku="SQ-AR-001")
    client = TestClient(create_app(platform))

    export_calls = 0
    execute_calls = 0
    orig_export = platform.ar.export
    orig_exec = platform.execute_job

    def counted_export(twin_dict: dict[str, Any], dest: Path) -> dict[str, Any]:
        nonlocal export_calls
        export_calls += 1
        return orig_export(twin_dict, dest)

    def counted_exec(*args: Any, **kwargs: Any) -> dict[str, Any]:
        nonlocal execute_calls
        execute_calls += 1
        return orig_exec(*args, **kwargs)

    monkeypatch.setattr(platform.ar, "export", counted_export)
    monkeypatch.setattr(platform, "execute_job", counted_exec)

    dam_before = len(platform.dam._index)
    payload = {
        "twinId": twin["twinId"],
        "kind": "AR_STUB",
        "idempotencyKey": "ar-idem-1",
    }

    with ThreadPoolExecutor(max_workers=4) as pool:
        responses = list(pool.map(lambda _: client.post(BASE, headers=H_A, json=payload), range(4)))

    assert all(r.status_code == 200 for r in responses)
    body = responses[0].json()
    assert all(r.json() == body for r in responses)
    assert export_calls == 1
    assert execute_calls == 0

    dam_after = len(platform.dam._index)
    assert dam_after == dam_before + 1

    assert body["status"] == "STUB"
    assert body["truthLabel"] == "STUB"
    assert body["usdzReserved"] is True
    assert body["videoGenerated"] is False
    assert "doorOpenReal" not in body
    assert "REAL" not in json.dumps(body)

    result = body["result"]
    assert result["truthLabel"] == "STUB"
    assert result["usdzReserved"] is True
    assert result["webFriendly"] is False
    assert result["glbAssetId"]
    assert len(result["lod"]) == 3
    # Never leak internal server root paths in HTTP payloads.
    assert str(platform.root) not in json.dumps(body)

    # Stored DAM asset is accessible only to Tenant A.
    asset_id = result["glbAssetId"]
    assert client.get(f"/api/assets/{asset_id}", headers=H_A).status_code == 200
    assert client.get(f"/api/assets/{asset_id}", headers=H_B).status_code == 404


def test_assembly_plan_returns_plan_only_without_video_or_door_open_real(
    platform: Platform,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    twin = _create_twin(
        platform,
        sku="SQ-ASM-001",
        metadata={"components": [{"partName": "side-left"}, {"partName": "shelf"}, {"partName": "door-front"}]},
    )
    client = TestClient(create_app(platform))

    asm_calls = 0
    exec_calls = 0
    video_calls = 0
    orig_asm = platform.assembly.from_component_graph
    orig_exec = platform.execute_job
    orig_video = platform.gateway.generate_video

    def counted_asm(spec: dict[str, Any]) -> dict[str, Any]:
        nonlocal asm_calls
        asm_calls += 1
        return orig_asm(spec)

    def counted_exec(*args: Any, **kwargs: Any) -> dict[str, Any]:
        nonlocal exec_calls
        exec_calls += 1
        return orig_exec(*args, **kwargs)

    def counted_video(*args: Any, **kwargs: Any) -> dict[str, Any]:
        nonlocal video_calls
        video_calls += 1
        return orig_video(*args, **kwargs)

    monkeypatch.setattr(platform.assembly, "from_component_graph", counted_asm)
    monkeypatch.setattr(platform, "execute_job", counted_exec)
    monkeypatch.setattr(platform.gateway, "generate_video", counted_video)

    dam_before = len(platform.dam._index)
    res = client.post(
        BASE,
        headers=H_A,
        json={"twinId": twin["twinId"], "kind": "ASSEMBLY_PLAN", "idempotencyKey": "asm-idem-1"},
    )
    assert res.status_code == 200, res.text
    body = res.json()

    assert asm_calls == 1
    assert exec_calls == 0
    assert video_calls == 0
    assert len(platform.dam._index) == dam_before

    assert body["status"] == "PLAN"
    assert body["truthLabel"] == "PLAN"
    assert body["videoGenerated"] is False
    assert "doorOpenReal" not in body
    assert "doorOpenReal" not in json.dumps(body)
    assert "REAL" not in json.dumps(body)

    result = body["result"]
    assert result["truthLabel"] == "PLAN"
    assert [p["part"] for p in result["explode"]] == ["side-left", "shelf", "door-front"]
    assert result["assembly"] == list(reversed(result["explode"]))
    assert result["disassembly"] == result["explode"]


@pytest.mark.parametrize("kind", ["SYNTHETIC_DATASET", "AR_STUB", "ASSEMBLY_PLAN"])
def test_non_mock_returns_blocked_and_never_executes_job_or_writes_dam(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
) -> None:
    plat = Platform(root=tmp_path / f"nonmock-{kind.lower()}", mock_blender=False)
    twin = plat.twins.create(
        ProductDigitalTwin(tenantId=TENANT_A, sku=f"SQ-NM-{kind}"),
        glb_bytes=b"glTF\x02\x00\x00\x00" + b"\x00" * 16,
    )
    client = TestClient(create_app(plat))

    exec_calls = 0
    syn_calls = 0
    ar_calls = 0
    asm_calls = 0

    def fail_exec(*args: Any, **kwargs: Any) -> dict[str, Any]:
        nonlocal exec_calls
        exec_calls += 1
        raise AssertionError("execute_job must not be called in non-mock mode")

    def fail_syn(*args: Any, **kwargs: Any) -> dict[str, Any]:
        nonlocal syn_calls
        syn_calls += 1
        raise AssertionError("synthetic_dataset must not be called in non-mock mode")

    def fail_ar(*args: Any, **kwargs: Any) -> dict[str, Any]:
        nonlocal ar_calls
        ar_calls += 1
        raise AssertionError("ARExporter.export must not be called in non-mock mode")

    def fail_asm(*args: Any, **kwargs: Any) -> dict[str, Any]:
        nonlocal asm_calls
        asm_calls += 1
        raise AssertionError("AssemblyAnimator must not be called in non-mock mode")

    monkeypatch.setattr(plat, "execute_job", fail_exec)
    monkeypatch.setattr(plat, "synthetic_dataset", fail_syn)
    monkeypatch.setattr(plat.ar, "export", fail_ar)
    monkeypatch.setattr(plat.assembly, "from_component_graph", fail_asm)

    dam_before = len(plat.dam._index)
    payload = {"twinId": twin.twinId, "kind": kind, "idempotencyKey": f"nonmock-{kind}"}
    res = client.post(BASE, headers=H_A, json=payload)
    assert res.status_code == 200, res.text
    body = res.json()

    assert body["status"] == "BLOCKED"
    assert body["truthLabel"] == "BLOCKED"
    assert body["blockedReason"] == "BLOCKED_MOCK_BLENDER_REQUIRED"
    assert body["error"] == "BLOCKED_MOCK_BLENDER_REQUIRED"
    assert body["mockBlender"] is False
    assert body["realBlender"] is False
    assert body["videoGenerated"] is False
    assert body["result"] is None
    assert "doorOpenReal" not in body
    assert exec_calls == 0
    assert syn_calls == 0
    assert ar_calls == 0
    assert asm_calls == 0
    assert len(plat.dam._index) == dam_before

    # Replay returns same blocked plan record idempotently.
    replay = client.post(BASE, headers=H_A, json=payload)
    assert replay.status_code == 200
    assert replay.json() == body


def test_cross_tenant_isolation_and_list_get_endpoints(platform: Platform) -> None:
    twin_a = _create_twin(platform, tenant=TENANT_A, sku="SQ-ISO-A")
    twin_b = _create_twin(platform, tenant=TENANT_B, sku="SQ-ISO-B")
    client = TestClient(create_app(platform))

    # Cross-tenant POST against Tenant A's twin returns 404.
    foreign_post = client.post(
        BASE,
        headers=H_B,
        json={"twinId": twin_a["twinId"], "kind": "AR_STUB", "idempotencyKey": "cross-post"},
    )
    assert foreign_post.status_code == 404

    # Missing twin returns 404.
    missing_post = client.post(
        BASE,
        headers=H_A,
        json={"twinId": "no-such-twin", "kind": "AR_STUB", "idempotencyKey": "missing-twin"},
    )
    assert missing_post.status_code == 404

    created_a = client.post(
        BASE,
        headers=H_A,
        json={"twinId": twin_a["twinId"], "kind": "ASSEMBLY_PLAN", "idempotencyKey": "iso-a-1"},
    )
    assert created_a.status_code == 200
    plan_a = created_a.json()

    created_b = client.post(
        BASE,
        headers=H_B,
        json={"twinId": twin_b["twinId"], "kind": "AR_STUB", "idempotencyKey": "iso-b-1"},
    )
    assert created_b.status_code == 200
    plan_b = created_b.json()

    # Tenant A sees only Tenant A's plan; Tenant B sees only Tenant B's plan.
    list_a = client.get(BASE, headers=H_A)
    assert list_a.status_code == 200
    assert [item["planId"] for item in list_a.json()["items"]] == [plan_a["planId"]]
    assert list_a.json()["total"] == 1

    list_b = client.get(BASE, headers=H_B)
    assert list_b.status_code == 200
    assert [item["planId"] for item in list_b.json()["items"]] == [plan_b["planId"]]

    # Single-record GET enforces tenant isolation (404 across tenants).
    assert client.get(f"{BASE}/{plan_a['planId']}", headers=H_A).json() == plan_a
    assert client.get(f"{BASE}/{plan_a['planId']}", headers=H_B).status_code == 404
    assert client.get(f"{BASE}/{plan_b['planId']}", headers=H_A).status_code == 404
    assert client.get(f"{BASE}/nonexistent-plan", headers=H_A).status_code == 404

    # Tenant header required (400) and body tenantId guard (403/422).
    assert client.get(BASE).status_code == 400
    assert client.get(f"{BASE}/{plan_a['planId']}").status_code == 400
    assert client.post(BASE, json={"twinId": twin_a["twinId"], "kind": "AR_STUB", "idempotencyKey": "k"}).status_code == 400
    assert (
        client.post(
            BASE,
            headers=H_A,
            json={"tenantId": TENANT_B, "twinId": twin_a["twinId"], "kind": "AR_STUB", "idempotencyKey": "k-mismatch"},
        ).status_code
        == 403
    )
    assert (
        client.post(
            BASE,
            headers=H_A,
            json={"tenantId": 123, "twinId": twin_a["twinId"], "kind": "AR_STUB", "idempotencyKey": "k-bad-tid"},
        ).status_code
        == 422
    )


def test_malformed_kind_returns_422_and_does_not_execute(platform: Platform) -> None:
    twin = _create_twin(platform, sku="SQ-BAD-KIND")
    client = TestClient(create_app(platform))
    dam_before = len(platform.dam._index)

    bad_kinds: list[Any] = [
        "BLENDER_TO_VIDEO",
        "VIDEO",
        "PRODUCT_360",
        "",
        "   ",
        None,
        123,
        True,
        ["AR_STUB"],
        "ar_stub",
        "SYNTHETIC_DATASET ",
    ]
    for bad_kind in bad_kinds:
        res = client.post(
            BASE,
            headers=H_A,
            json={"twinId": twin["twinId"], "kind": bad_kind, "idempotencyKey": "bad-kind-key"},
        )
        assert res.status_code == 422, f"{bad_kind!r} -> {res.status_code} {res.text}"
    assert len(platform.dam._index) == dam_before
    assert client.get(BASE, headers=H_A).json()["items"] == []


def test_removing_kind_check_breaks_422_guard(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Mutation check: bypassing _validate_kind causes malformed kind to stop returning 422."""
    plat = Platform(root=tmp_path / "nonmock-mutation", mock_blender=False)
    twin = plat.twins.create(
        ProductDigitalTwin(tenantId=TENANT_A, sku="SQ-MUT-1"),
        glb_bytes=b"glTF\x02\x00\x00\x00" + b"\x00" * 16,
    )
    client = TestClient(create_app(plat))
    bad_payload = {"twinId": twin.twinId, "kind": "BLENDER_TO_VIDEO", "idempotencyKey": "mut-1"}

    # With kind validation active, malformed kind MUST return 422 even in non-mock mode.
    guarded = client.post(BASE, headers=H_A, json=bad_payload)
    assert guarded.status_code == 422

    # If the kind check is removed, the same request slips through instead of returning 422.
    monkeypatch.setattr(render_page, "_validate_kind", lambda raw: str(raw))
    unguarded = client.post(BASE, headers=H_A, json=bad_payload)
    assert unguarded.status_code != 422


def test_missing_or_malformed_fields_return_422(platform: Platform) -> None:
    client = TestClient(create_app(platform))
    bad_bodies: list[Any] = [
        None,
        [],
        "not-an-object",
        {},
        {"kind": "AR_STUB", "idempotencyKey": "k1"},
        {"twinId": "", "kind": "AR_STUB", "idempotencyKey": "k1"},
        {"twinId": "   ", "kind": "AR_STUB", "idempotencyKey": "k1"},
        {"twinId": 42, "kind": "AR_STUB", "idempotencyKey": "k1"},
        {"twinId": "t1", "idempotencyKey": "k1"},
        {"twinId": "t1", "kind": "AR_STUB"},
        {"twinId": "t1", "kind": "AR_STUB", "idempotencyKey": ""},
        {"twinId": "t1", "kind": "AR_STUB", "idempotencyKey": "   "},
        {"twinId": "t1", "kind": "AR_STUB", "idempotencyKey": 99},
        {"twinId": "t1", "kind": "AR_STUB", "idempotencyKey": "x" * 201},
        {"twinId": "t1", "kind": "SYNTHETIC_DATASET", "idempotencyKey": "k1", "frames": 0},
        {"twinId": "t1", "kind": "SYNTHETIC_DATASET", "idempotencyKey": "k1", "frames": 33},
        {"twinId": "t1", "kind": "SYNTHETIC_DATASET", "idempotencyKey": "k1", "frames": True},
        {"twinId": "t1", "kind": "ASSEMBLY_PLAN", "idempotencyKey": "k1", "components": "bad"},
        {"twinId": "t1", "kind": "ASSEMBLY_PLAN", "idempotencyKey": "k1", "components": [{"partName": ""}]},
    ]
    for bad_body in bad_bodies:
        res = client.post(BASE, headers=H_A, json=bad_body)
        assert res.status_code == 422, f"{bad_body!r} -> {res.status_code} {res.text}"


def test_list_query_validation_and_persistence_across_restart(platform: Platform) -> None:
    twin = _create_twin(platform, sku="SQ-PERSIST")
    client = TestClient(create_app(platform))

    assert client.get(BASE, headers=H_A, params={"limit": 0}).status_code == 422
    assert client.get(BASE, headers=H_A, params={"offset": -1}).status_code == 422
    assert client.get(BASE, headers=H_A, params={"twinId": "   "}).status_code == 422

    created = client.post(
        BASE,
        headers=H_A,
        json={"twinId": twin["twinId"], "kind": "AR_STUB", "idempotencyKey": "persist-1"},
    )
    assert created.status_code == 200
    plan = created.json()

    # Fresh Platform instance against the same root reloads persisted plans and preserves idempotency.
    restarted = Platform(root=platform.root, mock_blender=True)
    restarted_client = TestClient(create_app(restarted))
    dam_before = len(restarted.dam._index)

    got = restarted_client.get(f"{BASE}/{plan['planId']}", headers=H_A)
    assert got.status_code == 200
    assert got.json() == plan

    listed = restarted_client.get(BASE, headers=H_A, params={"twinId": twin["twinId"], "limit": 10, "offset": 0})
    assert listed.status_code == 200
    assert listed.json()["items"] == [plan]

    replay = restarted_client.post(
        BASE,
        headers=H_A,
        json={"twinId": twin["twinId"], "kind": "AR_STUB", "idempotencyKey": "persist-1"},
    )
    assert replay.status_code == 200
    assert replay.json() == plan
    assert len(restarted.dam._index) == dam_before


def test_no_blender_to_video_http_route_registered(platform: Platform) -> None:
    app = create_app(platform)
    paths = set(app.openapi()["paths"].keys())
    assert BASE in paths
    assert f"{BASE}/{{plan_id}}" in paths
    assert not any("blender_to_video" in p or "blender-to-video" in p for p in paths)


def test_synthetic_dataset_failed_job_fails_closed_as_blocked(
    platform: Platform,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    twin = _create_twin(platform, sku="SQ-SYN-FAIL")
    client = TestClient(create_app(platform))
    monkeypatch.setattr(
        platform,
        "synthetic_dataset",
        lambda **_: {"job": {"jobId": "j-fail", "status": "failed", "error": "NO_ELIGIBLE_TARGET"}, "manifest": {}},
    )
    res = client.post(
        BASE,
        headers=H_A,
        json={"twinId": twin["twinId"], "kind": "SYNTHETIC_DATASET", "idempotencyKey": "syn-fail-1"},
    )
    assert res.status_code == 200
    body = res.json()
    assert body["status"] == "BLOCKED"
    assert body["truthLabel"] == "BLOCKED"
    assert body["blockedReason"] == "NO_ELIGIBLE_TARGET"
    assert body["result"] is None
