"""Tenant commerce-pack requests: one mock build, QA rejection stays unapproved."""
from __future__ import annotations

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from fox3d.api import create_app
from fox3d.platform import Platform

BASE = "/api/readiness/commerce-packs/requests"
A = {"X-Tenant-Id": "tenant-a"}
B = {"X-Tenant-Id": "tenant-b"}
_FLAGS = ("commercialAssetProductionReady", "liveGenerativeCommerceReady", "globalProductionReady")


def _rows(platform: Platform) -> int:
    path = platform.root / "commerce_content.sqlite3"
    with sqlite3.connect(path) as db:
        found = db.execute("SELECT COUNT(*) FROM requests").fetchone()
    assert found is not None
    return int(found[0])


def _assert_not_production(body: dict) -> None:
    for flag in _FLAGS:
        assert body[flag] is False


def test_mock_pack_is_created_once_and_hidden_from_other_tenants(platform: Platform, monkeypatch) -> None:  # noqa: ANN001
    import fox3d.commerce_content_api as api
    from fox3d.content_factory import build_commerce_asset_pack, qa_commerce_pack
    from fox3d.product_truth import run_phase_841_scenario

    assert "run_product_content_scenario" not in api.__dict__
    calls = {"scenario": 0, "build": 0, "qa": 0, "execute": 0, "content": 0}
    real_scenario = run_phase_841_scenario
    real_build = build_commerce_asset_pack
    real_qa = qa_commerce_pack
    real_execute = platform.execute_job

    def scenario(*args, **kwargs):
        calls["scenario"] += 1
        return real_scenario(*args, **kwargs)

    def build(*args, **kwargs):
        calls["build"] += 1
        return real_build(*args, **kwargs)

    def qa(*args, **kwargs):
        calls["qa"] += 1
        return real_qa(*args, **kwargs)

    def execute(*args, **kwargs):
        calls["execute"] += 1
        return real_execute(*args, **kwargs)

    def forbidden_content(*args, **kwargs):
        calls["content"] += 1
        raise AssertionError("acceptance-json-branch")

    monkeypatch.setattr(api, "run_phase_841_scenario", scenario)
    monkeypatch.setattr(api, "build_commerce_asset_pack", build)
    monkeypatch.setattr(api, "qa_commerce_pack", qa)
    monkeypatch.setattr(platform, "execute_job", execute)
    monkeypatch.setattr("fox3d.content_factory.run_product_content_scenario", forbidden_content)
    client = TestClient(create_app(platform))
    payload = {"idempotencyKey": "once"}
    with ThreadPoolExecutor(max_workers=4) as pool:
        responses = list(pool.map(lambda _: client.post(BASE, headers=A, json=payload), range(4)))
    assert all(response.status_code == 200 for response in responses), responses[0].text
    result = responses[0].json()
    assert all(response.json() == result for response in responses)
    assert calls == {"scenario": 1, "build": 1, "qa": 1, "execute": 0, "content": 0}
    assert _rows(platform) == 1
    assert result["status"] == "FIXTURE"
    assert result["qaStatus"] == "APPROVED_FOR_ASSET_REVIEW"
    assert result["approved"] is True
    assert result["truthLabel"] == "MOCK"
    assert len(result["views"]) == 6
    assert {row["viewRole"] for row in result["views"]} == {
        "WHITE_BACKGROUND_HERO", "HERO_45", "FRONT_CLOSED", "FRONT_OPEN", "DETAIL_ARTWORK", "DIMENSION_FRONT",
    }
    assert all(row["truthLabel"] == "MOCK" for row in result["views"])
    assert str(result["contentPackId"]).startswith("ccp_")
    assert result["renderPackId"]
    _assert_not_production(result)
    assert str(platform.root) not in client.post(BASE, headers=A, json=payload).text
    assert calls["scenario"] == 1 and calls["execute"] == 0
    assert client.get(BASE + "/" + result["requestId"], headers=B).status_code == 404
    assert client.get(BASE, headers=B).json()["items"] == []
    assert client.get(BASE + "/" + result["requestId"], headers=A).json() == result
    listed = client.get(BASE, headers=A, params={"limit": 1, "offset": 0}).json()
    assert listed["items"] == [result] and listed["limit"] == 1 and listed["offset"] == 0


def test_rejected_qa_is_not_approved(platform: Platform, monkeypatch) -> None:  # noqa: ANN001
    from fox3d.content_factory import build_commerce_asset_pack

    real_build = build_commerce_asset_pack

    def drop_view(*args, **kwargs):
        pack = real_build(*args, **kwargs)
        pack["views"].pop("DETAIL_ARTWORK")
        return pack

    monkeypatch.setattr("fox3d.commerce_content_api.build_commerce_asset_pack", drop_view)
    client = TestClient(create_app(platform))
    response = client.post(BASE, headers=A, json={"idempotencyKey": "reject-once"})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["qaStatus"] == "REJECT_COMMERCE_QA"
    assert body["approved"] is False
    assert body["status"] == "BLOCKED"
    assert body["truthLabel"] == "BLOCKED"
    assert body["status"] != "FIXTURE"
    assert "APPROVED_FOR_ASSET_REVIEW" not in response.text
    assert all(row["truthLabel"] == "BLOCKED" for row in body["views"])
    assert "DETAIL_ARTWORK" not in {row["viewRole"] for row in body["views"]}
    _assert_not_production(body)
    assert client.post(BASE, headers=A, json={"idempotencyKey": "reject-once"}).json() == body
    assert client.get(BASE + "/" + body["requestId"], headers=B).status_code == 404


