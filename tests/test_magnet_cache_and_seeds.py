"""#8137: measured seeders sort magnet results; repeat searches come from a bounded cache."""
import hashlib
import threading

import pytest

import find_schema
import magnet_cache
import tracker_probe as tp


def _scrape(infohash: bytes, seeds: int, leeches: int = 1) -> bytes:
    return (b"d5:filesd20:" + infohash + b"d8:completei%de10:incompletei%deeee" % (seeds, leeches))


def _addon_rows(monkeypatch, la, answer):
    """Stand in for the host's addons: every magnet search is answered with ``answer()``."""
    addon = {"url": "https://streams.example.org/manifest.json", "on": True, "manifest": {
        "id": "x", "name": "Fixture", "version": "", "search": [], "stream": {"types": ["movie"], "prefixes": []}}}
    monkeypatch.setattr(la.stremio_addons.Registry, "active", lambda self: [addon])
    # "Sintel" is also a pinned publisher title: keep that lane, and its fetch, out of addon tests.
    monkeypatch.setattr(la, "_WEBTORRENT_FILMS", ())
    monkeypatch.setattr(la.CommandProvider, "_addon_lane",
                        lambda self, text, addons, cancelled, on_source, cap: lambda: (answer(), True))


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
    provider.launcher, provider.search_curl = "/bin/true", "/bin/true"
    monkeypatch.setattr(la.CommandProvider, "magnet_search_available", lambda self: True)
    monkeypatch.setattr(la.CommandProvider, "_refresh_trackers", lambda self: None)
    calls = []
    hashes = [hashlib.sha1(bytes([i])).hexdigest() for i in range(3)]

    def search():
        calls.append(1)
        return [{"id": h, "title": f"t{i}", "seeders": None, "seed_provenance": "unknown"} for i, h in enumerate(hashes)]

    seeds = {hashes[0]: 2, hashes[1]: None, hashes[2]: 90}
    _addon_rows(monkeypatch, la, search)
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
        def owner_ranked(self, owner, schemes=("https",)):
            return [url for url in owner if url.startswith("https://")]

    provider = object.__new__(la.CommandProvider)
    provider.launcher, provider.search_curl = "fixture", "fixture"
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
        def owner_ranked(self, owner, schemes=("https",)):
            return [url for url in owner if url.startswith("https://")]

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
    provider.launcher, provider.search_curl = "fixture", "fixture"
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
    monkeypatch.setattr(la.magnet_sources.Policy, "read", lambda self: dict(la.magnet_sources.DEFAULT_POLICY))
    _addon_rows(monkeypatch, la, lambda: [
        {"id": "a" * 40, "title": "Sintel", "seeders": None, "seed_provenance": "unknown"}])
    cancelled = [False]
    monkeypatch.setattr(la.CommandProvider, "_measure_seeds", lambda *args: cancelled.__setitem__(0, True))
    provider = object.__new__(la.CommandProvider)
    provider.launcher, provider.search_curl = "fixture", "fixture"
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


def _scrape_reply(url):
    from urllib.parse import unquote_to_bytes
    asked = [unquote_to_bytes(part.split("=", 1)[1]) for part in url.split("?", 1)[1].split("&")]
    files = b"".join(b"20:" + h + b"d8:completei7ee" for h in sorted(asked))
    return b"d5:filesd" + files + b"ee"


def test_every_row_is_scraped_with_one_request_per_batch(monkeypatch):
    import link_acquisition as la

    class Book:
        def owner_ranked(self, owner, schemes=("https",)):
            return [url for url in owner if url.startswith("https://")]

    urls = []

    def fetch(launcher, curl, url, limit, cancelled, deadline):
        urls.append(url)
        return _scrape_reply(url)

    provider = object.__new__(la.CommandProvider)
    provider.launcher, provider.search_curl = "fixture", "fixture"
    monkeypatch.setattr(la.tracker_book, "Book", Book)
    monkeypatch.setattr(la, "_https_fetch", fetch)
    rows = [{"id": f"{n:040x}", "seeders": None, "seed_provenance": "unknown"} for n in range(95)]
    provider._measure_seeds(rows, {"trackers": ["https://tracker.example.org/announce"]}, lambda: False)
    assert [row["seeders"] for row in rows] == [7] * 95
    assert len(urls) == 3


def test_a_batch_the_trackers_barely_know_costs_no_more_than_the_tries():
    import tracker_probe

    hashes = [f"{n:040x}" for n in range(1, 41)]
    asked = []

    def fetch(url, limit):
        asked.append(url)
        return _scrape(bytes.fromhex(hashes[0]), 4)

    trackers = [f"https://{n}.example.org/announce" for n in range(3)]
    assert tracker_probe.seeders_many(fetch, trackers, hashes) == {hashes[0]: 4}
    assert len(asked) == 2


