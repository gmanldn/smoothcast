"""The daemon-hosted web room indexes and serves the host's library folders (#3466)."""
import http.client
import json
import time
import wave

import pytest

import error_log
import headless_library
import headless_owner
import headless_portal as hp
import portal_uploads


@pytest.fixture(autouse=True)
def reset_indexer_notice(monkeypatch):
    import portal_host_folders
    monkeypatch.setattr(portal_host_folders, "_INDEXER_FAILED", False)


def tiny_wav(path, frames=800):
    with wave.open(str(path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(8000)
        out.writeframes(b"\0\0" * frames)
    return path


def test_attach_starts_from_config_and_follows_folder_edits():
    calls = []
    host = type("Host", (), {})()
    library = headless_library.DaemonLibrary(
        host, ensure=lambda h, folders: calls.append(("ensure", h, folders)),
        stop=lambda h: calls.append(("stop", h)))
    library.attach()
    assert calls == [("ensure", host, None)]  # None: read library_folders from config
    host.on_library_folders_changed(["edited"])  # what portal_host_folders calls
    assert calls[-1] == ("ensure", host, ["edited"])
    library.close()
    assert calls[-1] == ("stop", host)


def test_start_and_stop_failures_are_logged_never_raised(monkeypatch):
    logged = []
    monkeypatch.setattr(error_log, "log",
                        lambda message, *, exc_info=False, code=None: logged.append(code))

    def broken(*_args):
        raise OSError("index database locked")

    library = headless_library.DaemonLibrary(object.__new__(type("Host", (), {})),
                                             ensure=broken, stop=broken)
    library.attach()
    library.close()
    assert logged == ["runtime.background_job_failed"] * 2


@pytest.fixture
def served_with_library(tmp_path, monkeypatch):
    music = tmp_path / "Music"
    music.mkdir()
    for frames, name in enumerate(("Alpha Song", "Beta Tune"), start=800):
        tiny_wav(music / f"{name}.wav", frames)  # distinct bytes: identical files are one item
    uploads = tmp_path / "uploads"
    uploads.mkdir()
    original = portal_uploads.UploadManager
    monkeypatch.setattr(hp.portal_uploads, "UploadManager", lambda *, active_playback_path: original(
        uploads, disk_usage=lambda p: None, active_playback_path=active_playback_path))
    cfg = {"library_indexer": True, "portal_link_youtube": False, "portal_link_magnet": False,
           "library_folders": [{"id": "f_music", "path": str(music), "label": "Music",
                                "kind": "music", "shared": True}]}
    served = hp.HostedPortal(hp.HeadlessPortalHost(headless_owner.HeadlessOwner(), cfg=cfg,
                                                   save=lambda cfg: None),
                             ("127.0.0.1", 0), "246810")
    yield served
    served.close()


def _client(served):
    def call(method, path, body=None, cookie=""):
        conn = http.client.HTTPConnection("127.0.0.1", served.port, timeout=10)
        head = {"Host": f"127.0.0.1:{served.port}", "Origin": f"http://127.0.0.1:{served.port}",
                "Content-Type": "application/json", **({"Cookie": cookie} if cookie else {})}
        conn.request(method, path, json.dumps(body) if body is not None else None, head)
        reply = conn.getresponse()
        return reply.status, json.loads(reply.read() or b"{}"), reply.getheader("Set-Cookie", "")
    status, _, cookie = call("POST", "/api/login", {"pin": "246810", "name": "Host"})
    assert status == 200
    cookie = cookie.split(";", 1)[0]
    return lambda method, path, body=None: call(method, path, body, cookie)[:2]


def test_daemon_room_serves_the_host_library_and_stops_it_on_close(served_with_library):
    served = served_with_library
    host = served.host
    call = _client(served)
    assert host._library_indexer is not None and host._mesh_library is not None
    deadline, page = time.monotonic() + 30, {}
    while time.monotonic() < deadline:
        status, page = call("GET", "/api/pool?kind=music&q=&cursor=0")
        assert status == 200
        if page["counts"]["music"] >= 2:
            break
        time.sleep(0.25)
    assert page["libraries"] is True
    assert page["counts"]["music"] == 2
    assert sorted(item["title"] for item in page["items"]) == ["Alpha Song", "Beta Tune"]
    # Guests never receive host paths.
    assert str(served.host.cfg["library_folders"][0]["path"]) not in json.dumps(page)
    indexer, mesh = host._library_indexer, host._mesh_library
    served.close()
    assert host._library_indexer is None and host._mesh_library is None
    assert indexer is not None and mesh is not None


def test_daemon_room_without_folders_or_with_indexing_off_starts_no_indexer(tmp_path, monkeypatch):
    original = portal_uploads.UploadManager
    monkeypatch.setattr(hp.portal_uploads, "UploadManager", lambda *, active_playback_path: original(
        tmp_path, disk_usage=lambda p: None, active_playback_path=active_playback_path))
    for cfg in ({}, {"library_indexer": False,
                     "library_folders": [{"id": "f", "path": str(tmp_path), "label": "Here"}]}):
        served = hp.HostedPortal(hp.HeadlessPortalHost(headless_owner.HeadlessOwner(), cfg=cfg,
                                                       save=lambda cfg: None),
                                 ("127.0.0.1", 0), "246810")
        try:
            assert getattr(served.host, "_library_indexer", None) is None
            assert getattr(served.server, "library_browser", None) is None
        finally:
            served.close()


def test_start_failure_is_told_to_the_folders_panel_and_clears_on_recovery(monkeypatch):
    """#5579: a failed indexer start leaves a fixed, path-free notice in the folder state."""
    import portal_host_folders as hf
    monkeypatch.setattr(error_log, "log", lambda *a, **k: None)
    monkeypatch.setattr(hf, "_INDEXER_FAILED", False)
    outcomes = [OSError("/home/alice/Music index database locked"), None]

    def ensure(_host, _folders):
        failure = outcomes.pop(0)
        if failure:
            raise failure

    host = type("Host", (), {})()
    library = headless_library.DaemonLibrary(host, ensure=ensure, stop=lambda _h: None)
    assert hf.state({})["indexer"] == {"failed": False, "message": ""}
    library.attach()  # raises nothing: the daemon keeps running
    notice = hf.state({})["indexer"]
    assert notice["failed"] is True and "restart" in notice["message"].lower()
    assert "alice" not in notice["message"] and "locked" not in notice["message"]
    library.folders_changed(["fixed"])
    assert hf.state({})["indexer"] == {"failed": False, "message": ""}
