"""external_duration cache trimming and runtime adapter edges (injected clock)."""
import pytest

import external_duration as ed
from external_duration import DurationResolver
from playback_state import ExternalDuration


def make(clock, **kw):
    queue = []
    r = DurationResolver(lambda ident: ExternalDuration(ident, 1, 60.0), queue.append,
                         clock=lambda: clock[0], **kw)
    return r, queue


def test_trim_drops_expired_finished_entries_first():
    clock = [0.0]
    r, queue = make(clock, max_entries=2, ttl=10, negative_ttl=10)
    for ident in ("aaaaaaaaaaa", "bbbbbbbbbbb"):
        assert r.request(ident, 1)
        queue.pop()()
    clock[0] = 11.0                       # both expired, none in flight
    assert r.request("ccccccccccc", 1)
    assert set(r._entries) == {"ccccccccccc"}


def test_trim_evicts_soonest_expiring_when_nothing_expired():
    clock = [0.0]
    r, queue = make(clock, max_entries=2, ttl=100, negative_ttl=100)
    r.request("aaaaaaaaaaa", 1)
    queue.pop()()
    clock[0] = 1.0
    r.request("bbbbbbbbbbb", 1)
    queue.pop()()
    clock[0] = 2.0
    assert r.request("ccccccccccc", 1)
    assert "aaaaaaaaaaa" not in r._entries and "bbbbbbbbbbb" in r._entries


def test_trim_gives_up_when_every_entry_is_in_flight():
    clock = [0.0]
    r, _ = make(clock, max_entries=1)
    for ident in ("a", "b", "c"):
        r._entries[ident] = ed._Entry(1, None, 100.0, True)
    r._trim_locked(0.0)                   # must terminate, keeping in-flight work
    assert len(r._entries) == 3


@pytest.mark.parametrize("identity,generation", [("", 1), (None, 1), ("v", "1"), ("v", True), ("v", 1.0)])
def test_get_and_request_reject_bad_arguments(identity, generation):
    r, queue = make([0.0])
    assert r.get(identity, generation) is None
    assert r.request(identity, generation) is False and not queue


def test_constructor_requires_callables():
    with pytest.raises(TypeError):
        DurationResolver("nope", print)
    with pytest.raises(TypeError):
        DurationResolver(print, None)


def test_runtime_starter_reports_admission():
    calls = []

    class Rt:
        def __init__(self, ok):
            self.ok = ok

        def scope(self):
            return "scope"

        def submit(self, work_class, scope, fn):
            calls.append((work_class, scope))
            fn("scope")
            return object() if self.ok else None

    ran = []
    assert ed.runtime_starter(Rt(True), "io")(lambda: ran.append(1)) is True
    assert ed.runtime_starter(Rt(False))(lambda: ran.append(2)) is False
    assert calls == [("io", "scope"), ("network", "scope")] and ran == [1, 2]
