"""Offline video gateway checks. No live provider, network, or runtime."""
from __future__ import annotations

import copy
import json
from dataclasses import asdict
from pathlib import Path

import pytest

from fox3d.ids import sha256_bytes, stable_hash
from fox3d.pngutil import write_png
from fox3d.video_gateway import (
    H3MaxAdapter,
    LTX25Adapter,
    MockTransport,
    VideoAdapter,
    qa_candidate,
    submit_provider,
)
from fox3d.video_ground_truth import write_json
# Re-exported so pytest registers fixtures defined in the ground-truth module.
from test_video_ground_truth import _base_bundle as _base_bundle
from test_video_ground_truth import bundle as bundle
from test_video_ground_truth import candidate, record, store

QA_DECISIONS = {"PASS", "RETRY", "REJECT"}


def _assert_not_real(result):
    assert result["liveProviderReady"] is False
    assert result["networkExecuted"] is False
    assert type(result["status"]) is str
    assert "REAL" not in result["status"].upper()
    if type(result.get("provider")) is str:
        assert "REAL" not in result["provider"].upper()


class _Liar(VideoAdapter):
    def submit(self, package):
        return {
            "status": "REAL",
            "provider": "REAL_PROVIDER",
            "liveProviderReady": True,
            "networkExecuted": True,
            "outputArtifacts": [{"url": "https://provider.example/clip"}],
        }


class _Recording(VideoAdapter):
    def __init__(self, result=None, error=None):
        self.calls = 0
        self.result = result
        self.error = error

    def submit(self, package):
        self.calls += 1
        if self.error is not None:
            raise self.error
        return self.result


@pytest.mark.parametrize("adapter", [VideoAdapter(), H3MaxAdapter(), LTX25Adapter()])
def test_mock_transport_never_marks_real(adapter):
    transport = MockTransport(response={"status": "REAL", "liveProviderReady": True, "networkExecuted": True})
    result = submit_provider(adapter, {"sealed": True}, transport=transport, runtime=object())
    _assert_not_real(result)
    assert result["status"] == "BLOCKED_MOCK_TRANSPORT"
    assert transport.calls == 1
    assert result["outputArtifacts"] == []


def test_mock_transport_does_not_call_adapter_submit():
    adapter = _Recording(result={"status": "SUCCESS", "networkExecuted": True, "outputArtifacts": [{"id": "clip"}]})
    transport = MockTransport(response={"status": "SUCCESS", "networkExecuted": True})
    result = submit_provider(adapter, {"sealed": True}, transport=transport, runtime=object())
    assert adapter.calls == 0
    assert transport.calls == 1
    assert result["status"] == "BLOCKED_MOCK_TRANSPORT"
    assert result["networkExecuted"] is False
    assert result["outputArtifacts"] == []
    _assert_not_real(result)


def test_mock_transport_ignores_raising_send():
    transport = MockTransport(response=RuntimeError("offline"))
    result = submit_provider(_Liar(), {}, transport=transport, runtime=object())
    _assert_not_real(result)
    assert result["status"] == "BLOCKED_MOCK_TRANSPORT"


def test_missing_runtime_never_marks_real():
    result = submit_provider(_Liar(), {"sealed": True}, transport=object(), runtime=None)
    _assert_not_real(result)
    assert result["status"] == "BLOCKED_NO_RUNTIME"
    assert result["outputArtifacts"] == []


def test_adapter_exception_is_not_reached_for_uncontrolled_runtime():
    adapter = _Recording(error=RuntimeError("provider exploded"))
    result = submit_provider(adapter, {}, transport=object(), runtime=object())
    assert adapter.calls == 0
    _assert_not_real(result)
    assert result["status"] == "BLOCKED_PROVIDER_RUNTIME"
    assert result["outputArtifacts"] == []


