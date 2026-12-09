"""Tenant portfolio outcome import, engineering rank, and substitution hints."""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from fox3d.api import create_app
from fox3d.platform import Platform
from fox3d.portfolio_outcomes import import_outcomes as real_import_outcomes
from fox3d.portfolio_outcomes import process_lock as real_process_lock
from fox3d.release import safe_tenant_filename

BASE = "/api/pages/portfolio"
TENANT = "tenant-a"
OTHER = "tenant-b"
H = {"X-Tenant-Id": TENANT}
H_B = {"X-Tenant-Id": OTHER}


def _client(platform: Platform) -> TestClient:
    return TestClient(create_app(platform))


def _outcome(key: str, *, source: str = "FIXTURE", text: str | None = None, **extra: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "idempotencyKey": key,
        "source": source,
        "format": "json",
        "text": text if text is not None else '[{"skuId":"sku-1","productVersion":1,"margin":0.2}]',
        "window": "week",
        "productVersion": 1,
        "releaseId": "rel-1",
        "recipeId": "recipe-1",
    }
    body.update(extra)
    return body


def _post_outcome(client: TestClient, key: str, headers: dict[str, str] = H, **extra: Any) -> Any:
    return client.post(f"{BASE}/outcomes", headers=headers, json=_outcome(key, **extra))


def test_outcome_idempotency_pagination_lineage_and_cross_tenant(platform: Platform, monkeypatch: pytest.MonkeyPatch) -> None:
    client = _client(platform)
    calls = 0
    count_lock = threading.Lock()
    hold = threading.Event()
    arrived = threading.Semaphore(0)

    def wrapped(text: str, *, fmt: str = "json", source: str) -> list[dict[str, Any]]:
        nonlocal calls
        with count_lock:
            calls += 1
            nth = calls
        if nth == 1:
            hold.wait()
        return real_import_outcomes(text, fmt=fmt, source=source)

    @contextmanager
    def counting_lock(path: Path) -> Iterator[None]:
        arrived.release()
        with real_process_lock(path):
            yield

    monkeypatch.setattr("fox3d.portfolio_outcomes.import_outcomes", wrapped)
    monkeypatch.setattr("fox3d.portfolio_outcomes.process_lock", counting_lock)

    def send(_: int) -> Any:
        return _post_outcome(client, "once")

    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = [pool.submit(send, i) for i in range(4)]
        for _ in range(4):
            arrived.acquire()
        hold.set()
        responses = [future.result() for future in futures]

    assert all(response.status_code == 200 for response in responses), [response.text for response in responses]
    first = responses[0].json()
    assert all(response.json() == first for response in responses)
    assert calls == 1
    assert first["tenantId"] == TENANT
    assert first["source"] == "FIXTURE"
    assert first["market"] == "MARKET_UNVERIFIED"
    assert first["demandReal"] is False
    assert first["demandLabel"] == "UNAVAILABLE"
    assert first["liveProvider"] is False
    assert len(first["rows"]) == 1
    lineage = first["rows"][0]["lineage"]
    assert lineage["productVersion"] == 1
    assert lineage["publicationRelease"] == "rel-1"
    assert lineage["recipeId"] == "recipe-1"
    assert lineage["outcomeWindow"] == "week"
    assert lineage["mixVersionsForbidden"] is True
    assert lineage["lineageHash"]
    assert first["rows"][0]["realMarketData"] is False
    assert "Traceback" not in json.dumps(first)

    def _reject_replay(*_args: Any, **_kwargs: Any) -> list[dict[str, Any]]:
        raise AssertionError("replay must not import again")

    monkeypatch.setattr("fox3d.portfolio_outcomes.import_outcomes", _reject_replay)
    replay = _post_outcome(client, "once")
    assert replay.status_code == 200
    assert replay.json()["importId"] == first["importId"]
    monkeypatch.setattr("fox3d.portfolio_outcomes.import_outcomes", real_import_outcomes)

    conflict = _post_outcome(client, "once", text='[{"skuId":"other"}]')
    assert conflict.status_code == 409
    assert "Traceback" not in conflict.text
    assert str(platform.root) not in conflict.text

    reloaded = Platform(root=platform.root, mock_blender=True)
    again = TestClient(create_app(reloaded))
    stored = again.get(f"{BASE}/outcomes/{first['importId']}", headers=H)
    assert stored.status_code == 200
    assert stored.json()["importId"] == first["importId"]
    hidden = again.get(f"{BASE}/outcomes/{first['importId']}", headers=H_B)
    assert hidden.status_code == 404

    second = _post_outcome(client, "second", text='[{"skuId":"sku-2","productVersion":2,"timeWindow":"month"}]')
    third = _post_outcome(client, "third", text='[{"skuId":"sku-3"}]')
    assert second.status_code == 200
    assert third.status_code == 200
    assert second.json()["rows"][0]["lineage"]["outcomeWindow"] == "month"
    page = client.get(f"{BASE}/outcomes?offset=0&limit=2", headers=H)
    assert page.status_code == 200
    body = page.json()
    assert body["total"] == 3
    assert len(body["items"]) == 2
    assert body["market"] == "MARKET_UNVERIFIED"
    assert body["demandReal"] is False
    rest = client.get(f"{BASE}/outcomes?offset=2&limit=2", headers=H).json()
    assert len(rest["items"]) == 1
    combined = body["items"] + rest["items"]
    assert [row["importId"] for row in combined] == [row["importId"] for row in sorted(combined, key=lambda row: (row["createdAt"], row["importId"]))]
    assert {row["importId"] for row in combined} == {first["importId"], second.json()["importId"], third.json()["importId"]}
    assert client.get(f"{BASE}/outcomes", headers=H_B).json()["total"] == 0

    isolated = _post_outcome(again, "once", headers=H_B)
    assert isolated.status_code == 200
    assert isolated.json()["importId"] != first["importId"]
    assert client.get(f"{BASE}/outcomes/{isolated.json()['importId']}", headers=H).status_code == 404

    folder = platform.root / "portfolio_outcomes" / safe_tenant_filename(TENANT)
    on_disk = json.loads((folder / "outcomes.json").read_text(encoding="utf-8"))
    assert on_disk["tenantId"] == TENANT
    assert len(on_disk["outcomes"]) == 3
    other_disk = json.loads((platform.root / "portfolio_outcomes" / safe_tenant_filename(OTHER) / "outcomes.json").read_text(encoding="utf-8"))
    assert other_disk["tenantId"] == OTHER
    assert len(other_disk["outcomes"]) == 1


