"""Host-only speed and sleep-timer controls for the web Settings pane (#2094)."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

import portal_host_playback as hp
from portal_errors import PortalRequestError


class _Server:
    def __init__(self, host=True):
        self.host = host

    def session_key_is_host(self, key):
        return self.host


def _window(host=True):
    calls = []
    w = SimpleNamespace(cfg={}, _portal=SimpleNamespace(server=_Server(host)),
                        _set_speed=lambda v: calls.append(("speed", v)),
                        _sleep_timer=lambda m: calls.append(("sleep", m)))
    return w, calls


def _call(w, **payload):
    return hp.apply(w, {"_portal_auth_key": "k", **payload})


def test_speed_and_sleep_are_applied_through_the_desktop_methods():
    w, calls = _window()
    _call(w, op="speed_set", speed=1.5)
    _call(w, op="sleep_set", minutes=30)
    assert calls == [("speed", 1.5), ("sleep", 30)]
    assert _call(w, op="state")["speeds"] == list(hp.SPEEDS)


@pytest.mark.parametrize("payload", [
    {"op": "speed_set", "speed": 0}, {"op": "speed_set", "speed": 41}, {"op": "speed_set", "speed": "2"},
    {"op": "speed_set", "speed": True}, {"op": "sleep_set", "minutes": 20}, {"op": "sleep_set", "minutes": "15"},
    {"op": "sleep_set", "minutes": True}, {"op": "reboot"},
])
def test_bad_choices_are_refused_without_mutation(payload):
    w, calls = _window()
    with pytest.raises(PortalRequestError) as refused:
        _call(w, **payload)
    assert refused.value.status == 400 and calls == []


def test_guests_cannot_change_playback_settings():
    # Speed, sleep, bookmarks and shuffle are shared (#10007); the rest stays host-only.
    w, calls = _window(host=False)
    with pytest.raises(PortalRequestError) as denied:
        _call(w, op="history_clear")
    assert denied.value.status == 403 and calls == []
    _call(w, op="sleep_set", minutes=15)
    assert len(calls) == 1


def test_controls_are_served_in_the_settings_pane():
    import settings_catalog
    html = settings_catalog.web_overview_html()
    assert 'id="hostSpeed"' in html and 'id="hostSleep"' in html


def _bookmark_window(path="/films/a.mkv", position=12.5):
    w, calls = _window()
    w._bookmark_current = lambda: (path, position)
    w.seek_to = lambda t: calls.append(("seek", t))
    return w, calls


DIGEST = "a" * 64


def test_bookmark_add_open_and_clear(monkeypatch):
    import config_persistence
    monkeypatch.setattr(config_persistence, "save_config", lambda cfg: None)
    w, calls = _bookmark_window()
    target = _call(w, op="bookmark_target")["target"]
    assert target == {"path": "/films/a.mkv", "position": 12.5}
    state = _call(w, op="bookmark_add", name="Good bit", path=target["path"],
                  position=target["position"], digest=DIGEST)
    assert [(b["name"], b["media"], b["position"]) for b in state["bookmarks"]] == [("Good bit", "a.mkv", 12.5)]
    _call(w, op="bookmark_open", index=0, path="/films/a.mkv", digest=DIGEST)
    assert calls == [("seek", 12.5)]
    assert _call(w, op="bookmark_clear")["bookmarks"] == []


@pytest.mark.parametrize("position", [10**400, -10**400, float("nan"), float("inf"), -1])
def test_bookmark_add_rejects_hostile_positions_with_400(monkeypatch, position):
    import config_persistence
    monkeypatch.setattr(config_persistence, "save_config", lambda cfg: None)
    w, calls = _bookmark_window()
    with pytest.raises(PortalRequestError) as refused:
        _call(w, op="bookmark_add", name="x", path="/films/a.mkv", position=position, digest=DIGEST)
    assert refused.value.status == 400
    assert not w.cfg.get("bookmarks")


def test_bookmark_refusals_never_seek_or_save(monkeypatch):
    import config_persistence
    monkeypatch.setattr(config_persistence, "save_config", lambda cfg: None)
    w, calls = _bookmark_window()
    _call(w, op="bookmark_add", name="x", path="/films/a.mkv", position=1, digest=DIGEST)
    for payload in (
        {"op": "bookmark_open", "index": 0, "path": "/films/a.mkv", "digest": "b" * 64},   # other film
        {"op": "bookmark_open", "index": 5, "path": "/films/a.mkv", "digest": DIGEST},     # no such mark
        {"op": "bookmark_open", "index": 0, "path": "/films/other.mkv", "digest": DIGEST},  # playback moved
        {"op": "bookmark_open", "index": 0, "path": "/films/a.mkv", "digest": "zz"},
        {"op": "bookmark_add", "name": 3, "path": "/films/a.mkv", "position": 1, "digest": DIGEST},
    ):
        with pytest.raises(PortalRequestError) as refused:
            _call(w, **payload)
        assert refused.value.status == 400
    assert calls == []
    idle, _ = _bookmark_window(path=None, position=None)
    with pytest.raises(PortalRequestError):
        _call(idle, op="bookmark_target")


def test_housekeeping_ops_call_the_same_methods_as_the_desktop_menu():
    w, calls = _window()
    for name in ("_clear_recents", "_clear_favourites", "_toggle_favourite",
                 "_clear_watch_history", "_shuffle_queue"):
        setattr(w, name, lambda n=name: calls.append(n))
    for op in ("recents_clear", "favourites_clear", "favourite_toggle", "history_clear", "queue_shuffle"):
        _call(w, op=op)
    assert calls == ["_clear_recents", "_clear_favourites", "_toggle_favourite",
                     "_clear_watch_history", "_shuffle_queue"]
    w.cfg["favourites"] = ["/films/a.mkv"]
    assert _call(w, op="state")["favourites"] == ["a.mkv"]
    guest, gcalls = _window(host=False)
    guest._shuffle_queue = lambda: gcalls.append("shuffle")
    guest._clear_watch_history = lambda: gcalls.append("history")
    guest.cfg.update(favourites=["/films/a.mkv"], recents=["/films/b.mkv"])
    out = _call(guest, op="queue_shuffle")
    assert gcalls == ["shuffle"] and out["favourites"] == [] == out["recents"]
    for op in ("history_clear", "recents_clear", "favourites_clear", "bookmark_clear", "playlist_load",
               "playlist_save", "recent_open", "screenshot"):
        with pytest.raises(PortalRequestError):
            _call(guest, op=op)
    assert gcalls == ["shuffle"]


def test_playlist_load_adds_only_new_entries_and_save_never_overwrites(tmp_path, monkeypatch):
    import portal_host_folders as hf
    monkeypatch.setattr(hf.paths, "home", lambda: tmp_path)
    monkeypatch.setattr(hf, "_MOUNT_ROOTS", ())
    w, _ = _window()
    added = []
    w.queue = ["/films/a.mkv"]
    w._enqueue = added.extend
    out = _call(w, op="playlist_load", items=["/films/a.mkv", "/films/b.mkv"], skipped=2)
    assert added == ["/films/b.mkv"] and out["playlist"] == {"added": 1, "skipped": 2}
    with pytest.raises(PortalRequestError):
        _call(w, op="playlist_load", items="nope")
    saved = _call(w, op="playlist_save", folder=str(tmp_path), name="mine")["playlist"]["saved"]
    assert saved == "mine.m3u" and (tmp_path / "mine.m3u").is_file()
    for bad in ({"folder": str(tmp_path), "name": "mine.m3u"},          # exists
                {"folder": str(tmp_path), "name": "../escape.m3u"},
                {"folder": str(tmp_path), "name": ".hidden"},
                {"folder": "/etc", "name": "x.m3u"}):
        with pytest.raises(PortalRequestError) as refused:
            _call(w, op="playlist_save", **bad)
        assert refused.value.status == 400
    assert not (tmp_path.parent / "escape.m3u").exists()
    w.queue = []
    with pytest.raises(PortalRequestError):
        _call(w, op="playlist_save", folder=str(tmp_path), name="empty")


def test_playlist_save_of_unencodable_queue_path_is_a_400_not_a_crash(tmp_path, monkeypatch):
    import portal_host_folders as hf
    monkeypatch.setattr(hf.paths, "home", lambda: tmp_path)
    monkeypatch.setattr(hf, "_MOUNT_ROOTS", ())
    w, _ = _window()
    w.queue = ["/films/bad\udc80name.mkv"]
    with pytest.raises(PortalRequestError) as refused:
        _call(w, op="playlist_save", folder=str(tmp_path), name="mine")
    assert refused.value.status == 400
    assert not (tmp_path / "mine.m3u").exists()


def test_playlist_browse_lists_only_playlists(tmp_path, monkeypatch):
    import portal_host_folders as hf
    monkeypatch.setattr(hf.paths, "home", lambda: tmp_path)
    monkeypatch.setattr(hf, "_MOUNT_ROOTS", ())
    (tmp_path / "a.m3u").write_text("x")
    (tmp_path / "b.srt").write_text("x")
    names = [f["name"] for f in hf.browse(str(tmp_path), files="playlist")["files"]]
    assert names == ["a.m3u"]
    with pytest.raises(hf.FolderError):
        hf.resolve_playlist_file(str(tmp_path / "b.srt"))


def test_recent_open_and_report_link(monkeypatch):
    w, calls = _window()
    w.cfg["recents"] = ["/films/a.mkv", "/films/b.mkv"]
    w.open_recent = lambda i: calls.append(("open", i))
    assert _call(w, op="state")["recents"] == ["a.mkv", "b.mkv"]
    _call(w, op="recent_open", index=1)
    assert calls == [("open", 1)]
    for bad in (2, -1, "0", True, None):
        with pytest.raises(PortalRequestError) as refused:
            _call(w, op="recent_open", index=bad)
        assert refused.value.status == 400
    assert calls == [("open", 1)]
    assert _call(w, op="report_link")["report_url"].startswith("https://github.com/")


def test_screenshot_and_benchmark_input_use_the_owner_only_for_cheap_reads():
    w, calls = _window()
    w._screenshot = lambda: calls.append("shot")
    _call(w, op="screenshot")
    assert calls == ["shot"]
    w.media = SimpleNamespace(fps=23.976)
    assert _call(w, op="benchmark_input")["fps"] == 23.976
    w.media = SimpleNamespace(fps=0)
    assert _call(w, op="benchmark_input")["fps"] == 30.0
    w.media = None
    assert _call(w, op="benchmark_input")["fps"] == 30.0


def test_benchmark_runs_one_at_a_time_off_the_owner(monkeypatch):
    import benchmark
    import portal_host_maintenance as hm
    monkeypatch.setattr(benchmark, "run_probe", lambda: 90.0)
    monkeypatch.setattr(benchmark, "recommend",
                        lambda fps, src: {"tier": "1080p", "reason": "fast", "tradeoff": "none"})

    class Handler:
        errors = []
        server = SimpleNamespace(dispatch=lambda op, payload: {"fps": 30.0})

        def _error(self, status, message):
            self.errors.append((status, message))

    handler = Handler()
    assert hm._run_benchmark(handler, {})["benchmark"]["tier"] == "1080p"
    assert hm._BENCHMARK_LOCK.acquire(blocking=False)
    try:
        assert hm._run_benchmark(handler, {}) is None
    finally:
        hm._BENCHMARK_LOCK.release()
    assert handler.errors == [(409, "A benchmark is already running.")]


def test_desktop_only_shortcuts_are_served_with_the_player_scripts():
    import settings_catalog
    html = settings_catalog.web_overview_html()
    for needle in ('key==="k"', 'key==="j"', 'key==="l"', 'key===","', 'key==="."', 'key==="Home"',
                   'key==="g"', 'key==="h"', 'key==="s"', 'shift&&key==="ArrowLeft"', 'shift&&key==="g"'):
        assert needle in html, needle


@pytest.mark.parametrize("skipped", ["abc", "1e5", [1], {"n": 1}, float("inf"), float("nan"), 10**400, -3, True, 2.7])
def test_playlist_load_hostile_skipped_count_is_clamped_not_a_server_error(skipped):
    w, _ = _window()
    added = []
    w.queue = []
    w._enqueue = added.extend
    out = _call(w, op="playlist_load", items=["/films/a.mkv"], skipped=skipped)
    # The count is advisory display text: never an exception after the queue was changed.
    assert out["playlist"]["added"] == 1
    assert out["playlist"]["skipped"] == 0


@pytest.mark.parametrize("op", ["bookmark_add", "bookmark_open"])
def test_a_guest_cannot_start_several_reads_of_the_whole_film_at_once(op, monkeypatch, tmp_path):
    """Identifying a film reads all of it, so the room does that for one bookmark at a time."""
    import threading
    from concurrent.futures import ThreadPoolExecutor, wait

    import bookmarks
    import test_portal

    film = tmp_path / "film.mkv"
    film.write_bytes(b"film")
    reading, release, reads = threading.Event(), threading.Event(), []

    def fingerprint(path):
        reads.append(path)
        reading.set()
        assert release.wait(20)
        return "a" * 64

    rig = test_portal.PortalRig()
    try:
        monkeypatch.setattr(rig.server, "is_host_client", lambda _peer: False)
        monkeypatch.setattr(bookmarks, "fingerprint", fingerprint)
        real = rig.server.dispatch
        monkeypatch.setattr(rig.server, "dispatch", lambda action, payload: (
            {"target": {"path": str(film), "position": 1.0}} if action == "host_playback" else real(action, payload)))
        status, joined, cookie = test_portal.login(rig)
        assert status == 200

        def ask():
            return rig.request("POST", "/api/update", {"action": "playback", "op": op, "name": "Here", "index": 0},
                               cookie=cookie, csrf=joined["csrf"], origin=f"http://{rig.host}")

        with ThreadPoolExecutor(5) as pool:
            first = pool.submit(ask)
            try:
                assert reading.wait(20)
                others = [pool.submit(ask) for _ in range(4)]
                wait(others, timeout=5)
                assert len(reads) == 1
                assert [other.result(1)[0] for other in others] == [409] * 4
            finally:
                release.set()
            assert first.result(20)[0] == 200
        assert ask()[0] == 200 and len(reads) == 2     # the next bookmark is not blocked
    finally:
        rig.close()
