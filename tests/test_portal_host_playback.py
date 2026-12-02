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
    w, calls = _window(host=False)
    with pytest.raises(PortalRequestError) as denied:
        _call(w, op="sleep_set", minutes=15)
    assert denied.value.status == 403 and calls == []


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
    import cast_widgets
    monkeypatch.setattr(cast_widgets, "save_config", lambda cfg: None)
    w, calls = _bookmark_window()
    target = _call(w, op="bookmark_target")["target"]
    assert target == {"path": "/films/a.mkv", "position": 12.5}
    state = _call(w, op="bookmark_add", name="Good bit", path=target["path"],
                  position=target["position"], digest=DIGEST)
    assert [(b["name"], b["media"], b["position"]) for b in state["bookmarks"]] == [("Good bit", "a.mkv", 12.5)]
    _call(w, op="bookmark_open", index=0, path="/films/a.mkv", digest=DIGEST)
    assert calls == [("seek", 12.5)]
    assert _call(w, op="bookmark_clear")["bookmarks"] == []


def test_bookmark_refusals_never_seek_or_save(monkeypatch):
    import cast_widgets
    monkeypatch.setattr(cast_widgets, "save_config", lambda cfg: None)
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
    with pytest.raises(PortalRequestError):
        _call(guest, op="queue_shuffle")
    assert gcalls == []
