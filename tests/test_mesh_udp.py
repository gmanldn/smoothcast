"""Real event loop and UDP sockets on loopback only (#396). Everything is closed."""
from __future__ import annotations

from pathlib import Path
import random
import socket
import sys
import threading
import time

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import mesh_beacon as mb
import mesh_udp
from mesh_ports import Datagram

LOOP = "127.0.0.1"


@pytest.fixture
def loop():
    value = mesh_udp.MeshLoop("smoothcast-mesh-test")
    value.start()
    yield value
    value.stop()
    assert not [t for t in threading.enumerate() if t.name == "smoothcast-mesh-test"]


def wait_for(predicate, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


def test_loop_runs_timers_in_order_cancels_and_accepts_cross_thread_calls(loop):
    seen = []
    loop.call_later(0.15, lambda: seen.append("c"))
    loop.call_later(0.05, lambda: seen.append("a"))
    loop.call_later(0.10, lambda: seen.append("x")).cancel()
    loop.call_soon_threadsafe(lambda: seen.append("now"))
    assert wait_for(lambda: len(seen) == 3)
    assert seen == ["now", "a", "c"]
    assert loop.monotonic() > 0 and loop.wall() > 1_600_000_000


def test_a_failing_callback_is_counted_and_does_not_stop_the_loop():
    errors = []
    loop = mesh_udp.MeshLoop("smoothcast-mesh-test2", on_error=errors.append)
    loop.start()
    try:
        done = []
        loop.call_later(0.0, lambda: 1 / 0)
        loop.call_later(0.05, lambda: done.append(1))
        assert wait_for(lambda: done) and loop.errors == 1
        assert isinstance(errors[0], ZeroDivisionError)
    finally:
        loop.stop()
        loop.stop()                                   # idempotent


def test_transport_refuses_public_bind_addresses(loop):
    with pytest.raises(ValueError):
        mesh_udp.UdpTransport(loop, "8.8.8.8", 0)


def test_unicast_round_trip_and_close_is_clean(loop):
    a = mesh_udp.UdpTransport(loop, LOOP, 0, multicast=False)
    b = mesh_udp.UdpTransport(loop, LOOP, 0, multicast=False)
    got = []
    b.set_datagram_handler(got.append)
    a.send_unicast(f"{LOOP}:{b.port}", b"hello")
    assert wait_for(lambda: got)
    assert got[0] == Datagram(LOOP, b"hello", False)
    a.send_unicast("8.8.8.8:9", b"never")             # public targets are refused
    a.send_unicast("not-an-address", b"x")
    assert a.send_errors >= 1
    b.close()
    b.close()
    a.send_unicast(f"{LOOP}:{b.port}", b"after-close")
    time.sleep(0.1)
    assert len(got) == 1
    a.close()
    a.send_multicast(b"x")                            # harmless after close


def test_stand_in_multicast_fans_out_to_configured_peers(loop):
    a = mesh_udp.UdpTransport(loop, LOOP, 0, multicast=False)
    peers = [mesh_udp.UdpTransport(loop, LOOP, 0, multicast=False) for _ in range(3)]
    inbox = []
    for peer in peers:
        peer.set_datagram_handler(inbox.append)
    a.stand_in_peers = [f"{LOOP}:{p.port}" for p in peers]
    a.send_multicast(b"hi")
    assert wait_for(lambda: len(inbox) == 3)
    for transport in (a, *peers):
        transport.close()


def test_request_reports_unsupported_until_sync_exists(loop):
    a = mesh_udp.UdpTransport(loop, LOOP, 0, multicast=False)
    result = []
    a.request("127.0.0.1", b"x", lambda r, e: result.append((r, e)))
    assert wait_for(lambda: result) and result == [(None, "unsupported")]
    a.close()


def test_real_multicast_when_the_host_supports_it(loop):
    try:
        a = mesh_udp.UdpTransport(loop, LOOP, 0, multicast=True, group="239.255.83.99")
        b = mesh_udp.UdpTransport(loop, LOOP, a.port, multicast=True, group="239.255.83.99")
    except OSError:
        pytest.skip("loopback multicast is not available here")
    got = []
    b.set_datagram_handler(got.append)
    a.send_multicast(b"mc")
    arrived = wait_for(lambda: got, 2.0)
    a.close()
    b.close()
    if not arrived:
        pytest.skip("multicast packets are not routed on loopback here")
    assert got[0].multicast is True


def make_node(loop, name):
    transport = mesh_udp.UdpTransport(loop, LOOP, 0, multicast=False)
    local = mb.LocalState(name * 32, ("%s" % name) * 32, 1_700_000_000, 8801, rev=1)
    events = []
    beacon = mb.Beacon(clock=loop, transport=transport, rng=random.Random(ord(name)),
                       local=local, on_event=events.append)
    return transport, beacon, events


def test_two_beacons_find_each_other_and_say_goodbye_over_real_udp(loop):
    ta, ba, ea = make_node(loop, "a")
    tb, bb, eb = make_node(loop, "b")
    ta.stand_in_peers = [f"{LOOP}:{tb.port}"]
    tb.stand_in_peers = [f"{LOOP}:{ta.port}"]
    loop.call_soon_threadsafe(ba.start)
    loop.call_soon_threadsafe(bb.start)
    assert wait_for(lambda: any(isinstance(e, mb.PeerSeen) for e in ea)
                    and any(isinstance(e, mb.PeerSeen) for e in eb), 3.0)
    assert ea[0].node_id == "b" * 32 and ea[0].why == "new"
    bb_state = ba.peer("b" * 32)
    assert bb_state is not None and bb_state.address == LOOP
    # A revision bump is announced promptly.
    loop.call_soon_threadsafe(lambda: bb.update_local(rev=9))
    assert wait_for(lambda: any(isinstance(e, mb.RevAhead) and e.rev == 9 for e in ea), 3.0)
    # Clean shutdown: goodbye arrives and the peer is reported gone.
    loop.call_soon_threadsafe(bb.close)
    assert wait_for(lambda: any(isinstance(e, mb.PeerGone) for e in ea), 3.0)
    loop.call_soon_threadsafe(ba.close)
    assert wait_for(lambda: ta.closed and tb.closed)
    assert loop.errors == 0


def test_raw_garbage_from_a_socket_never_breaks_a_beacon(loop):
    ta, ba, ea = make_node(loop, "a")
    ready = threading.Event()

    def start():
        ba.start()
        ready.set()

    loop.call_soon_threadsafe(start)
    assert ready.wait(2)
    raw = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        for blob in (b"", b"\xff" * 2000, b"{}", b"[" * 500):
            raw.sendto(blob, (LOOP, ta.port))
        assert wait_for(lambda: ba.stats.malformed >= 3)
    finally:
        raw.close()
        loop.call_soon_threadsafe(ba.close)
        wait_for(lambda: ta.closed)
    assert ea == [] and loop.errors == 0


def test_stopped_generation_rejects_late_callbacks_and_cannot_restart(loop):
    timer = loop.call_later(60, lambda: None)
    loop.stop()
    late = loop.call_later(0, lambda: pytest.fail("stale callback ran"))
    assert timer.cancelled and late.cancelled
    assert not loop._heap
    with pytest.raises(RuntimeError, match="new generation"):
        loop.start()
    loop.stop()


def test_stop_fences_pending_callbacks_even_if_one_is_in_flight():
    loop = mesh_udp.MeshLoop("smoothcast-mesh-stop-test")
    entered, release = threading.Event(), threading.Event()
    seen = []

    def blocked():
        entered.set()
        release.wait(2)

    loop.call_later(0, blocked)
    loop.call_later(0, lambda: seen.append("stale"))
    loop.start()
    try:
        assert entered.wait(1)
        loop.stop(timeout=0.01)
        late = loop.call_later(0, lambda: seen.append("late"))
        release.set()
        loop._thread.join(2)
        assert not loop._thread.is_alive()
        assert late.cancelled and seen == []
    finally:
        release.set()
        loop.stop()


def test_loop_health_detects_blocked_callback_and_recovers(loop):
    entered, release, recovered = threading.Event(), threading.Event(), threading.Event()

    def blocked():
        entered.set()
        release.wait(5)

    loop.call_soon_threadsafe(blocked)
    try:
        assert entered.wait(2)
        assert loop._thread.is_alive()
        assert wait_for(lambda: not loop.healthy(max_stall_s=0.02), 2)
        loop.call_soon_threadsafe(recovered.set)
    finally:
        release.set()
    assert recovered.wait(2)
    assert loop.healthy()


def test_due_timer_burst_yields_to_socket_readers():
    loop = mesh_udp.MeshLoop("smoothcast-mesh-fairness-test")
    reader, writer = socket.socketpair()
    observed, processed = [], []
    done = threading.Event()

    def first():
        writer.sendall(b"x")
        processed.append(0)

    def read():
        reader.recv(1)
        observed.append(len(processed))

    try:
        loop.add_reader(reader, read)
        loop.call_soon_threadsafe(first)
        for i in range(1, mesh_udp.MAX_TIMERS_PER_TURN * 3):
            loop.call_soon_threadsafe(lambda i=i: processed.append(i))
        loop.call_soon_threadsafe(done.set)
        loop.start()
        assert done.wait(5)
        assert observed and 0 < observed[0] <= mesh_udp.MAX_TIMERS_PER_TURN
        assert processed == list(range(mesh_udp.MAX_TIMERS_PER_TURN * 3))
    finally:
        loop.stop()
        reader.close()
        writer.close()


def test_broken_selector_exits_once_and_rejects_new_work(monkeypatch):
    errors = []
    loop = mesh_udp.MeshLoop("smoothcast-mesh-selector-test", on_error=errors.append)

    def broken(_timeout):
        raise OSError("selector failed")

    monkeypatch.setattr(loop._selector, "select", broken)
    try:
        loop.start()
        assert wait_for(lambda: not loop._thread.is_alive())
        assert not loop.healthy()
        assert loop.errors == 1
        assert len(errors) == 1
        assert loop.call_later(0, lambda: pytest.fail("dead loop accepted work")).cancelled
    finally:
        loop.stop()


def test_urgent_callbacks_precede_normal_timers_with_bounded_burst():
    loop = mesh_udp.MeshLoop("smoothcast-urgent-fairness-test")
    seen = []
    finished = threading.Event()
    try:
        loop.call_soon_threadsafe(lambda: seen.append("normal"))
        for i in range(mesh_udp.MAX_URGENT_PENDING):
            assert loop.call_soon_urgent(lambda i=i: seen.append(i))
        assert not loop.call_soon_urgent(lambda: pytest.fail("overload admitted"))
        loop.call_later(0.01, finished.set)
        loop.start()
        assert finished.wait(2)
        assert wait_for(lambda: len(seen) == mesh_udp.MAX_URGENT_PENDING + 1)
        burst = mesh_udp.MAX_URGENT_PER_TURN
        assert seen[:burst] == list(range(burst))
        assert seen[burst] == "normal"
        assert seen[burst + 1:] == list(range(burst, mesh_udp.MAX_URGENT_PENDING))
    finally:
        loop.stop()


def test_stopped_loop_discards_urgent_work_and_refuses_new_admission():
    loop = mesh_udp.MeshLoop("smoothcast-urgent-stop-test")
    assert loop.call_soon_urgent(lambda: pytest.fail("retired urgent callback ran"))
    loop.stop()
    assert not loop._urgent
    assert not loop.call_soon_urgent(lambda: pytest.fail("late urgent callback ran"))


def test_timing_diagnostics_bounded_buckets_and_detached_snapshot(monkeypatch):
    from types import SimpleNamespace

    loop = mesh_udp.MeshLoop("smoothcast-mesh-timing-test")
    try:
        # Monotonic instants are injected without sleeping or changing the
        # process-wide time module.
        ticks = iter([1.0, 1.02, 2.0, 2.30, 3.0, 3.005])
        monkeypatch.setattr(mesh_udp, "time", SimpleNamespace(monotonic=lambda: next(ticks)))
        loop._guard(lambda: None, lane="urgent", due=0.875)
        loop._guard(lambda: None, lane="normal", due=2.0)
        loop._guard(lambda: None, lane="reader")
        diag = loop.timing_diagnostics()
        assert diag["bucket_upper_ms"] == [10, 50, 100, 250]
        hist = diag["histograms"]
        assert hist["urgent_wait"]["counts"] == [0, 0, 0, 1, 0]
        assert hist["urgent_run"]["counts"] == [0, 1, 0, 0, 0]
        assert hist["normal_lateness"]["counts"] == [1, 0, 0, 0, 0]
        assert hist["normal_run"]["counts"] == [0, 0, 0, 0, 1]
        assert hist["reader_run"]["counts"] == [1, 0, 0, 0, 0]
        assert hist["urgent_wait"]["max_ms"] == 125
        hist["urgent_wait"]["counts"][3] = 999
        assert loop.timing_diagnostics()["histograms"]["urgent_wait"]["counts"][3] == 1
    finally:
        loop.stop()


def test_urgent_loop_records_real_callbacks_and_pending_depth():
    loop = mesh_udp.MeshLoop("smoothcast-mesh-urgent-timing")
    done = threading.Event()
    try:
        assert loop.call_soon_urgent(done.set)
        assert loop.timing_diagnostics()["pending"]["urgent"] == 1
        loop.start()
        assert done.wait(2)
        assert wait_for(lambda: sum(loop.timing_diagnostics()["histograms"]["urgent_run"]["counts"]) == 1)
        diag = loop.timing_diagnostics()
        assert diag["pending"]["urgent"] == 0
        assert sum(diag["histograms"]["urgent_wait"]["counts"]) == 1
    finally:
        loop.stop()


def test_new_urgent_admission_interrupts_due_timer_batch():
    loop = mesh_udp.MeshLoop("smoothcast-mesh-urgent-interleave")
    seen = []
    done = threading.Event()

    def first():
        seen.append("first")
        assert loop.call_soon_urgent(lambda: seen.append("urgent"))

    try:
        loop.call_soon_threadsafe(first)
        for i in range(20):
            loop.call_soon_threadsafe(lambda i=i: seen.append(i))
        loop.call_soon_threadsafe(done.set)
        loop.start()
        assert done.wait(3)
        assert seen == ["first", "urgent", *range(20)]
    finally:
        loop.stop()


def test_udp_receive_burst_yields_after_time_budget(monkeypatch):
    from types import SimpleNamespace

    loop = mesh_udp.MeshLoop("smoothcast-udp-budget")
    transport = mesh_udp.UdpTransport(loop, "127.0.0.1", 0, multicast=False)
    seen = []
    now = [1.0]

    class Incoming:
        def recvfrom(self, _size):
            return b"x", ("127.0.0.1", 1234)

    def receive(packet):
        seen.append(packet)
        now[0] += mesh_udp.ROUTINE_SLICE_S

    try:
        transport.set_datagram_handler(receive)
        monkeypatch.setattr(mesh_udp, "time", SimpleNamespace(monotonic=lambda: now[0]))
        transport._read(Incoming(), False)
        assert len(seen) == 1
        assert transport.recv_bytes == 1
        transport._read(Incoming(), False)
        assert len(seen) == 2
    finally:
        transport.close()
        loop.stop()


def test_slow_callback_attribution_is_bounded_and_redacted(monkeypatch):
    from types import SimpleNamespace

    loop = mesh_udp.MeshLoop("smoothcast-slow-attribution")
    def callback():
        pass
    callback.__module__ = "mesh_sync"
    def unknown():
        return None
    unknown.__module__ = "private.module.never.export"
    ticks = iter([1.0, 1.125, 2.0, 2.25, 3.0, 3.001])
    cpu = iter([0, 20_000_000, 30_000_000, 40_000_000, 50_000_000])
    try:
        monkeypatch.setattr(mesh_udp, "time", SimpleNamespace(monotonic=lambda: next(ticks)))
        monkeypatch.setattr(mesh_udp, "thread_time_ns", lambda: next(cpu))
        loop._guard(callback)
        loop._guard(unknown)
        loop._guard(callback)
        slow = loop.timing_diagnostics()["slow_callbacks"]
        assert slow == {
            "replication": {"count": 1, "wall_ms": 125, "cpu_ms": 20, "max_ms": 125},
            "other": {"count": 1, "wall_ms": 250, "cpu_ms": 10, "max_ms": 250},
        }
        assert mesh_udp.valid_slow_callbacks(slow)
        slow["replication"]["count"] = 99
        assert loop.timing_diagnostics()["slow_callbacks"]["replication"]["count"] == 1
        assert not mesh_udp.valid_slow_callbacks({"private.module": slow["other"]})
    finally:
        loop.stop()


def test_hostname_target_is_refused_without_dns_on_the_loop_thread(loop, monkeypatch):
    """#1230: sendto() on a name would resolve DNS on the control-plane thread."""
    def boom(*a, **k):
        raise AssertionError("name resolution reached the loop thread")
    monkeypatch.setattr(socket, "getaddrinfo", boom)
    monkeypatch.setattr(socket, "gethostbyname", boom)
    a = mesh_udp.UdpTransport(loop, LOOP, 0, multicast=False)
    a.stand_in_peers = ["slow-dns.invalid:9", "also.invalid"]
    a.send_multicast(b"x")
    assert a.send_errors == 2
    a.close()


def test_malformed_stand_in_entry_does_not_stop_the_fan_out(loop):
    a = mesh_udp.UdpTransport(loop, LOOP, 0, multicast=False)
    b = mesh_udp.UdpTransport(loop, LOOP, 0, multicast=False)
    inbox = []
    b.set_datagram_handler(inbox.append)
    a.stand_in_peers = [f"{LOOP}:notaport", f"{LOOP}:0", f"{LOOP}:70000", f"{LOOP}:{b.port}"]
    a.send_multicast(b"hi")
    assert wait_for(lambda: len(inbox) == 1)
    assert a.send_errors == 3
    a.close()
    b.close()


def test_one_flooding_peer_cannot_take_a_whole_read_turn():
    loop = mesh_udp.MeshLoop("smoothcast-udp-fair")
    transport = mesh_udp.UdpTransport(loop, "127.0.0.1", 0, multicast=False)
    queue = [(b"f", ("127.0.0.1", 1))] * 40 + [(b"g", ("127.0.0.2", 1))] * 3

    class Incoming:
        def recvfrom(self, _size):
            if not queue:
                raise BlockingIOError
            return queue.pop(0)

    seen = []
    try:
        transport.set_datagram_handler(lambda packet: seen.append(packet.src))
        transport._read(Incoming(), False)
        assert seen.count("127.0.0.1") == mesh_udp.MAX_READ_PER_PEER
        assert seen.count("127.0.0.2") == 3
        assert transport.fair_drops == 40 - mesh_udp.MAX_READ_PER_PEER
    finally:
        transport.close()
        loop.stop()


def test_raising_datagram_handler_does_not_forfeit_the_rest_of_the_read_turn():
    errors = []
    loop = mesh_udp.MeshLoop("smoothcast-udp-poison", on_error=errors.append)
    transport = mesh_udp.UdpTransport(loop, "127.0.0.1", 0, multicast=False)
    queue = [(b"bad", ("127.0.0.1", 1)), (b"ok1", ("127.0.0.2", 1)), (b"ok2", ("127.0.0.3", 1))]

    class Incoming:
        def recvfrom(self, _size):
            if not queue:
                raise BlockingIOError
            return queue.pop(0)

    seen = []

    def handler(packet):
        if packet.payload == b"bad":
            raise ValueError("hostile")
        seen.append(packet.payload)

    try:
        transport.set_datagram_handler(handler)
        transport._read(Incoming(), False)
        assert seen == [b"ok1", b"ok2"]
        assert loop.errors == 1 and len(errors) == 1
    finally:
        transport.close()
        loop.stop()


def test_transport_on_a_stopped_loop_refuses_without_leaking_its_sockets(monkeypatch):
    loop = mesh_udp.MeshLoop("smoothcast-udp-stopped")
    loop.start()
    loop.stop()
    made = []
    real = socket.socket

    class Tracked(real):
        pass

    def factory(*args, **kwargs):
        sock = Tracked(*args, **kwargs)
        made.append(sock)
        return sock

    monkeypatch.setattr(mesh_udp.socket, "socket", factory)
    with pytest.raises((OSError, ValueError, KeyError)):
        mesh_udp.UdpTransport(loop, "127.0.0.1", 0, multicast=False)
    assert made and all(sock.fileno() == -1 for sock in made)


def test_retired_loop_refuses_registration_even_if_selector_accepts_it(monkeypatch):
    loop = mesh_udp.MeshLoop("smoothcast-retired-reader")
    loop.stop()
    calls = []
    monkeypatch.setattr(loop._selector, "register", lambda *args: calls.append(args))
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as reader:
        with pytest.raises(ValueError, match="Mesh loop is closed"):
            loop.add_reader(reader, lambda: None)
    assert calls == []


def test_call_later_compacts_cancelled_timers_then_refuses_past_cap(monkeypatch):
    from types import SimpleNamespace

    monkeypatch.setattr(mesh_udp, "MAX_PENDING_TIMERS", 4)
    monkeypatch.setattr(mesh_udp, "time", SimpleNamespace(monotonic=lambda: 100.0))
    loop = mesh_udp.MeshLoop("smoothcast-timer-cap")
    try:
        timers = [loop.call_later(1.0 + i, lambda: None) for i in range(4)]
        assert len(loop._heap) == 4
        # Full of live timers: refused, counted, returned already cancelled.
        refused = loop.call_later(0.0, lambda: None)
        assert refused.cancelled and loop.timers_refused == 1 and len(loop._heap) == 4
        # Cancelled entries are compacted to make room.
        timers[0].cancel()
        timers[2].cancel()
        kept = loop.call_later(0.5, lambda: None)
        assert not kept.cancelled and loop.timers_compacted == 2
        assert len(loop._heap) == 3 and loop.timers_refused == 1
        assert loop.timing_diagnostics()["timer_admission"] == {
            "refused": 1, "compacted": 2}
        # Heap order survives compaction: earliest deadline is first.
        assert loop._heap[0][2] is kept
    finally:
        loop.stop()


def test_immediate_admission_reports_full_and_closed_timer_heap(monkeypatch):
    monkeypatch.setattr(mesh_udp, "MAX_PENDING_TIMERS", 1)
    loop = mesh_udp.MeshLoop("smoothcast-admission-refusal")
    try:
        assert loop.call_soon_threadsafe(lambda: None) is True
        assert loop.call_soon_threadsafe(lambda: pytest.fail("refused work ran")) is False
        assert loop.timers_refused == 1
        assert loop.call_soon_urgent(lambda: None) is True
    finally:
        loop.stop()
    assert loop.call_soon_threadsafe(lambda: pytest.fail("closed loop ran")) is False


def test_reserved_completion_lane_survives_full_timers_and_yields(monkeypatch):
    monkeypatch.setattr(mesh_udp, "MAX_PENDING_TIMERS", 1)
    loop = mesh_udp.MeshLoop("smoothcast-completion-overflow")
    seen = []
    finished = threading.Event()

    def completion(i):
        seen.append(i)
        if i == mesh_udp.MAX_COMPLETION_PENDING - 1:
            finished.set()

    try:
        assert loop.call_soon_threadsafe(lambda: seen.append("timer"))
        for i in range(mesh_udp.MAX_COMPLETION_PENDING):
            assert loop.call_soon_completion(lambda i=i: completion(i))
        assert not loop.call_soon_completion(lambda: pytest.fail("overflow admitted"))
        assert loop.call_soon_urgent(lambda: seen.append("urgent"))
        loop.start()
        assert finished.wait(3)
        assert seen[0] == "urgent"
        assert seen.index("timer") <= mesh_udp.MAX_COMPLETIONS_PER_TURN + 1
        assert [v for v in seen if isinstance(v, int)] == list(range(mesh_udp.MAX_COMPLETION_PENDING))
    finally:
        loop.stop()
    assert not loop.call_soon_completion(lambda: pytest.fail("closed loop ran"))


def test_routine_timer_wakes_only_for_earlier_deadlines(monkeypatch):
    from types import SimpleNamespace

    loop = mesh_udp.MeshLoop("smoothcast-mesh-wake-budget")
    wakes = []
    try:
        monkeypatch.setattr(mesh_udp, "time", SimpleNamespace(monotonic=lambda: 100.0))
        monkeypatch.setattr(loop, "_wake", lambda: wakes.append(1))
        loop.call_later(10, lambda: None)
        loop.call_later(20, lambda: None)
        loop.call_later(10, lambda: None)
        loop.call_later(1, lambda: None)
        assert len(wakes) == 2
        # Urgent/completion admission remains independently wakeable.
        assert loop.call_soon_urgent(lambda: None)
        assert loop.call_soon_completion(lambda: None)
        assert len(wakes) == 4
    finally:
        loop.stop()


def test_timer_scheduled_by_running_loop_needs_no_socket_wake(loop, monkeypatch):
    done = threading.Event()
    wakes = []
    original = loop._wake

    def wake():
        wakes.append(threading.current_thread())
        original()

    monkeypatch.setattr(loop, "_wake", wake)
    assert loop.call_soon_urgent(lambda: loop.call_later(0, done.set))
    assert done.wait(2)
    assert wakes and all(thread is not loop._thread for thread in wakes)


def test_publication_reservation_survives_full_timer_heap(monkeypatch):
    """Real scheduler + real publisher: no further input needed after refusal."""
    from dataclasses import replace
    import mesh_state
    import mesh_model

    monkeypatch.setattr(mesh_udp, "MAX_PENDING_TIMERS", 2)
    loop = mesh_udp.MeshLoop("smoothcast-publication-reserved")
    own = mesh_model.NodeRecord(node_id="1" * 32, boot_id="2" * 32,
                                name="local", rev=1)
    state = mesh_state.MeshState(own, clock=loop)
    pub = mesh_state.ViewPublisher(
        clock=loop, state=state, is_alive=lambda _: True,
        schedule_publication=loop.call_later_publication)
    ready = threading.Event()
    sub = pub.subscribe(on_ready=ready.set)
    sub.poll()
    ready.clear()
    try:
        assert not loop.call_later(60, lambda: None).cancelled
        assert not loop.call_later(60, lambda: None).cancelled
        assert loop.call_later(0, lambda: None).cancelled
        for rev in range(2, 102):
            state.set_own(replace(own, rev=rev, name=f"Node {rev}"))
            pub.changed()
        assert len(loop._heap) == 3
        assert loop.call_later_publication(0, lambda: None).cancelled
        assert loop.call_later(0, lambda: None).cancelled
        loop.start()
        assert ready.wait(3)
        items = sub.poll()
        assert len(items) == 1 and isinstance(items[0], mesh_state.Delta)
        assert pub.view.node(own.node_id).rev == 101
        assert pub.publications == 1
        # Reservation becomes available again after the previous publication.
        ready.clear()
        def change_again():
            state.set_own(replace(own, rev=102, name="Next"))
            pub.changed()

        assert loop.call_soon_urgent(change_again)
        assert ready.wait(3)
        assert pub.view.node(own.node_id).rev == 102
    finally:
        loop.stop()
        pub.close()
    assert loop.call_later_publication(0, lambda: None).cancelled


def test_cancelled_publication_reservation_is_reusable_and_bounded(monkeypatch):
    monkeypatch.setattr(mesh_udp, "MAX_PENDING_TIMERS", 1)
    loop = mesh_udp.MeshLoop("smoothcast-publication-cancel")
    try:
        assert not loop.call_later(60, lambda: None).cancelled
        for _ in range(100):
            timer = loop.call_later_publication(60, lambda: None)
            assert not timer.cancelled
            assert len(loop._heap) <= 2
            timer.cancel()
        assert not loop.call_later_publication(60, lambda: None).cancelled
        assert len(loop._heap) == 2
        assert loop.call_later_publication(60, lambda: None).cancelled
    finally:
        loop.stop()


def test_replication_reservations_preserve_ordinary_cap_and_order(monkeypatch):
    monkeypatch.setattr(mesh_udp, "MAX_PENDING_TIMERS", 1)
    loop = mesh_udp.MeshLoop("smoothcast-replication-reserve")
    seen = []
    finished = threading.Event()
    try:
        assert not loop.call_later(0, lambda: seen.append("ordinary")).cancelled
        for schedule, name in (
                (loop.call_later_publication, "publication"),
                (loop.call_later_replication_push, "push"),
                (loop.call_later_replication_repair, "repair")):
            for _ in range(20):
                cancelled = schedule(30, lambda: pytest.fail("cancelled timer ran"))
                assert not cancelled.cancelled
                cancelled.cancel()
            assert not schedule(0, lambda name=name: (
                seen.append(name), finished.set() if name == "repair" else None)).cancelled
            assert schedule(0, lambda: pytest.fail("duplicate timer ran")).cancelled
        assert len(loop._heap) <= 4
        assert loop.call_later(0, lambda: pytest.fail("ordinary overflow")).cancelled
        loop.start()
        assert finished.wait(3)
        assert seen == ["ordinary", "publication", "push", "repair"]
    finally:
        loop.stop()
    assert loop.call_later_replication_push(0, lambda: None).cancelled
    assert loop.call_later_replication_repair(0, lambda: None).cancelled
