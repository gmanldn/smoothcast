"""Fast deterministic peer decoder transport contracts (#7954)."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from browser_range_source import BLOCK_BYTES
from growing_file import Cancelled, Stalled, Superseded
from mesh_playback_source import open_source

KEY = "qh:" + "a" * 32
TOTAL = 4 * 1024**3
URL = "http://192.168.1.20:666/"


class Reply:
    def __init__(self, start, end, *, generation="boot.file.1", status=206):
        self.status = status
        self.headers = {"Content-Range": f"bytes {start}-{end}/{TOTAL}",
                        "Content-Length": str(end - start + 1),
                        "X-SmoothCast-Generation": generation}
        self.body = b"x" * (end - start + 1)
        self.read_bytes = 0

    def getheader(self, key):
        return self.headers.get(key)

    def read(self, length):
        self.read_bytes += length
        return self.body[:length]


class Wire:
    def __init__(self):
        self.calls = []
        self.closed = []
        self.replies = []
        self.url = URL
        self.origins = ["origin"]
        self.change = lambda reply: None

    def peer_url(self, origin):
        return self.url if origin == "origin" else None

    def peers_with(self, key):
        assert key == KEY
        return self.origins

    def _open(self, url, key, header, head, *, timeout):
        assert url == URL and key == KEY and 0 < timeout <= 5
        start, end = map(int, header.removeprefix("bytes=").split("-"))
        self.calls.append((head, start, end))
        reply = Reply(start, end)
        self.change(reply)
        self.replies.append(reply)
        return SimpleNamespace(close=lambda: self.closed.append(True)), reply


def test_large_peer_source_reads_header_and_tail_without_complete_copy():
    wire = Wire()
    source = open_source(wire, KEY)
    assert source is not None and source.total == TOTAL
    assert wire.calls == [(True, 0, 0)]
    assert wire.replies[0].read_bytes == 0
    assert source.read(0, 12) == b"x" * 12
    assert source.read(8, 4) == b"x" * 4  # cached header block
    assert source.read(TOTAL - 12, 12) == b"x" * 12
    assert wire.calls == [(True, 0, 0), (False, 0, BLOCK_BYTES - 1),
                          (False, TOTAL - BLOCK_BYTES, TOTAL - 1)]
    assert sum(reply.read_bytes for reply in wire.replies) == 2 * BLOCK_BYTES
    assert len(wire.closed) == len(wire.calls)


@pytest.mark.parametrize("header,value", [
    ("X-SmoothCast-Generation", None),
    ("X-SmoothCast-Generation", "changed"),
    ("Content-Range", "bytes 0-1/2"),
    ("Content-Length", "1"),
    ("Content-Encoding", "gzip"),
    ("Transfer-Encoding", "chunked"),
])
def test_changed_generation_or_invalid_framing_retires_source(header, value):
    wire = Wire()
    source = open_source(wire, KEY)
    source.read(0, 1)
    wire.change = lambda reply: reply.headers.update({header: value})
    with pytest.raises(Superseded):
        source.read(BLOCK_BYTES, 1)
    assert wire.replies[-1].read_bytes == 0
    assert len(wire.closed) == len(wire.calls)
    with pytest.raises(Cancelled):
        source.read(0, 1)


def test_removed_peer_rejects_even_cached_reads():
    wire = Wire()
    source = open_source(wire, KEY)
    source.read(0, 1)
    wire.url = None
    with pytest.raises(Superseded):
        source.read(0, 1)
    assert len(wire.calls) == 2


def test_legacy_peer_without_generation_does_not_admit_direct_source():
    wire = Wire()
    wire.change = lambda reply: reply.headers.pop("X-SmoothCast-Generation")
    assert open_source(wire, KEY) is None
    assert len(wire.closed) == 1
    assert not wire.replies[0].read_bytes


def test_short_block_is_not_eof_or_a_successful_cached_read():
    wire = Wire()
    source = open_source(wire, KEY)
    wire.change = lambda reply: setattr(reply, "body", b"x")
    with pytest.raises(Stalled):
        source.read(0, 1)
    wire.change = lambda reply: None
    assert source.read(0, 1) == b"x"
    assert len(wire.calls) == 3 and len(wire.closed) == 3


def test_invalid_key_performs_no_network_io():
    wire = Wire()
    assert open_source(wire, "http://example.com") is None
    assert wire.calls == []


def test_transient_peer_overload_does_not_retire_the_source():
    wire = Wire()
    source = open_source(wire, KEY)
    wire.change = lambda reply: setattr(reply, "status", 503)
    with pytest.raises(Stalled):
        source.read(0, 1)
    wire.change = lambda reply: None
    assert source.read(0, 1) == b"x"
    assert len(wire.closed) == 3


class Swarm(Wire):
    """Two peers with their own generations; content is `byte` repeated."""

    def __init__(self):
        super().__init__()
        self.peers = {"a": "http://10.0.0.1:666/", "b": "http://10.0.0.2:666/"}
        self.gen = {"a": "boot.a.1", "b": "boot.b.9"}
        self.byte = {"a": b"x", "b": b"x"}
        self.total = {"a": TOTAL, "b": TOTAL}
        self.origins = ["a", "b"]
        self.busy = set()
        self.reads = []

    def peer_url(self, origin):
        return self.peers.get(origin)

    def _open(self, url, key, header, head, *, timeout):
        name = next(n for n, u in self.peers.items() if u == url)
        start, end = map(int, header.removeprefix("bytes=").split("-"))
        self.reads.append((name, head, start, end))
        reply = Reply(start, end, generation=self.gen[name])
        reply.headers["Content-Range"] = f"bytes {start}-{end}/{self.total[name]}"
        reply.body = self.byte[name] * (end - start + 1)
        if name in self.busy:
            reply.status = 503
        return SimpleNamespace(close=lambda: None), reply


def test_lost_peer_fails_over_to_a_peer_with_identical_bytes():
    swarm = Swarm()
    source = open_source(swarm, KEY)
    assert source.read(0, 1) == b"x"
    del swarm.peers["a"]
    assert source.read(BLOCK_BYTES, 1) == b"x"
    assert swarm.reads[-1][0] == "b" and swarm.reads[-1][2] == BLOCK_BYTES
    assert source.read(0, 1) == b"x"  # cache survives the swap


def test_replacement_with_different_bytes_is_refused():
    swarm = Swarm()
    swarm.byte["b"] = b"y"
    source = open_source(swarm, KEY)
    source.read(0, 1)
    del swarm.peers["a"]
    with pytest.raises(Superseded):
        source.read(BLOCK_BYTES, 1)
    with pytest.raises(Cancelled):
        source.read(0, 1)


def test_replacement_with_different_size_is_refused():
    swarm = Swarm()
    swarm.total["b"] = TOTAL - 1
    source = open_source(swarm, KEY)
    source.read(0, 1)
    del swarm.peers["a"]
    with pytest.raises(Superseded):
        source.read(BLOCK_BYTES, 1)


def test_all_peers_gone_ends_cleanly():
    swarm = Swarm()
    source = open_source(swarm, KEY)
    source.read(0, 1)
    swarm.peers.clear()
    with pytest.raises(Superseded):
        source.read(BLOCK_BYTES, 1)


def test_repeated_stalls_move_to_another_peer():
    swarm = Swarm()
    source = open_source(swarm, KEY)
    source.read(0, 1)
    swarm.busy.add("a")
    for _ in range(2):
        with pytest.raises(Stalled):
            source.read(BLOCK_BYTES, 1)
    # The third stall adopts a verified replacement and finishes the same read.
    assert source.read(BLOCK_BYTES, 1) == b"x"
    assert swarm.reads[-1][0] == "b"
    reads = list(swarm.reads)
    assert source.read(BLOCK_BYTES, 1) == b"x"
    assert swarm.reads == reads  # the successful block is already cached


def test_changed_generation_on_origin_fails_over_when_replacement_matches():
    swarm = Swarm()
    source = open_source(swarm, KEY)
    source.read(0, 1)
    swarm.gen["a"] = "boot.a.2"
    assert source.read(BLOCK_BYTES, 1) == b"x"
    assert swarm.reads[-1][0] == "b"


def test_cancel_during_failover_stays_cancelled():
    swarm = Swarm()
    source = open_source(swarm, KEY)
    source.read(0, 1)
    source.cancel()
    del swarm.peers["a"]
    with pytest.raises(Cancelled):
        source.read(0, 1)
    assert not [r for r in swarm.reads if r[0] == "b"]


def inflight_churn_source(monkeypatch):
    swarm = Swarm()
    source = open_source(swarm, KEY)
    assert source.read(0, 1) == b"x"
    original, first, second = swarm._open, swarm.peers["a"], swarm.peers["b"]

    def churn(url, key, header, head, **kwargs):
        conn, reply = original(url, key, header, head, **kwargs)
        if not head and header.startswith(f"bytes={BLOCK_BYTES}-"):
            if url == first:
                read = reply.read

                def remove_origin(length):
                    data = read(length)
                    del swarm.peers["a"]
                    return data

                reply.read = remove_origin
            elif url == second:
                # The original witness matches but the in-flight range does not.
                reply.body = b"z" * len(reply.body)
        return conn, reply

    monkeypatch.setattr(swarm, "_open", churn)
    return source


def test_inflight_block_must_match_replacement_before_delivery(monkeypatch):
    source = inflight_churn_source(monkeypatch)
    with pytest.raises(Superseded):
        source.read(BLOCK_BYTES, 1)
    with pytest.raises(Cancelled):
        source.read(0, 1)


def test_failover_refuses_endpoint_changed_during_witness(monkeypatch):
    swarm = Swarm()
    source = open_source(swarm, KEY)
    assert source.read(0, 1) == b"x"
    del swarm.peers["a"]
    original = swarm._open

    def churn(url, key, header, head, **kwargs):
        conn, reply = original(url, key, header, head, **kwargs)
        if not head:
            read = reply.read

            def replace_address(length):
                data = read(length)
                swarm.peers["b"] = "http://10.0.0.3:666/"
                return data

            reply.read = replace_address
        return conn, reply

    monkeypatch.setattr(swarm, "_open", churn)
    with pytest.raises(Superseded):
        source.read(BLOCK_BYTES, 1)
    with pytest.raises(Cancelled):
        source.read(0, 1)


def test_cancel_during_witness_never_adopts_replacement(monkeypatch):
    swarm = Swarm()
    source = open_source(swarm, KEY)
    assert source.read(0, 1) == b"x"
    del swarm.peers["a"]
    original = swarm._open

    def churn(url, key, header, head, **kwargs):
        conn, reply = original(url, key, header, head, **kwargs)
        if not head:
            read = reply.read

            def retire(length):
                data = read(length)
                source.cancel()
                return data

            reply.read = retire
        return conn, reply

    monkeypatch.setattr(swarm, "_open", churn)
    with pytest.raises(Cancelled):
        source.read(BLOCK_BYTES, 1)
    assert source._origin == "a"


def deadline_swarm(monkeypatch):
    """No sleep or network: consume the read budget at exact wire boundaries."""
    import mesh_playback_source

    now = [100.0]
    monkeypatch.setattr(mesh_playback_source.time, "monotonic", lambda: now[0])
    swarm = Swarm()
    source = open_source(swarm, KEY)
    assert source.read(0, 1) == b"x"
    del swarm.peers["a"]
    original = swarm._open
    calls = []

    def slow(url, key, header, head, *, timeout):
        calls.append((head, timeout))
        conn, reply = original(url, key, header, head, timeout=timeout)
        now[0] += 0.5 if head else timeout
        return conn, reply

    monkeypatch.setattr(swarm, "_open", slow)
    return swarm, source, calls, original


def test_failover_shares_read_budget_and_remains_retryable(monkeypatch):
    swarm, source, calls, original = deadline_swarm(monkeypatch)
    with pytest.raises(Stalled):
        source.read(BLOCK_BYTES, 1, wait=1.0)
    assert calls == [(True, 0.75), (False, 0.5)]
    # No replacement payload was requested after the witness exhausted the budget.
    monkeypatch.setattr(swarm, "_open", original)
    assert source.read(BLOCK_BYTES, 1) == b"x"


def test_expired_read_never_starts_peer_recovery(monkeypatch):
    _, source, calls, _ = deadline_swarm(monkeypatch)
    with pytest.raises(Stalled):
        source.read(BLOCK_BYTES, 1, wait=0)
    assert calls == []


def test_busy_transition_lock_uses_remaining_budget(monkeypatch):
    _, source, calls, _ = deadline_swarm(monkeypatch)
    attempts = []

    class Busy:
        def acquire(self, *, timeout):
            attempts.append(timeout)
            return False

        def release(self):
            pytest.fail("unacquired transition lock released")

    monkeypatch.setattr(source, "_transition_lock", Busy())
    with pytest.raises(Stalled):
        source.read(BLOCK_BYTES, 1, wait=2.0, stall=0.25)
    assert attempts == [0.25]
    assert calls == []


@pytest.mark.parametrize("fail", [False, True])
def test_retiring_mesh_source_revokes_relay_even_if_cache_cancel_fails(monkeypatch, fail):
    import growing_http

    source = open_source(Wire(), KEY)
    relay = "http://127.0.0.1:12345/fixture"
    revoked = []
    monkeypatch.setattr(growing_http, "publish", lambda item: relay)
    monkeypatch.setattr(growing_http, "unpublish", revoked.append)
    assert source.input_url() == relay
    cancel = source._source.cancel

    if fail:
        def fail_cancel():
            raise RuntimeError("fixture: cancellation failed")

        monkeypatch.setattr(source._source, "cancel", fail_cancel)
        with pytest.raises(RuntimeError, match="cancellation failed"):
            source.cancel()
        monkeypatch.setattr(source._source, "cancel", cancel)
    else:
        source.cancel()

    assert revoked == [relay]
    with pytest.raises(Cancelled):
        source.input_url()
    with pytest.raises(Cancelled):
        source.read(0, 1)
    source.close()
    assert revoked == [relay]


def test_stall_failover_refuses_mismatched_replacement():
    swarm = Swarm()
    source = open_source(swarm, KEY)
    assert source.read(0, 1) == b"x"
    swarm.busy.add("a")
    swarm.byte["b"] = b"y"
    for _ in range(3):
        with pytest.raises(Stalled):
            source.read(BLOCK_BYTES, 1)
    assert source._origin == "a"
    assert not any(name == "b" and not head and start == BLOCK_BYTES
                   for name, head, start, end in swarm.reads)


def test_stall_failover_does_not_extend_read_deadline(monkeypatch):
    import mesh_playback_source

    now = [100.0]
    monkeypatch.setattr(mesh_playback_source.time, "monotonic", lambda: now[0])
    swarm = Swarm()
    source = open_source(swarm, KEY)
    assert source.read(0, 1) == b"x"
    swarm.busy.add("a")
    for _ in range(2):
        with pytest.raises(Stalled):
            source.read(BLOCK_BYTES, 1)
    original = swarm._open

    def slow(url, key, header, head, *, timeout):
        conn, reply = original(url, key, header, head, timeout=timeout)
        if url == swarm.peers["b"] and not head:
            now[0] += timeout
        return conn, reply

    monkeypatch.setattr(swarm, "_open", slow)
    with pytest.raises(Stalled):
        source.read(BLOCK_BYTES, 1, wait=1.0)
    assert not any(name == "b" and not head and start == BLOCK_BYTES
                   for name, head, start, end in swarm.reads)
    monkeypatch.setattr(swarm, "_open", original)
    swarm.busy.clear()
    assert source.read(BLOCK_BYTES, 1) == b"x"


def test_failover_rejects_holder_withdrawn_during_witness(monkeypatch):
    swarm = Swarm()
    source = open_source(swarm, KEY)
    assert source.read(0, 1) == b"x"
    del swarm.peers["a"]
    original = swarm._open

    def withdraw(url, key, header, head, **kwargs):
        conn, reply = original(url, key, header, head, **kwargs)
        if url == swarm.peers["b"] and not head:
            read = reply.read

            def remove_holder(length):
                data = read(length)
                swarm.origins = ["a"]
                return data

            reply.read = remove_holder
        return conn, reply

    monkeypatch.setattr(swarm, "_open", withdraw)
    with pytest.raises(Superseded):
        source.read(BLOCK_BYTES, 1)
    assert source._origin == "a"
    assert swarm.peer_url("b") is not None
    assert not any(name == "b" and not head and start == BLOCK_BYTES
                   for name, head, start, end in swarm.reads)
    with pytest.raises(Cancelled):
        source.read(0, 1)


def test_failover_membership_recheck_respects_remaining_budget(monkeypatch):
    import mesh_playback_source

    now = [100.0]
    monkeypatch.setattr(mesh_playback_source.time, "monotonic", lambda: now[0])
    swarm = Swarm()
    source = open_source(swarm, KEY)
    assert source.read(0, 1) == b"x"
    del swarm.peers["a"]
    original = swarm.peers_with
    lookups = []

    def slow_membership(key):
        lookups.append(key)
        if len(lookups) == 2:
            now[0] += 2.0
        return original(key)

    monkeypatch.setattr(swarm, "peers_with", slow_membership)
    with pytest.raises(Stalled):
        source.read(BLOCK_BYTES, 1, wait=1.0)
    assert lookups == [KEY, KEY]
    assert source._origin == "a"
    monkeypatch.setattr(swarm, "peers_with", original)
    assert source.read(BLOCK_BYTES, 1) == b"x"


def test_a_lost_holder_is_reported_once_in_words_that_name_it():
    swarm = Swarm()
    swarm.origins = ["a"]
    source = open_source(swarm, KEY)
    said = []
    source.on_lost, source.holder_name = said.append, {"a": "Study PC"}.get
    assert source.read(0, 1) == b"x"
    swarm.busy.add("a")
    for expected in (0, 0, 1, 1):
        with pytest.raises(Stalled):
            source.read(BLOCK_BYTES, 1)
        assert len(said) == expected
    assert said == ["Study PC stopped answering, so playback ended. "
                    "Check that it is on and connected, then try again."]


def test_a_passing_stall_or_a_takeover_is_not_a_loss():
    swarm = Swarm()
    source = open_source(swarm, KEY)
    said = []
    source.on_lost = said.append
    for offset in (1, 2):                     # two stalls, then a block: never three in a row
        swarm.busy.add("a")
        for _ in range(2):
            with pytest.raises(Stalled):
                source.read(offset * BLOCK_BYTES, 1)
        swarm.busy.clear()
        assert source.read(offset * BLOCK_BYTES, 1) == b"x"
    swarm.busy.add("a")
    for _ in range(2):
        with pytest.raises(Stalled):
            source.read(3 * BLOCK_BYTES, 1)
    assert source.read(3 * BLOCK_BYTES, 1) == b"x" and source._origin == "b"
    assert said == []


def test_a_withdrawn_only_holder_is_reported_without_a_known_name():
    swarm = Swarm()
    swarm.origins = ["a"]
    source = open_source(swarm, KEY)
    said = []
    source.on_lost = said.append
    del swarm.peers["a"]
    with pytest.raises(Superseded):
        source.read(0, 1)
    assert len(said) == 1 and said[0].startswith("The other computer stopped answering")


def silent_swarm(monkeypatch, *origins):
    """Peer a accepts every request and never answers: each one costs its whole timeout."""
    import mesh_playback_source

    now = [100.0]
    monkeypatch.setattr(mesh_playback_source.time, "monotonic", lambda: now[0])
    swarm = Swarm()
    swarm.origins = list(origins)
    source = open_source(swarm, KEY)
    assert source.read(0, 1) == b"x"
    original = swarm._open

    def mute(url, key, header, head, *, timeout):
        if url == swarm.peers["a"]:
            now[0] += timeout
            raise TimeoutError("timed out")
        return original(url, key, header, head, timeout=timeout)

    monkeypatch.setattr(swarm, "_open", mute)
    return swarm, source, now, original


def test_a_silent_holder_is_replaced_within_the_read_that_met_the_silence(monkeypatch):
    _, source, now, _ = silent_swarm(monkeypatch, "a", "b")
    said = []
    source.on_lost = said.append
    assert source.read(BLOCK_BYTES, 1, wait=20.0) == b"x"
    assert source._origin == "b" and now[0] - 100.0 <= 6.0 and said == []


def test_a_silent_only_holder_gets_three_full_reads_before_it_is_lost(monkeypatch):
    _, source, now, _ = silent_swarm(monkeypatch, "a")
    said = []
    source.on_lost = said.append
    for waited in (5.0, 10.0, 15.0):
        assert said == []
        with pytest.raises(Stalled):
            source.read(BLOCK_BYTES, 1, wait=20.0)
        assert now[0] - 100.0 == waited
    assert len(said) == 1


def test_a_copy_that_appears_during_the_silence_is_used(monkeypatch):
    swarm, source, _, _ = silent_swarm(monkeypatch, "a")
    said = []
    source.on_lost = said.append
    with pytest.raises(Stalled):
        source.read(BLOCK_BYTES, 1, wait=20.0)
    swarm.origins.append("b")
    assert source.read(BLOCK_BYTES, 1, wait=20.0) == b"x"
    assert source._origin == "b" and said == []


def unlisted_after_silence(monkeypatch, event):
    """Peer a falls silent, then leaves the mesh list; `event(swarm)` runs 2 s into the wait."""
    swarm, source, now, original = silent_swarm(monkeypatch, "a")
    said, began = [], []
    source.on_lost = said.append
    with pytest.raises(Stalled):
        source.read(BLOCK_BYTES, 1, wait=20.0)
    address = swarm.peers.pop("a")
    swarm.peers["a"] = None

    def wait(seconds):
        began.append(seconds)
        now[0] += seconds
        if len(began) == 4:
            monkeypatch.setattr(swarm, "_open", original)
            event(swarm, source, address)

    monkeypatch.setattr(source._retired, "wait", wait)
    return swarm, source, now, said


def test_a_silent_holder_that_left_the_list_is_read_again_when_it_returns(monkeypatch):
    _, source, _, said = unlisted_after_silence(
        monkeypatch, lambda swarm, source, address: swarm.peers.update(a=address))
    assert source.read(BLOCK_BYTES, 1, wait=20.0) == b"x"
    assert source._origin == "a" and said == [] and source._silence == 0


def test_another_copy_is_used_while_a_silent_holder_is_off_the_list(monkeypatch):
    _, source, _, said = unlisted_after_silence(
        monkeypatch, lambda swarm, source, address: swarm.origins.append("b"))
    assert source.read(BLOCK_BYTES, 1, wait=20.0) == b"x"
    assert source._origin == "b" and said == []


def test_a_silent_holder_that_never_returns_to_the_list_is_lost_in_the_same_time(monkeypatch):
    _, source, now, said = unlisted_after_silence(monkeypatch, lambda *_: None)
    with pytest.raises(Superseded):
        source.read(BLOCK_BYTES, 1, wait=20.0)
    assert now[0] - 100.0 == 15.0 and len(said) == 1


def test_stopping_ends_the_wait_for_a_silent_holder(monkeypatch):
    _, source, now, said = unlisted_after_silence(
        monkeypatch, lambda swarm, source, address: source.cancel())
    with pytest.raises(Cancelled):
        source.read(BLOCK_BYTES, 1, wait=20.0)
    assert now[0] - 100.0 <= 7.5 and said == []


def test_one_silent_read_from_the_only_holder_is_not_a_loss(monkeypatch):
    swarm, source, _, original = silent_swarm(monkeypatch, "a")
    said = []
    source.on_lost = said.append
    mute = swarm._open
    for block in (1, 2, 3):               # silence never adds up across blocks that arrived
        monkeypatch.setattr(swarm, "_open", mute)
        with pytest.raises(Stalled):
            source.read(block * BLOCK_BYTES, 1, wait=20.0)
        monkeypatch.setattr(swarm, "_open", original)
        assert source.read(block * BLOCK_BYTES, 1, wait=20.0) == b"x"
    assert said == []


def drip(monkeypatch, swarm, now, seconds):
    """Peer a sends each body a sliver at a time, so no single wait ever times out."""
    from http.client import HTTPResponse

    original = swarm._open

    class Dripping(HTTPResponse):
        def __init__(self, reply, step):
            self.reply, self.step, self.status = reply, step, reply.status

        def getheader(self, name, default=None):
            return self.reply.getheader(name)

        def read1(self, n=-1):
            now[0] += seconds / 16
            sliver, self.reply.body = self.reply.body[:self.step], self.reply.body[self.step:]
            return sliver

        def read(self, amt=None):
            return b"".join(iter(self.read1, b""))

        def close(self):
            pass

    def slow(url, key, header, head, *, timeout):
        conn, reply = original(url, key, header, head, timeout=timeout)
        if url == swarm.peers["a"] and not head:
            reply = Dripping(reply, BLOCK_BYTES // 16)
        return conn, reply

    monkeypatch.setattr(swarm, "_open", slow)


def dripping_swarm(monkeypatch, origins, seconds):
    swarm, source, now, original = silent_swarm(monkeypatch, *origins)
    monkeypatch.setattr(swarm, "_open", original)
    drip(monkeypatch, swarm, now, seconds)
    said = []
    source.on_lost = said.append
    return source, now, said


def test_a_dripping_holder_cannot_hold_a_read_past_its_deadline(monkeypatch):
    source, now, said = dripping_swarm(monkeypatch, ["a"], 64.0)
    with pytest.raises(Stalled):
        source.read(BLOCK_BYTES, 1, wait=20.0)
    assert now[0] - 100.0 <= 24.0 and len(said) == 1


def test_a_dripping_holder_leaves_time_for_another_copy_in_the_same_read(monkeypatch):
    source, now, said = dripping_swarm(monkeypatch, ["a", "b"], 64.0)
    assert source.read(BLOCK_BYTES, 1, wait=20.0) == b"x"
    assert source._origin == "b" and now[0] - 100.0 <= 20.0 and said == []


def test_a_slow_only_holder_that_finishes_in_time_still_plays(monkeypatch):
    source, _, said = dripping_swarm(monkeypatch, ["a"], 16.0)
    assert source.read(BLOCK_BYTES, 1, wait=20.0) == b"x"
    assert source._origin == "a" and said == []
