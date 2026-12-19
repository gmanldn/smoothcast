"""Headless playback ops for the web host controls (#3286)."""
from __future__ import annotations

import portal_host_playback
import pytest
from headless_playback_ops import HeadlessPlaybackOps


class _Room:
    def __init__(self):
        self.playback = {"item": None, "status": "idle", "position": 0.0, "owner": "core"}

    def snapshot(self):
        return {"playback": self.playback}


class _Owner:
    def __init__(self):
        self.room = _Room()
        self.calls = []
        self.accept = True

    def handle(self, command, args):
        self.calls.append((command, args))
        return {"accepted": self.accept}


class Host(HeadlessPlaybackOps):
    def __init__(self):
        self.owner = _Owner()
        self.cfg = {"recents": [], "bookmarks": [], "sleep_timer_deadline": 0.0}
        self.saves = 0
        self.cast = []
        self.published = 0

    def _save(self, cfg):
        self.saves += 1

    @property
    def now_playing(self):
        p = self.owner.room.playback
        return p["item"] if p["status"] != "idle" else None

    def _cast_path(self, path, start):
        self.cast.append(str(path))

    def _publish_portal_status(self):
        self.published += 1


def test_sleep_timer_arms_persists_then_stops_playback_once_when_expired():
    host = Host()
    host._sleep_timer(15)
    assert host.cfg["sleep_timer_minutes"] == 15 and host.cfg["sleep_timer_deadline"] > 0 and host.saves == 1
    host.owner.room.playback.update(item="/m/a.mkv", status="playing")
    assert host.sleep_tick(now=host.cfg["sleep_timer_deadline"] - 1) is False and not host.owner.calls
    assert host.sleep_tick(now=host.cfg["sleep_timer_deadline"] + 1) is True
    assert host.owner.calls == [("stop", {})] and host.cfg["sleep_timer_deadline"] == 0.0
    assert host.sleep_tick(now=1e12) is False
    host._sleep_timer(-5)
    assert host.cfg["sleep_timer_minutes"] == 0 and host.cfg["sleep_timer_deadline"] == 0.0


def test_expired_timer_with_nothing_playing_just_disarms():
    host = Host()
    host.cfg["sleep_timer_deadline"] = 10.0
    assert host.sleep_tick(now=11.0) is True and not host.owner.calls


def test_bookmark_current_reports_playing_item_and_position_or_nothing():
    host = Host()
    assert host._bookmark_current() == (None, None)
    host.owner.room.playback.update(item="/m/a.mkv", status="paused", position=42.5)
    assert host._bookmark_current() == ("/m/a.mkv", 42.5)


def test_open_recent_casts_existing_file_and_ignores_missing_or_bad_index(tmp_path):
    host = Host()
    film = tmp_path / "f.mkv"
    film.write_bytes(b"x")
    host.cfg["recents"] = [str(film), str(tmp_path / "gone.mkv")]
    host.open_recent(0)
    host.open_recent(1)
    host.open_recent(7)
    host.open_recent(-1)
    assert host.cast == [str(film)]


def test_set_speed_clamps_and_persists_without_touching_the_receiver():
    host = Host()
    host._set_speed(100)
    assert host.cfg["playback_speed"] == 40.0 and host.saves == 1 and not host.owner.calls


def test_seek_to_goes_through_owner_and_reports_refusal():
    host = Host()
    assert host.seek_to(-5, feedback_label="x") is True
    assert host.owner.calls == [("seek", {"position": 0.0})] and host.published == 1
    host.owner.accept = False
    assert host.seek_to(30) is False


def test_portal_host_playback_apply_runs_on_a_headless_host(tmp_path):
    host = Host()
    film = tmp_path / "f.mkv"
    film.write_bytes(b"x")
    host.cfg["recents"] = [str(film)]
    host._portal = type("P", (), {"server": type("S", (), {"session_key_is_host": lambda s, k: True})()})()
    base = {"_portal_auth_key": "k"}
    out = portal_host_playback.apply(host, {**base, "op": "speed_set", "speed": 1.5})
    assert out["speed"] == 1.5 and out["speed_applied"] == "next_session"
    assert "next cast" in out["speed_note"]
    out = portal_host_playback.apply(host, {**base, "op": "sleep_set", "minutes": 30})
    assert out["sleep_minutes_left"] >= 29
    portal_host_playback.apply(host, {**base, "op": "recent_open", "index": 0})
    assert host.cast == [str(film)]
    with pytest.raises(Exception, match="local video"):
        portal_host_playback.apply(host, {**base, "op": "bookmark_target"})


def test_page_shows_speed_note_when_speed_is_not_applied_live():
    import portal_host_maintenance as hm
    assert "if(d.speed_note)mnote.textContent=d.speed_note" in hm.panel_html()
