"""#8137: measured seeders sort magnet results; repeat searches come from a bounded cache."""
import hashlib

import find_schema
import magnet_cache
import tracker_probe as tp


def _scrape(infohash: bytes, seeds: int, leeches: int = 1) -> bytes:
    return (b"d5:filesd20:" + infohash + b"d8:completei%de10:incompletei%deeee" % (seeds, leeches))


def test_seeders_come_from_the_first_tracker_that_answers_and_count_only_seeds():
    infohash = hashlib.sha1(b"x").digest()
    asked = []

    def fetch(url, limit):
        asked.append(url)
        if "dead" in url:
            raise OSError("down")
        return _scrape(infohash, 41, 9)

    got = tp.seeders(fetch, ["https://dead.example.org/announce", "udp://u.example.org:1/announce",
                             "https://ok.example.org/announce", "https://late.example.org/announce"],
                     infohash.hex())
    assert got == 41 and len(asked) == 2 and "late" not in "".join(asked)  # udp skipped, no third try


def test_unreachable_trackers_or_bad_hashes_give_none_not_zero():
    assert tp.seeders(lambda u, n: b"junk", ["https://a.example.org/announce"], "ab" * 20) is None
    assert tp.seeders(lambda u, n: b"", ["https://a.example.org/announce"], "not-hex") is None
    assert tp.seeders(lambda u, n: b"", ["https://a.example.org/announce"], "ab" * 5) is None


def test_cache_expires_is_bounded_and_isolates_callers():
    now = [0.0]
    cache = magnet_cache.Cache(ttl=60, size=2, clock=lambda: now[0])
    cache.put(("a",), [{"id": "1"}])
    cache.put(("empty",), [])
    assert cache.get(("empty",)) is None
    first = cache.get(("a",))
    first[0]["id"] = "mutated"
    assert cache.get(("a",)) == [{"id": "1"}]
    cache.put(("b",), [{"id": "2"}])
    cache.put(("c",), [{"id": "3"}])
    assert cache.get(("a",)) is None and cache.get(("c",)) is not None  # oldest dropped
    now[0] += 61
    assert cache.get(("c",)) is None


def test_provider_sorts_by_measured_seeders_and_answers_repeats_from_cache(monkeypatch, tmp_path):
    import link_acquisition as la
    import magnet_sources
    import tracker_book

    monkeypatch.setattr(la, "_MAGNET_CACHE", magnet_cache.Cache())
    monkeypatch.setattr(tracker_book.paths, "state_dir", lambda: tmp_path)
    provider = object.__new__(la.CommandProvider)
    provider.launcher, provider.archive_curl = "/bin/true", "/bin/true"
    monkeypatch.setattr(la.CommandProvider, "magnet_search_available", lambda self: True)
    monkeypatch.setattr(la.CommandProvider, "_refresh_trackers", lambda self: None)
    calls = []
    hashes = [hashlib.sha1(bytes([i])).hexdigest() for i in range(3)]

    def search(*args, **kwargs):
        calls.append(1)
        return la.MagnetSearchResults([{"id": h, "title": f"t{i}", "seeders": None, "seed_provenance": "unknown"}
                                       for i, h in enumerate(hashes)])

    seeds = {hashes[0]: 2, hashes[1]: None, hashes[2]: 90}
    monkeypatch.setattr(la, "_archive_search_command", search)
    monkeypatch.setattr(la.tracker_probe, "seeders_many", lambda fetch, trackers, asked, **kw: {
        h: seeds[h] for h in asked if seeds[h] is not None})
    monkeypatch.setattr(la.magnet_sources.Policy, "read", lambda self: dict(magnet_sources.DEFAULT_POLICY))
    first = provider.search_magnets("Sintel film", lambda: False)
    assert [row["id"] for row in first] == [hashes[2], hashes[0], hashes[1]]
    assert first[0]["seeders"] == 90 and first[0]["seed_provenance"] == "observed" and first[0]["seeders_observed_at"]
    assert first[2]["seed_provenance"] == "unknown" and first[2]["seeders"] is None
    again = provider.search_magnets("sintel   FILM", lambda: False)
    assert [row["id"] for row in again] == [row["id"] for row in first] and len(calls) == 1