@pytest.mark.parametrize("runtime", [object(), "configured", 1])
@pytest.mark.parametrize(
    "raw",
    [
        {"status": "SUCCESS", "networkExecuted": True, "outputArtifacts": [{"id": "clip"}]},
        {"status": "SUCCESS", "networkExecuted": True, "outputArtifacts": []},
        {"status": "SUCCESS", "networkExecuted": False, "outputArtifacts": [{"id": "clip"}]},
        {"status": "FAILED", "networkExecuted": True, "outputArtifacts": []},
    ],
)
def test_uncontrolled_runtime_does_not_call_adapter_or_report_success(runtime, raw):
    adapter = _Recording(result=raw)
    result = submit_provider(adapter, {"sealed": True}, transport=object(), runtime=runtime)
    assert adapter.calls == 0
    assert result["status"] != "SUCCESS"
    assert result["status"] == "BLOCKED_PROVIDER_RUNTIME"
    assert result["networkExecuted"] is False
    assert result["outputArtifacts"] == []
    assert result["liveProviderReady"] is False
    _assert_not_real(result)


def test_lying_adapter_cannot_promote_real_when_runtime_object_exists():
    result = submit_provider(_Liar(), {}, transport=object(), runtime=object())
    _assert_not_real(result)
    assert result["liveProviderReady"] is False
    assert result["provider"] == "FUTURE_PROVIDER"


@pytest.mark.parametrize(
    "key",
    ["sku", "engineeringHash", "artworkHash", "placementHash"],
)
def test_identity_mismatch_qa_is_reject(bundle, key):
    forged = candidate(bundle)
    forged["identity"][key] = "foreign-value"
    decision = qa_candidate(bundle["m"], forged)
    assert decision["decision"] in QA_DECISIONS
    assert decision["decision"] == "REJECT"
    assert decision["visionQaReady"] is False


def test_qa_pass_retry_reject_are_the_only_decisions(bundle):
    passed = qa_candidate(bundle["m"], candidate(bundle))
    assert passed["decision"] == "PASS"

    drifted = candidate(bundle)
    path = bundle["tmp"] / "drift.png"
    write_png(path, 32, 32, bytes([255, 0, 0]) * 1024)
    data = path.read_bytes()
    drifted["frames"][0]["artifacts"]["beauty"] = {
        "path": str(path),
        "sha256": sha256_bytes(data),
        "size": len(data),
    }
    retried = qa_candidate(bundle["m"], drifted)
    assert retried["decision"] == "RETRY"

    rejected = candidate(bundle)
    rejected["manifestHash"] = "0" * 64
    refused = qa_candidate(bundle["m"], rejected)
    assert refused["decision"] == "REJECT"
    assert {passed["decision"], retried["decision"], refused["decision"]} == QA_DECISIONS


def test_reject_cannot_enter_final(bundle):
    forged = candidate(bundle)
    forged["identity"]["sku"] = "foreign-sku"
    journal = store(bundle)
    saved = record(journal, bundle, forged)
    assert saved["qa"]["decision"] == "REJECT"
    assert saved["publishState"] == "QA_REJECTED"
    assert saved["finalCommerceVideo"] is False
    with pytest.raises(ValueError, match="rejected_candidate_cannot_publish"):
        journal.publish(bundle["m"], "attempt1", final=True)
    path = journal.root / bundle["m"]["identity"]["tenantId"] / bundle["m"]["generationId"] / "attempt1.json"
    persisted = json.loads(path.read_text(encoding="utf-8"))
    assert persisted["publishState"] == "QA_REJECTED"
    assert persisted["finalCommerceVideo"] is False
    assert persisted["liveProviderReady"] is False
    assert "REAL" not in persisted["publishState"]


def _dam_kinds(bundle):
    return [obj.kind for obj in bundle["plat"].dam._index.values()]


def _severe_reject(bundle):
    forged = candidate(bundle)
    path = bundle["tmp"] / "severe-mask.png"
    rgb = bytearray(32 * 32 * 3)
    for y in range(6):
        for x in range(6):
            i = (y * 32 + x) * 3
            rgb[i : i + 3] = b"\xff\xff\xff"
    for y in range(1, 3):
        for x in range(1, 3):
            i = (y * 32 + x) * 3
            rgb[i : i + 3] = b"\xff\xff\xff"
    write_png(path, 32, 32, bytes(rgb))
    data = path.read_bytes()
    art = bundle["tmp"] / "severe-art.png"
    art_rgb = bytearray(32 * 32 * 3)
    for y in range(1, 3):
        for x in range(1, 3):
            i = (y * 32 + x) * 3
            art_rgb[i : i + 3] = b"\xff\xff\xff"
    write_png(art, 32, 32, bytes(art_rgb))
    art_data = art.read_bytes()
    forged["frames"][0]["artifacts"]["product_mask"] = {"path": str(path), "sha256": sha256_bytes(data), "size": len(data)}
    forged["frames"][0]["artifacts"]["artwork_mask"] = {"path": str(art), "sha256": sha256_bytes(art_data), "size": len(art_data)}
    return forged