def test_outcome_rejects_live_source_malformed_payload_and_limits(platform: Platform) -> None:
    client = _client(platform)
    live = _post_outcome(client, "live", source="LIVE")
    assert live.status_code == 422
    assert "來源" in live.json()["detail"]
    provider = _post_outcome(client, "live-provider", source="LIVE_PROVIDER")
    assert provider.status_code == 422
    broken = _post_outcome(client, "broken", text="{broken")
    assert broken.status_code == 422
    assert broken.json()["detail"] == "JSON 或 CSV 格式不正確"
    assert _post_outcome(client, "row", text="[1]").status_code == 422
    assert _post_outcome(client, "null-row", text="[null]").status_code == 422
    assert "Traceback" not in broken.text
    uneven = client.post(
        f"{BASE}/outcomes",
        headers={**H, "Content-Type": "text/csv"},
        params={"idempotencyKey": "bad-csv", "source": "FIXTURE", "window": "week"},
        content='skuId,margin\n"sku-1,0.2\n',
    )
    assert uneven.status_code == 422
    missing = client.post(f"{BASE}/outcomes", headers=H, json={"source": "FIXTURE", "text": "[]", "format": "json", "window": "week"})
    assert missing.status_code == 422
    assert client.post(f"{BASE}/outcomes", headers=H, json={"idempotencyKey": "w", "source": "FIXTURE", "text": "[]", "format": "json"}).status_code == 422
    assert client.post(f"{BASE}/outcomes").status_code == 400
    mismatch = _post_outcome(client, "mismatch", tenantId=OTHER)
    assert mismatch.status_code == 403

    csv_ok = client.post(
        f"{BASE}/outcomes",
        headers={**H, "Content-Type": "text/csv"},
        params={
            "idempotencyKey": "csv-1",
            "source": "IMPORTED",
            "window": "week",
            "productVersion": "3",
            "releaseId": "rel-csv",
            "recipeId": "recipe-csv",
        },
        content="skuId,margin,productVersion\nsku-csv,0.4,3\n",
    )
    assert csv_ok.status_code == 200
    csv_body = csv_ok.json()
    assert csv_body["source"] == "IMPORTED"
    assert csv_body["rows"][0]["skuId"] == "sku-csv"
    assert csv_body["rows"][0]["realMarketData"] is True
    assert csv_body["market"] == "MARKET_UNVERIFIED"
    assert csv_body["demandReal"] is False
    assert csv_body["rows"][0]["lineage"]["productVersion"] == "3"
    assert csv_body["rows"][0]["lineage"]["publicationRelease"] == "rel-csv"

    too_many = _post_outcome(client, "rows", text=json.dumps([{"skuId": f"s{i}"} for i in range(201)]))
    assert too_many.status_code == 422
    assert too_many.json()["detail"] == "列數超過上限"
    assert client.get(f"{BASE}/outcomes", headers=H).json()["total"] == 1

    huge = b"{" + b"x" * 262144
    oversize = client.post(f"{BASE}/outcomes", headers={**H, "Content-Type": "application/json"}, content=huge)
    assert oversize.status_code == 413
    assert client.get(f"{BASE}/outcomes", headers=H).json()["total"] == 1

    index = client.get("/api/admin/features").json()
    assert index["unclaimed"] == []
    portfolio = next(feature for feature in index["features"] if feature["id"] == "portfolio")
    paths = {route["path"] for route in portfolio["routes"]}
    assert "/api/pages/portfolio/outcomes" in paths
    assert "/api/pages/portfolio/rankings" in paths
    assert "/api/pages/portfolio/substitutions" in paths


