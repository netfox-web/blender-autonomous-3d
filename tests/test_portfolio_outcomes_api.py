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
    dfm = {"engineeringOk": True, "conservationOk": True}
    supplied_dfm = extra.pop("dfm", None)
    if isinstance(supplied_dfm, dict):
        dfm.update(supplied_dfm)
    commercial: dict[str, Any] = {}
    supplied_commercial = extra.pop("commercial", None)
    if isinstance(supplied_commercial, dict):
        commercial.update(supplied_commercial)
    rec = {
        "candidateId": candidate_id,
        "tenantId": tenant,
        "portfolioId": portfolio_id,
        "productId": extra.pop("productId", candidate_id),
        "kind": extra.pop("kind", "OPEN_SHELF"),
        "state": "CANDIDATE",
        "dfm": dfm,
        "commercial": commercial,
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


def _portfolio(client: TestClient, headers: dict[str, str]) -> str:
    created = client.post("/api/portfolio/intents", headers=headers, json={"segment": "STUDENT"})
    assert created.status_code == 200, created.text
    portfolio_id = created.json()["portfolioId"]
    assert isinstance(portfolio_id, str)
    return portfolio_id


def _scored(candidate_id: str, tenant: str, portfolio_id: str, sku: str, **extra: Any) -> dict[str, Any]:
    return _candidate(
        candidate_id,
        tenant,
        portfolio_id,
        productId=sku,
        dfm={"utilization": 0.6, "trueWasteRatio": 0.1},
        **extra,
    )


def _rank(client: TestClient, headers: dict[str, str], portfolio_id: str) -> dict[str, Any]:
    ranked = client.post(f"{BASE}/rankings", headers=headers, json={"portfolioId": portfolio_id})
    assert ranked.status_code == 200, ranked.text
    assert "Traceback" not in ranked.text
    body = ranked.json()
    assert body["market"] == "MARKET_UNVERIFIED"
    assert body["demandReal"] is False
    return body


def _one(body: dict[str, Any], sku: str, version: Any = None) -> dict[str, Any]:
    rows = [
        row
        for row in body["ranked"]
        if row.get("productId") == sku and (version is None or row.get("productVersion") == version)
    ]
    assert len(rows) == 1, body["ranked"]
    return rows[0]


def test_import_rejects_nonfinite_margin_and_rank_ignores_stored_junk(platform: Platform) -> None:
    client = _client(platform)
    bad_values: list[Any] = ["bad", "nan", "inf", "-Infinity", True, [], {}, "", "1e309"]
    for index, value in enumerate(bad_values):
        rejected = _post_outcome(
            client,
            f"bad-{index}",
            source="IMPORTED",
            text=json.dumps([{"skuId": "sku-1", "margin": value}]),
        )
        assert rejected.status_code == 422, rejected.text
        assert rejected.json()["detail"] == "margin 須為有限數字"
        assert "Traceback" not in rejected.text
        assert str(platform.root) not in rejected.text
    items = _outcome("bad-items", source="IMPORTED")
    items.pop("text")
    items["items"] = [{"skuId": "sku-1", "margin": "bad"}]
    item_rejected = client.post(f"{BASE}/outcomes", headers=H, json=items)
    assert item_rejected.status_code == 422
    assert item_rejected.json()["detail"] == "margin 須為有限數字"
    for name, content in (
        ("bad-csv", "skuId,margin\nsku-1,bad\n"),
        ("nan-csv", "skuId,margin\nsku-1,nan\n"),
        ("blank-csv", "skuId,margin\nsku-1,\n"),
        ("mixed-csv", "skuId,margin\nsku-ok,0.2\nsku-bad,nope\n"),
    ):
        csv_rejected = client.post(
            f"{BASE}/outcomes",
            headers={**H, "Content-Type": "text/csv"},
            params={"idempotencyKey": name, "source": "IMPORTED", "window": "week"},
            content=content,
        )
        assert csv_rejected.status_code == 422, csv_rejected.text
        assert csv_rejected.json()["detail"] == "margin 須為有限數字"
        assert "Traceback" not in csv_rejected.text
    overflow = _post_outcome(client, "overflow", source="IMPORTED", text='[{"skuId":"sku-1","margin":1e309}]')
    assert overflow.status_code == 422, overflow.text
    assert overflow.json()["detail"] == "margin 須為有限數字"
    assert client.get(f"{BASE}/outcomes", headers=H).json()["total"] == 0

    reused = _post_outcome(client, "bad-0", source="IMPORTED", text='[{"skuId":"sku-1","margin":0.4}]')
    assert reused.status_code == 200, reused.text
    negative = _post_outcome(client, "negative", source="IMPORTED", text='[{"skuId":"sku-neg","margin":-0.2}]')
    assert negative.status_code == 200, negative.text
    zero = _post_outcome(client, "zero", source="IMPORTED", text='[{"skuId":"sku-zero","margin":0}]')
    assert zero.status_code == 200, zero.text
    spaced = _post_outcome(client, "spaced", source="IMPORTED", text='[{"skuId":"sku-space","margin":" 0.4 "}]')
    assert spaced.status_code == 200, spaced.text
    null_margin = _post_outcome(client, "null-margin", source="IMPORTED", text='[{"skuId":"sku-null","margin":null}]')
    assert null_margin.status_code == 200, null_margin.text

    portfolio_id = _portfolio(client, H)
    platform.portfolio.candidates["c-good"] = _scored(
        "c-good", TENANT, portfolio_id, "sku-1", kind="OPEN_SHELF", productVersion=1
    )
    platform.portfolio.candidates["c-zero"] = _scored(
        "c-zero", TENANT, portfolio_id, "sku-zero", kind="DESK", productVersion=1
    )
    platform.portfolio.candidates["c-null"] = _scored(
        "c-null", TENANT, portfolio_id, "sku-null", kind="BENCH", productVersion=1
    )
    blended = _rank(client, H, portfolio_id)
    good = _one(blended, "sku-1", 1)
    assert blended["marketUsed"] is True
    assert good["rankSource"] == "ENGINEERING+MARKET"
    assert good["rankScore"] == pytest.approx(0.45)
    assert _one(blended, "sku-zero", 1)["rankScore"] == pytest.approx(0.25)
    assert _one(blended, "sku-zero", 1)["rankSource"] == "ENGINEERING+MARKET"
    assert _one(blended, "sku-null", 1)["rankScore"] == pytest.approx(0.25)
    assert _one(blended, "sku-null", 1)["rankSource"] == "ENGINEERING+MARKET"

    folder = platform.root / "portfolio_outcomes" / safe_tenant_filename(TENANT) / "outcomes.json"
    stored = json.loads(folder.read_text(encoding="utf-8"))
    target = next(row for row in stored["outcomes"] if row["idempotencyKey"] == "bad-0")
    for junk in ("bad", {"nested": True}):
        target["rows"][0]["margin"] = junk
        folder.write_text(json.dumps(stored), encoding="utf-8")
        defended = _rank(client, H, portfolio_id)
        row = _one(defended, "sku-1", 1)
        assert row["rankSource"] == "ENGINEERING_MATERIAL_ONLY"
        assert row["rankScore"] == pytest.approx(0.5)
        assert "sku-1" not in {item["productId"] for item in defended["ranked"] if item["rankSource"] == "ENGINEERING+MARKET"}
    assert client.get(f"{BASE}/outcomes", headers=H).json()["total"] == 5


def test_import_rejects_unhashable_format(platform: Platform) -> None:
    client = _client(platform)
    for index, fmt in enumerate(([], {}, {"kind": "json"}, ["json"])):
        payload = _outcome(f"fmt-{index}")
        payload["format"] = fmt
        rejected = client.post(f"{BASE}/outcomes", headers=H, json=payload)
        assert rejected.status_code == 422, rejected.text
        assert rejected.json()["detail"] == "format 只允許 json 或 csv"
        assert "Traceback" not in rejected.text
        assert str(platform.root) not in rejected.text
    assert client.get(f"{BASE}/outcomes", headers=H).json()["total"] == 0
    accepted = _post_outcome(client, "fmt-ok")
    assert accepted.status_code == 200, accepted.text


def test_rank_market_used_requires_a_matching_candidate(platform: Platform) -> None:
    client = _client(platform)
    imported = _post_outcome(client, "market-sku", source="IMPORTED", text='[{"skuId":"sku-market","margin":0.4}]')
    assert imported.status_code == 200, imported.text
    empty = client.post(f"{BASE}/rankings", headers=H, json={})
    assert empty.status_code == 200, empty.text
    assert empty.json()["ranked"] == []
    assert empty.json()["marketUsed"] is False
    assert empty.json()["market"] == "MARKET_UNVERIFIED"
    assert empty.json()["demandReal"] is False
    assert "Traceback" not in empty.text

    portfolio_id = _portfolio(client, H)
    platform.portfolio.candidates["c-other"] = _scored("c-other", TENANT, portfolio_id, "sku-other", kind="OPEN_SHELF")
    unmatched = _rank(client, H, portfolio_id)
    assert unmatched["marketUsed"] is False
    other = _one(unmatched, "sku-other")
    assert other["rankSource"] == "ENGINEERING_MATERIAL_ONLY"
    assert other["rankScore"] == pytest.approx(0.5)

    other_portfolio = _portfolio(client, H_B)
    platform.portfolio.candidates["c-foreign"] = _scored("c-foreign", OTHER, other_portfolio, "sku-market", kind="OPEN_SHELF", productVersion=1)
    hidden = _rank(client, H_B, other_portfolio)
    assert hidden["marketUsed"] is False
    assert _one(hidden, "sku-market", 1)["rankScore"] == pytest.approx(0.5)
    assert client.get(f"{BASE}/rankings/{unmatched['rankingId']}", headers=H_B).status_code == 404


def test_rank_lineage_does_not_mix_versions_or_follow_import_order(platform: Platform) -> None:
    client = _client(platform)
    orders = (
        (H, "a", ((2, 0.9), (1, 0.2))),
        (H_B, "b", ((1, 0.2), (2, 0.9))),
    )
    for headers, prefix, batches in orders:
        portfolio_id = _portfolio(client, headers)
        tenant = headers["X-Tenant-Id"]
        platform.portfolio.candidates[f"{prefix}-v1"] = _scored(
            f"{prefix}-v1", tenant, portfolio_id, "sku-order", kind="OPEN_SHELF", productVersion=1
        )
        platform.portfolio.candidates[f"{prefix}-v2"] = _scored(
            f"{prefix}-v2", tenant, portfolio_id, "sku-order", kind="DESK", productVersion=2
        )
        platform.portfolio.candidates[f"{prefix}-open"] = _scored(
            f"{prefix}-open", tenant, portfolio_id, "sku-order", kind="BENCH"
        )
        for version, margin in batches:
            imported = _post_outcome(
                client,
                f"{prefix}-{version}",
                headers=headers,
                source="IMPORTED",
                productVersion=version,
                text=json.dumps([{"skuId": "sku-order", "margin": margin, "productVersion": version}]),
            )
            assert imported.status_code == 200, imported.text
        ranked = _rank(client, headers, portfolio_id)
        assert ranked["marketUsed"] is True
        assert _one(ranked, "sku-order", 1)["rankScore"] == pytest.approx(0.35)
        assert _one(ranked, "sku-order", 2)["rankScore"] == pytest.approx(0.7)
        assert _one(ranked, "sku-order", 1)["rankSource"] == "ENGINEERING+MARKET"
        assert _one(ranked, "sku-order", 2)["rankSource"] == "ENGINEERING+MARKET"
        untouched = next(row for row in ranked["ranked"] if row["kind"] == "BENCH")
        assert "productVersion" not in untouched
        assert untouched["rankSource"] == "ENGINEERING_MATERIAL_ONLY"
        assert untouched["rankScore"] == pytest.approx(0.5)

    missing_id = _portfolio(client, H)
    platform.portfolio.candidates["only-v1"] = _scored("only-v1", TENANT, missing_id, "sku-missing", kind="OPEN_SHELF", productVersion=1)
    only_v2 = _post_outcome(
        client,
        "only-v2",
        source="IMPORTED",
        productVersion=2,
        text='[{"skuId":"sku-missing","margin":0.9,"productVersion":2}]',
    )
    assert only_v2.status_code == 200, only_v2.text
    missing = _rank(client, H, missing_id)
    assert missing["marketUsed"] is False
    assert _one(missing, "sku-missing", 1)["rankScore"] == pytest.approx(0.5)
    assert _one(missing, "sku-missing", 1)["rankSource"] == "ENGINEERING_MATERIAL_ONLY"

    same_margin = _portfolio(client, H)
    platform.portfolio.candidates["same"] = _scored("same", TENANT, same_margin, "sku-same", kind="OPEN_SHELF")
    for version in (1, 2):
        assert _post_outcome(
            client,
            f"same-{version}",
            source="IMPORTED",
            productVersion=version,
            text=json.dumps([{"skuId": "sku-same", "margin": 0.4, "productVersion": version}]),
        ).status_code == 200
    tied = _rank(client, H, same_margin)
    assert tied["marketUsed"] is False
    assert _one(tied, "sku-same")["rankScore"] == pytest.approx(0.5)

    conflict_id = _portfolio(client, H)
    platform.portfolio.candidates["conflict"] = _scored(
        "conflict", TENANT, conflict_id, "sku-conflict", kind="OPEN_SHELF", productVersion=1, releaseId="rel-1", recipeId="recipe-1", window="week"
    )
    for key, margin in (("conflict-a", 0.2), ("conflict-b", 0.4)):
        assert _post_outcome(
            client,
            key,
            source="IMPORTED",
            productVersion=1,
            releaseId="rel-1",
            recipeId="recipe-1",
            window="week",
            text=json.dumps([{"skuId": "sku-conflict", "margin": margin}]),
        ).status_code == 200
    conflicted = _rank(client, H, conflict_id)
    assert conflicted["marketUsed"] is False
    assert _one(conflicted, "sku-conflict", 1)["rankScore"] == pytest.approx(0.5)

    dup_id = _portfolio(client, H)
    platform.portfolio.candidates["dup"] = _scored("dup", TENANT, dup_id, "sku-dup", kind="OPEN_SHELF", productVersion=1)
    for key in ("dup-a", "dup-b"):
        assert _post_outcome(
            client,
            key,
            source="IMPORTED",
            productVersion=1,
            text=json.dumps([{"skuId": "sku-dup", "margin": 0.4}]),
        ).status_code == 200
    duplicated = _rank(client, H, dup_id)
    assert duplicated["marketUsed"] is True
    assert _one(duplicated, "sku-dup", 1)["rankScore"] == pytest.approx(0.45)

    spec_id = _portfolio(client, H)
    platform.portfolio.candidates["from-spec"] = _scored(
        "from-spec", TENANT, spec_id, "sku-spec", kind="DESK", spec={"revision": 2}
    )
    platform.portfolio.candidates["explicit"] = _scored(
        "explicit",
        TENANT,
        spec_id,
        "sku-explicit",
        kind="OPEN_SHELF",
        productVersion=5,
        spec={"revision": 2},
    )
    for sku, version, margin in (("sku-spec", 1, 0.9), ("sku-spec", 2, 0.2), ("sku-explicit", 2, 0.1), ("sku-explicit", 5, 0.4)):
        assert _post_outcome(
            client,
            f"spec-{sku}-{version}",
            source="IMPORTED",
            productVersion=version,
            text=json.dumps([{"skuId": sku, "margin": margin, "productVersion": version}]),
        ).status_code == 200
    spec_ranked = _rank(client, H, spec_id)
    assert _one(spec_ranked, "sku-spec", 2)["rankScore"] == pytest.approx(0.35)
    assert _one(spec_ranked, "sku-explicit", 5)["rankScore"] == pytest.approx(0.45)
    assert _one(spec_ranked, "sku-explicit", 5)["productVersion"] == 5

    lineage_id = _portfolio(client, H)
    platform.portfolio.candidates["pinned"] = _scored(
        "pinned",
        TENANT,
        lineage_id,
        "sku-line",
        kind="OPEN_SHELF",
        productVersion=1,
        releaseId="rel-1",
        recipeId="recipe-1",
        window="week",
    )
    platform.portfolio.candidates["version-only"] = _scored(
        "version-only", TENANT, lineage_id, "sku-line", kind="DESK", productVersion=1
    )
    imports = (
        ("line-week", 0.2, "rel-1", "recipe-1", "week"),
        ("line-recipe", 0.7, "rel-1", "recipe-2", "week"),
        ("line-month", 0.8, "rel-1", "recipe-1", "month"),
        ("line-release", 0.6, "rel-2", "recipe-1", "week"),
    )
    for key, margin, release, recipe, window in imports:
        assert _post_outcome(
            client,
            key,
            source="IMPORTED",
            productVersion=1,
            releaseId=release,
            recipeId=recipe,
            window=window,
            text=json.dumps([{"skuId": "sku-line", "margin": margin}]),
        ).status_code == 200
    lined = _rank(client, H, lineage_id)
    assert lined["marketUsed"] is True
    pinned = next(row for row in lined["ranked"] if row["candidateId"] == "pinned")
    version_only = next(row for row in lined["ranked"] if row["candidateId"] == "version-only")
    assert pinned["rankScore"] == pytest.approx(0.35)
    assert pinned["rankSource"] == "ENGINEERING+MARKET"
    assert pinned["window"] == "week"
    assert pinned["releaseId"] == "rel-1"
    assert pinned["recipeId"] == "recipe-1"
    assert version_only["rankSource"] == "ENGINEERING_MATERIAL_ONLY"
    assert version_only["rankScore"] == pytest.approx(0.5)

    row_id = _portfolio(client, H)
    platform.portfolio.candidates["row-v1"] = _scored("row-v1", TENANT, row_id, "sku-row", kind="OPEN_SHELF", productVersion=1)
    platform.portfolio.candidates["row-v2"] = _scored("row-v2", TENANT, row_id, "sku-row", kind="DESK", productVersion=2)
    assert _post_outcome(
        client,
        "row-version",
        source="IMPORTED",
        productVersion=1,
        text='[{"skuId":"sku-row","margin":0.4,"productVersion":2}]',
    ).status_code == 200
    row_ranked = _rank(client, H, row_id)
    assert _one(row_ranked, "sku-row", 1)["rankScore"] == pytest.approx(0.5)
    assert _one(row_ranked, "sku-row", 2)["rankScore"] == pytest.approx(0.45)

    csv_id = _portfolio(client, H)
    platform.portfolio.candidates["csv-3"] = _scored("csv-3", TENANT, csv_id, "sku-csv", kind="OPEN_SHELF", productVersion=3)
    platform.portfolio.candidates["csv-4"] = _scored("csv-4", TENANT, csv_id, "sku-csv", kind="DESK", productVersion=4)
    csv_ok = client.post(
        f"{BASE}/outcomes",
        headers={**H, "Content-Type": "text/csv"},
        params={
            "idempotencyKey": "csv-line",
            "source": "IMPORTED",
            "window": "week",
            "productVersion": "3",
            "releaseId": "rel-csv",
            "recipeId": "recipe-csv",
        },
        content="skuId,margin\nsku-csv,0.4\n",
    )
    assert csv_ok.status_code == 200, csv_ok.text
    csv_ranked = _rank(client, H, csv_id)
    assert _one(csv_ranked, "sku-csv", 3)["rankScore"] == pytest.approx(0.45)
    assert _one(csv_ranked, "sku-csv", 4)["rankScore"] == pytest.approx(0.5)
    assert csv_ranked["marketUsed"] is True


def test_rank_omits_ineligible_candidates_from_competitive_scores(platform: Platform) -> None:
    client = _client(platform)
    portfolio_id = _portfolio(client, H)
    other_portfolio = _portfolio(client, H)
    foreign_portfolio = _portfolio(client, H_B)

    def add(
        cid: str,
        sku: str,
        *,
        tenant: str = TENANT,
        portfolio: str = portfolio_id,
        state: str | None = "CANDIDATE",
        util: float = 0.99,
        dfm: dict[str, Any] | None = None,
        commercial: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        flags: dict[str, Any] = {
            "utilization": util,
            "trueWasteRatio": 0.0,
            "engineeringOk": True,
            "conservationOk": True,
        }
        if dfm:
            flags.update(dfm)
        rec = _candidate(
            cid,
            tenant,
            portfolio,
            productId=sku,
            kind=sku,
            dfm=flags,
            commercial=commercial or {},
        )
        if state is None:
            rec.pop("state", None)
        else:
            rec["state"] = state
        platform.portfolio.candidates[cid] = rec
        return rec

    add("keep", "sku-keep", util=0.5)
    add("short", "sku-short", util=0.4, state="SHORTLISTED")
    add("wait", "sku-wait", util=0.3, state="WAITING_PRODUCT_APPROVAL")
    add("approved", "sku-approved", util=0.2, state="APPROVED_FOR_PROTOTYPE")
    add("nostate", "sku-no-state", util=0.1, state=None)
    add("reject", "sku-reject-dfm", state="REJECTED_DFM")
    add("needs", "sku-needs-input", state="NEEDS_INPUT")
    add("super", "sku-superseded", state="SUPERSEDED")
    add("bad-eng", "sku-bad-eng", dfm={"engineeringOk": False})
    add("bad-cons", "sku-bad-cons", dfm={"conservationOk": False})
    add("zero-eng", "sku-zero-eng", dfm={"engineeringOk": 0})
    missing = add("missing-flag", "sku-missing-flag")
    missing["dfm"].pop("conservationOk")
    add("stale", "sku-stale", commercial={"stale": True, "grossMargin": 0.99})
    shaped = add("bad-shape", "sku-bad-shape")
    shaped["dfm"] = ["not-a-map"]
    add("other-port", "sku-other-portfolio", portfolio=other_portfolio)
    add("foreign", "sku-foreign", tenant=OTHER, portfolio=foreign_portfolio)

    imported = _post_outcome(
        client,
        "reject-market",
        source="IMPORTED",
        text='[{"skuId":"sku-reject-dfm","margin":0.8}]',
    )
    assert imported.status_code == 200, imported.text
    hidden = (
        "sku-reject-dfm",
        "sku-needs-input",
        "sku-superseded",
        "sku-bad-eng",
        "sku-bad-cons",
        "sku-zero-eng",
        "sku-missing-flag",
        "sku-stale",
        "sku-bad-shape",
        "sku-other-portfolio",
        "sku-foreign",
    )
    eligible = ["sku-keep", "sku-short", "sku-wait", "sku-approved", "sku-no-state"]
    states = {cid: rec.get("state", None) for cid, rec in platform.portfolio.candidates.items()}
    factory_rankings = set(platform.portfolio.rankings)

    body = _rank(client, H, portfolio_id)
    again = _rank(client, H, portfolio_id)
    assert [row["productId"] for row in body["ranked"]] == eligible
    assert [row["productId"] for row in again["ranked"]] == eligible
    keep = body["ranked"][0]
    assert keep["rankScore"] == pytest.approx(0.5)
    assert keep["rankSource"] == "ENGINEERING_MATERIAL_ONLY"
    assert keep["market"] == "MARKET_UNVERIFIED"
    assert body["marketUsed"] is False
    assert again["marketUsed"] is False
    assert all(isinstance(row.get("rankScore"), int | float) and row["rankScore"] > 0 for row in body["ranked"])
    blob = json.dumps(body)
    for sku in hidden:
        assert sku not in blob
    assert "Traceback" not in blob
    assert str(platform.root) not in blob
    assert {cid: rec.get("state", None) for cid, rec in platform.portfolio.candidates.items()} == states
    assert set(platform.portfolio.rankings) == factory_rankings

    fetched = client.get(f"{BASE}/rankings/{body['rankingId']}", headers=H)
    assert fetched.status_code == 200, fetched.text
    assert [row["productId"] for row in fetched.json()["ranked"]] == eligible
    assert client.get(f"{BASE}/rankings/{body['rankingId']}", headers=H_B).status_code == 404

    foreign_body = _rank(client, H_B, foreign_portfolio)
    assert [row["productId"] for row in foreign_body["ranked"]] == ["sku-foreign"]
    assert "sku-keep" not in json.dumps(foreign_body)
    assert client.get(f"{BASE}/rankings/{foreign_body['rankingId']}", headers=H).status_code == 404

    alone = _portfolio(client, H)
    add("alone", "sku-alone", portfolio=alone, state="REJECTED_DFM", util=0.95)
    alone_market = _post_outcome(
        client,
        "alone-market",
        source="IMPORTED",
        text='[{"skuId":"sku-alone","margin":0.8}]',
    )
    assert alone_market.status_code == 200, alone_market.text
    empty = _rank(client, H, alone)
    assert empty["ranked"] == []
    assert empty["marketUsed"] is False
    assert "sku-alone" not in json.dumps(empty)
    assert "Traceback" not in json.dumps(empty)
