"""Cache-backed Find lookup (#8070). Offline: the cache is a fake."""
import js_slice
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import link_acquisition as la
from find_classify import classify
from find_lookup import cache_lookup


class FakeCache:
    def __init__(self, path, records=(), boom=None):
        self.path, self.records, self.boom = path, list(records), boom

    def search(self, text, *, limit=20):
        if self.boom:
            raise self.boom
        return self.records[:limit]


def lookup_for(records=(), boom=None, path="/x"):
    return cache_lookup(lambda: path, factory=lambda p: FakeCache(p, records, boom))


SHOW = [{"kind": "series", "title": "Black Books", "year": 2000}]


def test_hit_classifies_show():
    assert classify("Black Books", lookup_for(SHOW))["kind"] == "show"


def test_miss_unknown():
    assert classify("Black Books", lookup_for([]))["kind"] == "unknown"


def test_no_cache_path_unknown():
    assert classify("Black Books", lookup_for(SHOW, path=None))["kind"] == "unknown"


def test_bad_cache_never_raises():
    for exc in (RuntimeError("x"), OSError("y"), KeyError("z")):
        assert lookup_for(SHOW, boom=exc)("Black Books") == []
        assert classify("Black Books", lookup_for(SHOW, boom=exc))["kind"] == "unknown"
    assert cache_lookup(lambda: 1 / 0)("Black Books") == []


def test_override_wins():
    assert classify("Black Books", lookup_for(SHOW), "film")["kind"] == "film"


def test_magnet_response_carries_classification():
    payload = la.magnet_search_response([], "Black Books", None, lookup_for(SHOW))
    assert payload["classification"]["kind"] == "show"


def test_live_metadata_fallback_only_on_exact_cache_miss():
    from find_lookup import with_live_fallback
    calls = []

    def live(name, stopped, deadline):
        assert not stopped()
        calls.append(name)
        return [{"kind": "film", "title": name}]

    lookup = with_live_fallback(lookup_for([{"kind": "film", "title": "Other"}]),
                                live, lambda: False)
    assert classify("Example Film", lookup)["kind"] == "film"
    assert calls == ["Example Film"]
    cached = with_live_fallback(lookup_for(SHOW), live, lambda: False)
    assert classify("Black Books", cached)["kind"] == "show"
    assert calls == ["Example Film"]


def test_live_identity_preserves_ambiguity_override_and_cancellation():
    from find_lookup import with_live_fallback
    calls = []

    def live(name, stopped, deadline):
        calls.append(name)
        return [{"kind": "film", "title": name}, {"kind": "series", "title": name}]

    lookup = with_live_fallback(None, live, lambda: False)
    assert classify("Example", lookup)["kind"] == "unknown"
    assert classify("Example", lookup, "book")["kind"] == "book"
    assert calls == ["Example"]
    assert with_live_fallback(None, live, lambda: True)("Example") == []
    assert calls == ["Example"]
    assert classify("Example", lookup_for([{"kind": "book", "title": "Example"}]))["kind"] == "book"


def test_broad_lookup_does_not_let_one_exact_cache_hit_hide_other_kinds():
    from find_lookup import with_live_fallback

    calls = []
    def live(name, stopped, deadline):
        calls.append(name)
        return [{"kind": "film", "title": name + " Finale"}]

    lookup = with_live_fallback(lookup_for(SHOW), live, lambda: False, broad=True)
    found = lookup("Black Books")
    assert calls == ["Black Books"]
    assert [row["kind"] for row in found] == ["film", "series"]


def test_broad_lookup_keeps_cached_metadata_if_live_lookup_fails():
    from find_lookup import with_live_fallback

    def live(*args):
        raise OSError("fixture outage")

    lookup = with_live_fallback(lookup_for(SHOW), live, lambda: False, broad=True)
    assert lookup("Black Books")[0]["title"] == "Black Books"
    assert with_live_fallback(lookup_for(SHOW), live, lambda: True, broad=True)("Black Books") == []


