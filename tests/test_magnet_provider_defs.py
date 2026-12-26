"""Deterministic provider registry and scheduler contracts (Refs #9185)."""
import copy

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


def _document(revision=1):
    return {**copy.deepcopy(defs.BUNDLED), "revision": revision}


@pytest.mark.parametrize("field,value", [
    ("schema", 2), ("schema", True), ("revision", 0), ("revision", "2"),
    ("providers", []), ("providers", {}), ("extra", 1),
])
def test_malformed_document_is_refused(field, value):
    with pytest.raises(ValueError):
        defs.parse({**_document(), field: value})


@pytest.mark.parametrize("field,value", [
    ("key", "unreviewed"), ("key", ["archive"]), ("key", "archive"),
    ("origin", "https://unreviewed.example"), ("origin", "http://webtorrent.io"),
    ("origin", "https://user@webtorrent.io"), ("origin", "https://webtorrent.io/path"),
    ("capabilities", []), ("capabilities", ["plugin"]), ("capabilities", [["film"]]),
    ("capabilities", "film"), ("capabilities", ["film", "film"]),
    ("provenance", " "), ("provenance", None), ("budget", 0), ("budget", True),
    ("budget", 61), ("default_enabled", 1), ("command", "run"),
])
def test_one_bad_definition_refuses_the_whole_document(field, value):
    document = _document()
    document["providers"][0][field] = value
    with pytest.raises(ValueError):
        defs.parse(document)


def test_missing_definition_field_is_refused():
    document = _document()
    del document["providers"][0]["provenance"]
    with pytest.raises(ValueError):
        defs.parse(document)


@pytest.mark.parametrize("revision", [1, 2])
def test_replayed_or_downgraded_update_is_refused(revision):
    with pytest.raises(ValueError):
        defs.check_update(_document(2), _document(revision))


def test_update_cannot_switch_an_opted_out_default_back_on():
    current = _document()
    current["providers"][0]["default_enabled"] = False
    with pytest.raises(ValueError):
        defs.check_update(current, _document(2))


def test_checking_a_newer_document_changes_nothing_that_is_searched():
    candidate = _document(2)
    candidate["providers"][1]["default_enabled"] = False
    candidate["providers"][0]["budget"] = 1
    before = (defs.origins(), defs.defaults(), defs.search_plan(defs.defaults(), 20))
    assert defs.check_update(_document(), candidate) is None
    assert before == (defs.origins(), defs.defaults(), defs.search_plan(defs.defaults(), 20))