def _warm(monkeypatch, la, tmp_path):
    """A provider whose next streamed search finds one title already held."""
    held = {"policy": dict(la.magnet_sources.DEFAULT_POLICY, trackers=[]), "cancelled": False,
            "answer": ([{"id": "a" * 40, "title": "Sintel", "seeders": None, "seed_provenance": "unknown"}], True),
            "during": lambda: None, "events": []}
    now = [0.0]
    monkeypatch.setattr(la, "_MAGNET_CACHE", magnet_cache.Cache(clock=lambda: now[0]))
    monkeypatch.setattr(la.stremio_addons.paths, "state_dir", lambda: tmp_path)
    monkeypatch.setattr(la.CommandProvider, "magnet_search_available", lambda self: True)
    monkeypatch.setattr(la.CommandProvider, "_refresh_trackers", lambda self: None)
    monkeypatch.setattr(la.CommandProvider, "_measure_seeds", lambda *args: None)
    monkeypatch.setattr(la.magnet_sources.Policy, "read", lambda self: dict(held["policy"]))
    _addon_rows(monkeypatch, la, lambda: [])

    def lane(self, text, addons, cancelled, on_source, cap):
        def join():
            held["events"].append(("asked",))
            held["during"]()
            return held["answer"]
        return join

    monkeypatch.setattr(la.CommandProvider, "_addon_lane", lane)
    provider = object.__new__(la.CommandProvider)
    provider.launcher, provider.search_curl = "fixture", "fixture"
    provider.search_magnets("Sintel", lambda: False)
    held["events"].clear()
    held["clock"] = now
    held["plain"] = lambda: provider.search_magnets("Sintel", lambda: False)
    held["search"] = lambda: provider.search_magnets(
        "Sintel", lambda: held["cancelled"],
        on_source=lambda source, rows: held["events"].append((source, [r["id"] for r in rows])))
    return held


def test_streamed_refresh_shows_held_rows_first_and_the_new_answer_replaces_them(monkeypatch, tmp_path):
    import link_acquisition as la

    warm = _warm(monkeypatch, la, tmp_path)
    warm["answer"] = ([{"id": "b" * 40, "title": "Sintel", "seeders": None, "seed_provenance": "unknown"}], True)
    found = warm["search"]()
    assert warm["events"] == [("retained", ["a" * 40]), ("asked",)]
    assert [r["id"] for r in found] == ["b" * 40] and found.complete is True


@pytest.mark.parametrize("failure", ["busy", "silent"])
def test_streamed_refresh_that_cannot_run_keeps_held_rows_as_incomplete(monkeypatch, tmp_path, failure):
    import link_acquisition as la

    warm = _warm(monkeypatch, la, tmp_path)
    warm["answer"] = ([], False)
    if failure == "busy":
        monkeypatch.setattr(la, "_MAGNET_SEARCH_SLOT", threading.BoundedSemaphore(1))
        assert la._MAGNET_SEARCH_SLOT.acquire(blocking=False)
    found = warm["search"]()
    assert [r["id"] for r in found] == ["a" * 40] and found.complete is False
    payload = la.magnet_search_response(found)
    assert payload["incomplete"] is True
    assert ("busy" if failure == "busy" else "did not answer") in payload["discovery_error"]
    # Held rows are not a check: the answer says what this attempt reached (#10384).
    assert payload["magnet_coverage"] == {
        "webtorrent": "not_applicable", "addons": "not_searched" if failure == "busy" else "incomplete"}


@pytest.mark.parametrize("change", ["policy", "expiry", "revoked"])
def test_streamed_refresh_failure_never_returns_rows_no_longer_allowed(monkeypatch, tmp_path, change):
    import link_acquisition as la

    warm = _warm(monkeypatch, la, tmp_path)
    warm["answer"] = ([], False)
    warm["during"] = {
        "policy": lambda: warm["policy"].update(result_limit=1),
        "expiry": lambda: warm["clock"].__setitem__(0, magnet_cache.TTL),
        "revoked": lambda: warm.__setitem__("cancelled", True)}[change]
    with pytest.raises(la.LinkError) as refused:
        warm["search"]()
    assert refused.value.status == (403 if change == "revoked" else 502)


def test_held_rows_are_not_shown_once_the_host_s_magnet_search_is_off(monkeypatch, tmp_path):
    """#9443: this 503 is the permission and sandbox gate, not an outage, so nothing held is replayed."""
    import link_acquisition as la

    warm = _warm(monkeypatch, la, tmp_path)
    monkeypatch.setattr(la.CommandProvider, "magnet_search_available", lambda self: False)
    with pytest.raises(la.LinkError) as refused:
        warm["search"]()
    assert refused.value.status == 503 and warm["events"] == []