def _candidate(candidate_id: str, tenant: str, portfolio_id: str, **extra: Any) -> dict[str, Any]:
    rec = {
        "candidateId": candidate_id,
        "tenantId": tenant,
        "portfolioId": portfolio_id,
        "productId": extra.pop("productId", candidate_id),
        "kind": extra.pop("kind", "OPEN_SHELF"),
        "state": "CANDIDATE",
        "dfm": {},
        "commercial": {},
    }
    rec.update(extra)
    return rec


def test_engineering_rank_ignores_market_without_real_import_and_skips_portfolio_store(platform: Platform) -> None:
    client = _client(platform)
    intent = client.post("/api/portfolio/intents", headers=H, json={"segment": "STUDENT"}).json()
    portfolio_id = intent["portfolioId"]
    platform.portfolio.candidates["c-scored"] = _candidate(
        "c-scored",
        TENANT,
        portfolio_id,
        productId="sku-1",
        kind="OPEN_SHELF",
        dfm={"utilization": 0.6, "trueWasteRatio": 0.1},
        commercial={"grossMargin": 0.9},
    )
    platform.portfolio.candidates["c-empty"] = _candidate(
        "c-empty",
        TENANT,
        portfolio_id,
        productId="sku-2",
        kind="DESK",
    )
    platform.portfolio.candidates["c-foreign"] = _candidate(
        "c-foreign",
        OTHER,
        portfolio_id,
        productId="secret-sku",
        kind="SECRET",
        dfm={"utilization": 1},
    )
    portfolio_path = platform.portfolio.root / "portfolio.json"
    before = portfolio_path.read_text(encoding="utf-8")
    ranking_ids = set(platform.portfolio.rankings)
    states = {cid: rec.get("state") for cid, rec in platform.portfolio.candidates.items()}

    ranked = client.post(f"{BASE}/rankings", headers=H, json={"portfolioId": portfolio_id})
    assert ranked.status_code == 200, ranked.text
    body = ranked.json()
    assert body["market"] == "MARKET_UNVERIFIED"
    assert body["demandReal"] is False
    assert body["demandLabel"] == "UNAVAILABLE"
    assert body["marketUsed"] is False
    assert body["liveProvider"] is False
    assert [row["productId"] for row in body["ranked"]] == ["sku-1", "sku-2"]
    scored, empty = body["ranked"]
    assert scored["rankSource"] == "ENGINEERING_MATERIAL_ONLY"
    assert scored["market"] == "MARKET_UNVERIFIED"
    assert scored["rankScore"] == pytest.approx(0.5)
    assert scored["estimatedMargin"] == pytest.approx(0.9)
    assert scored["rankScore"] != pytest.approx(0.7)
    assert empty["rankSource"] == "ENGINEERING_MATERIAL_ONLY"
    assert empty["market"] == "MARKET_UNVERIFIED"
    assert empty["materialUtilization"] == 0
    assert empty["trueScrap"] == 0
    assert empty["estimatedMargin"] == 0
    assert empty["rankScore"] == 0
    assert portfolio_path.read_text(encoding="utf-8") == before
    assert set(platform.portfolio.rankings) == ranking_ids
    assert {cid: rec.get("state") for cid, rec in platform.portfolio.candidates.items()} == states

    other_intent = client.post("/api/portfolio/intents", headers=H_B, json={"segment": "STUDENT"}).json()
    assert client.post(f"{BASE}/rankings", headers=H, json={"portfolioId": other_intent["portfolioId"]}).status_code == 404
    assert client.get(f"{BASE}/rankings/{body['rankingId']}", headers=H_B).status_code == 404
    assert client.get(f"{BASE}/rankings/{body['rankingId']}", headers=H).json()["rankingId"] == body["rankingId"]

    fixture = _post_outcome(client, "fixture-rank", text='[{"skuId":"sku-1","margin":9}]')
    assert fixture.status_code == 200
    assert fixture.json()["rows"][0]["realMarketData"] is False
    after_fixture = client.post(f"{BASE}/rankings", headers=H, json={"portfolioId": portfolio_id})
    fixture_row = next(row for row in after_fixture.json()["ranked"] if row["productId"] == "sku-1")
    assert after_fixture.json()["marketUsed"] is False
    assert fixture_row["rankSource"] == "ENGINEERING_MATERIAL_ONLY"
    assert fixture_row["market"] == "MARKET_UNVERIFIED"
    assert fixture_row["rankScore"] == pytest.approx(0.5)
    assert after_fixture.json()["market"] == "MARKET_UNVERIFIED"
    assert after_fixture.json()["demandReal"] is False

    imported = _post_outcome(
        client,
        "imported-rank",
        source="IMPORTED",
        text='[{"skuId":"sku-1","margin":0.4}]',
    )
    assert imported.json()["market"] == "MARKET_UNVERIFIED"
    assert imported.json()["demandReal"] is False
    blended = client.post(f"{BASE}/rankings", headers=H, json={"portfolioId": portfolio_id}).json()
    blended_row = next(row for row in blended["ranked"] if row["productId"] == "sku-1")
    assert blended["marketUsed"] is True
    assert blended["market"] == "MARKET_UNVERIFIED"
    assert blended["demandReal"] is False
    assert blended_row["rankSource"] == "ENGINEERING+MARKET"
    assert blended_row["rankScore"] == pytest.approx(0.45)
    assert "secret-sku" not in {row["productId"] for row in blended["ranked"]}
    assert set(platform.portfolio.rankings) == ranking_ids


