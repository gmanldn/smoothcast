"""Bounded observation cache for warm route preparation (#1247 slice 1)."""
from __future__ import annotations

import pytest

from warm_observations import Key, Measurement, ObservationCache


def key(**changes):
    base = dict(node_boot="boot-1", target_id="cast:tv", interface="eth0",
                source_fingerprint="sha256:abc")
    return Key(**(base | changes))


def measurement(**changes):
    base = dict(reachable=True, codecs=frozenset({"h264", "aac"}),
                spare_streams=2, rtt_ms=12)
    return Measurement(**(base | changes))


def test_put_then_get_round_trips():
    cache = ObservationCache()
    assert cache.put(key(), measurement(), now=100.0)
    assert cache.get(key(), now=101.0) == measurement()
    assert len(cache) == 1


def test_get_is_a_miss_when_missing_or_expired():
    cache = ObservationCache(ttl_s=5.0)
    assert cache.get(key(), now=100.0) is None
    cache.put(key(), measurement(), now=100.0)
    assert cache.get(key(), now=105.0) == measurement()          # exactly at the TTL
    assert cache.get(key(), now=105.001) is None                 # past the TTL
    assert cache.get(key(), now=104.0) == measurement()          # a read never refreshes


@pytest.mark.parametrize("field", ["node_boot", "target_id", "interface", "source_fingerprint"])
def test_every_key_field_is_part_of_the_identity(field):
    cache = ObservationCache()
    cache.put(key(), measurement(), now=1.0)
    assert cache.get(key(**{field: "different"}), now=1.0) is None


def test_invalidation_drops_only_matching_entries():
    cache = ObservationCache()
    cache.put(key(), measurement(), now=1.0)
    cache.put(key(target_id="cast:other"), measurement(), now=1.0)
    cache.put(key(target_id="cast:other", interface="wlan0"), measurement(), now=1.0)

    assert cache.invalidate_target("cast:tv") == 1
    assert cache.get(key(), now=1.0) is None
    assert cache.get(key(target_id="cast:other"), now=1.0) == measurement()
    assert cache.invalidate_interface("wlan0") == 1
    assert cache.get(key(target_id="cast:other", interface="wlan0"), now=1.0) is None
    assert cache.clear() == 1
    assert len(cache) == 0


def test_full_cache_evicts_the_oldest_observation():
    cache = ObservationCache(max_entries=2)
    cache.put(key(node_boot="old"), measurement(), now=1.0)
    cache.put(key(node_boot="mid"), measurement(), now=2.0)
    cache.put(key(node_boot="new"), measurement(), now=3.0)
    assert len(cache) == 2
    assert cache.get(key(node_boot="old"), now=3.0) is None
    assert cache.get(key(node_boot="mid"), now=3.0) == measurement()
    assert cache.get(key(node_boot="new"), now=3.0) == measurement()


def test_invalid_input_is_rejected_without_raising():
    cache = ObservationCache()
    assert cache.put(Key("bad/field", "cast:tv", "eth0", "fp"), measurement(), now=1.0) is False
    assert cache.put(Key(123, "cast:tv", "eth0", "fp"), measurement(), now=1.0) is False  # non-str field
    assert cache.put(Key("a", None, "eth0", "fp"), measurement(), now=1.0) is False       # None field
    assert cache.put(key(), measurement(rtt_ms=-1), now=1.0) is False
    assert cache.put(key(), measurement(spare_streams=2**17), now=1.0) is False
    assert cache.put(key(), measurement(reachable="yes"), now=1.0) is False
    assert cache.put(key(), measurement(codecs=frozenset({"BAD"})), now=1.0) is False
    assert cache.put(key(), measurement(codecs={"h264"}), now=1.0) is False   # not a frozenset
    assert len(cache) == 0


@pytest.mark.parametrize("kwargs", [
    {"ttl_s": 0.0}, {"ttl_s": -1.0}, {"ttl_s": 4000.0},
    {"max_entries": 0}, {"max_entries": 5000},
])
def test_invalid_cache_bounds_raise(kwargs):
    with pytest.raises(ValueError):
        ObservationCache(**kwargs)
