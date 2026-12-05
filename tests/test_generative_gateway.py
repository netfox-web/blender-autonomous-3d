"""Offline generative gateway lineage and fixture safety contracts."""

import pytest

from fox3d.generative_gateway import (
    GenerativeRenderGateway, qa_product_consistency, route_generative_request,
    validate_generative_result,
)


@pytest.fixture
def pack():
    return {"renderPackId": "pack-1", "engineeringHash": "eng", "artworkHash": "art",
            "placementHash": "place", "cameraRecipeHash": "camera"}


def test_route_defaults_and_provider_fallback():
    route = route_generative_request({"mode": "unknown", "providerPreference": ["unknown"]})
    assert route["mode"] == "IMAGE"
    assert route["requiredControls"] == ["depth", "normal", "product_mask"]
    assert route["selectedProvider"] == "H3_MAX"
    assert route["liveProviderAvailable"] is False
    assert route_generative_request({"mode": "video"})["selectedProvider"] == "LTX_2_5"


def test_submit_blocks_wrong_pack_and_never_claims_live(pack):
    gateway = GenerativeRenderGateway(None)
    blocked = gateway.submit({"renderPackId": "other"}, pack=pack)
    assert blocked["status"] == "BLOCKED"
    assert "wrong_render_pack" in blocked["acceptanceFailures"]
    result = gateway.submit({}, pack=pack)
    assert result["status"] == "MOCK" and result["ok"] is True
    assert result["liveH3MaxProviderReady"] is False
    assert result["liveLtx25ProviderReady"] is False
    assert result["acceptanceFailures"] == []


@pytest.mark.parametrize("field", ["engineeringHash", "artworkHash", "placementHash", "cameraRecipeHash"])
def test_lineage_mismatch_is_reported(pack, field):
    result = GenerativeRenderGateway(None).submit({}, pack=pack)
    result[field] = "different"
    assert f"{field}_mismatch" in validate_generative_result(result, pack=pack)


def test_validation_rejects_false_live_and_missing_result(pack):
    assert validate_generative_result(None, pack=pack) == ["result_missing"]
    result = GenerativeRenderGateway(None).submit({}, pack=pack)
    result.update(usedMock=False, liveH3MaxProviderReady=True, liveLtx25ProviderReady=True)
    failures = validate_generative_result(result, pack=pack)
    assert "mock_claimed_live_provider" in failures
    assert "fixture_live_provider" in failures


def test_qa_without_live_vision_and_missing_generation(pack):
    missing = qa_product_consistency(pack=pack, generated=None)
    assert missing["decision"] == "REJECT_MISSING_EVIDENCE"
    wrong = qa_product_consistency(pack=pack, generated={"inputRenderPackId": "other"})
    assert wrong["decision"] == "REJECT_PRODUCT_DRIFT"
    qa = qa_product_consistency(pack=pack, generated={"inputRenderPackId": "pack-1"}, vision_live=False)
    assert qa["visionLabel"] == "MOCK" and qa["liveVisionJudgeReady"] is False
    assert qa["decision"] == "APPROVED_FOR_ASSET_REVIEW"
    assert qa_product_consistency(pack=pack, generated={"inputRenderPackId": "pack-1",
        "engineeringHash": "tampered"})["decision"] == "REJECT_PRODUCT_DRIFT"
    assert qa["humanReviewRequired"] is True and qa["productionAsset"] is False
    assert "REAL" not in qa["visionLabel"] and "PASS" not in qa["decision"]


def test_fixture_candidate_is_deterministic_and_single_flight():
    import base64
    import hashlib
    from concurrent.futures import ThreadPoolExecutor
    from threading import Lock

    from fox3d.content_factory import canonical_lifestyle_briefs
    from fox3d.generative_gateway import FixtureCandidateAdapter

    class CountingAdapter(FixtureCandidateAdapter):
        def __init__(self):
            self.calls = 0
            self.lock = Lock()

        def generate(self, **kwargs):
            with self.lock:
                self.calls += 1
            return super().generate(**kwargs)

    source = {"tenantId": "tenant-a", "productId": "p", "renderPackId": "rp",
              "engineeringHash": "eng"}
    brief = canonical_lifestyle_briefs(source)["CHILD_ROOM"]
    adapter = CountingAdapter()
    gateway = GenerativeRenderGateway(None, fixture_adapter=adapter)
    def submit():
        return gateway.generate_lifestyle_candidate(tenant_id="tenant-a", request_id="one",
                                                    mode="IMAGE", brief=brief, pack=source)
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda _: submit(), range(20)))
    assert adapter.calls == 1
    assert all(result == results[0] for result in results)
    artifact = results[0]["outputArtifacts"][0]
    assert hashlib.sha256(base64.b64decode(artifact["content"])).hexdigest() == artifact["sha256"]
    other = GenerativeRenderGateway(None, fixture_adapter=FixtureCandidateAdapter())
    assert other.generate_lifestyle_candidate(tenant_id="tenant-a", request_id="two", mode="IMAGE",
                                              brief=brief, pack=source)["outputArtifacts"] == results[0]["outputArtifacts"]
    assert gateway.generate_lifestyle_candidate(tenant_id="tenant-a", request_id="one", mode="VIDEO",
                                                brief=brief, pack=source)["status"] == "REJECT"
    assert results[0]["qa"]["decision"] == "APPROVED_FOR_ASSET_REVIEW"
    assert results[0]["liveProviderReady"] is False


def test_fixture_rejects_cross_tenant_and_tampered_brief():
    from fox3d.content_factory import canonical_lifestyle_briefs
    from fox3d.generative_gateway import FixtureCandidateAdapter
    source = {"tenantId": "a", "productId": "p", "renderPackId": "rp", "engineeringHash": "eng"}
    brief = canonical_lifestyle_briefs(source)["ENTRYWAY"]
    gateway = GenerativeRenderGateway(None, fixture_adapter=FixtureCandidateAdapter())
    for tenant, candidate, pack in [("b", brief, source), ("a", {**brief, "engineeringHash": "other"}, source),
                                    ("a", brief, {**source, "renderPackId": "foreign"}),
                                    ("a", brief, {**source, "tenantId": "b"})]:
        assert gateway.generate_lifestyle_candidate(tenant_id=tenant, request_id="id", mode="IMAGE",
                                                    brief=candidate, pack=pack)["status"] == "REJECT"


def test_fixture_adapter_failure_is_cached_without_leaking_error():
    from fox3d.content_factory import canonical_lifestyle_briefs
    class BrokenAdapter:
        calls = 0
        def generate(self, **kwargs):
            self.calls += 1
            raise ValueError("private internal detail")
    pack = {"tenantId": "a", "renderPackId": "rp", "engineeringHash": "eng"}
    adapter = BrokenAdapter()
    gateway = GenerativeRenderGateway(None, fixture_adapter=adapter)
    kwargs = dict(tenant_id="a", request_id="r", mode="IMAGE", pack=pack,
                  brief=canonical_lifestyle_briefs(pack)["ENTRYWAY"])
    first = gateway.generate_lifestyle_candidate(**kwargs)
    assert gateway.generate_lifestyle_candidate(**kwargs) == first
    assert first["status"] == "REJECT" and "private internal detail" not in str(first)
    assert adapter.calls == 1
