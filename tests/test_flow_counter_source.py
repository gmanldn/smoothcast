"""Opt-in aggregate collection; no real network or capture in tests."""
import threading

import pytest

from flow_counters import AggregateCounterRegistry
from flow_counter_source import CounterPoller, LinuxInterfaceCounter


@pytest.fixture
def world():
    now = [1.0]
    registry = AggregateCounterRegistry(lambda: now[0])
    grant = registry.enrol("source", device_consent=True, network_consent=True)
    return now, registry, grant


def test_poller_measures_and_bounds_reads(world):
    now, registry, grant = world
    counts = iter([100, 1_000_100, 1_000_100])
    poller = CounterPoller(registry, "source", grant, lambda: next(counts), lambda: now[0])
    assert poller.poll() == "sampled"
    assert registry.snapshot("source") is None
    for _ in range(100):
        assert poller.poll() == "not_due"
    now[0] += 1
    assert poller.poll() == "sampled"
    assert registry.snapshot("source") == {"bits_per_s": 8_000_000,
                                           "provenance": "aggregate_counter",
                                           "playback_confirmed": False}
    now[0] += 1
    assert poller.poll() == "sampled"
    assert registry.snapshot("source")["bits_per_s"] == 0


@pytest.mark.parametrize("failure", [None, True, -1, "100", 1 << 64, OSError("unavailable")])
def test_unavailable_clears_rate_and_rebaselines(world, failure):
    now, registry, grant = world
    values = iter([100, 200, failure, 900, 1000])

    def read():
        value = next(values)
        if isinstance(value, OSError):
            raise value
        return value

    poller = CounterPoller(registry, "source", grant, read, lambda: now[0])
    for _ in range(2):
        assert poller.poll() == "sampled"
        now[0] += 1
    assert registry.snapshot("source")["bits_per_s"] == 800
    assert poller.poll() == "unavailable"
    assert registry.snapshot("source") is None
    # A failed read backs off for two seconds; the next value starts a new epoch.
    now[0] += 1
    assert poller.poll() == "not_due"
    now[0] += 1
    assert poller.poll() == "sampled"
    assert registry.snapshot("source") is None
    now[0] += 1
    assert poller.poll() == "sampled"
    assert registry.snapshot("source")["bits_per_s"] == 800


def test_revoked_expired_or_wrong_capability_never_reads(world):
    now, registry, grant = world
    calls = []
    def reader():
        calls.append(1)
        return 100

    wrong = CounterPoller(registry, "source", object(), reader, lambda: now[0])
    assert wrong.poll() == "refused"
    poller = CounterPoller(registry, "source", grant, reader, lambda: now[0])
    now[0] += 300
    assert poller.poll() == "refused"
    grant = registry.enrol("source", device_consent=True, network_consent=True)
    poller = CounterPoller(registry, "source", grant, reader, lambda: now[0])
    registry.revoke("source")
    assert poller.poll() == "refused"
    assert calls == []


def test_inflight_read_cannot_publish_after_rotation_and_second_poll_does_not_queue(world):
    now, registry, grant = world
    entered, release = threading.Event(), threading.Event()
    results = []

    def read():
        entered.set()
        assert release.wait(3)
        return 9000

    poller = CounterPoller(registry, "source", grant, read, lambda: now[0])
    worker = threading.Thread(target=lambda: results.append(poller.poll()))
    worker.start()
    try:
        assert entered.wait(2)
        assert poller.poll() == "busy"
        new = registry.enrol("source", device_consent=True, network_consent=True)
        assert registry.sample("source", new, 50)
        now[0] += 1
        assert registry.sample("source", new, 150)
        release.set()
        worker.join(3)
        assert results == ["refused"]
        assert registry.snapshot("source")["bits_per_s"] == 800
    finally:
        release.set()
        worker.join(3)


