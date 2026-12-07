"""Dry-run wall layout preview API (POST /api/pages/factory/layouts)."""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient

from fox3d.api import create_app

TENANT_A = "tenant-layout-a"
TENANT_B = "tenant-layout-b"
HEADERS_A = {"X-Tenant-Id": TENANT_A}
HEADERS_B = {"X-Tenant-Id": TENANT_B}


@pytest.fixture()
def client(platform) -> TestClient:  # noqa: ANN001
    return TestClient(create_app(platform))


def _counts(platform) -> tuple[int, int, int]:  # noqa: ANN001
    fac = platform.factory
    return len(fac.quotes), len(fac.runs), len(fac.spaces)


def _dry_run_body(**overrides: Any) -> dict[str, Any]:
    body = {
        "space": {"width": 3600, "depth": 3000, "height": 2600},
        "wallName": "N",
        "productTypes": ["STORAGE_CABINET", "WARDROBE"],
    }
    body.update(overrides)
    return body


def test_dry_run_does_not_create_quotes_or_runs(client: TestClient, platform) -> None:
    q0, r0, s0 = _counts(platform)
    res = client.post("/api/pages/factory/layouts", json=_dry_run_body(), headers=HEADERS_A)
    assert res.status_code == 200
    data = res.json()
    assert data["legalLayoutCount"] >= 1
    assert data["photogrammetryStatus"] == "mock"
    assert all("layoutHash" in c and "spaceHash" in c for c in data["candidates"])
    q1, r1, s1 = _counts(platform)
    assert (q1, r1) == (q0, r0)
    assert s1 == s0


def test_duplicate_dry_run_requests_do_not_accumulate_writes(client: TestClient, platform) -> None:
    q0, r0, s0 = _counts(platform)
    for _ in range(3):
        res = client.post("/api/pages/factory/layouts", json=_dry_run_body(), headers=HEADERS_A)
        assert res.status_code == 200
    q1, r1, s1 = _counts(platform)
    assert (q1, r1, s1) == (q0, r0, s0)


def test_collision_candidates_are_rejected(client: TestClient) -> None:
    body: dict[str, Any] = {
        "space": {
            "width": 3000,
            "depth": 3000,
            "height": 2600,
            "walls": [
                {"wallId": "wall-n", "name": "N", "length": 3000, "height": 2600},
                {"wallId": "wall-e", "name": "E", "length": 3000, "height": 2600},
                {"wallId": "wall-s", "name": "S", "length": 3000, "height": 2600},
                {"wallId": "wall-w", "name": "W", "length": 3000, "height": 2600},
            ],
            "keepOuts": [
                {
                    "kind": "reserved",
                    "wallId": "wall-n",
                    "startMm": 0,
                    "endMm": 3000,
                    "z0": 0,
                    "z1": 2600,
                }
            ],
        },
        "wallName": "N",
        "productTypes": ["STORAGE_CABINET"],
    }
    res = client.post("/api/pages/factory/layouts", json=body, headers=HEADERS_A)
    assert res.status_code == 200
    data = res.json()
    assert data["candidates"]
    assert all(c.get("rejected") for c in data["candidates"])
    assert data["legalLayoutCount"] == 0
    assert any(
        "RESERVED_COLLISION" in str(code)
        for c in data["candidates"]
        for code in (c.get("reasons") or [])
    )


def test_cross_tenant_space_id_returns_404(client: TestClient) -> None:
    created = client.post(
        "/api/factory/spaces",
        json={"width": 3200, "depth": 2800, "height": 2600},
        headers=HEADERS_A,
    )
    assert created.status_code == 200
    space_id = created.json()["spaceId"]
    denied = client.post(
        "/api/pages/factory/layouts",
        json={"spaceId": space_id, "wallName": "N", "productTypes": ["STORAGE_CABINET"]},
        headers=HEADERS_B,
    )
    assert denied.status_code == 404


def test_existing_space_id_is_read_only(client: TestClient, platform) -> None:
    created = client.post(
        "/api/factory/spaces",
        json={"width": 3400, "depth": 2900, "height": 2600},
        headers=HEADERS_A,
    )
    space_id = created.json()["spaceId"]
    q0, r0, _ = _counts(platform)
    res = client.post(
        "/api/pages/factory/layouts",
        json={"spaceId": space_id, "wallName": "N", "productTypes": ["BOOKCASE"]},
        headers=HEADERS_A,
    )
    assert res.status_code == 200
    assert res.json()["spaceId"] == space_id
    q1, r1, _ = _counts(platform)
    assert (q1, r1) == (q0, r0)


@pytest.mark.parametrize(
    "body",
    [
        {"wallName": "N"},
        {"space": {"width": "abc", "depth": 3000, "height": 2600}},
        {"space": {"width": 3600, "depth": 3000}},
        {"space": {"width": 3600, "depth": 3000, "height": 2600}, "wallName": "ZZ"},
        {"space": {"width": 3600, "depth": 3000, "height": 2600}, "productTypes": ["NOPE"]},
    ],
)
def test_invalid_layout_input_returns_422(client: TestClient, body: dict) -> None:
    res = client.post("/api/pages/factory/layouts", json=body, headers=HEADERS_A)
    assert res.status_code == 422


def test_persist_true_creates_space_without_quote(client: TestClient, platform) -> None:
    q0, r0, s0 = _counts(platform)
    res = client.post(
        "/api/pages/factory/layouts",
        json=_dry_run_body(persist=True),
        headers=HEADERS_A,
    )
    assert res.status_code == 200
    assert res.json()["persisted"] is True
    q1, r1, s1 = _counts(platform)
    assert s1 == s0 + 1
    assert (q1, r1) == (q0, r0)