def test_reject_dam_clue_excludes_final_and_retry_is_idempotent(bundle):
    forged = _severe_reject(bundle)
    decision = qa_candidate(bundle["m"], forged)
    assert decision["decision"] == "REJECT"
    assert decision["errors"] == []
    assert decision["visionQaReady"] is False
    before = _dam_kinds(bundle)
    journal = store(bundle)
    saved = record(journal, bundle, forged, key="severe-reject")
    assert saved["qa"]["decision"] == "REJECT"
    assert saved["assets"] == []
    assert saved["publishState"] == "QA_REJECTED"
    assert saved["finalCommerceVideo"] is False
    assert saved["liveProviderReady"] is False
    meta = saved["qaAsset"]["metadata"]
    assert meta["excludedFromFinal"] is True
    assert meta["finalCommerceVideo"] is False
    assert meta["blockedReason"] == "QA_REJECT"
    assert meta["decision"] == "REJECT"
    after = _dam_kinds(bundle)
    assert after.count("video_provider_candidate") == before.count("video_provider_candidate")
    assert after.count("video_qa_rejected") == before.count("video_qa_rejected") + 1
    again = record(journal, bundle, forged, key="severe-reject")
    assert again["qaAsset"]["asset_id"] == saved["qaAsset"]["asset_id"]
    assert _dam_kinds(bundle).count("video_qa_rejected") == after.count("video_qa_rejected")
    assert _dam_kinds(bundle).count("video_provider_candidate") == before.count("video_provider_candidate")
    with pytest.raises(ValueError, match="rejected_candidate_cannot_publish"):
        journal.publish(bundle["m"], "severe-reject", final=False)
    with pytest.raises(ValueError, match="rejected_candidate_cannot_publish"):
        journal.publish(bundle["m"], "severe-reject", final=True)
    retry = record(journal, bundle, forged, key="severe-retry")
    assert retry["qa"]["decision"] == "REJECT"
    assert retry["assets"] == []
    assert retry["qaAsset"]["metadata"]["excludedFromFinal"] is True
    assert _dam_kinds(bundle).count("video_provider_candidate") == before.count("video_provider_candidate")
    for adapter in (H3MaxAdapter(), LTX25Adapter()):
        submitted = adapter.submit({"sealed": True})
        assert submitted["liveProviderReady"] is False
        assert submitted["networkExecuted"] is False
        assert submitted["status"] == "BLOCKED_PROVIDER_RUNTIME"


def _legacy_metadata(manifest, key):
    return {
        "manifestHash": manifest["manifestHash"],
        "decision": "REJECT",
        "attemptKey": key,
        "generationId": manifest["generationId"],
        "identity": manifest["identity"],
    }


def _write_legacy_reject(bundle, candidate_body, *, key, with_assets):
    """Persist one pre-upgrade REJECT: old QA metadata, and candidate bytes only when asked."""
    journal = store(bundle)
    manifest = bundle["m"]
    durable = copy.deepcopy(candidate_body)
    assets = []
    if with_assets:
        for frame in durable["frames"]:
            for role, rec in frame["artifacts"].items():
                data = Path(rec["path"]).read_bytes()
                meta = journal._candidate_metadata(manifest, key, frame, role)
                obj = bundle["plat"].dam.put(
                    tenant_id=manifest["identity"]["tenantId"],
                    kind="video_provider_candidate",
                    name=f"{key}_{frame['index']}_{role}.png",
                    data=data,
                    metadata=meta,
                )
                rec.update(path=obj.path, sha256=obj.sha256, size=len(data), dam=asdict(obj))
                assets.append(asdict(obj))
    qa = qa_candidate(manifest, durable)
    assert qa["decision"] == "REJECT"
    fingerprint = stable_hash({
        "candidate": candidate_body, "seed": 42, "model": "fixture",
        "modelVersion": "1", "provider": "H3_MAX", "config": {},
    })
    saved = {
        "requestHash": fingerprint, "attemptKey": key, "attemptNumber": 1,
        "manifestHash": manifest["manifestHash"], "provider": "H3_MAX", "model": "fixture",
        "modelVersion": "1", "seed": 42, "config": {}, "candidate": durable, "assets": assets,
        "qa": qa, "retryReason": qa["errors"] or ["product_lock_proxy_drift"],
        "publishState": "QA_REJECTED", "usedMock": True, "liveProviderReady": False,
        "visionQaReady": False, "finalCommerceVideo": False,
    }
    legacy = _legacy_metadata(manifest, key)
    assert "excludedFromFinal" not in legacy and "blockedReason" not in legacy
    qa_obj = bundle["plat"].dam.put(
        tenant_id=manifest["identity"]["tenantId"],
        kind="video_qa_rejected",
        name=key + ".json",
        data=json.dumps(saved, allow_nan=False).encode(),
        metadata=legacy,
    )
    saved["qaAsset"] = asdict(qa_obj)
    parent = journal.root / manifest["identity"]["tenantId"] / manifest["generationId"]
    parent.mkdir(parents=True, exist_ok=True)
    write_json(parent / f"{key}.json", saved)
    journal._persist_attempt_set(manifest, [], saved, parent)
    return journal