def test_revoked_or_reconfigured_streamed_search_emits_no_held_rows(monkeypatch, tmp_path):
    import link_acquisition as la

    warm = _warm(monkeypatch, la, tmp_path)
    warm["policy"]["result_limit"] = 1
    warm["search"]()
    assert warm["events"] == [("asked",)]
    warm["events"].clear()
    warm["cancelled"] = True
    with pytest.raises(la.LinkError) as gone:
        warm["search"]()
    assert gone.value.status == 403 and warm["events"] == []


def test_a_complete_empty_refresh_stops_the_held_rows_being_replayed(monkeypatch, tmp_path):
    import link_acquisition as la

    warm = _warm(monkeypatch, la, tmp_path)
    warm["answer"] = ([], True)
    assert warm["search"]() == []
    warm["events"].clear()
    warm["search"]()
    assert warm["events"] == [("asked",)]
    warm["events"].clear()
    assert warm["plain"]() == [] and warm["events"] == [("asked",)]


def test_an_incomplete_refresh_does_not_evict_the_held_answer(monkeypatch, tmp_path):
    import link_acquisition as la

    warm = _warm(monkeypatch, la, tmp_path)
    warm["answer"] = ([{"id": "b" * 40, "title": "Sintel", "seeders": None, "seed_provenance": "unknown"}], False)
    warm["search"]()
    assert [r["id"] for r in warm["plain"]()] == ["a" * 40]


def test_a_partial_answer_carries_no_whole_search_failure(monkeypatch, tmp_path):
    import link_acquisition as la

    warm = _warm(monkeypatch, la, tmp_path)
    warm["answer"] = ([{"id": "b" * 40, "title": "Sintel", "seeders": None, "seed_provenance": "unknown"}], False)
    payload = la.magnet_search_response(warm["search"]())
    assert payload["incomplete"] is True and "discovery_error" not in payload


@pytest.mark.parametrize("stage", ["lane", "seeds"])
def test_successful_refresh_rejects_changed_policy(monkeypatch, tmp_path, stage):
    import link_acquisition as la

    warm = _warm(monkeypatch, la, tmp_path)
    fresh = {"id": "b" * 40, "title": "Sintel", "seeders": None, "seed_provenance": "unknown"}
    warm["answer"] = ([fresh], True)

    def change_policy():
        warm["policy"]["result_limit"] = 1

    if stage == "lane":
        warm["during"] = change_policy
    else:
        monkeypatch.setattr(la.CommandProvider, "_measure_seeds", lambda *args: change_policy())
    with pytest.raises(la.LinkError) as refused:
        warm["search"]()
    assert refused.value.status == 409
    assert la._MAGNET_CACHE.lookup(fresh["id"]) is None
    assert la._MAGNET_SEARCH_SLOT.acquire(blocking=False)
    la._MAGNET_SEARCH_SLOT.release()


def test_refresh_does_not_emit_addon_rows_after_policy_change(monkeypatch, tmp_path):
    import link_acquisition as la

    warm = _warm(monkeypatch, la, tmp_path)
    fresh = {"id": "b" * 40, "title": "Sintel", "seeders": None, "seed_provenance": "unknown"}

    def lane(self, text, addons, cancelled, on_source, cap):
        def join():
            warm["policy"]["result_limit"] = 1
            on_source("addons", [fresh])
            return [fresh], True
        return join

    monkeypatch.setattr(la.CommandProvider, "_addon_lane", lane)
    with pytest.raises(la.LinkError) as refused:
        warm["search"]()
    assert refused.value.status == 409
    assert warm["events"] == [("retained", ["a" * 40])]
    assert la._MAGNET_CACHE.lookup(fresh["id"]) is None
    assert la._MAGNET_SEARCH_SLOT.acquire(blocking=False)
    la._MAGNET_SEARCH_SLOT.release()


def test_publisher_retry_bounded_backoff_and_recovery():
    from magnet_cache import PublisherRetry

    now = [100.0]
    retry = PublisherRetry(clock=lambda: now[0])
    for delay in (15, 30, 60, 120, 120):
        assert retry.ready("one")
        retry.failed("one")
        assert retry.ready("other")
        now[0] += delay - 0.01
        assert not retry.ready("one")
        now[0] += 0.01
        assert retry.ready("one")
    retry.succeeded("one")
    retry.failed("one")
    now[0] += 15
    assert retry.ready("one")


def test_publisher_retry_state_has_a_hard_bound():
    from magnet_cache import PublisherRetry

    retry = PublisherRetry(clock=lambda: 100.0)
    for i in range(17):
        retry.failed(str(i))
    assert retry.ready("0")
    assert not retry.ready("1")
    assert not retry.ready("16")
