"""#8137: measured seeders sort magnet results; repeat searches come from a bounded cache."""
import hashlib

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
    monkeypatch.setattr(la.tracker_probe, "seeders", lambda fetch, trackers, h, **kw: seeds[h])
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