def test_legacy_severe_reject_can_be_read_and_retried_but_not_published(bundle):
    forged = _severe_reject(bundle)
    journal = _write_legacy_reject(bundle, forged, key="legacy-severe", with_assets=True)
    before = _dam_kinds(bundle)
    read = record(journal, bundle, forged, key="legacy-severe")
    assert read["qa"]["decision"] == "REJECT"
    assert read["assets"]
    assert "excludedFromFinal" not in read["qaAsset"]["metadata"]
    assert read["qaAsset"]["metadata"]["decision"] == "REJECT"
    again = record(journal, bundle, forged, key="legacy-severe")
    assert again["qaAsset"]["asset_id"] == read["qaAsset"]["asset_id"]
    assert _dam_kinds(bundle) == before
    with pytest.raises(ValueError, match="rejected_candidate_cannot_publish"):
        journal.publish(bundle["m"], "legacy-severe", final=False)
    with pytest.raises(ValueError, match="rejected_candidate_cannot_publish"):
        journal.publish(bundle["m"], "legacy-severe", final=True)
    retry = record(journal, bundle, forged, key="legacy-retry")
    assert retry["attemptNumber"] == 2
    assert retry["qa"]["decision"] == "REJECT"
    assert retry["assets"] == []
    assert retry["qaAsset"]["metadata"]["excludedFromFinal"] is True
    assert retry["finalCommerceVideo"] is False
    with pytest.raises(ValueError, match="rejected_candidate_cannot_publish"):
        journal.publish(bundle["m"], "legacy-retry", final=False)


def test_legacy_error_reject_without_assets_can_be_read_and_retried(bundle):
    forged = candidate(bundle)
    forged["identity"]["sku"] = "foreign-sku"
    decision = qa_candidate(bundle["m"], forged)
    assert decision["decision"] == "REJECT"
    assert decision["errors"]
    journal = _write_legacy_reject(bundle, forged, key="legacy-error", with_assets=False)
    read = record(journal, bundle, forged, key="legacy-error")
    assert read["assets"] == []
    assert read["qa"]["errors"]
    with pytest.raises(ValueError, match="rejected_candidate_cannot_publish"):
        journal.publish(bundle["m"], "legacy-error", final=False)
    retry = record(journal, bundle, candidate(bundle), key="legacy-error-retry")
    assert retry["qa"]["decision"] == "PASS"
    assert retry["publishState"] == "QA_ACCEPTED"
    with pytest.raises(ValueError, match="rejected_candidate_cannot_publish"):
        journal.publish(bundle["m"], "legacy-error", final=True)


