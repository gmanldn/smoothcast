"""Deterministic provider registry and scheduler contracts (Refs #9185)."""
import pytest

import magnet_provider_defs as defs


def test_reviewed_source_identities_defaults_and_dispatch_are_consistent():
    assert defs.origins() == {
        "archive": "https://archive.org",
        "archive_texts": "https://archive.org",
        "webtorrent": "https://webtorrent.io",
    }
    assert len(defs.PROVIDERS) == len(defs.origins())
    assert defs.defaults() == dict.fromkeys(defs.origins(), True)
    assert defs.search_plan(defs.defaults(), 20) == (
        ("webtorrent", 6), ("archive", 20), ("archive_texts", 20))


def test_disabled_and_unreviewed_sources_are_never_scheduled():
    policy = {"archive": False, "archive_texts": True, "webtorrent": "yes",
              "unknown": True, "https://unreviewed.example": True}
    assert defs.search_plan(policy, 20) == (("archive_texts", 20),)
    assert defs.search_plan({}, 20) == ()


def test_each_source_is_bounded_by_the_shared_deadline():
    assert defs.search_plan(defs.defaults(), 3) == (
        ("webtorrent", 3), ("archive", 3), ("archive_texts", 3))


@pytest.mark.parametrize("budget", [0, -1, True, 1.5, None])
def test_invalid_deadline_is_rejected(budget):
    with pytest.raises(ValueError):
        defs.search_plan(defs.defaults(), budget)


def test_projection_mutation_cannot_change_reviewed_definitions():
    origins = defs.origins()
    origins["archive"] = "https://unreviewed.example"
    defaults = defs.defaults()
    defaults["archive"] = False
    assert defs.origins()["archive"] == "https://archive.org"
    assert defs.defaults()["archive"] is True
