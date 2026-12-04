"""Offline video gateway checks. No live provider, network, or runtime."""
from __future__ import annotations

import json

import pytest

from fox3d.ids import sha256_bytes
from fox3d.pngutil import write_png
from fox3d.video_gateway import (
    H3MaxAdapter,
    LTX25Adapter,
    MockTransport,
    VideoAdapter,
    qa_candidate,
    submit_provider,
)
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
