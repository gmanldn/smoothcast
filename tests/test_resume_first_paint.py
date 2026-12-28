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


def test_repeated_restarts_publish_only_the_latest_requested_origin():
    owner, host, work = _world()
    for start in (1800.0, 2400.0, 600.0):
        assert owner.handle("play", {"media": "/m/film.mp4", "start": start})["accepted"]
        status = host.status()
        assert (status["source_start"], status["position"], status["duration"]) == (start, start, 7200.0)
    work.pop()()  # one worker drains only the newest intent
    settled = host.status()
    assert (settled["source_start"], settled["position"]) == (600.0, 602.0)


def test_same_file_name_with_a_new_identity_never_inherits_the_origin():
    owner, host, _ = _world()
    cast_first_paint.note(host, "/other/film.mp4", 5400.0)
    assert owner.handle("play", {"media": "/m/film.mp4", "start": 1800.0})["accepted"]
    assert owner.handle("play", {"media": "/other/film.mp4"})["accepted"]
    status = host.status()
    assert (status["source_start"], status["position"], status["duration"]) == (0.0, 0.0, 5400.0)
    assert owner.source_start("/m/film.mp4") is None


def test_failed_restart_offers_the_same_origin_and_one_retry_restores_it():
    owner, host, work = _world()
    receiver = owner.bound_port()
    receiver.load = lambda media, start=0.0: False
    assert owner.handle("play", {"media": "/m/film.mp4", "start": 1800.0})["accepted"]
    assert host.status()["duration"] == 7200.0  # the page polls while it prepares
    work.pop()()
    failed = host.status()
    assert not failed["active"] and failed["source_start"] is None
    assert owner.recovery.pending.position == 1800.0  # never a retry from 0:00
    token = failed["cast_recovery"]["token"]
    assert owner.recover(token) is None
    retrying = host.status()
    assert (retrying["source_start"], retrying["position"], retrying["duration"]) == (1800.0, 1800.0, 7200.0)
    assert retrying["duration_provisional"] and not retrying["can_seek"]  # not yet reconfirmed
    assert owner.recover(token)  # a repeated or stale click starts nothing
    assert len(work) == 1


def test_superseded_failing_load_cannot_move_the_newer_timeline():
    owner, host, work = _world()
    receiver = owner.bound_port()
    loads = []

    def load(media, start=0.0):
        loads.append(start)
        if start != 1800.0:
            receiver.start = start
            return True
        assert owner.handle("play", {"media": "/m/film.mp4", "start": 2400.0})["accepted"]
        return False  # the old LOAD fails after the newer one was accepted

    receiver.load = load
    assert owner.handle("play", {"media": "/m/film.mp4", "start": 1800.0})["accepted"]
    work.pop()()
    status = host.status()
    assert loads == [1800.0, 2400.0]
    assert (status["source_start"], status["position"]) == (2400.0, 2402.0)
    assert status["cast_recovery"] is None and not status["last_error"]


def test_a_kept_length_never_crosses_to_another_file():
    owner, host, work = _world()
    assert owner.handle("play", {"media": "/m/film.mp4", "start": 1800.0})["accepted"]
    assert host.status()["duration"] == 7200.0
    assert owner.handle("play", {"media": "/other/film.mp4"})["accepted"]
    assert host.status()["duration"] == 0.0  # unknown stays unknown


def test_stop_forgets_the_kept_length():
    owner, host, work = _world()
    assert owner.handle("play", {"media": "/m/film.mp4", "start": 1800.0})["accepted"]
    assert host.status()["duration"] == 7200.0
    assert owner.handle("stop", {})["accepted"]
    work.pop()()
    assert not host.status()["active"]
    assert owner.handle("play", {"media": "/m/film.mp4"})["accepted"]
    assert host.status()["duration"] == 0.0  # the file may have changed: unknown again