def test_live_catalogue_search_fans_out_all_four_media_kinds(monkeypatch):
    import threading
    import time
    from urllib.parse import parse_qs, urlsplit

    import catalogue_https
    import find_lookup
    import task_runtime

    runtime = task_runtime.Runtime()
    monkeypatch.setattr(task_runtime, "shared", lambda: runtime)
    barrier = threading.Barrier(4)
    calls = []

    def fetch(url):
        host, _ = catalogue_https.endpoint(url)
        params = parse_qs(urlsplit(url).query)
        if host == "www.wikidata.org":
            assert params["action"] == ["wbsearchentities"]
            calls.append("exact-film")
            return {"search": []}
        media = params.get("media", ["tv"])[0]
        calls.append(media)
        if media == "audiobook":  # a fifth, shorter lane: it may wait for a free worker
            return {"results": [{"wrapperType": "audiobook", "collectionName": "Example Companion (Unabridged)",
                                 "artistName": "Author A", "collectionId": 9}]}
        barrier.wait(timeout=5)
        if host == "api.tvmaze.com":
            return [{"show": {"id": 12, "name": "Example", "premiered": "1961-01-01"}}]
        if media == "movie":
            return {"results": [{"kind": "feature-movie", "trackName": "Example",
                                  "trackId": 1, "releaseDate": "2012-01-01"}]}
        if media == "music":
            return {"results": [
                {"kind": "song", "trackName": "Example Theme", "artistName": "Artist A", "trackId": 2},
                {"kind": "song", "trackName": "Example Theme", "artistName": "Artist B", "trackId": 3},
                {"kind": "feature-movie", "trackName": "Example", "artistName": "Fake", "trackId": 4},
                {"kind": "song", "trackName": "Unrelated", "artistName": "Example", "trackId": 5},
                {"kind": "song", "trackName": "Example", "artistName": "Invalid", "trackId": True},
            ]}
        return {"results": [
            {"wrapperType": "ebook", "trackName": "Example Companion", "artistName": "Author A", "trackId": 6},
            {"kind": "book", "trackName": "Example Companion", "artistName": "Author B", "trackId": 7},
            {"kind": "song", "trackName": "Example", "artistName": "Fake", "trackId": 8},
        ]}

    try:
        rows = find_lookup.live_candidates("Example", fetch, lambda: False, time.monotonic() + 6)
        assert set(calls) == {"movie", "tv", "music", "ebook", "audiobook", "exact-film"} and len(calls) == 6
        assert [row["kind"] for row in rows] == ["film", "series", "music", "music", "book", "book"]
        from find_classify import matching_works
        works = matching_works("Example", rows)
        assert [row["artist"] for row in works if row["kind"] == "music"] == ["Artist A", "Artist B"]
        assert [row["author"] for row in works if row["kind"] == "book"] == ["Author A", "Author B"]
        assert [row.get("audiobook", {}).get("identity_id") for row in works if row["kind"] == "book"] == [
            "apple:audiobook:9", None]
    finally:
        runtime.shutdown()


def test_live_catalogue_timeout_keeps_completed_categories_and_fences_late_result(monkeypatch):
    import threading
    import time
    import find_lookup
    import task_runtime

    runtime = task_runtime.Runtime()
    monkeypatch.setattr(task_runtime, "shared", lambda: runtime)
    release, started = threading.Event(), threading.Event()
    late = []

    def candidate(name, kind, fetch, cancelled):
        if kind == "film":
            started.set()
            assert release.wait(5)
            late.append(cancelled())
        return [{"kind": kind, "title": name}]

    def partial_wait(futures, timeout):
        ordered = list(futures)
        assert started.wait(5)
        for future in ordered[1:]:
            future.result(timeout=5)
        return set(ordered[1:]), {ordered[0]}

    monkeypatch.setattr(find_lookup.external_identify, "find_title_candidates", candidate)
    monkeypatch.setattr(find_lookup, "wait", partial_wait)
    try:
        rows = find_lookup.live_candidates("Example", None, lambda: False, time.monotonic() + 6)
        assert [row["kind"] for row in rows] == ["show", "music", "book"]
        assert rows.coverage["film"] == "unavailable"
    finally:
        release.set()
        runtime.shutdown(budget=5)
    assert late == [True]
    assert [row["kind"] for row in rows] == ["show", "music", "book"]


def test_cancelled_live_metadata_does_not_submit_catalogue_work(monkeypatch):
    import time
    import find_lookup

    def no_fetch(url):
        raise AssertionError("cancelled query reached catalogue")

    assert find_lookup.live_candidates("Example", no_fetch, lambda: True,
                                       time.monotonic() + 1) == []