def test_missing_infohash_or_complete_is_unknown_for_seed_observation():
    infohash = hashlib.sha1(b"unknown hash").digest()
    missing_hash = b"d5:filesdee"
    missing_complete = b"d5:filesd20:" + infohash + b"d10:incompletei9eeee"
    negative_complete = _scrape(infohash, -1)
    for reply in (missing_hash, missing_complete, negative_complete):
        assert tp.parse_scrape(reply, infohash, seeds_only=True) is None
    assert tp.parse_scrape(missing_hash, infohash) == 0  # responding health, not a seed observation
    assert tp.parse_scrape(_scrape(infohash, 0), infohash, seeds_only=True) == 0


def test_unknown_hash_tries_next_reviewed_tracker_within_existing_budget():
    infohash = hashlib.sha1(b"unknown on first tracker").digest()
    asked = []

    def fetch(url, _limit):
        asked.append(url)
        return b"d5:filesdee" if "first" in url else _scrape(infohash, 17)

    trackers = ["https://first.example.org/announce", "https://second.example.org/announce",
                "https://third.example.org/announce"]
    assert tp.seeders(fetch, trackers, infohash.hex()) == 17
    assert len(asked) == 2
    asked.clear()
    assert tp.seeders(fetch, trackers, infohash.hex(), tries=1) is None
    assert len(asked) == 1


def test_cache_lookup_is_exact_expiring_and_defensive():
    now = [0.0]
    cache = magnet_cache.Cache(ttl=60, size=2, clock=lambda: now[0])
    cache.put(("query", "policy"), [{"id": "a" * 40, "title": "Public fixture"}])
    row = cache.lookup("a" * 40)
    assert row["title"] == "Public fixture"
    row["title"] = "Changed"
    assert cache.lookup("a" * 40)["title"] == "Public fixture"
    assert cache.lookup("a" * 39) is None
    now[0] = 60
    assert cache.lookup("a" * 40) is None


def test_explicit_zero_does_not_hide_positive_second_tracker():
    infohash = hashlib.sha1(b"public fixture").digest()
    trackers = ["https://first.example.org/announce", "https://second.example.org/announce"]
    asked = []

    def fetch(url, limit):
        asked.append(url)
        return _scrape(infohash, 0 if "first" in url else 19)

    assert tp.seeders(fetch, trackers, infohash.hex()) == 19
    assert len(asked) == 2
    assert tp.seeders(fetch, trackers, infohash.hex(), tries=1) == 0
    assert tp.seeders(lambda url, limit: _scrape(infohash, 0), trackers, infohash.hex()) == 0


