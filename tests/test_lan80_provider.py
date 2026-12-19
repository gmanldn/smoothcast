"""Synthetic descriptor handoff; never bind privileged ports or contact a receiver."""
import array
import os
import socket
import sys

import pytest

import lan80_provider

pytestmark = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux SCM_RIGHTS helper")


def _send(channel, sockets, marker=b"S"):
    channel.sendmsg([marker], [(socket.SOL_SOCKET, socket.SCM_RIGHTS,
                                array.array("i", [s.fileno() for s in sockets]))])


def test_receive_owns_a_verified_listener():
    receiver, sender = socket.socketpair(socket.AF_UNIX, socket.SOCK_DGRAM)
    with receiver, sender, socket.socket() as original:
        original.bind(("127.0.0.1", 0))
        original.listen(1)
        address = original.getsockname()
        _send(sender, [original])
        received = lan80_provider.receive_listener(receiver, address)
        assert received is not None
        with received:
            assert received.getsockname() == address
            assert not os.get_inheritable(received.fileno())
            original.close()
            with socket.create_connection(address, timeout=1):
                received.settimeout(1)
                connection, _ = received.accept()
                connection.close()


@pytest.mark.parametrize("kind", ["wrong_address", "not_listening", "extra_fd", "bad_marker"])
def test_receive_rejects_invalid_descriptor_without_leaking(kind):
    receiver, sender = socket.socketpair(socket.AF_UNIX, socket.SOCK_DGRAM)
    with receiver, sender, socket.socket() as original:
        original.bind(("127.0.0.1", 0))
        if kind != "not_listening":
            original.listen(1)
        address = original.getsockname()
        expected = ("127.0.0.2", address[1]) if kind == "wrong_address" else address
        before = len(os.listdir("/proc/self/fd"))
        _send(sender, [original, original] if kind == "extra_fd" else [original],
              b"X" if kind == "bad_marker" else b"S")
        assert lan80_provider.receive_listener(receiver, expected) is None
        assert len(os.listdir("/proc/self/fd")) == before


def test_provider_never_invokes_helper_for_nonprivate_or_untrusted_path(monkeypatch):
    invoked = []
    monkeypatch.setattr(lan80_provider.subprocess, "run", lambda *a, **kw: invoked.append(a))
    monkeypatch.setattr(lan80_provider, "trusted_helper", lambda _: False)
    for address in ("0.0.0.0", "127.0.0.1", "8.8.8.8", "192.168.1.9"):
        assert lan80_provider.bind_private_port80(address) is None
    assert not invoked


def test_node_provider_rejects_arbitrary_ports_before_launch(monkeypatch):
    monkeypatch.setattr(lan80_provider, "trusted_helper", lambda _: pytest.fail("unexpected helper lookup"))
    for port in (0, 22, 665, 676, 1023, 8080, "666", True):
        assert lan80_provider.bind_private_port("192.168.1.9", port) is None


def test_node_provider_only_accepts_new_abi(monkeypatch):
    monkeypatch.setattr(lan80_provider, "trusted_helper",
                        lambda path: path == lan80_provider.LEGACY_HELPER)
    monkeypatch.setattr(lan80_provider.subprocess, "run",
                        lambda *a, **k: pytest.fail("legacy helper cannot bind node ports"))
    assert lan80_provider.bind_private_port("192.168.1.9", 666) is None


def test_node_helper_availability_requires_new_trusted_abi(monkeypatch):
    monkeypatch.setattr(lan80_provider, "trusted_helper",
                        lambda path: path == lan80_provider.HELPER)
    assert lan80_provider.node_helper_available("192.168.1.9")
    assert not lan80_provider.node_helper_available("127.0.0.1")
    monkeypatch.setattr(lan80_provider, "trusted_helper",
                        lambda path: path == lan80_provider.LEGACY_HELPER)
    assert not lan80_provider.node_helper_available("192.168.1.9")


def test_hung_helper_is_killed_within_bounded_time(monkeypatch, tmp_path):
    import time
    helper = tmp_path / "hung-helper"
    helper.write_text("#!/bin/sh\nexec sleep 30\n")
    helper.chmod(0o700)
    monkeypatch.setattr(lan80_provider, "HELPER", helper)
    monkeypatch.setattr(lan80_provider, "trusted_helper", lambda path: path == helper)
    started = time.monotonic()
    assert lan80_provider.bind_private_port("192.168.1.9", 666, timeout=10) is None
    assert time.monotonic() - started < 4.0
    started = time.monotonic()
    assert lan80_provider.bind_private_port("192.168.1.9", 666, timeout=0.5) is None
    assert time.monotonic() - started < 1.5


def test_helper_timeout_is_swallowed_and_capped(monkeypatch):
    seen = []

    def run(*args, **kwargs):
        seen.append(kwargs["timeout"])
        raise lan80_provider.subprocess.TimeoutExpired(args[0], kwargs["timeout"])

    monkeypatch.setattr(lan80_provider, "trusted_helper", lambda path: path == lan80_provider.HELPER)
    monkeypatch.setattr(lan80_provider.subprocess, "run", run)
    assert lan80_provider.bind_private_port("192.168.1.9", 666, timeout=100) is None
    assert seen and seen[0] <= 2.0
