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
    assert qa["humanReviewRequired"] is True and qa["productionAsset"] is False
    assert "REAL" not in qa["visionLabel"] and "PASS" not in qa["decision"]