def test_late_seed_probe_cannot_mutate_returned_results(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    import threading
    import link_acquisition as la

    class Book:
        def enabled(self):
            return False

    provider = object.__new__(la.CommandProvider)
    provider.launcher, provider.archive_curl = "fixture", "fixture"
    monkeypatch.setattr(la.tracker_book, "Book", Book)
    started, release = threading.Event(), threading.Event()
    rows = [{"id": "a" * 40, "seeders": None, "seed_provenance": "unknown"}]
    original = [dict(row) for row in rows]
    scope = la.task_runtime.Scope()
    futures = []

    def probe(*args):
        started.set()
        assert release.wait(5)
        return {"a" * 40: 99}

    def timeout(pending, *, timeout):
        assert started.wait(5)
        return set(), set(pending)

    monkeypatch.setattr(la.tracker_probe, "seeders_many", probe)
    monkeypatch.setattr(la, "wait", timeout)
    with ThreadPoolExecutor(max_workers=1) as pool:
        class Runtime:
            def scope(self, deadline):
                return scope

            def submit(self, lane, worker_scope, work):
                future = pool.submit(work, worker_scope)
                futures.append(future)
                return future

        monkeypatch.setattr(la.task_runtime, "shared", Runtime)
        try:
            provider._measure_seeds(rows, {"trackers": ["https://tracker.example.org/announce"]},
                                    lambda: False)
            assert rows == original
            assert scope.cancelled
        finally:
            release.set()
        for future in futures:
            future.result(timeout=5)
    assert rows == original, "late probe must not mutate published rows or cached evidence"


def test_measured_zero_ranks_above_unknown_and_bad_observations(monkeypatch):
    from concurrent.futures import Future
    import link_acquisition as la

    class Book:
        def enabled(self):
            return False

    class Runtime:
        def scope(self, deadline):
            return la.task_runtime.Scope()

        def submit(self, lane, scope, work):
            assert lane == "magnet_seed_probe"
            assert la.task_runtime.LIMITS[lane] == 2
            future = Future()
            future.set_result(work(scope))
            return future

    provider = object.__new__(la.CommandProvider)
    provider.launcher, provider.archive_curl = "fixture", "fixture"
    monkeypatch.setattr(la.tracker_book, "Book", Book)
    monkeypatch.setattr(la.task_runtime, "shared", Runtime)
    observations = {"a": None, "b": 0, "c": -1, "d": 14, "e": True}
    monkeypatch.setattr(la.tracker_probe, "seeders_many",
                        lambda fetch, trackers, hashes: {h: observations[h[0]] for h in hashes})
    rows = [{"id": c * 40, "seeders": None, "seed_provenance": "unknown"} for c in observations]
    provider._measure_seeds(rows, {"trackers": ["https://tracker.example.org/announce"]}, lambda: False)
    assert [row["id"][0] for row in rows] == ["d", "b", "a", "c", "e"]
    assert rows[1]["seeders"] == 0 and rows[1]["seed_provenance"] == "observed"
    assert all(row["seeders"] is None and row["seed_provenance"] == "unknown" for row in rows[2:])


def test_cancelled_query_never_returns_or_caches_seed_results(monkeypatch):
    import pytest
    import link_acquisition as la

    cache = magnet_cache.Cache()
    monkeypatch.setattr(la, "_MAGNET_CACHE", cache)
    monkeypatch.setattr(la.CommandProvider, "magnet_search_available", lambda self: True)
    monkeypatch.setattr(la.CommandProvider, "_refresh_trackers", lambda self: None)
    monkeypatch.setattr(la.CommandProvider, "_warm_public_catalogue", lambda self, policy: None)
    monkeypatch.setattr(la.magnet_sources.Policy, "read", lambda self: dict(la.magnet_sources.DEFAULT_POLICY))
    monkeypatch.setattr(la, "_archive_search_command", lambda *args, **kwargs: la.MagnetSearchResults([
        {"id": "a" * 40, "title": "Sintel", "seeders": None, "seed_provenance": "unknown"}]))
    cancelled = [False]
    monkeypatch.setattr(la.CommandProvider, "_measure_seeds", lambda *args: cancelled.__setitem__(0, True))
    provider = object.__new__(la.CommandProvider)
    provider.launcher, provider.archive_curl = "fixture", "fixture"
    with pytest.raises(la.LinkError) as exc:
        provider.search_magnets("Sintel", lambda: cancelled[0])
    assert exc.value.status == 403
    assert cache.lookup("a" * 40) is None


def test_seed_observations_expire_independently_of_the_cached_answer():
    # The entry's monotonic clock does not advance while the host is suspended.
    wall = [1_000_000.0]
    cache = magnet_cache.Cache(clock=lambda: 0.0, wall=lambda: wall[0])
    rows = [{"id": "a" * 40, "seeders": 0, "seeders_observed_at": wall[0], "seed_provenance": "observed"},
            {"id": "b" * 40, "seeders": 7, "seeders_observed_at": wall[0] + 60, "seed_provenance": "observed"}]
    cache.put(("q",), rows)
    wall[0] += find_schema.FRESH_SECONDS
    assert cache.get(("q",)) == rows
    assert cache.lookup("a" * 40) == rows[0]
    wall[0] += 1
    expired = {"id": "a" * 40, "seeders": None, "seeders_observed_at": None, "seed_provenance": "unknown"}
    assert cache.get(("q",)) == [expired, rows[1]]
    assert cache.lookup("a" * 40) == expired


def test_streamed_repeat_emits_cached_rows_before_live_refresh(monkeypatch):
    import link_acquisition as la

    provider = object.__new__(la.CommandProvider)
    provider.launcher, provider.archive_curl = "fixture", "fixture"
    monkeypatch.setattr(la, "_MAGNET_CACHE", magnet_cache.Cache())
    monkeypatch.setattr(la.CommandProvider, "magnet_search_available", lambda self: True)
    monkeypatch.setattr(la.CommandProvider, "_refresh_trackers", lambda self: None)
    monkeypatch.setattr(la.CommandProvider, "_warm_public_catalogue", lambda self, policy: None)
    monkeypatch.setattr(la.CommandProvider, "_measure_seeds", lambda *args: None)
    policy = dict(la.magnet_sources.DEFAULT_POLICY)
    monkeypatch.setattr(la.magnet_sources.Policy, "read", lambda self: dict(policy))
    old = {"id": "a" * 40, "title": "Sintel", "seeders": None, "seed_provenance": "unknown"}
    new = {**old, "id": "b" * 40}
    calls, events = [], []

    def search(*args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            return la.MagnetSearchResults([old])
        callback = kwargs["on_source"]
        if callback is not None:
            callback("archive", [new])
        return la.MagnetSearchResults([new])

    monkeypatch.setattr(la, "_archive_search_command", search)
    assert provider.search_magnets("Sintel", lambda: False) == [old]
    assert provider.search_magnets("SINTEL", lambda: False) == [old]
    refreshed = provider.search_magnets(
        "Sintel", lambda: False, on_source=lambda source, rows: events.append((source, rows)))
    assert len(calls) == 2
    assert events == [("retained", [old]), ("archive", [new])]
    assert refreshed == [new]
    assert provider.search_magnets("Sintel", lambda: False) == [new]
    assert len(calls) == 2

    # Revocation during the retained event prevents a new live request.
    import pytest
    stopped = [False]
    with pytest.raises(la.LinkError) as exc:
        provider.search_magnets(
            "Sintel", lambda: stopped[0],
            on_source=lambda *_: stopped.__setitem__(0, True))
    assert exc.value.status == 403
    assert len(calls) == 2

    # A changed source policy must not expose a previous policy's cached rows.
    policy["webtorrent"] = not policy["webtorrent"]
    events.clear()
    provider.search_magnets(
        "Sintel", lambda: False, on_source=lambda source, rows: events.append((source, rows)))
    assert events == [("archive", [new])]
    assert len(calls) == 3


def test_streamed_warm_cache_survives_availability_only_refresh_failure(monkeypatch):
    import pytest
    import link_acquisition as la

    now = [0.0]
    cache = magnet_cache.Cache(ttl=60, clock=lambda: now[0])
    provider = object.__new__(la.CommandProvider)
    provider.launcher, provider.archive_curl = "fixture", "fixture"
    monkeypatch.setattr(la, "_MAGNET_CACHE", cache)
    monkeypatch.setattr(la.CommandProvider, "magnet_search_available", lambda self: True)
    monkeypatch.setattr(la.CommandProvider, "_refresh_trackers", lambda self: None)
    monkeypatch.setattr(la.CommandProvider, "_warm_public_catalogue", lambda self, policy: None)
    measured = []
    monkeypatch.setattr(la.CommandProvider, "_measure_seeds", lambda *args: measured.append(1))
    policy = dict(la.magnet_sources.DEFAULT_POLICY)
    monkeypatch.setattr(la.magnet_sources.Policy, "read", lambda self: dict(policy))
    old = {"id": "a" * 40, "title": "Sintel", "seeders": None, "seed_provenance": "unknown"}
    events = []

    def prime(*args, **kwargs):
        return la.MagnetSearchResults([old])

    monkeypatch.setattr(la, "_archive_search_command", prime)
    assert provider.search_magnets("Sintel", lambda: False) == [old]
    assert measured == [1]

    status = [429]
    after = [lambda: None]
    revoked = [False]

    def fail(*args, **kwargs):
        after[0]()
        raise la.LinkError(status[0], "fixture refresh failure")

    monkeypatch.setattr(la, "_archive_search_command", fail)

    def refresh(query="Sintel"):
        return provider.search_magnets(query, lambda: revoked[0],
                                       on_source=lambda source, rows: events.append((source, rows)))

    now[0] = 30.0
    for code in (429, 502, 503, 504):
        status[0] = code
        events.clear()
        result = refresh()
        assert result == [old]
        assert events == [("retained", [old])]
        assert result.unavailable_sources == tuple(name for name in la.magnet_sources.ORIGINS
                                                   if policy.get(name) is True)
        assert result.partial_sources == ()
        assert measured == [1]

    for code in (400, 403, 413, 422, 500):
        status[0] = code
        with pytest.raises(la.LinkError) as exc:
            refresh()
        assert exc.value.status == code

    status[0] = 503
    with pytest.raises(la.LinkError) as exc:
        refresh("Cold title")
    assert exc.value.status == 503

    # Policy changes during an unsuccessful refresh cannot resurrect rows.
    original = policy["webtorrent"]
    after[0] = lambda: policy.__setitem__("webtorrent", not original)
    with pytest.raises(la.LinkError) as exc:
        refresh()
    assert exc.value.status == 503
    policy["webtorrent"] = original

    after[0] = lambda: revoked.__setitem__(0, True)
    with pytest.raises(la.LinkError) as exc:
        refresh()
    assert exc.value.status == 403
    revoked[0] = False

    # Expiry during refresh must remain expiry; repeated failure cannot renew TTL.
    after[0] = lambda: now.__setitem__(0, 60.0)
    with pytest.raises(la.LinkError) as exc:
        refresh()
    assert exc.value.status == 503
    assert cache.lookup(old["id"]) is None
    assert measured == [1]


def _scrape_reply(url, *, one_per_request=False):
    from urllib.parse import unquote_to_bytes
    asked = [unquote_to_bytes(part.split("=", 1)[1]) for part in url.split("?", 1)[1].split("&")]
    if one_per_request:
        asked = asked[:1]
    files = b"".join(b"20:" + h + b"d8:completei7ee" for h in sorted(asked))
    return b"d5:filesd" + files + b"ee"


def test_every_row_is_scraped_with_one_request_per_batch(monkeypatch):
    import link_acquisition as la

    class Book:
        def enabled(self):
            return False

    urls = []

    def fetch(launcher, curl, url, limit, cancelled, deadline):
        urls.append(url)
        return _scrape_reply(url)

    provider = object.__new__(la.CommandProvider)
    provider.launcher, provider.archive_curl = "fixture", "fixture"
    monkeypatch.setattr(la.tracker_book, "Book", Book)
    monkeypatch.setattr(la, "_archive_fetch", fetch)
    rows = [{"id": f"{n:040x}", "seeders": None, "seed_provenance": "unknown"} for n in range(95)]
    provider._measure_seeds(rows, {"trackers": ["https://tracker.example.org/announce"]}, lambda: False)
    assert [row["seeders"] for row in rows] == [7] * 95
    assert len(urls) == 3


def test_a_tracker_which_answers_one_hash_per_request_is_asked_for_each():
    import tracker_probe

    hashes = [f"{n:040x}" for n in range(1, 5)]
    counts = tracker_probe.seeders_many(lambda url, limit: _scrape_reply(url, one_per_request=True),
                                        ["https://tracker.example.org/announce"], hashes)
    assert counts == dict.fromkeys(hashes, 7)