def test_metadata_coverage_distinguishes_empty_failed_and_partial_catalogues(monkeypatch):
    import time
    from urllib.parse import parse_qs, urlsplit

    import find_lookup
    import task_runtime

    runtime = task_runtime.Runtime()
    monkeypatch.setattr(task_runtime, "shared", lambda: runtime)

    def fetch(url):
        params = parse_qs(urlsplit(url).query)
        media = params.get("media", ["tv"])[0]
        if media == "tv":
            return []  # successful empty response
        if media == "music":
            raise OSError("provider unavailable")
        if media == "ebook":
            return {"error": "invalid reply"}
        if params.get("country") == ["GB"]:
            raise OSError("second storefront unavailable")
        return {"results": [{"kind": "feature-movie", "trackName": "Example Finale",
                              "trackId": 1, "releaseDate": "2012-01-01"}]}

    try:
        rows = find_lookup.live_candidates("Example", fetch, lambda: False,
                                           time.monotonic() + 6)
        assert [row["title"] for row in rows] == ["Example Finale"]
        assert rows.coverage == {"film": "partial", "show": "searched",
                                 "music": "unavailable", "book": "unavailable"}
    finally:
        runtime.shutdown()


def test_metadata_coverage_survives_cache_fallback_and_acquisition_outage():
    from find_lookup import MetadataMatches, with_live_fallback

    cached = lookup_for(SHOW)
    lookup = with_live_fallback(cached, None, lambda: False, broad=True)
    payload = la.magnet_search_response([], "Black Books", lookup=lookup)
    assert payload["works"][0]["title"] == "Black Books"
    assert set(payload["metadata_coverage"].values()) == {"not_searched"}

    coverage = {"film": "searched", "show": "searched", "music": "unavailable",
                "book": "partial"}

    def live(*args):
        return MetadataMatches([], coverage)

    def search():
        raise la.LinkError(503, "fixture outage")

    lookup = with_live_fallback(None, live, lambda: False, broad=True)
    payload = la.magnet_discovery_response(search, "Example", None, lookup, lambda: False)
    assert payload["results"] == []
    assert payload["metadata_coverage"] == coverage
    assert payload["discovery_error"]
    assert "works" not in payload


def test_busy_magnet_search_with_coverage_only_retains_429(monkeypatch):
    import pytest
    from find_lookup import MetadataMatches, with_live_fallback

    def search():
        raise la.LinkError(429, "Magnet search is busy.")

    lookup = with_live_fallback(None, lambda *_: MetadataMatches([], {"film": "searched"}),
                                lambda: False, broad=True)
    with pytest.raises(la.LinkError) as error:
        la.magnet_discovery_response(search, "Example", None, lookup, lambda: False)
    assert error.value.status == 429


def test_metadata_coverage_does_not_leak_between_requests():
    from find_lookup import MetadataMatches, with_live_fallback

    def live(name, stopped, deadline):
        return MetadataMatches([], {"film": "searched" if name == "One" else "unavailable"})

    lookup = with_live_fallback(None, live, lambda: False, broad=True)
    first, second = lookup("One"), lookup("Two")
    assert first.coverage["film"] == "searched"
    assert second.coverage["film"] == "unavailable"
    first.coverage["book"] = "searched"
    assert second.coverage["book"] == "not_searched"


def test_metadata_coverage_browser_note_only_warns_for_unchecked_categories():
    import shutil
    import subprocess
    import pytest
    from portal_page_js import JS

    if not shutil.which("node"):
        pytest.skip("node is not installed")
    scenario = r"""
const assert=require("node:assert/strict");
assert.equal(coverageNote({}),"");
assert.equal(coverageNote({metadata_coverage:{film:"searched",show:"searched",
  music:"searched",book:"searched"}}),"");
const note=coverageNote({metadata_coverage:{film:"searched",show:"partial",
  music:"unavailable",book:"not_searched"},incomplete:true});
assert.ok(note.includes("Live metadata unavailable: Music"));
assert.ok(note.includes("Live metadata not checked: Books"));
assert.ok(note.includes("Partial live metadata: TV"));
assert.ok(note.includes("one of the addons did not answer"));
assert.ok(!note.includes("Movies"));
assert.equal(coverageNote({incomplete:true}),"Incomplete search: one of the addons did not answer. The others may have more results.");
assert.equal(coverageNote({incomplete:"yes"}),"");
assert.equal(coverageNote({discovery_error:"Your addons did not answer. Try again shortly."}),"Incomplete search: Your addons did not answer. Try again shortly.");
// Fields from before addons say nothing now.
assert.equal(coverageNote({unavailable_sources:["archive"],partial_sources:["webtorrent"],indexer_coverage:"unavailable"}),"");
"""
    subprocess.run(["node", "-"], input=js_slice.functions(JS, "coverageNote")+scenario, text=True,
                   check=True, timeout=10)