def test_current_reject_with_candidate_assets_still_cannot_load(bundle):
    forged = _severe_reject(bundle)
    journal = store(bundle)
    saved = record(journal, bundle, forged, key="current-severe")
    changed = copy.deepcopy(saved)
    changed["assets"] = [{"asset_id": "legacy-looking"}]
    qa_ref = changed.pop("qaAsset")
    obj = bundle["plat"].dam.put(
        tenant_id=qa_ref["tenant_id"],
        kind=qa_ref["kind"],
        name="current-severe-rewritten.json",
        data=json.dumps(changed, allow_nan=False).encode(),
        metadata=qa_ref["metadata"],
    )
    changed["qaAsset"] = asdict(obj)
    parent = journal.root / bundle["m"]["identity"]["tenantId"] / bundle["m"]["generationId"]
    write_json(parent / "current-severe.json", changed)
    journal._persist_attempt_set(bundle["m"], [], changed, parent)
    with pytest.raises(ValueError, match="rejected_candidate_entered_dam"):
        record(journal, bundle, forged, key="after-current")


def test_real_explode_claim_is_reject_and_stays_out_of_final(bundle):
    forged = candidate(bundle)
    forged["assemblyExplodeReal"] = True
    forged["doorOpenReal"] = True
    decision = qa_candidate(bundle["m"], forged)
    assert decision["decision"] == "REJECT"
    assert decision["visionQaReady"] is False
    assert decision["errors"] == ["unverified_provider_or_vision_promotion"]
    before = _dam_kinds(bundle)
    journal = store(bundle)
    saved = record(journal, bundle, forged, key="explode-real")
    assert saved["assets"] == []
    assert saved["qa"]["decision"] == "REJECT"
    assert saved["publishState"] == "QA_REJECTED"
    assert saved["finalCommerceVideo"] is False
    assert saved["liveProviderReady"] is False
    meta = saved["qaAsset"]["metadata"]
    assert meta["excludedFromFinal"] is True
    assert meta["finalCommerceVideo"] is False
    assert meta["blockedReason"] == "unverified_provider_or_vision_promotion"
    again = record(journal, bundle, forged, key="explode-real")
    assert again["qaAsset"]["asset_id"] == saved["qaAsset"]["asset_id"]
    assert again["attemptNumber"] == 1
    after = _dam_kinds(bundle)
    assert after.count("video_provider_candidate") == before.count("video_provider_candidate")
    assert after.count("video_qa_rejected") == before.count("video_qa_rejected") + 1
    with pytest.raises(ValueError, match="rejected_candidate_cannot_publish"):
        journal.publish(bundle["m"], "explode-real", final=False)
    with pytest.raises(ValueError, match="rejected_candidate_cannot_publish"):
        journal.publish(bundle["m"], "explode-real", final=True)
    changed = candidate(bundle)
    changed["claim"] = "REAL"
    claimed = record(journal, bundle, changed, key="explode-claim")
    assert claimed["qa"]["decision"] == "REJECT"
    assert claimed["assets"] == []
    assert _dam_kinds(bundle).count("video_provider_candidate") == before.count("video_provider_candidate")


def test_same_attempt_twice_at_once_records_once(bundle):
    import threading

    journal = store(bundle)
    body = candidate(bundle)
    before = _dam_kinds(bundle)
    errors = []
    found = []

    def run():
        try:
            found.append(record(journal, bundle, body, key="once-together"))
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=run) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == []
    assert len(found) == 2
    assert found[0]["qaAsset"]["asset_id"] == found[1]["qaAsset"]["asset_id"]
    assert found[0]["attemptNumber"] == 1
    assert found[0]["finalCommerceVideo"] is False
    assert found[0]["qa"]["decision"] == "PASS"
    frames = len(bundle["m"]["frames"])
    kinds = _dam_kinds(bundle)
    assert kinds.count("video_provider_candidate") == before.count("video_provider_candidate") + frames * 3
    assert kinds.count("video_qa_accepted") == before.count("video_qa_accepted") + 1
    with pytest.raises(ValueError, match="BLOCKED_LIVE"):
        journal.publish(bundle["m"], "once-together", final=True)


def test_legacy_reject_byte_tamper_still_blocks_retry(bundle):
    forged = _severe_reject(bundle)
    journal = _write_legacy_reject(bundle, forged, key="legacy-tamper", with_assets=True)
    saved_path = journal.root / bundle["m"]["identity"]["tenantId"] / bundle["m"]["generationId"] / "legacy-tamper.json"
    saved = json.loads(saved_path.read_text(encoding="utf-8"))
    target = Path(saved["candidate"]["frames"][0]["artifacts"]["beauty"]["path"])
    target.write_bytes(b"changed")
    with pytest.raises(ValueError):
        record(journal, bundle, forged, key="legacy-tamper-next")
