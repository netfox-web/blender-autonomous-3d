"""Read-only shop packet and keep-out dry-run for /admin/factory."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from fox3d.api import create_app
from fox3d.manufacturing import (
    HardwareRegistry,
    build_cutting_manifest,
    build_drilling_manifest,
    edge_banding_edges,
    edge_banding_length_mm,
)
from fox3d.parametric import CabinetSpec

TENANT_A = "tenant-shop-a"
TENANT_B = "tenant-shop-b"
HEADERS_A = {"X-Tenant-Id": TENANT_A}
HEADERS_B = {"X-Tenant-Id": TENANT_B}


@pytest.fixture()
def client(platform) -> TestClient:  # noqa: ANN001
    return TestClient(create_app(platform))


def _counts(platform) -> tuple[int, int, int]:  # noqa: ANN001
    fac = platform.factory
    return len(fac.quotes), len(fac.runs), len(fac.spaces)


def _state_path(platform) -> Path:  # noqa: ANN001
    return Path(platform.root) / "factory" / "state.json"


def _run_factory(client: TestClient, headers: dict[str, str] = HEADERS_A) -> dict[str, Any]:
    res = client.post(
        "/api/factory/run",
        headers=headers,
        json={
            "space": {"width": 3600, "depth": 3000, "height": 2600},
            "wallName": "N",
            "productTypes": ["STORAGE_CABINET"],
            "render": False,
        },
    )
    assert res.status_code == 200
    body = res.json()
    assert body["runId"]
    assert "LIVE_CNC" not in res.text
    return body


def _room(**extra: Any) -> dict[str, Any]:
    space: dict[str, Any] = {"width": 3600, "depth": 3000, "height": 2600}
    space.update(extra)
    return {
        "wallName": "N",
        "productTypes": ["STORAGE_CABINET"],
        "persist": True,
        "space": space,
    }


def _edge_total(lines: list[dict[str, Any]]) -> float:
    total = 0.0
    for line in lines:
        if line.get("hardware"):
            continue
        role = str(line.get("partType") or line.get("role") or "")
        edges = line.get("edgeBandingEdges")
        if not isinstance(edges, dict):
            edges = edge_banding_edges(role)
        per = edge_banding_length_mm(float(line.get("length") or 0), float(line.get("width") or 0), edges)
        qty = int(line.get("quantity") or 1)
        total += per * qty
    return round(total, 2)


def _hole_sig(hole: dict[str, Any]) -> tuple[Any, ...]:
    return (hole["partId"], hole["purpose"], hole["face"], hole["x"], hole["y"], hole["diameter"], hole["depth"])


def test_shop_packet_recompute_does_not_write(client: TestClient, platform) -> None:  # noqa: ANN001
    created = _run_factory(client)
    run_id = created["runId"]
    stored = platform.factory.runs[run_id]
    quote_hash = stored["quote"]["quoteHash"]
    gate = json.loads(json.dumps(stored["gate"]))
    q0, r0, s0 = _counts(platform)
    disk = _state_path(platform).read_bytes()

    first = client.get(f"/api/pages/factory/runs/{run_id}/shop-packet", headers=HEADERS_A)
    second = client.get(f"/api/pages/factory/runs/{run_id}/shop-packet", headers=HEADERS_A)
    assert first.status_code == 200
    assert second.status_code == 200
    body = first.json()
    assert second.json()["quoteHash"] == body["quoteHash"] == quote_hash
    assert body["liveMachineControl"] is False
    assert body["machineReady"] is False
    assert body["approvalState"] == "CANDIDATE"
    assert body["holeCount"] > 0
    assert body["boardCount"] > 0
    assert body["panelCount"] > 0
    assert body["holeTotal"] == body["holeCount"]
    assert body["truncated"] is (body["holeCount"] > 200)
    assert len(body["holes"]) == min(200, body["holeCount"])
    assert body["edgeBandingLengthMm"] == _edge_total(stored["bom"]["lines"])
    assert body["edgeBanding"]
    skus = [item["sku"] for cab in body["cabinets"] for item in cab["hardware"]]
    assert "HW_CAM_LOCK_15" in skus
    assert "LIVE_CNC" not in first.text
    assert "LIVE_CNC" not in second.text

    assert _counts(platform) == (q0, r0, s0)
    assert _state_path(platform).read_bytes() == disk
    again = platform.factory.runs[run_id]
    assert again["quote"]["quoteHash"] == quote_hash
    assert again["gate"] == gate
    assert len(platform.factory.runs) == r0


def test_shop_packet_other_tenant_and_missing_are_404(client: TestClient) -> None:
    created = _run_factory(client)
    run_id = created["runId"]
    denied = client.get(f"/api/pages/factory/runs/{run_id}/shop-packet", headers=HEADERS_B)
    missing = client.get("/api/pages/factory/runs/missing-run/shop-packet", headers=HEADERS_A)
    assert denied.status_code == 404
    assert missing.status_code == 404
    assert denied.json()["detail"] == missing.json()["detail"]
    assert "LIVE_CNC" not in denied.text
    assert client.get(f"/api/pages/factory/runs/{run_id}/shop-packet").status_code == 400


def test_shop_packet_truncates_long_hole_list(client: TestClient, platform) -> None:  # noqa: ANN001
    created = _run_factory(client)
    run_id = created["runId"]
    stored = platform.factory.runs[run_id]
    cabinet = stored["assembly"]["cabinets"][0]
    spec = CabinetSpec.model_validate(cabinet["spec"])
    lines = [
        {
            "partId": f"side-{index}",
            "partName": f"SIDE_{index}",
            "partType": "left",
            "role": "left",
            "length": 2400,
            "width": 400,
            "thickness": 18,
            "quantity": 1,
            "hardware": False,
            "cabinetId": cabinet["cabinetId"],
        }
        for index in range(8)
    ]
    stored["assembly"]["cabinets"] = [cabinet]
    stored["bom"] = {**stored["bom"], "lines": lines}
    stored["createdAt"] = "2999-01-01T00:00:00+00:00"
    quote_hash = stored["quote"]["quoteHash"]
    platform.factory.persist()
    disk = _state_path(platform).read_bytes()
    q0, r0, s0 = _counts(platform)

    res = client.get(f"/api/pages/factory/runs/{run_id}/shop-packet", headers=HEADERS_A)
    assert res.status_code == 200
    body = res.json()
    bom = {"productId": spec.productId, "lines": lines}
    expected = build_drilling_manifest(spec, bom)
    expected_panels = build_cutting_manifest(spec, bom)
    assert len(expected.holes) > 200
    assert body["truncated"] is True
    assert body["holeTotal"] == body["holeCount"] == len(expected.holes)
    assert len(body["holes"]) == 200
    assert [_hole_sig(hole) for hole in body["holes"]] == [
        _hole_sig(hole.model_dump(mode="json")) for hole in expected.holes[:200]
    ]
    assert all(hole["cabinetId"] == cabinet["cabinetId"] and hole["productId"] == spec.productId for hole in body["holes"])
    assert body["panelCount"] == len(expected_panels.panels)
    assert body["boardCount"] == sum(panel.quantity for panel in expected_panels.panels)
    assert body["edgeBandingLengthMm"] == _edge_total(lines)
    assert body["liveMachineControl"] is False
    assert body["approvalState"] == "CANDIDATE"
    assert "LIVE_CNC" not in res.text
    assert platform.factory.runs[run_id]["quote"]["quoteHash"] == quote_hash
    assert _counts(platform) == (q0, r0, s0)
    assert _state_path(platform).read_bytes() == disk


def test_shop_packet_holes_keep_cabinet_owner(client: TestClient, platform) -> None:  # noqa: ANN001
    created = _run_factory(client)
    run_id = created["runId"]
    stored = platform.factory.runs[run_id]
    base = stored["assembly"]["cabinets"][0]
    quote_hash = stored["quote"]["quoteHash"]

    def cabinet(cabinet_id: str, product_id: str, height: float, depth: float) -> dict[str, Any]:
        spec = copy.deepcopy(base["spec"])
        spec["productId"] = product_id
        spec["height"] = height
        spec["depth"] = depth
        row = copy.deepcopy(base)
        row["cabinetId"] = cabinet_id
        row["spec"] = spec
        return row

    def line(cabinet_id: str, part_id: str, role: str, length: float, width: float) -> dict[str, Any]:
        return {
            "partId": part_id,
            "partName": part_id.upper(),
            "partType": role,
            "role": role,
            "length": length,
            "width": width,
            "thickness": 18,
            "quantity": 1,
            "hardware": False,
            "cabinetId": cabinet_id,
        }

    tall = cabinet("cab-tall", "prod-tall", 2100, 500)
    short = cabinet("cab-short", "prod-short", 900, 320)
    lines = [
        line("cab-tall", "l_side", "left", 2100, 500),
        line("cab-tall", "door_1", "door", 2000, 360),
        line("cab-short", "l_side", "left", 900, 320),
        line("cab-short", "door_1", "door", 800, 200),
    ]
    stored["assembly"]["cabinets"] = [tall, short]
    stored["assembly"]["cabinetCount"] = 2
    stored["bom"] = {**stored["bom"], "lines": lines}
    stored["createdAt"] = "2999-01-03T00:00:00+00:00"
    platform.factory.persist()
    disk = _state_path(platform).read_bytes()
    q0, r0, s0 = _counts(platform)

    first = client.get(f"/api/pages/factory/runs/{run_id}/shop-packet", headers=HEADERS_A)
    second = client.get(f"/api/pages/factory/runs/{run_id}/shop-packet", headers=HEADERS_A)
    denied = client.get(f"/api/pages/factory/runs/{run_id}/shop-packet", headers=HEADERS_B)
    assert first.status_code == 200
    assert second.status_code == 200
    assert denied.status_code == 404
    body = first.json()

    def owned(holes: list[dict[str, Any]]) -> list[tuple[Any, ...]]:
        return [(hole["cabinetId"], hole["productId"], hole["partId"], hole["purpose"], hole["y"]) for hole in holes]

    assert owned(body["holes"]) == owned(second.json()["holes"])
    assert body["truncated"] is False
    assert body["holeTotal"] == body["holeCount"] == len(body["holes"])
    by_cab: dict[str, list[dict[str, Any]]] = {}
    for hole in body["holes"]:
        assert hole["cabinetId"] in {"cab-tall", "cab-short"}
        expected_product = "prod-tall" if hole["cabinetId"] == "cab-tall" else "prod-short"
        assert hole["productId"] == expected_product
        by_cab.setdefault(hole["cabinetId"], []).append(hole)
    assert set(by_cab) == {"cab-tall", "cab-short"}

    for row, owner_lines in (
        (tall, [item for item in lines if item["cabinetId"] == "cab-tall"]),
        (short, [item for item in lines if item["cabinetId"] == "cab-short"]),
    ):
        spec = CabinetSpec.model_validate(row["spec"])
        expected = build_drilling_manifest(spec, {"productId": spec.productId, "lines": owner_lines})
        got = by_cab[row["cabinetId"]]
        assert [(hole["partId"], hole["purpose"], hole["y"]) for hole in got] == [
            (hole.partId, hole.purpose, hole.y) for hole in expected.holes
        ]
        assert all(hole["cabinetId"] == row["cabinetId"] and hole["productId"] == spec.productId for hole in got)

    tall_pins = [hole for hole in by_cab["cab-tall"] if hole["partId"] == "l_side" and hole["purpose"] == "shelf_pin"]
    short_pins = [hole for hole in by_cab["cab-short"] if hole["partId"] == "l_side" and hole["purpose"] == "shelf_pin"]
    assert tall_pins and short_pins
    assert len(tall_pins) != len(short_pins)
    assert {hole["y"] for hole in by_cab["cab-tall"] if hole["partId"] == "door_1"} != {
        hole["y"] for hole in by_cab["cab-short"] if hole["partId"] == "door_1"
    }
    assert body["liveMachineControl"] is False
    assert body["machineReady"] is False
    assert "LIVE_CNC" not in first.text
    assert platform.factory.runs[run_id]["quote"]["quoteHash"] == quote_hash
    assert _counts(platform) == (q0, r0, s0)
    assert _state_path(platform).read_bytes() == disk


def test_shop_packet_reports_compatibility_errors_without_writing(client: TestClient, platform) -> None:  # noqa: ANN001
    created = _run_factory(client)
    run_id = created["runId"]
    stored = platform.factory.runs[run_id]
    quote_hash = stored["quote"]["quoteHash"]
    for cabinet in stored["assembly"]["cabinets"]:
        cabinet["spec"]["boardThickness"] = 12
    stored["createdAt"] = "2999-01-02T00:00:00+00:00"
    platform.factory.persist()
    disk = _state_path(platform).read_bytes()

    res = client.get(f"/api/pages/factory/runs/{run_id}/shop-packet", headers=HEADERS_A)
    assert res.status_code == 200
    body = res.json()
    codes = {issue["code"] for issue in body["compatibilityIssues"]}
    spec = CabinetSpec.model_validate(platform.factory.runs[run_id]["assembly"]["cabinets"][0]["spec"])
    expected_codes = {issue["code"] for issue in HardwareRegistry().compatibility(spec)}
    assert expected_codes
    assert codes == expected_codes
    assert body["blocked"] is True
    assert body["machineReady"] is False
    assert body["liveMachineControl"] is False
    assert "LIVE_CNC" not in res.text
    assert platform.factory.runs[run_id]["quote"]["quoteHash"] == quote_hash
    assert _state_path(platform).read_bytes() == disk


def test_constraint_door_and_window_overlaps_are_not_placeable(client: TestClient, platform) -> None:  # noqa: ANN001
    q0, r0, s0 = _counts(platform)
    door = client.post(
        "/api/pages/factory/constraints",
        headers=HEADERS_A,
        json=_room(doors=[{"kind": "door", "width": 3600, "height": 2400, "sill": 0, "startMm": 0, "wallId": "N"}]),
    )
    window = client.post(
        "/api/pages/factory/constraints",
        headers=HEADERS_A,
        json=_room(
            windows=[{"kind": "window", "width": 3600, "height": 2200, "sill": 0, "startMm": 0, "wallId": "N"}]
        ),
    )
    assert door.status_code == 200
    assert window.status_code == 200
    for res, code in ((door, "DOOR_COLLISION"), (window, "WINDOW_COLLISION")):
        body = res.json()
        assert body["persisted"] is False
        assert body["dryRun"] is True
        assert body["liveMachineControl"] is False
        assert body["machineReady"] is False
        assert body["approvalState"] == "CANDIDATE"
        assert body["legalLayoutCount"] == 0
        assert body["candidates"]
        assert all(candidate["rejected"] for candidate in body["candidates"])
        assert any(
            item.get("code") == code
            for candidate in body["candidates"]
            for item in (candidate.get("violations") or [])
        )
        assert "LIVE_CNC" not in res.text
    assert _counts(platform) == (q0, r0, s0)

    clear = client.post("/api/pages/factory/constraints", headers=HEADERS_A, json=_room())
    assert clear.status_code == 200
    clear_body = clear.json()
    assert clear_body["legalLayoutCount"] >= 1
    assert any(not candidate["rejected"] for candidate in clear_body["candidates"])
    assert clear_body["persisted"] is False
    assert _counts(platform) == (q0, r0, s0)


def test_layout_route_keeps_persist_default_and_reports_door_violations(client: TestClient, platform) -> None:  # noqa: ANN001
    q0, r0, s0 = _counts(platform)
    res = client.post(
        "/api/pages/factory/layouts",
        headers=HEADERS_A,
        json={
            "wallName": "N",
            "productTypes": ["STORAGE_CABINET"],
            "space": {
                "width": 3600,
                "depth": 3000,
                "height": 2600,
                "doors": [{"kind": "door", "width": 3600, "height": 2400, "sill": 0, "startMm": 0}],
                "windows": [{"kind": "window", "width": 800, "height": 600, "sill": 900, "startMm": 200}],
                "columns": [{"width": 200, "depth": 200, "startMm": 0}],
                "beams": [{"width": 400, "startMm": 500, "z0": 2300}],
                "outlets": [{"width": 80, "startMm": 1500, "z0": 300, "z1": 400}],
                "keepOuts": [],
            },
        },
    )
    assert res.status_code == 200
    body = res.json()
    assert body["persisted"] is False
    assert body["legalLayoutCount"] == 0
    assert any(
        item.get("code") == "DOOR_COLLISION"
        for candidate in body["candidates"]
        for item in (candidate.get("violations") or [])
    )
    assert _counts(platform) == (q0, r0, s0)


@pytest.mark.parametrize(
    "body",
    [
        _room(doors=[{"kind": "door", "width": -10, "height": 2100, "sill": 0, "startMm": 0}]),
        _room(windows=[{"kind": "window", "width": 800, "height": "NaN", "sill": 900, "startMm": 0}]),
        _room(beams=[{"width": -5, "startMm": 10, "z0": 2200}]),
        _room(beams=[{"width": 100, "z0": 2600}]),
        _room(outlets=[{"width": 100, "z0": 400}]),
        _room(outlets=[{"width": 80, "startMm": 10, "z0": "Infinity", "z1": 400}]),
        _room(keepOuts=[{"kind": "reserved", "wallId": "N", "startMm": -1, "endMm": 100, "z0": 0, "z1": 200}]),
        {**_room(), "wallName": "ZZ"},
        {**_room(), "gap": -1},
        {"wallName": "N", "space": {"width": -100, "depth": 3000, "height": 2600}},
        {"wallName": "N", "space": {"width": 3600, "depth": 3000, "height": 2600, "doors": "bad"}},
    ],
)
def test_constraint_rejects_bad_numbers_and_unknown_wall(client: TestClient, platform, body: dict[str, Any]) -> None:  # noqa: ANN001
    q0, r0, s0 = _counts(platform)
    res = client.post("/api/pages/factory/constraints", headers=HEADERS_A, json=body)
    assert res.status_code == 422
    assert _counts(platform) == (q0, r0, s0)
    assert "Traceback" not in res.text


def test_constraint_rejects_overflow_number(client: TestClient, platform) -> None:  # noqa: ANN001
    q0, r0, s0 = _counts(platform)
    raw = (
        '{"wallName":"N","persist":true,"space":{"width":3600,"depth":3000,"height":2600,'
        '"columns":[{"width":1e309,"depth":200,"startMm":0}]}}'
    )
    res = client.post(
        "/api/pages/factory/constraints",
        headers={**HEADERS_A, "Content-Type": "application/json"},
        content=raw,
    )
    assert res.status_code == 422
    assert _counts(platform) == (q0, r0, s0)


def test_pages_do_not_put_shop_data_in_inner_html() -> None:
    root = Path(__file__).resolve().parents[1]
    html = (root / "src/fox3d/static/pages/factory.html").read_text(encoding="utf-8")
    assert "/admin/pages/assets/factory-shop.js" in html
    assert "/admin/pages/assets/factory-constraints.js" in html
    assert 'id="shop-packet"' in html
    assert 'id="keep-outs"' in html
    for name in ("factory-shop.js", "factory-constraints.js"):
        script = (root / "src/fox3d/static/pages" / name).read_text(encoding="utf-8")
        assert "innerHTML" not in script
        assert script.index("dialog.returnValue = ''") < script.index("dialog.showModal()")
        assert "textContent" in script


@pytest.mark.parametrize("kind,zone,code", [
    ("beams", {"width": 3600, "startMm": 0, "z0": 0, "z1": 400}, "BEAM_COLLISION"),
    ("outlets", {"width": 3600, "startMm": 0, "z0": 0, "z1": 400}, "OUTLET_COLLISION"),
])
def test_constraint_beam_outlet_collision_and_vertical_clearance(client: TestClient, kind: str, zone: dict[str, Any], code: str) -> None:
    response = client.post('/api/pages/factory/constraints', headers=HEADERS_A, json=_room(**{kind: [zone]}))
    assert response.status_code == 200
    body = response.json()
    assert body['legalLayoutCount'] == 0
    assert any(v['code'] == code for c in body['candidates'] for v in c['violations'])
    high = {**zone, 'z0': 2500, 'z1': 2600}
    response = client.post('/api/pages/factory/constraints', headers=HEADERS_A, json=_room(**{kind: [high]}))
    assert response.status_code == 200
    assert response.json()['legalLayoutCount'] > 0


@pytest.mark.parametrize('zone', [
    {'startMm': 3000, 'endMm': 0, 'z0': 0, 'z1': 200},
    {'startMm': 0, 'endMm': 0, 'z0': 0, 'z1': 200},
    {'startMm': 0, 'endMm': 100, 'z0': 200, 'z1': 200},
    {'startMm': 0, 'endMm': 100, 'z0': 201, 'z1': 200},
    {'startMm': 0, 'endMm': 100, 'z1': 0},
    {'startMm': 0, 'endMm': 100, 'z0': 2600},
])
def test_constraint_rejects_empty_or_reversed_intervals(client: TestClient, zone: dict[str, Any]) -> None:
    response = client.post('/api/pages/factory/constraints', headers=HEADERS_A, json=_room(keepOuts=[{'kind': 'reserved', 'wallId': 'N', **zone}]))
    assert response.status_code == 422


def test_constraint_saved_space_tenant_and_ambiguous_input(client: TestClient, platform) -> None:  # noqa: ANN001
    space = platform.factory.create_space({'tenantId': TENANT_A, 'width': 3600, 'depth': 3000, 'height': 2600})
    disk = _state_path(platform).read_bytes()
    counts = _counts(platform)
    body = {'spaceId': space.spaceId, 'persist': True}
    response = client.post('/api/pages/factory/constraints', headers=HEADERS_A, json=body)
    assert response.status_code == 200
    assert response.json()['persisted'] is False
    assert response.json()['legalLayoutCount'] > 0
    assert client.post('/api/pages/factory/constraints', headers=HEADERS_B, json=body).status_code == 404
    extras: list[dict[str, Any]] = [{'space': {'doors': [{'width': 3600, 'height': 2400}]}}, {'doors': []}]
    for extra in extras:
        assert client.post('/api/pages/factory/constraints', headers=HEADERS_A, json={**body, **extra}).status_code == 422
    assert _counts(platform) == counts
    assert _state_path(platform).read_bytes() == disk
