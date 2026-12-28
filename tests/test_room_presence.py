"""The daemon-hosted room shows itself on the LAN exactly as the desktop room does (#3476).

No real zeroconf: every test injects fakes, so nothing reaches the LAN.
"""
import sys
import threading
import types

import pytest

import headless_owner
import headless_portal as hp
import entry_name
import portal
import portal_loopback
import portal_uploads
import room_presence


class Server:
    def __init__(self):
        self.peer_directory = "unset"


class Entry:
    def __init__(self, calls, url="http://smoothcast.local:8000/"):
        self.calls, self.url = calls, url

    def apply(self, primary):
        self.calls.append(("entry.apply", primary))

    def close(self):
        self.calls.append(("entry.close",))


class Peers:
    def __init__(self, calls):
        self.calls = calls

    def close(self):
        self.calls.append(("peers.close",))


def presence(server, ip, calls, **kw):
    def advertise(name, bind_ip, port):
        calls.append(("advertise", name, bind_ip, port))
        return "zc", "info"

    def peers(bind_ip, name, port, *, zeroconf):
        calls.append(("peers", bind_ip, name, port, zeroconf))
        return Peers(calls)

    options = {"advertise_fn": advertise,
               "unadvertise_fn": lambda zc, info: calls.append(("unadvertise", zc, info)),
               "peers_factory": peers,
               "entry_factory": lambda bind_ip, port: Entry(calls), **kw}
    return room_presence.RoomPresence(server, ip, 8000, name="smoothcast-den", **options)


def test_lan_room_advertises_browses_and_claims_the_entry_name_in_desktop_order():
    calls, server = [], Server()
    room = presence(server, "192.168.1.20", calls)
    room.start()
    assert calls == [("advertise", "smoothcast-den", "192.168.1.20", 8000),
                     ("peers", "192.168.1.20", "smoothcast-den", 8000, "zc"),
                     ("entry.apply", True)]
    assert isinstance(server.peer_directory, Peers)
    assert server.join_url() == "http://smoothcast.local:8000/"
    calls.clear()
    room.close()
    assert calls == [("entry.close",), ("peers.close",), ("unadvertise", "zc", "info")]
    assert server.peer_directory is None
    assert server.join_url() == "http://192.168.1.20:8000/"


@pytest.mark.parametrize("ip", ["127.0.0.1", "8.8.8.8"])
def test_non_lan_bind_advertises_and_browses_nothing(ip):
    calls, server = [], Server()
    room = presence(server, ip, calls)
    room.start()
    room.close()
    assert [c for c in calls if c[0] != "unadvertise"] == []
    assert server.peer_directory is None
    assert server.join_url() == f"http://{ip}:8000/"


def test_optional_parts_fail_quietly_and_the_numeric_url_keeps_working():
    calls, server = [], Server()

    def broken(*_args, **_kw):
        raise OSError("no multicast")

    room = presence(server, "10.0.0.5", calls, peers_factory=broken, entry_factory=broken)
    room.start()
    assert server.peer_directory is None
    assert server.join_url() == "http://10.0.0.5:8000/"
    room.close()  # nothing left to close but the advertisement
    assert calls[-1] == ("unadvertise", "zc", "info")


def test_advertisement_publishes_only_the_desktop_fields(monkeypatch):
    seen = {}

    class ServiceInfo:
        def __init__(self, kind, name, **fields):
            seen.update(kind=kind, name=name, **fields)

    class Zeroconf:
        def __init__(self, interfaces):
            seen["interfaces"] = interfaces

        def register_service(self, info):
            seen["registered"] = True

    monkeypatch.setitem(sys.modules, "zeroconf",
                        types.SimpleNamespace(ServiceInfo=ServiceInfo, Zeroconf=Zeroconf))
    zc, info = room_presence.advertise("smoothcast-den", "192.168.1.20", 8000)
    assert isinstance(zc, Zeroconf) and isinstance(info, ServiceInfo)
    assert seen["kind"] == "_http._tcp.local."
    assert seen["name"] == "SmoothCast on smoothcast-den._http._tcp.local."
    assert seen["properties"] == {"path": "/", "name": "smoothcast-den"}  # nothing more
    assert seen["server"] == "smoothcast-den.local." and seen["port"] == 8000
    assert seen["interfaces"] == ["192.168.1.20"] and seen["registered"] is True


def test_failed_registration_closes_what_it_opened(monkeypatch):
    closed = []

    class Zeroconf:
        def __init__(self, interfaces):
            pass

        def register_service(self, info):
            raise OSError("name in use")

        def close(self):
            closed.append(True)

    monkeypatch.setitem(sys.modules, "zeroconf", types.SimpleNamespace(
        ServiceInfo=lambda *a, **k: object(), Zeroconf=Zeroconf))
    assert room_presence.advertise("x", "192.168.1.2", 1) == (None, None)
    assert closed == [True]


