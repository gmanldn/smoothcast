"""#1978 slice 2: bounded single-flight external-duration resolver (headless)."""
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import external_duration
from external_duration import DurationResolver
from playback_state import ExternalDuration

VIDEO = "dQw4w9WgXcQ"


class FakeClock:
    def __init__(self, now=0.0):
        self.now = now

    def __call__(self):
        return self.now


def sync_start(fn):
    fn()


def deferred_start(queue):
    def start(fn):
        queue.append(fn)
    return start


def test_single_flight_and_positive_cache():
    clock = FakeClock()
    calls = []

    def lookup(identity):
        calls.append(identity)
        return ExternalDuration(video_id=identity, generation=1, seconds=120.0)

    resolver = DurationResolver(lookup, sync_start, clock=clock, ttl=100.0)
    assert resolver.get(VIDEO, 1) is None
    assert resolver.request(VIDEO, 1) is True
    assert calls == [VIDEO]
    assert resolver.get(VIDEO, 1) == ExternalDuration(VIDEO, 1, 120.0)
    # Cached: a receiver poll neither re-requests nor re-hits the provider.
    assert resolver.request(VIDEO, 1) is False
    assert resolver.get(VIDEO, 1) is not None
    assert calls == [VIDEO]
    # Expiry re-looks-up.
    clock.now = 101.0
    assert resolver.get(VIDEO, 1) is None
    assert resolver.request(VIDEO, 1) is True
    assert calls == [VIDEO, VIDEO]


def test_negative_results_use_a_shorter_ttl_and_do_not_retry_every_poll():
    clock = FakeClock()
    calls = []

    def lookup(identity):
        calls.append(identity)
        return None

    resolver = DurationResolver(lookup, sync_start, clock=clock, ttl=100.0, negative_ttl=10.0)
    assert resolver.request(VIDEO, 1) is True
    assert resolver.get(VIDEO, 1) is None
    clock.now = 5.0
    assert resolver.request(VIDEO, 1) is False  # inside the negative TTL
    assert calls == [VIDEO]
    clock.now = 11.0
    assert resolver.request(VIDEO, 1) is True
    assert calls == [VIDEO, VIDEO]


def test_generation_change_supersedes_and_drops_the_stale_completion():
    clock = FakeClock()
    queue = []
    outputs = iter([ExternalDuration(VIDEO, 1, 100.0), ExternalDuration(VIDEO, 2, 200.0)])
    resolver = DurationResolver(lambda identity: next(outputs), deferred_start(queue), clock=clock)
    assert resolver.request(VIDEO, 1) is True
    # A new observation epoch supersedes the in-flight lookup.
    assert resolver.request(VIDEO, 2) is True
    queue[0]()  # the stale completion arrives late
    assert resolver.get(VIDEO, 2) is None
    queue[1]()
    assert resolver.get(VIDEO, 2) == ExternalDuration(VIDEO, 2, 200.0)
    assert resolver.get(VIDEO, 1) is None  # never leaks across generations


def test_provider_result_bound_to_another_stream_is_rejected():
    resolver = DurationResolver(
        lambda identity: ExternalDuration("aaaaaaaaaaa", 1, 90.0), sync_start)
    assert resolver.request(VIDEO, 1) is True
    assert resolver.get(VIDEO, 1) is None


def test_lookup_failure_is_a_negative_result_not_an_exception():
    def lookup(identity):
        raise RuntimeError("provider down")

    resolver = DurationResolver(lookup, sync_start)
    assert resolver.request(VIDEO, 1) is True
    assert resolver.get(VIDEO, 1) is None


def test_inflight_is_bounded_per_identity_and_globally():
    queue = []
    resolver = DurationResolver(lambda identity: None, deferred_start(queue), max_inflight=1)
    assert resolver.request(VIDEO, 1) is True
    assert resolver.request(VIDEO, 1) is False          # single-flight per identity
    assert resolver.request("aaaaaaaaaaa", 1) is False  # global cap saturated
    assert len(queue) == 1
    queue[0]()
    assert resolver.request("aaaaaaaaaaa", 1) is True


def test_cache_is_bounded_by_lru_eviction():
    resolver = DurationResolver(
        lambda identity: ExternalDuration(identity, 1, 10.0), sync_start, max_entries=2)
    for identity in ("aaaaaaaaaaa", "bbbbbbbbbbb", "ccccccccccc"):
        assert resolver.request(identity, 1) is True
    assert resolver.get("aaaaaaaaaaa", 1) is None
    assert resolver.get("bbbbbbbbbbb", 1) is not None
    assert resolver.get("ccccccccccc", 1) is not None


def test_invalid_inputs_are_rejected_without_starting_work():
    calls = []
    resolver = DurationResolver(lambda identity: calls.append(identity) or None, sync_start)
    assert resolver.request("", 1) is False
    assert resolver.request(VIDEO, "1") is False
    assert resolver.request(None, 1) is False
    assert resolver.get("", 1) is None
    assert resolver.get(VIDEO, None) is None
    assert calls == []
    with pytest.raises(TypeError):
        DurationResolver(None, sync_start)
    with pytest.raises(TypeError):
        DurationResolver(lambda identity: None, None)


