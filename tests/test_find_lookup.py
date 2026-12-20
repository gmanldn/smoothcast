"""Cache-backed Find lookup (#8070). Offline: the cache is a fake."""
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
        media = params.get("media", ["tv"])[0]
        calls.append(media)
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
        assert set(calls) == {"movie", "tv", "music", "ebook"} and len(calls) == 4
        assert [row["kind"] for row in rows] == ["film", "series", "music", "music", "book", "book"]
        from find_classify import matching_works
        works = matching_works("Example", rows)
        assert [row["artist"] for row in works if row["kind"] == "music"] == ["Artist A", "Artist B"]
        assert [row["author"] for row in works if row["kind"] == "book"] == ["Author A", "Author B"]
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