def test_desktop_portal_uses_the_same_advertisement(monkeypatch):
    calls = []
    monkeypatch.setattr(room_presence, "advertise", lambda *a: calls.append(a) or ("zc", "info"))
    monkeypatch.setattr(room_presence, "unadvertise", lambda zc, info: calls.append((zc, info)))
    shell = object.__new__(portal.Portal)
    shell.name, shell.bind_ip, shell.port = "smoothcast-den", "192.168.1.20", 8000
    shell._advertise()
    assert (shell._zeroconf, shell._service_info) == ("zc", "info")
    shell._unadvertise()
    assert calls == [("smoothcast-den", "192.168.1.20", 8000), ("zc", "info")]
    assert shell._zeroconf is None and shell._service_info is None


def test_daemon_room_starts_and_withdraws_its_presence(tmp_path, monkeypatch):
    original = portal_uploads.UploadManager
    monkeypatch.setattr(hp.portal_uploads, "UploadManager", lambda *, active_playback_path: original(
        tmp_path, disk_usage=lambda p: None, active_playback_path=active_playback_path))
    calls = []
    monkeypatch.setattr(room_presence, "is_lan_address", lambda ip: True)  # loopback stands in for the LAN
    monkeypatch.setattr(room_presence, "advertise", lambda *a: calls.append("advertise") or ("zc", "info"))
    monkeypatch.setattr(room_presence, "unadvertise", lambda zc, info: calls.append("unadvertise"))
    monkeypatch.setattr(room_presence, "_peer_directory", lambda *a, zeroconf: Peers(calls))
    monkeypatch.setattr(room_presence, "_entry_name", lambda ip, port: Entry(calls, url=None))
    monkeypatch.setattr(portal, "friendly_name", lambda: "smoothcast-den")
    served = hp.HostedPortal(hp.HeadlessPortalHost(headless_owner.HeadlessOwner(), cfg={},
                                                   save=lambda cfg: None),
                             ("127.0.0.1", 0), "246810")
    try:
        assert calls == ["advertise", ("entry.apply", True)]
        assert isinstance(served.server.peer_directory, Peers)
        assert served.server.join_url() == served.url  # no entry name claimed: numeric
        # The mesh adapter (cast_mesh.start) reuses this entry instead of claiming a second one.
        assert served.host._entry_name is served.presence.entry is not None
    finally:
        served.close()
    assert calls[2:] == [("entry.close",), ("peers.close",), "unadvertise"]
    assert served.server.peer_directory is None
    assert served.host._entry_name is None


def test_entry_name_closes_alongside_the_room_goodbye_and_close_waits_for_it():
    calls, server = [], Server()
    room_withdrawn = threading.Event()

    class SlowEntry(Entry):
        def begin_close(self):
            calls.append(("entry.goodbye",))

            def finish():
                # Only an overlapping close lets the room's goodbye happen meanwhile.
                calls.append(("entry.overlapped", room_withdrawn.wait(2.0)))

            return finish

    def unadvertise(zc, info):
        calls.append(("unadvertise", zc, info))
        room_withdrawn.set()

    room = presence(server, "192.168.1.20", calls, unadvertise_fn=unadvertise,
                    entry_factory=lambda ip, port: SlowEntry(calls))
    room.start()
    calls.clear()
    room.close()
    assert ("entry.overlapped", True) in calls  # finished before close() returned
    ordered = [c for c in calls if c[0] != "entry.overlapped"]
    assert ordered == [("entry.goodbye",), ("peers.close",), ("unadvertise", "zc", "info")]


def test_entry_name_sends_its_goodbye_before_the_blocking_close():
    calls = []

    class Zeroconf:
        def __init__(self, ip):
            pass

        def register_service(self, info):
            calls.append("register")

        def unregister_service(self, info):
            calls.append("goodbye")

        def close(self):
            calls.append("close")

    entry = entry_name.EntryName("192.168.1.20", 8000, zeroconf_factory=Zeroconf,
                                 info_factory=lambda *a, **k: object())
    entry.apply(True)
    finish = entry.begin_close()
    assert calls == ["register", "goodbye"] and entry.name is None
    finish()
    assert calls == ["register", "goodbye", "close"]


def test_loopback_mirrors_stop_together_then_close():
    together = threading.Barrier(2)
    stopped, closed = [], []

    class Mirror:
        def shutdown(self):
            together.wait(2.0)  # one-at-a-time shutdowns would break the barrier
            stopped.append(self)

        def server_close(self):
            closed.append((self, len(stopped)))

    mirrors = [Mirror(), Mirror()]
    portal_loopback.close_mirrors(mirrors)
    assert closed == [(mirrors[0], 2), (mirrors[1], 2)]