def test_real_blender_is_blocked_without_execute_and_pages(platform: Platform, monkeypatch) -> None:  # noqa: ANN001
    calls = {"scenario": 0, "execute": 0, "build": 0}

    def forbidden(*args, **kwargs):
        calls["scenario"] += 1
        raise AssertionError("scenario")

    def execute(*args, **kwargs):
        calls["execute"] += 1
        raise AssertionError("execute_job")

    def build(*args, **kwargs):
        calls["build"] += 1
        raise AssertionError("build")

    monkeypatch.setattr(platform, "mock_blender", False)
    monkeypatch.setattr("fox3d.commerce_content_api.run_phase_841_scenario", forbidden)
    monkeypatch.setattr("fox3d.commerce_content_api.build_commerce_asset_pack", build)
    monkeypatch.setattr(platform, "execute_job", execute)
    client = TestClient(create_app(platform))
    first = client.post(BASE, headers=A, json={"idempotencyKey": "block-a"})
    second = client.post(BASE, headers=A, json={"idempotencyKey": "block-b"})
    assert first.status_code == 200 and second.status_code == 200
    assert first.json()["status"] == "BLOCKED" and first.json()["truthLabel"] == "BLOCKED"
    assert first.json()["approved"] is False and first.json()["qaStatus"] == "BLOCKED"
    assert first.json()["views"] == []
    _assert_not_production(first.json())
    assert calls == {"scenario": 0, "execute": 0, "build": 0}
    assert client.post(BASE, headers=A, json={"idempotencyKey": "block-a"}).json() == first.json()
    assert calls == {"scenario": 0, "execute": 0, "build": 0}
    with ThreadPoolExecutor(max_workers=4) as pool:
        raced = list(pool.map(lambda _: client.post(BASE, headers=A, json={"idempotencyKey": "block-a"}), range(4)))
    assert all(item.json() == first.json() for item in raced)
    assert _rows(platform) == 2
    page = client.get(BASE, headers=A, params={"limit": 1}).json()
    assert page["items"] == [second.json()]
    assert client.get(BASE, headers=A, params={"limit": 1, "offset": 1}).json()["items"] == [first.json()]
    assert client.get(BASE, headers=A, params={"offset": 2}).json()["items"] == []
    assert client.get(BASE, headers=B).json()["items"] == []
    assert client.get(BASE + "/" + second.json()["requestId"], headers=B).status_code == 404
    assert "execute_job" not in first.text and str(platform.root) not in first.text
    restarted = TestClient(create_app(Platform(platform.root, mock_blender=True)))
    assert restarted.get(BASE + "/" + first.json()["requestId"], headers=A).json() == first.json()
    bad: Any
    for bad in (
        {},
        None,
        [],
        {"idempotencyKey": ""},
        {"idempotencyKey": "   "},
        {"idempotencyKey": " x"},
        {"idempotencyKey": "k" * 201},
        {"idempotencyKey": 99},
        {"idempotencyKey": True},
        {"idempotencyKey": ["k"]},
        {"idempotencyKey": "bad\nkey"},
        {"idempotencyKey": "ok", "extra": 1},
    ):
        assert client.post(BASE, headers=A, json=bad).status_code == 422
    assert client.get(BASE, headers=A, params={"limit": 0}).status_code == 422
    assert client.get(BASE, headers=A, params={"limit": 101}).status_code == 422
    assert client.get(BASE, headers=A, params={"offset": -1}).status_code == 422
    assert calls == {"scenario": 0, "execute": 0, "build": 0}


def test_generation_failure_hides_internals_and_stores_nothing(platform: Platform, monkeypatch) -> None:  # noqa: ANN001
    def explode(*args, **kwargs):
        raise RuntimeError("private detail /tmp/commerce-secret")

    monkeypatch.setattr("fox3d.commerce_content_api.run_phase_841_scenario", explode)
    client = TestClient(create_app(platform))
    response = client.post(BASE, headers=A, json={"idempotencyKey": "boom"})
    assert response.status_code == 409
    assert "private detail" not in response.text
    assert "commerce-secret" not in response.text
    assert "Traceback" not in response.text
    assert client.get(BASE, headers=A).json()["items"] == []


def test_commerce_panel_script_snapshots_dialog_and_uses_text() -> None:
    root = Path(__file__).resolve().parents[1] / "src/fox3d/static/pages"
    html = (root / "readiness.html").read_text(encoding="utf-8")
    script = (root / "readiness-commerce.js").read_text(encoding="utf-8")
    assert html.count("/admin/pages/assets/readiness-commerce.js") == 1
    assert 'id="commerce-packs"' in html
    assert 'id="cp-dialog"' in html
    assert "innerHTML" not in script
    assert "textContent" in script
    assert script.index("dialog.returnValue = ''") < script.index("dialog.showModal()")
    assert "confirm.disabled = true" in script
    assert "網路錯誤" in script
    assert "REJECT_COMMERCE_QA" in script
    assert "未就緒" in script
