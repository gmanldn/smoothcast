"""Malformed public catalogue facts must not interrupt the canonical resolver."""
import pytest

from external_metadata_cache import clean_record


def _record(**changes):
    return {"kind": "film", "title": "Example Film", "year": 2020,
            "provider": "Apple", "provider_id": 123, "confidence": 0.99,
            "match_basis": "exact_title_year_unique", "runtime": 5400,
            "description": "Public synopsis."} | changes


@pytest.mark.parametrize("kind", [[], {}, None, True, "unknown"])
def test_malformed_kind_is_rejected(kind):
    assert clean_record(_record(kind=kind)) is None


@pytest.mark.parametrize("runtime", [10**400, -(10**400), float("nan"), float("inf"), True, 604801])
def test_bad_optional_runtime_preserves_valid_identity(runtime):
    result = clean_record(_record(runtime=runtime))
    assert result["identity_id"] == "apple:movie:123"
    assert result["runtime"] is None
    assert result["description"] == "Public synopsis."
    assert "runtime" not in result["provenance"]


@pytest.mark.parametrize("confidence", [10**400, -(10**400), float("nan"), float("inf"), True, 0.89])
def test_bad_identity_confidence_rejects_entire_record(confidence):
    assert clean_record(_record(confidence=confidence)) is None


def test_valid_numeric_boundaries_remain_available():
    for runtime in (0.5, 604800):
        for confidence in (0.90, 1):
            result = clean_record(_record(runtime=runtime, confidence=confidence))
            assert result["runtime"] == runtime
            assert result["confidence"] == confidence
            assert result["provenance"]["runtime"] == "Apple"