def test_linux_counter_reads_only_selected_interface_and_rejects_identity_change(tmp_path, monkeypatch):
    import flow_counter_source as source

    monkeypatch.setattr(source.sys, "platform", "linux")
    monkeypatch.setattr(source, "_SYS_NET", tmp_path)
    index = [7]
    monkeypatch.setattr(source.socket, "if_nametoindex", lambda name: index[0])
    stats = tmp_path / "lan0" / "statistics"
    stats.mkdir(parents=True)
    rx = stats / "rx_bytes"
    rx.write_bytes(b"123456\n")
    (stats / "tx_bytes").write_bytes(b"999999\n")
    reader = LinuxInterfaceCounter("lan0")
    assert reader.read() == 123456
    rx.write_bytes(b"222222\n")
    assert reader.read() == 222222
    index[0] = 8
    assert reader.read() is None
    index[0] = 7
    assert reader.read() is None


@pytest.mark.parametrize("raw", [b"", b"-1\n", b"not bytes", b"0" * 33, b"18446744073709551616\n"])
def test_linux_counter_rejects_invalid_values(tmp_path, monkeypatch, raw):
    import flow_counter_source as source

    monkeypatch.setattr(source.sys, "platform", "linux")
    monkeypatch.setattr(source, "_SYS_NET", tmp_path)
    monkeypatch.setattr(source.socket, "if_nametoindex", lambda name: 7)
    stats = tmp_path / "lan0" / "statistics"
    stats.mkdir(parents=True)
    (stats / "rx_bytes").write_bytes(raw)
    assert LinuxInterfaceCounter("lan0").read() is None


def test_linux_counter_unsupported_missing_and_unsafe_interface(tmp_path, monkeypatch):
    import flow_counter_source as source

    monkeypatch.setattr(source, "_SYS_NET", tmp_path)
    monkeypatch.setattr(source.sys, "platform", "win32")
    assert LinuxInterfaceCounter("lan0").read() is None
    monkeypatch.setattr(source.sys, "platform", "linux")
    monkeypatch.setattr(source.socket, "if_nametoindex", lambda name: 7)
    assert LinuxInterfaceCounter("lan0").read() is None
    for bad in ("../lan0", "..", ".", "a/b", "", "a" * 16):
        with pytest.raises(ValueError):
            LinuxInterfaceCounter(bad)


def test_slow_read_cannot_publish_rate_and_recovery_rebaselines(world):
    now, registry, grant = world
    calls = []

    def reader():
        calls.append(1)
        if len(calls) == 3:
            now[0] += 2
        return 100 * len(calls)

    poller = CounterPoller(registry, "source", grant, reader, lambda: now[0])
    assert poller.poll() == "sampled"
    now[0] += 1
    assert poller.poll() == "sampled"
    assert registry.snapshot("source")["bits_per_s"] == 800
    now[0] += 1
    assert poller.poll() == "unavailable"
    assert registry.snapshot("source") is None
    now[0] += 2
    assert poller.poll() == "sampled"
    assert registry.snapshot("source") is None


def test_expiry_during_read_cannot_publish(world):
    now, registry, grant = world
    now[0] += 299

    def reader():
        now[0] += 1
        return 100

    poller = CounterPoller(registry, "source", grant, reader, lambda: now[0])
    assert poller.poll() == "refused"
    assert registry.snapshot("source") is None


def test_interface_change_during_read_retires_source(tmp_path, monkeypatch):
    import flow_counter_source as source

    monkeypatch.setattr(source.sys, "platform", "linux")
    monkeypatch.setattr(source, "_SYS_NET", tmp_path)
    stats = tmp_path / "lan0" / "statistics"
    stats.mkdir(parents=True)
    (stats / "rx_bytes").write_bytes(b"123\n")
    indices = iter([7, 8])
    monkeypatch.setattr(source.socket, "if_nametoindex", lambda name: next(indices))
    reader = LinuxInterfaceCounter("lan0")
    assert reader.read() is None
    assert reader.read() is None