def test_cache_lookup_preserves_catalogue_identity_without_forwarding_arbitrary_fields():
    row = {"kind": "episode", "title": "Example S01E02", "provider": "TVmaze",
           "provider_id": 12, "season": 1, "episode": 2, "imdb_id": "tt1234567",
           "identity_id": "untrusted", "url": "https://example.invalid/file"}
    found = lookup_for([row])("Example")[0]
    assert found["provider_id"] == 12 and found["provider"] == "TVmaze"
    assert found["season"] == 1 and found["episode"] == 2
    assert "identity_id" not in found and "url" not in found
    from find_classify import matching_works
    assert matching_works("Example", [found])[0]["identity_id"] == "tvmaze:episode:12:s01e002"


def test_find_harvest_reuses_canonical_store_without_title_alias(tmp_path):
    from external_metadata_cache import MetadataCache
    from find_lookup import with_live_fallback

    path = tmp_path / "metadata.sqlite3"
    cached = cache_lookup(lambda: path)
    rows = [
        {"kind": "film", "title": "Example", "year": 2020, "provider": "Apple",
         "provider_id": 101, "runtime": 5400, "description": "Catalogue synopsis."},
        {"kind": "film", "title": "Example", "year": 2020, "provider": "Apple",
         "provider_id": 102, "runtime": 5500},
        {"kind": "film", "title": "Example", "year": 2020, "provider": "Untrusted",
         "provider_id": 103},
        {"kind": "book", "title": "Example", "provider": "Apple", "provider_id": 104},
    ]
    lookup = with_live_fallback(cached, lambda *args: rows, lambda: False, broad=True)
    assert len(lookup("Example")) == 4
    fresh = MetadataCache(path)
    assert fresh.get(("film", "Example", 2020, 0)) is None
    assert fresh.get_identity("apple:movie:101")["description"] == "Catalogue synopsis."
    assert fresh.get_identity("apple:movie:102")["runtime"] == 5500
    assert fresh.get_identity("apple:movie:103") is None
    assert fresh.get_identity("apple:ebook:104") is None
    assert len(cache_lookup(lambda: path)("Example")) == 2


def test_find_harvest_is_bounded_and_cancellable(tmp_path):
    from external_metadata_cache import MetadataCache

    path = tmp_path / "metadata.sqlite3"
    lookup = cache_lookup(lambda: path)
    rows = [{"kind": "film", "title": "Example", "year": 2020, "provider": "Apple",
             "provider_id": number} for number in range(1, 15)]
    lookup.harvest("Example", rows, lambda: True)
    assert not path.exists()
    lookup.harvest("Example", rows, lambda: False)
    assert len(MetadataCache(path).search("Example")) == 8


def test_blades_of_glory_exact_identity_survives_stalled_primary(monkeypatch):
    import threading
    import time
    from urllib.parse import parse_qs, urlsplit

    import catalogue_https
    import find_lookup
    import task_runtime
    from find_classify import matching_works

    runtime = task_runtime.Runtime()
    monkeypatch.setattr(task_runtime, "shared", lambda: runtime)
    release, started = threading.Event(), threading.Event()
    calls = []
    title = "Blades of Glory"

    def claim(value):
        return {"rank": "normal", "mainsnak": {
            "snaktype": "value", "datavalue": {"value": value}}}

    def fetch(url):
        host, _ = catalogue_https.endpoint(url)
        params = parse_qs(urlsplit(url).query)
        if host == "www.wikidata.org":
            if params["action"] == ["query"]:
                # The independent actor/title search may also be running.
                return {"batchcomplete": ""}
            calls.append(params["action"][0])
            if params["action"] == ["wbsearchentities"]:
                return {"search": [{"id": "Q1212139", "label": title}]}
            return {"entities": {"Q1212139": {
                "labels": {"en": {"value": title}}, "claims": {
                    "P31": [claim({"id": "Q11424"})],
                    "P577": [claim({"time": "+2007-03-30T00:00:00Z", "precision": 11})]}}}}
        if params.get("media") == ["movie"]:
            started.set()
            assert release.wait(5)
        return [] if host == "api.tvmaze.com" else {"results": []}

    def wait_with_primary_stalled(futures, timeout):
        ordered = list(futures)
        assert len(ordered) == 6 and started.wait(5)
        for future in ordered[1:]:
            future.result(timeout=5)
        return set(ordered[1:]), {ordered[0]}

    monkeypatch.setattr(find_lookup, "wait", wait_with_primary_stalled)
    try:
        rows = find_lookup.live_candidates(title, fetch, lambda: False, time.monotonic() + 6)
        works = matching_works(title, rows)
        assert [(row["title"], row["year"]) for row in works] == [(title, 2007)]
        assert rows.coverage["film"] == "partial"
        assert calls == ["wbsearchentities", "wbgetentities"]
        assert "identity_id" not in works[0] and "magnet" not in works[0]
    finally:
        release.set()
        runtime.shutdown(budget=5)


