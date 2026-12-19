"""Priority-lane wake budget, cross-thread progress and FIFO admission."""
import threading

import pytest

import mesh_udp


def drain_wake(loop):
    data = bytearray()
    while True:
        try:
            data.extend(loop._wake_r.recv(4096))
        except BlockingIOError:
            return bytes(data)


@pytest.mark.parametrize('lane,capacity', [
    ('urgent', mesh_udp.MAX_URGENT_PENDING),
    ('completion', mesh_udp.MAX_COMPLETION_PENDING),
])
def test_priority_burst_wakes_once_preserves_fifo_and_rearms(lane, capacity):
    loop = mesh_udp.MeshLoop()
    admit = getattr(loop, 'call_soon_' + lane)
    seen = []
    try:
        for index in range(capacity):
            assert admit(lambda index=index: seen.append(index))
        assert not admit(lambda: pytest.fail('overflow admitted'))
        assert drain_wake(loop) == b'x'
        # Actual scheduler consumes the callbacks; the final callback ends this turn.
        assert loop.call_soon_threadsafe(lambda: None)
        loop._running = True
        original = loop._selector.select
        turns = 0

        def bounded(timeout):
            nonlocal turns
            turns += 1
            assert turns <= capacity + 2, 'priority queue failed to drain'
            if len(seen) == capacity:
                loop._running = False
                return []
            return original(timeout)

        loop._selector.select = bounded
        loop._run()
        assert seen == list(range(capacity))
        drain_wake(loop)
        assert admit(lambda: None)
        assert drain_wake(loop) == b'x'
    finally:
        loop.stop()


@pytest.mark.parametrize('lane', ['urgent', 'completion'])
def test_idle_selector_is_woken_by_external_admission(lane, monkeypatch):
    loop = mesh_udp.MeshLoop()
    entered = threading.Event()
    done = threading.Event()
    original = loop._selector.select
    observed = []

    def select(timeout):
        entered.set()
        events = original(timeout)
        observed.append(bool(events))
        return events

    monkeypatch.setattr(loop._selector, 'select', select)

    def finish():
        done.set()
        loop._running = False

    thread = threading.Thread(target=loop._run, daemon=True)
    loop._thread = thread
    loop._running = True
    thread.start()
    try:
        assert entered.wait(2)
        assert getattr(loop, 'call_soon_' + lane)(finish)
        assert done.wait(2)
        thread.join(2)
        assert not thread.is_alive()
        assert observed == [True], 'admission must wake select, not rely on its timeout'
    finally:
        loop._running = False
        loop._wake()
        thread.join(2)
        loop.stop()


@pytest.mark.parametrize('lane', ['urgent', 'completion'])
def test_owner_thread_admission_does_not_write_wake_socket(lane):
    loop = mesh_udp.MeshLoop()
    seen = []
    try:
        loop._thread = threading.current_thread()
        loop._running = True
        assert getattr(loop, 'call_soon_' + lane)(lambda: seen.append(lane))
        assert drain_wake(loop) == b''
        assert loop.call_soon_threadsafe(lambda: None)
        original = loop._selector.select
        turns = 0

        def stop_after_work(timeout):
            nonlocal turns
            turns += 1
            assert turns <= 2, 'owner-thread callback did not execute'
            if seen:
                loop._running = False
                return []
            return original(timeout)

        loop._selector.select = stop_after_work
        loop._run()
        assert seen == [lane]
    finally:
        loop.stop()
