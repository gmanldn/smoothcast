"""Stable remote port: deterministic selection, collision handling and preferences."""
from pathlib import Path
import socket

import config_control
import portal


def _server(address):
    return portal.bind_room_server(
        address, "234567", lambda *_args: {},
    )


def test_automatic_port_is_canonical_and_custom_high_ports_are_preserved():
    assert portal.preferred_room_port(0) == 666
    assert portal.preferred_room_port(51000) == 51000
    for invalid in (-1, 1024, 49151, 65536, True, "50000"):
        try:
            portal.preferred_room_port(invalid)
        except ValueError:
            pass
        else:
            raise AssertionError(f"accepted invalid port: {invalid}")


def test_room_port_is_reused_across_fresh_server_starts():
    first, fallback = _server(("127.0.0.1", 0))
    port = first.server_address[1]
    assert not fallback
    first.server_close()
    second, fallback = _server(("127.0.0.1", port))
    try:
        assert second.server_address[1] == port
        assert not fallback
    finally:
        second.server_close()


def test_taken_port_falls_back_to_new_port_without_stealing_listener():
    occupied = socket.socket()
    occupied.bind(("127.0.0.1", 0))
    occupied.listen()
    port = occupied.getsockname()[1]
    server, fallback = _server(("127.0.0.1", port))
    try:
        assert fallback
        assert server.server_address[1] != port
    finally:
        server.server_close()
        occupied.close()


def test_port_config_is_bounded_and_the_daemon_persists_the_selected_port():
    import settings_catalog
    defaults = {"portal_port": 0, "hls_port": 8767}
    for value in (0, 49152, 65535):
        assert config_control.sanitise_config({"portal_port": value}, defaults)["portal_port"] == value
    for value in (-1, 1, 49151, 65536, True, "49152"):
        assert config_control.sanitise_config({"portal_port": value}, defaults)["portal_port"] == 0
    root = Path(__file__).resolve().parents[1]
    host = (root / "src" / "headless_portal.py").read_text()
    assert 'self.host.cfg["portal_port"] = 0' in host   # fallback never becomes a preference
    assert "self.port_fallback = portal.bind_room_server(" in host.replace("self.server, self.port_fallback", "self.port_fallback")
    assert "persist_port()" in (root / "src" / "sc_core_daemon.py").read_text()
    # The native Preferences pages were deleted at the cutover (#2007); the web settings
    # page offers the same control.
    assert settings_catalog.HOST_CONTROLS["portal_port"]["title"] == "Room remote port"


def test_windows_access_denied_on_a_busy_port_falls_back_like_address_in_use(monkeypatch):
    """Windows reports a taken port as WinError 10013 (errno EACCES); that must fall back."""
    import errno

    import pytest

    real = portal._PortalHTTPServer
    calls = []

    def flaky(address, *args, **kwargs):
        calls.append(address)
        if len(calls) == 1:
            exc = PermissionError(errno.EACCES, "access denied")
            exc.winerror = 10013  # what Python sets for WSAEACCES on Windows
            raise exc
        return real(address, *args, **kwargs)

    monkeypatch.setattr(portal, "_PortalHTTPServer", flaky)
    server, fallback = _server(("127.0.0.1", 50000))
    try:
        assert fallback is True and calls[1] == ("127.0.0.1", 0)
    finally:
        server.server_close()
    # A plain permission error (no Windows port-taken code) still propagates.
    calls.clear()
    monkeypatch.setattr(portal, "_PortalHTTPServer",
                        lambda *a, **k: (_ for _ in ()).throw(PermissionError(errno.EACCES, "no")))
    with pytest.raises(PermissionError):
        _server(("127.0.0.1", 50000))


def test_canonical_port_collision_tries_bounded_alternatives_on_same_interface(monkeypatch):
    import errno
    attempts = []
    sentinel = object()

    def bind(address, *args, **kwargs):
        attempts.append(address)
        if address[1] in (666, 667):
            raise OSError(errno.EADDRINUSE, "occupied")
        return sentinel

    monkeypatch.setattr(portal, "_PortalHTTPServer", bind)
    monkeypatch.setattr(portal, "PREFERRED_PORT_WAIT_S", 0)
    assert _server(("192.168.0.200", 666)) == (sentinel, True)
    assert attempts == [("192.168.0.200", p) for p in (666, 667, 668)]


def test_web_preference_marks_explicit_port_and_auto_clears_it():
    import portal_host_ops
    import settings_catalog
    cfg = {"portal_port": 58959}
    assert settings_catalog.host_setting_values(cfg)["portal_port"] == 0
    result = portal_host_ops.settings_update(cfg, {"key": "portal_port", "value": 51000},
                                             save=lambda _: None)
    assert cfg["portal_port_custom"] is True and result["portal_port"] == 51000
    result = portal_host_ops.settings_update(cfg, {"key": "portal_port", "value": 0},
                                             save=lambda _: None)
    assert cfg["portal_port_custom"] is False and result["portal_port"] == 0


def test_automatic_node_port_exhaustion_uses_bounded_unprivileged_fallback(monkeypatch):
    import errno
    attempts = []
    sentinel = object()

    def bind(address, *args, **kwargs):
        attempts.append(address)
        if 666 <= address[1] <= 675:
            raise OSError(errno.EADDRINUSE, "occupied")
        return sentinel

    monkeypatch.setattr(portal, "_PortalHTTPServer", bind)
    monkeypatch.setattr(portal, "PREFERRED_PORT_WAIT_S", 0)
    host = "192.168.0.200"
    assert _server((host, 666)) == (sentinel, True)
    assert attempts == [(host, p) for p in range(666, 676)] + [(host, portal.FALLBACK_ROOM_PORT)]
    assert portal.FALLBACK_ROOM_PORT >= 1024
