"""A nonzero LOAD must paint its source anchor before receiver confirmation."""
import pytest

import cast_first_paint
import headless_owner
import headless_portal


class Receiver:
    name = "fake-tv"

    def __init__(self):
        self.start = 0.0

    def load(self, media, start=0.0):
        self.start = start
        return True

    def duration_for(self, media):
        return 7200.0

    def playback_display(self, media):
        return self.start + 2.0, 1.0, "PLAYING"


def _world(spawn=None):
    work = []
    owner = headless_owner.HeadlessOwner(port=Receiver(), spawn=work.append if spawn is None else spawn)
    host = headless_portal.HeadlessPortalHost(owner, cfg={}, save=lambda cfg: None)
    cast_first_paint.note(host, "/m/film.mp4", 7200.0)
    return owner, host, work


def test_resume_first_paint_uses_source_time_not_zero():
    owner, host, work = _world()
    assert owner.handle("play", {"media": "/m/film.mp4", "start": 1800.0})["accepted"]
    for _ in range(3):
        status = host.status()
        assert status["state"] == "BUFFERING" and status["starting"]
        assert status["position"] == 1800.0
        assert status["source_start"] == 1800.0
        assert status["duration"] == 7200.0 and not status["can_seek"]
    work.pop()()
    settled = host.status()
    assert not settled["starting"] and settled["state"] == "PLAYING"
    assert settled["position"] == 1802.0 and settled["source_start"] == 1800.0
    assert settled["duration"] == 7200.0


def test_same_media_restart_at_zero_supersedes_previous_resume():
    owner, host, _ = _world()
    assert owner.handle("play", {"media": "/m/film.mp4", "start": 1800.0})["accepted"]
    assert host.status()["position"] == 1800.0
    assert owner.handle("play", {"media": "/m/film.mp4", "start": 0.0})["accepted"]
    assert host.status()["source_start"] == 0.0
    assert host.status()["position"] == 0.0
    assert owner.source_start("/m/other.mp4") is None


def test_withdrawn_load_never_leaks_old_resume_anchor():
    owner, host, work = _world()
    assert owner.handle("play", {"media": "/m/film.mp4", "start": 1800.0})["accepted"]
    assert owner.source_start("/m/film.mp4") == 1800.0
    assert owner.handle("stop", {})["accepted"]
    assert owner.source_start("/m/film.mp4") is None
    assert not host.status()["active"] and host.status()["source_start"] is None
    work.pop()()
    assert host.status()["source_start"] is None


def test_failed_load_admission_never_exposes_resume_anchor():
    owner, host, _ = _world(spawn=lambda work: False)
    assert not owner.handle("play", {"media": "/m/film.mp4", "start": 1800.0})["accepted"]
    assert owner.source_start("/m/film.mp4") is None
    assert host.status()["source_start"] is None


@pytest.mark.parametrize("start", [True, -1.0, float("nan"), float("inf"), 10**400])
def test_invalid_requested_start_is_not_published(start):
    owner, host, _ = _world()
    owner.handle("play", {"media": "/m/film.mp4", "start": start})
    assert owner.source_start("/m/film.mp4") is None
    assert host.status()["source_start"] is None


def test_old_generation_anchor_is_rejected_even_for_same_active_media():
    owner, host, _ = _world()
    assert owner.handle("play", {"media": "/m/film.mp4", "start": 1800.0})["accepted"]
    assert owner.source_start("/m/film.mp4") == 1800.0
    # Model a newer generation winning before its source anchor is installed.
    owner._load_generation += 1
    assert owner.source_start("/m/film.mp4") is None
    assert host.status()["source_start"] is None