def test_substitutions_keep_guard_flags_and_do_not_purchase(platform: Platform) -> None:
    client = _client(platform)
    requests_before = len(platform.pilot.receiving.requests)
    receipts_before = len(platform.pilot.receiving.receipts)
    near = platform.lots.create(tenant_id=TENANT, material="NEAR_BOARD", thickness=18.49, sheet_count=1)
    edge = platform.lots.create(tenant_id=TENANT, material="EDGE_BOARD", thickness=18.5, sheet_count=1)
    foreign = platform.lots.create(tenant_id=OTHER, material="SECRET_BOARD", thickness=18, sheet_count=1)
    lots_after_seed = len(platform.lots.lots)

    res = client.post(f"{BASE}/substitutions", headers=H, json={"thickness": 18, "material": "WOOD_WHITE"})
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["autoSwapForbidden"] is True
    assert body["tenantId"] == TENANT
    assert body["market"] == "MARKET_UNVERIFIED"
    assert body["demandReal"] is False
    assert body["liveProvider"] is False
    by_id = {alt["snapshotId"]: alt for alt in body["alternatives"]}
    assert set(by_id) == {near["lotId"], edge["lotId"]}
    assert foreign["lotId"] not in by_id
    assert by_id[near["lotId"]]["compatible"] is True
    assert by_id[edge["lotId"]]["compatible"] is False
    assert by_id[near["lotId"]]["reapprovalRequired"] is True
    assert by_id[near["lotId"]]["material"] == "NEAR_BOARD"
    assert all(alt["reapprovalRequired"] is True for alt in body["alternatives"])
    assert len(platform.pilot.receiving.requests) == requests_before
    assert len(platform.pilot.receiving.receipts) == receipts_before
    assert len(platform.lots.lots) == lots_after_seed

    again = client.post(f"{BASE}/substitutions", headers=H, json={"thickness": "18", "material": "WOOD_WHITE"})
    assert again.status_code == 200
    assert again.json()["autoSwapForbidden"] is True
    assert len(platform.pilot.receiving.requests) == requests_before
    assert len(platform.pilot.receiving.receipts) == receipts_before
    assert client.post(f"{BASE}/substitutions", headers=H, json={"thickness": "nope"}).status_code == 422
    assert client.post(f"{BASE}/substitutions", headers=H, json={"tenantId": OTHER, "thickness": 18}).status_code == 403
