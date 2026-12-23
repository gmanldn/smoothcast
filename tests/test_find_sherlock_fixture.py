"""#2070 acceptance: deterministic synthetic Sherlock fixture, headless.

Offline data only: no catalogue, peers, GTK or browser. Drives the same
normalise -> dedupe -> group pipeline the portal Find results use.
"""
from __future__ import annotations

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import find_schema as fs  # noqa: E402

NOW = 2_000_000.0
FRESH = NOW - 60
STALE = NOW - fs.FRESH_SECONDS - 3600


def h(n: int) -> str:
    return f"{n:040x}"


def raw(title, kind, seeders, infohash, *, at=FRESH, source="fixture-a"):
    row = {"title": title, "kind": kind, "source": source, "infohash": infohash,
           "seed_provenance": "observed" if seeders is not None else "unknown"}
    if seeders is not None:
        row.update(seeders=seeders, seeders_observed_at=at)
    return row


FIXTURE = [
    raw("Sherlock Holmes (book, 100 seeds)", "texts", 100, h(1)),
    raw("Sherlock Holmes (book, 5 seeds)", "book", 5, h(2)),
    raw("Sherlock Holmes (film, zero)", "movies", 0, h(3)),
    raw("Sherlock Holmes (film, unknown)", "film", None, h(4)),
    raw("Sherlock Holmes (film, stale)", "film", 50, h(5), at=STALE),
    raw("Sherlock Holmes (music)", "music", 7, h(6)),
    raw("Sherlock Holmes (show)", "tvshows", 12, h(7)),
    # Same release from a second provider, with the same infohash: must dedupe.
    raw("Sherlock Holmes (book, 100 seeds)", "book", 100, h(1).upper(), source="fixture-b"),
    raw("<img src=x onerror=alert(1)> Holmes", "show", 1, h(8)),
]


def groups():
    results = [fs.normalise_result(r, now=NOW) for r in FIXTURE]
    return dict(fs.group_by_kind(fs.dedupe(results), now=NOW))


def test_every_requested_kind_present_in_owner_order():
    result = fs.group_by_kind(fs.dedupe(fs.normalise_result(r, now=NOW) for r in FIXTURE), now=NOW)
    assert [kind for kind, _ in result] == ["book", "film", "music", "show"]


def test_per_kind_order_is_fresh_seeds_then_zero_stale_unknown():
    films = groups()["film"]
    assert [r.title.split("(")[1] for r in films] == [
        "film, zero)", "film, stale)", "film, unknown)"]
    books = groups()["book"]
    assert [r.seeders for r in books] == [100, 5]


def test_badges_are_honest_for_zero_unknown_and_stale():
    status = {r.title: r.availability for r in groups()["film"]}
    assert status["Sherlock Holmes (film, zero)"] == "unavailable"
    assert status["Sherlock Holmes (film, stale)"] == "stale"
    assert status["Sherlock Holmes (film, unknown)"] == "unknown"
    unknown = next(r for r in groups()["film"] if "unknown" in r.title)
    assert unknown.seeders is None and unknown.seed_provenance == "unknown"


def test_duplicate_infohash_collapses_and_nothing_else_is_lost():
    grouped = groups()
    assert sum(len(v) for v in grouped.values()) == len(FIXTURE) - 1
    assert len([r for r in grouped["book"] if r.infohash == h(1)]) == 1


def test_markup_in_titles_is_data_not_interpreted():
    shows = groups()["show"]
    assert any(r.title.startswith("<img") for r in shows)  # kept verbatim; the renderer escapes
    assert [r.seeders for r in shows][0] == 12


def test_filtering_and_repeat_queries_are_lossless_and_deterministic():
    first, second = groups(), groups()
    assert {k: [r.key for r in v] for k, v in first.items()} == \
           {k: [r.key for r in v] for k, v in second.items()}
    films_only = [r for r in fs.dedupe(fs.normalise_result(r, now=NOW) for r in FIXTURE) if r.kind == "film"]
    assert len(films_only) == len(first["film"])
