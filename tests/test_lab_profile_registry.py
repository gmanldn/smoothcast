"""The virtual device lab's profile registry must cover every fake profile (#5123)."""
import pytest

import lab_profiles as lp
from fake_receivers import FakeDlnaRenderer
from fakecast.profiles import PROFILES as CAST_PROFILES


def test_every_fake_profile_is_registered_and_nothing_is_stale():
    assert {e.name for e in lp.entries("dlna")} == set(FakeDlnaRenderer.PROFILES)
    assert {e.name for e in lp.entries("cast")} == set(CAST_PROFILES)


def test_entries_declare_evidence_class_version_and_known_unknowns():
    assert lp.SCHEMA_VERSION == 1
    for e in lp.ALL:
        assert e.protocol in lp.PROTOCOLS
        assert e.evidence in lp.EVIDENCE_CLASSES
        assert e.source.strip() and e.known_unknowns, e.name


def test_no_fake_profile_claims_physical_evidence():
    assert all(e.evidence != "physical" for e in lp.ALL)


def test_keys_are_unique_and_lookup_fails_closed():
    keys = [e.key for e in lp.ALL]
    assert len(keys) == len(set(keys))
    assert lp.get("dlna", "no-range").protocol == "dlna"
    with pytest.raises(KeyError):
        lp.get("dlna", "no-such-profile")
    with pytest.raises(ValueError):
        lp.Entry("x", "ghost", "simulated", "s", ("u",))
    with pytest.raises(ValueError):
        lp.Entry("x", "dlna", "physical", "s", ("u",))
