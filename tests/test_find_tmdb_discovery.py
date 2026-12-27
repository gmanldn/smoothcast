"""Independent TMDB title discovery: metadata only, no live network."""
import json
import threading
import time
from urllib.parse import parse_qs, urlsplit

import pytest

import find_film_tmdb
import find_lookup
import find_watch
import task_runtime
from test_portal import PIN, PortalRig, decode


def _hit(ident, title, date="2026-11-01", **extra):
    return {"id": ident, "title": title, "release_date": date, "adult": False, **extra}


def test_tmdb_search_is_bounded_and_metadata_only():
    requests = []

    def get(url, *, timeout, max_bytes):
        requests.append((urlsplit(url), timeout, max_bytes))
        return json.dumps({"results": [
            _hit(1, "Example Returns"), _hit(1, "Example Returns"),
            _hit(2, "Example"), _hit(3, "Unrelated"),
            _hit(4, "Example", "2025-01-01"),
            _hit(5, "Example", adult=True),
            _hit(6, "Example", "bad"),
        ]})

    rows = find_film_tmdb.search_titles("Example 2026", "test-key", get,
                                         lambda: False, time.monotonic() + 5)
    assert [row["title"] for row in rows] == ["Example Returns", "Example"]
    assert all(row["provider"] == "TMDB" and row["year"] == 2026 for row in rows)
    assert all("magnet" not in row and "provider_id" not in row for row in rows)
    url, timeout, limit = requests[0]
    assert url.netloc == "api.themoviedb.org" and url.path == "/3/search/movie"
    assert parse_qs(url.query)["primary_release_year"] == ["2026"]
    assert 0 < timeout <= 4 and limit <= 256 * 1024


def test_missing_key_cancelled_or_failed_source():
    def forbidden(*args, **kwargs):
        raise AssertionError("network called")

    deadline = time.monotonic() + 5
    assert find_film_tmdb.search_titles("Example", "", forbidden, lambda: False, deadline) is None
    assert find_film_tmdb.search_titles("Example", "key", forbidden, lambda: True, deadline) is None

    def broken(*args, **kwargs):
        raise OSError("offline")

    assert find_film_tmdb.search_titles("Example", "key", broken, lambda: False, deadline) is None
    assert find_film_tmdb.search_titles(
        "Example", "key", lambda *a, **kw: b'{"results":[]}', lambda: False, deadline) == []


def test_tmdb_survives_missing_catalogue_transport(monkeypatch):
    runtime = task_runtime.Runtime()
    monkeypatch.setattr(task_runtime, "shared", lambda: runtime)
    film = {"title": "Example", "kind": "film", "year": 2026, "provider": "TMDB"}
    try:
        rows = find_lookup.live_candidates("Example", None, lambda: False, time.monotonic() + 5,
                                           extra_films=lambda *_: [film])
        assert rows == [film]
        assert rows.coverage["film"] == "partial"
        assert rows.coverage["music"] == "not_searched"
    finally:
        runtime.shutdown()


def test_tmdb_provider_failure_does_not_erase_apple_results(monkeypatch):
    runtime = task_runtime.Runtime()
    monkeypatch.setattr(task_runtime, "shared", lambda: runtime)
    film = {"kind": "film", "title": "Example", "year": 2025, "provider": "Apple", "provider_id": 1}

    def candidate(name, kind, fetch, cancelled):
        fetch("https://itunes.apple.com/search?term=Example")
        return [film] if kind == "film" else []

    def broken(*args):
        raise OSError("offline")

    monkeypatch.setattr(find_lookup.external_identify, "find_title_candidates", candidate)
    monkeypatch.setattr(find_lookup, "_exact_film", lambda *a: [])
    try:
        rows = find_lookup.live_candidates("Example", lambda _: {"results": []}, lambda: False,
                                           time.monotonic() + 5, extra_films=broken)
        assert rows == [film]
        assert rows.coverage["film"] == "partial"
    finally:
        runtime.shutdown()