def test_exact_film_observations_keep_primary_identity_and_partial_coverage():
    from find_lookup import _merge_film_observations

    apple = {"kind": "film", "title": "Blades of Glory", "year": 2007,
             "provider": "Apple", "provider_id": 271407294}
    wiki = {"kind": "film", "title": "blades of glory", "year": 2007,
            "provider": "Wikidata"}
    assert _merge_film_observations(([apple], "searched"), ([wiki], "searched")) == (
        [apple], "searched")
    assert _merge_film_observations(([], "unavailable"), ([wiki], "searched")) == (
        [wiki], "partial")
    assert _merge_film_observations(([], "searched"), ([], "unavailable")) == (
        [], "partial")
    assert _merge_film_observations(([], "unavailable"), ([], "unavailable")) == (
        [], "unavailable")


def test_malformed_wikidata_reply_is_not_successful_empty_search():
    from external_identify import valid_catalogue
    from find_film_wikidata import url

    for bad in ({}, [], {"query": {}}, {"query": {"pages": []}},
                {"batchcomplete": "", "error": {}}, {"batchcomplete": "", "continue": {}}):
        assert not valid_catalogue(url("Blades of Glory"), bad)
    for good in ({"batchcomplete": ""}, {"query": {"pages": {}}}):
        assert valid_catalogue(url("Blades of Glory"), good)
    search = "https://www.wikidata.org/w/api.php?action=wbsearchentities"
    entities = "https://www.wikidata.org/w/api.php?action=wbgetentities"
    assert valid_catalogue(search, {"search": []})
    assert valid_catalogue(entities, {"entities": {}})
    assert not valid_catalogue(search, {"results": []})
    assert not valid_catalogue(entities, {"entities": []})

def test_failed_adaptation_lookup_preserves_other_recognised_works(monkeypatch):
    import time
    import find_lookup
    import task_runtime

    runtime = task_runtime.Runtime()
    monkeypatch.setattr(task_runtime, "shared", lambda: runtime)
    monkeypatch.setattr(find_lookup, "_exact_film", lambda *args: [])
    book = {"kind": "book", "title": "Example Novel", "author": "Author",
            "query_match": True, "about": "Detective Strike meets Strike again."}
    direct = {"kind": "series", "title": "Example Novel", "provider": "TVmaze", "provider_id": 1}
    aliases = []

    def candidate(name, kind, fetch, cancelled):
        if name == "Strike":
            aliases.append(name)
            raise RuntimeError("related catalogue failed")
        if kind == "book":
            return [book]
        if kind == "show":
            fetch("https://api.tvmaze.com/search/shows?q=example")
            return [direct]
        return []

    monkeypatch.setattr(find_lookup.external_identify, "find_title_candidates", candidate)
    try:
        found = find_lookup.live_candidates("Example Novel", lambda _: [], lambda: False,
                                            time.monotonic() + 5)
        assert aliases == ["Strike"]
        assert found == [direct, book]
        assert found.coverage["show"] == "partial"
    finally:
        runtime.shutdown()


def test_stalled_adaptation_lookup_cannot_hold_completed_book_results(monkeypatch):
    import threading
    import time
    import find_lookup
    import task_runtime

    runtime = task_runtime.Runtime()
    monkeypatch.setattr(task_runtime, "shared", lambda: runtime)
    release, started = threading.Event(), threading.Event()
    late = []
    book = {"kind": "book", "title": "Example Novel", "query_match": True,
            "about": "Detective Strike meets Strike again."}

    def candidate(name, kind, fetch, cancelled):
        if name == "Strike":
            started.set()
            release.wait(3)
            late.append(cancelled())
            return [{"kind": "series", "title": "Strike"}]
        return [book] if kind == "book" else []

    monkeypatch.setattr(find_lookup.external_identify, "find_title_candidates", candidate)
    try:
        began = time.monotonic()
        found = find_lookup.live_candidates("Example Novel", None, lambda: False, began + 0.8)
        assert started.is_set()
        assert time.monotonic() - began < 2
        assert found == [book]
    finally:
        release.set()
        runtime.shutdown(budget=5)
    assert late == [True]
    assert found == [book]