def test_runtime_starter_runs_the_lookup_off_the_control_thread():
    import task_runtime
    runtime = task_runtime.Runtime(limits={"network": 1})
    calls = []
    resolver = DurationResolver(lambda identity: calls.append(identity) or None,
                                external_duration.runtime_starter(runtime, "network"))
    try:
        assert resolver.request(VIDEO, 1) is True
        for _ in range(400):
            if calls:
                break
            time.sleep(0.01)
        assert calls == [VIDEO]
    finally:
        runtime.shutdown(1.0)


def test_resolver_module_stays_pure_and_injected():
    from import_purity import modules_loaded_by_import
    loaded = modules_loaded_by_import("external_duration")
    for forbidden in ("urllib", "subprocess", "socket", "http", "gi", "requests"):
        assert forbidden not in loaded, forbidden


def test_superseded_work_still_counts_against_real_concurrency_budget():
    queue = []
    resolver = DurationResolver(lambda identity: None, deferred_start(queue),
                                max_inflight=2)
    assert resolver.request(VIDEO, 1)
    assert resolver.request(VIDEO, 2)
    assert not resolver.request(VIDEO, 3)
    assert not resolver.request("aaaaaaaaaaa", 1)
    assert len(queue) == 2
    queue.pop(0)()
    assert resolver.request(VIDEO, 3)
    assert len(queue) == 2
    queue.pop(0)()
    queue.pop(0)()


def test_worker_rejection_is_negative_cached_not_a_stuck_flight():
    clock = FakeClock()
    calls = []

    def reject(fn):
        calls.append(fn)
        return False

    resolver = DurationResolver(lambda identity: None, reject, clock=clock,
                                negative_ttl=10, max_inflight=1)
    assert not resolver.request(VIDEO, 1)
    assert not resolver.request(VIDEO, 1)
    assert len(calls) == 1
    assert not resolver.request("aaaaaaaaaaa", 1)
    assert len(calls) == 2
    clock.now = 11
    assert not resolver.request(VIDEO, 1)
    assert len(calls) == 3


def test_live_retry_backoff_is_quick_bounded_and_resets_for_new_generation():
    clock, calls = FakeClock(), []
    resolver = DurationResolver(lambda identity: calls.append(identity) or None,
                                sync_start, clock=clock, negative_ttl=2, negative_ttl_max=60)
    for delay in (2, 4, 8, 16, 32, 60, 60):
        assert resolver.request(VIDEO, 1)
        assert resolver.get(VIDEO, 1) is None
        clock.now += delay - 0.001
        assert not resolver.request(VIDEO, 1)
        clock.now += 0.002
        assert resolver.get(VIDEO, 1) is None  # expiry must retain the miss counter
    assert len(calls) == 7
    assert resolver.request(VIDEO, 2)
    clock.now += 1
    assert not resolver.request(VIDEO, 2)
    clock.now += 1
    assert resolver.request(VIDEO, 2)


def test_live_worker_rejection_recovers_quickly_without_stuck_flight():
    clock, attempts = FakeClock(), []
    def start(fn):
        attempts.append(True)
        if len(attempts) == 1:
            return False
        fn()
        return True
    resolver = DurationResolver(lambda identity: ExternalDuration(identity, 1, 120.0),
                                start, clock=clock, negative_ttl=2, negative_ttl_max=60)
    assert not resolver.request(VIDEO, 1)
    clock.now = 1.9
    assert not resolver.request(VIDEO, 1)
    clock.now = 2
    assert resolver.request(VIDEO, 1)
    assert resolver.get(VIDEO, 1).seconds == 120


def test_positive_result_policy_caps_lifetime_and_keeps_negative_backoff():
    clock, calls = FakeClock(), []

    def lookup(identity):
        calls.append(identity)
        return ExternalDuration(identity, 1, 120.0)

    caps = iter((10, 0, 1000))
    resolver = DurationResolver(lookup, sync_start, clock=clock, ttl=100,
                                negative_ttl=2, result_ttl=lambda result: next(caps))
    assert resolver.request(VIDEO, 1)
    clock.now = 9
    assert not resolver.request(VIDEO, 1)
    assert resolver.get(VIDEO, 1).seconds == 120
    clock.now = 10
    assert resolver.get(VIDEO, 1) is None
    assert resolver.request(VIDEO, 1)
    assert resolver.get(VIDEO, 1) is None
    assert not resolver.request(VIDEO, 1)
    clock.now = 12
    assert resolver.request(VIDEO, 1)
    assert resolver.get(VIDEO, 1).seconds == 120
    clock.now = 112
    assert resolver.get(VIDEO, 1) is None
    assert calls == [VIDEO] * 3