def test_tmdb_merge_preserves_identity_and_shares_budget():
    apple = [{"kind": "film", "title": f"Example {i}", "year": 2026,
              "provider": "Apple", "provider_id": i + 1} for i in range(20)]
    extra = [{**apple[0], "provider": "TMDB", "provider_id": None}]
    extra += [{"kind": "film", "title": f"Example New {i}", "year": 2026,
               "provider": "TMDB"} for i in range(20)]
    rows, status = find_lookup._merge_film_observations((apple, "searched"),
                                                        (extra, "searched"), prefer_exact=False)
    assert status == "searched" and len(rows) == 20
    assert rows[:10] == apple[:10] and rows[10:] == extra[1:11]


@pytest.mark.parametrize("body, expected", [
    (b"not json", None), (b"[]", None), (b'{"results":null}', None), (b'{"results":"x"}', None),
    (b'{"results":[null,7,"x",{},{"adult":false,"id":"1","title":3}]}', [])])
def test_malformed_tmdb_reply_adds_nothing(body, expected):
    assert find_film_tmdb.search_titles("Example", "key", lambda *a, **kw: body,
                                        lambda: False, time.monotonic() + 5) == expected


def test_a_future_release_is_marked_unreleased():
    body = json.dumps({"results": [_hit(1, "Example", "2199-01-01")]}).encode()
    rows = find_film_tmdb.search_titles("Example", "key", lambda *a, **kw: body,
                                        lambda: False, time.monotonic() + 5)
    assert rows[0]["unreleased"] is True


def test_a_stalled_tmdb_keeps_completed_results(monkeypatch):
    runtime = task_runtime.Runtime()
    monkeypatch.setattr(task_runtime, "shared", lambda: runtime)
    film = {"kind": "film", "title": "Example", "year": 2025, "provider": "Apple", "provider_id": 1}
    release = threading.Event()

    def candidate(name, kind, fetch, cancelled):
        fetch("https://itunes.apple.com/search?term=Example")
        return [film] if kind == "film" else []

    def stalled(*args):
        release.wait(10)
        return []

    monkeypatch.setattr(find_lookup.external_identify, "find_title_candidates", candidate)
    monkeypatch.setattr(find_lookup, "_exact_film", lambda *a: [])
    try:
        rows = find_lookup.live_candidates("Example", lambda _: {"results": []}, lambda: False,
                                           time.monotonic() + 2, extra_films=stalled)
        assert rows == [film]
        assert rows.coverage["film"] == "partial"
    finally:
        release.set()
        runtime.shutdown(budget=5)


@pytest.mark.parametrize("consent, key, asked", [(True, True, True), (False, True, False),
                                                 (True, False, False)])
def test_portal_search_asks_tmdb_only_with_consent_and_key_and_needs_no_magnet_worker(
        tmp_path, consent, key, asked):
    requests = []

    def get(url, **_kwargs):
        requests.append(urlsplit(url).path)
        return json.dumps({"results": [_hit(1, "Example Returns", "2020-01-01")]}).encode()

    rig = PortalRig()
    try:
        rig.server.title_lookup_enabled = lambda: consent
        rig.server.find_lookup = lambda _: []
        rig.server.find_watch = find_watch.WatchService(tmp_path / "tmdb-key.json", http_get=get)
        if key:
            rig.server.find_watch.set_key("0" * 32)
        token, secret, _ = rig.server.login("127.0.0.1", PIN, "Host")
        status, raw, _ = rig.request("POST", "/api/search/magnets", {"q": "Example Returns"},
                                     cookie=f"sc_portal_session={token}", csrf=secret,
                                     origin=f"http://{rig.host}")
    finally:
        rig.close()
    assert ("/3/search/movie" in requests) is asked
    titles = [work["title"] for work in decode(raw).get("works", [])]
    assert titles == (["Example Returns"] if asked else [])
    assert status == 200 and decode(raw)["discovery_error"]  # no magnet worker here
