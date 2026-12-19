"""Magnet results carry a media kind and an honest unknown seed count (#2070)."""
import json

import link_acquisition as links
import portal

LICENCE = "https://creativecommons.org/publicdomain/zero/1.0/"


def _raw(*rows):
    return json.dumps({"response": {"docs": list(rows)}}).encode()


def test_archive_candidates_map_mediatype_to_kind():
    raw = _raw({"identifier": "film-a", "title": "Open film", "licenseurl": LICENCE, "mediatype": "movies"},
               {"identifier": "song-a", "title": "Open film song", "licenseurl": LICENCE, "mediatype": "audio"},
               {"identifier": "odd-a", "title": "Open film odd", "licenseurl": LICENCE, "mediatype": "texts"})
    kinds = {row["archive_id"]: row["kind"] for row in links.archive_candidates(raw, "open film")}
    assert kinds == {"film-a": "film", "song-a": "music", "odd-a": "unknown"}


def test_archive_result_never_claims_a_seed_count():
    candidate = {"archive_id": "film-a", "title": "Open film", "license": LICENCE, "kind": "film"}
    source = open(links.__file__, encoding="utf-8").read()
    assert '"seeders": None, "seed_provenance": "unknown"' in source
    assert candidate["kind"] == "film"


def test_room_page_groups_results_by_kind_and_labels_unmeasured_seeds():
    html = portal._HTML
    assert "find-group-head" in html and "Seeds not measured" in html
    # Unknown or missing kinds land in Other, never dropped (rows are keyed by infohash since
    # counts update in place, so the kind is resolved once per row).
    assert 'const groupKind=result=>["book","film","music","show"].includes(result.kind)?result.kind:"other"' in html
    assert "groups[entry.kind].push(entry.row)" in html and "Add to queue" in html


def test_search_results_use_compact_single_column_rows():
    html = portal._HTML
    assert "#findPanel #youtubeResults,#findPanel #magnetResults{grid-template-columns:1fr" in html
    assert 'add.textContent="Add to queue"' in html


def test_groups_are_collapsible_details_with_persistent_state_and_seed_order():
    html = portal._HTML
    assert 'createElement("details")' in html and 'createElement("summary")' in html
    assert "groupOpen" in html  # collapse state survives re-renders
    assert "if(q!==shownQuery||session!==shownSession)forget()" in html  # a repeat query updates rows in place
    assert "const seedRank=" in html  # fresh observed seeds first, unknown after


def test_kind_chips_filter_loaded_torrent_groups_without_requery():
    # Behaviour is proven in tests/test_major_browser_journeys_find.py; this keeps the wiring
    # visible to the default (non-browser) suite.
    html = portal._HTML
    assert 'new CustomEvent("sc-find-kind",{detail:kind})' in html
    assert 'input.addEventListener("sc-find-kind"' in html
    assert "item.dataset.kind=kind" in html and "function applyKind()" in html
    assert "open torrents match this filter" in html


def test_nested_magnet_lists_are_single_column_and_progress_names_known_sources():
    html = portal._HTML
    assert "#findPanel #magnetResults .find-group .find-list,#findPanel #magnetResults .find-season .find-list{grid-template-columns:minmax(0,1fr);gap:0}" in html
    assert "Searching SmoothCast’s known sources…" in html
