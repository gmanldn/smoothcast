"""Table-driven Find query classifier (#8070). Offline: lookups are fakes."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import link_acquisition as la
from find_classify import classify


def fake(*entries):
    return lambda name: [dict(kind=k, title=t) for k, t in entries]


@pytest.mark.parametrize("query,lookup,override,kind", [
    ("Black Books", fake(("series", "Black Books")), None, "show"),
    ("Black Books S01E02", None, None, "show"),
    ("black books season 2", None, None, "show"),
    ("Black Books complete series", None, None, "show"),
    ("Blade Runner 2049 (2017)", None, None, "film"),
    ("Heat", fake(("film", "Heat")), None, "film"),
    ("Abbey Road album", None, None, "music"),
    ("Dune epub", None, None, "book"),
    ("Dune", fake(("film", "Dune"), ("series", "Dune")), None, "unknown"),
    ("Dune", fake(("film", "Dune Part Two")), None, "unknown"),
    ("Dune", None, None, "unknown"),
    ("Dune", lambda n: (_ for _ in ()).throw(OSError("down")), None, "unknown"),
    ("", None, None, "unknown"),
    (None, None, None, "unknown"),
    ("Black Books", fake(("series", "Black Books")), "book", "book"),
    ("Black Books S01E02", None, "film", "film"),
    ("Black Books", None, "bogus", "unknown"),
])
def test_classify_kind(query, lookup, override, kind):
    assert classify(query, lookup, override)["kind"] == kind


def test_result_shape_and_override_confidence():
    r = classify("Black Books", fake(("series", "Black Books")))
    assert set(r) == {"kind", "confidence", "reason"} and 0 < r["confidence"] <= 1
    assert classify("x", None, "music") == {"kind": "music", "confidence": 1.0, "reason": "user override"}


def test_payload_is_additive():
    rows = [{"id": "a" * 40, "title": "Plain", "kind": "show"}]
    assert la.magnet_search_response(rows) == {"results": rows}
    p = la.magnet_search_response(rows, "Black Books", None, fake(("series", "Black Books")))
    assert p["classification"]["kind"] == "show" and p["results"] == rows
    assert la.magnet_search_response(rows, "Black Books", "film")["classification"]["kind"] == "film"


def test_identified_work_is_independent_of_magnet_hits_and_one_lookup():
    calls = []

    def lookup(name):
        calls.append(name)
        return [{"kind": "film", "title": "Example Film", "year": 2020, "runtime": 5400}]

    payload = la.magnet_search_response([], "Example Film", lookup=lookup)
    assert calls == ["Example Film"]
    assert payload["results"] == []
    assert payload["work"] == {"title": "Example Film", "kind": "film",
                               "year": 2020, "runtime": 5400}
    row = {"id": "a" * 40, "title": "Example Film trailer", "kind": "film"}
    payload = la.magnet_search_response([row], "Example Film", lookup=lookup)
    assert payload["title_matches"][row["id"]] == 0
    assert payload["work"]["title"] == "Example Film"


def test_identified_work_does_not_invent_an_edition_or_resolve_kind_ambiguity():
    def editions(name):
        return [{"kind": "film", "title": name, "year": year, "runtime": 5400}
                for year in (1950, 2020)]

    payload = la.magnet_search_response([], "Example Film", lookup=editions)
    assert payload["work"] == {"title": "Example Film", "kind": "film"}
    assert "work" not in la.magnet_search_response([], "Example Film",
        lookup=fake(("film", "Example Film"), ("series", "Example Film")))
    assert "work" not in la.magnet_search_response([], "Example Film",
        lookup=fake(("film", "Example Film trailer")))
