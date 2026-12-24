"""Exact hash lookup follows observation insertion order, not LRU touches."""
import pytest

from magnet_cache import Cache

HASH = "a" * 40


@pytest.mark.parametrize("advance", [0.0, 1.0])
@pytest.mark.parametrize("latest_count", [0, None, 7])
def test_accessing_older_query_does_not_revive_old_observation(advance, latest_count):
    now = [1000.0]
    cache = Cache(clock=lambda: now[0], wall=lambda: now[0])
    old = {"id": HASH, "title": "Old metadata", "seeders": 99,
           "seeders_observed_at": now[0], "seed_provenance": "observed"}
    cache.put(("old",), [old])
    now[0] += advance
    new = {"id": HASH, "title": "New metadata", "seeders": latest_count,
           "seeders_observed_at": now[0] if latest_count is not None else None,
           "seed_provenance": "observed" if latest_count is not None else "unknown"}
    cache.put(("new",), [new])
    assert cache.get(("old",)) == [old]
    assert cache.lookup(HASH) == new
    assert cache.lookup(HASH) is not new


def test_replacement_of_existing_query_is_new_observation():
    cache = Cache(clock=lambda: 1000.0)
    cache.put(("a",), [{"id": HASH, "title": "First"}])
    cache.put(("b",), [{"id": HASH, "title": "Second"}])
    cache.put(("a",), [{"id": HASH, "title": "Replacement"}])
    cache.get(("b",))
    assert cache.lookup(HASH)["title"] == "Replacement"


def test_lookup_does_not_disturb_lru_eviction_or_extend_ttl():
    now = [1000.0]
    cache = Cache(ttl=60, size=2, clock=lambda: now[0])
    cache.put(("a",), [{"id": HASH}])
    cache.put(("b",), [{"id": "b" * 40}])
    assert cache.lookup(HASH) == {"id": HASH}
    cache.put(("c",), [{"id": "c" * 40}])
    assert cache.get(("a",)) is None
    assert cache.lookup(HASH) is None
    now[0] += 60
    assert cache.lookup("b" * 40) is None


def test_lookup_skips_unrelated_newer_entries_and_returns_defensive_copy():
    cache = Cache(clock=lambda: 1000.0)
    cache.put(("a",), [{"id": HASH, "title": "Original"}])
    cache.put(("b",), [{"id": "b" * 40}])
    found = cache.lookup(HASH)
    found["title"] = "Mutated"
    assert cache.lookup(HASH)["title"] == "Original"
    cache.clear()
    assert cache.lookup(HASH) is None
