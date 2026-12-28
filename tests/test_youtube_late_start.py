"""A video that starts late is adopted; a stopped one is closed when it shows up (#9727)."""
import functools
import threading
import time

import pytest

import native_youtube as yt
import withdrawn_stop
from tests.test_youtube_slow_buffering import OTHER, VIDEO, _info, _launch, _room, _until


def test_a_video_that_starts_well_after_a_minute_is_adopted_not_loaded_over():
    result, ended, _ = _launch(lambda t: _info("PLAYING" if t >= 240.0 else "BUFFERING"))
    assert result and ended == 240.0


def test_a_tv_that_stops_answering_is_not_waited_for_the_whole_limit():
    result, ended, _ = _launch(lambda t: None if t >= 30.0 else _info("BUFFERING"))
    assert result is None and 60.0 <= ended <= 120.0


@pytest.fixture(autouse=True)
def _no_watch_left_behind(monkeypatch):
    """A watch outlives its test otherwise, and other tests look for its thread."""
    watches, follow = [], withdrawn_stop.LateWatch.follow

    def tracked(self, step):
        watches.append(self)
        follow(self, step)

    monkeypatch.setattr(withdrawn_stop.LateWatch, "follow", tracked)
    yield
    for watch in watches:
        watch.cancel()
    _until(lambda: not any(t.name == "sc-late-landing" for t in threading.enumerate()))


def _stopped_before_buffering(monkeypatch, before=None):
    """Play, then Stop while the TV still shows ``before``: our video is only on its way."""
    monkeypatch.setattr(withdrawn_stop, "LATE_POLL", 0.01)
    owner, port, tv, sent, quits = _room(monkeypatch)
    send = yt.launch.keywords["send"]

    def silent(cast, video):
        send(cast, video)
        tv[0] = before
        port.silent_sends.append(video)

    port.silent_sends = []

    monkeypatch.setattr(yt, "launch", functools.partial(yt.launch.func, send=silent))
    tv[0] = before
    assert owner.handle("play", {"media": yt.item(VIDEO)})["accepted"]
    _until(lambda: sent == [VIDEO])
    assert owner.handle("stop", {})["accepted"]
    _until(lambda: not owner.loading())
    assert quits == []
    return owner, port, tv, quits


def _settle():
    time.sleep(0.15)  # several polls of the watch


@pytest.mark.parametrize("state", ["BUFFERING", "PLAYING"])
def test_stop_before_buffering_closes_our_video_when_it_shows_up(monkeypatch, state):
    owner, _, tv, quits = _stopped_before_buffering(monkeypatch)
    tv[0] = _info(state)
    _until(lambda: quits)
    _settle()
    assert quits == [VIDEO] and owner.snapshot()["playback"]["owner"] is None


@pytest.mark.parametrize("theirs", [_info("PLAYING", OTHER), _info("BUFFERING", OTHER)])
def test_another_senders_video_ends_the_watch(monkeypatch, theirs):
    _, _, tv, quits = _stopped_before_buffering(monkeypatch)
    tv[0] = theirs
    _settle()
    tv[0] = _info("PLAYING")  # even our id later: the TV is theirs now
    _settle()
    assert quits == []


def test_the_same_video_already_playing_before_the_send_is_not_ours(monkeypatch):
    _, _, _, quits = _stopped_before_buffering(monkeypatch, before=_info("PLAYING"))
    _settle()
    assert quits == []


def test_a_new_load_ends_the_watch(monkeypatch):
    _, port, tv, quits = _stopped_before_buffering(monkeypatch)
    port._late.cancel()  # what every LOAD does before it sends
    tv[0] = _info("PLAYING")
    _settle()
    assert quits == []


def test_play_again_after_stop_is_not_closed_by_the_old_watch(monkeypatch):
    owner, port, tv, quits = _stopped_before_buffering(monkeypatch)
    assert owner.handle("play", {"media": yt.item(VIDEO)})["accepted"]
    _until(lambda: len(port.silent_sends) == 2)  # the old watch is over by the send
    tv[0] = _info("PLAYING")
    _until(lambda: not owner.loading())
    _settle()
    assert quits == []
