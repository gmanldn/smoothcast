"""#9793 guest transcript polls stay off the owner queue; a bad op is a 400."""
import threading
from types import SimpleNamespace

import pytest

import headless_portal_ops
import portal_transcript
import subtitle_asr
import subtitle_engine


def _host(tmp_path):
    engine = subtitle_engine.SpeechEngine()
    engine._folder = lambda: tmp_path
    cues = subtitle_asr.CueSession("/film.mkv")
    cues.cues = [subtitle_asr.Cue(0.0, 5.0, "hello")]
    engine._item, engine._cues = "/film.mkv", cues
    host = headless_portal_ops.HeadlessOpsMixin.__new__(headless_portal_ops.HeadlessOpsMixin)
    host._speech, host._closing = engine, False
    host.owner = SimpleNamespace(playback_display=lambda _item: (1.0, 60.0, "PLAYING"))
    return host, engine


def _busy_scheduler():
    return SimpleNamespace(idle_add=lambda _run: pytest.fail("a guest poll joined the owner queue"))


def test_guest_status_is_answered_beside_the_owner_queue(tmp_path):
    host, _engine = _host(tmp_path)
    answer = host.dispatch(_busy_scheduler())("transcript", {"op": "status", "_portal_host": False})
    assert answer["line"] == "hello" and answer["can_control"] is False
    assert answer["tv_wanted"] is False


def test_host_status_still_goes_through_the_owner(tmp_path):
    host, _engine = _host(tmp_path)
    queued = threading.Event()

    def idle_add(_run):
        queued.set()
        raise OSError("owner")

    with pytest.raises(OSError):
        host.dispatch(SimpleNamespace(idle_add=idle_add))("transcript", {"op": "status", "_portal_host": True})
    assert queued.is_set()


def test_a_reader_off_the_owner_never_ends_the_transcript(tmp_path):
    _host_, engine = _host(tmp_path)
    assert engine.view("/other.mkv", 1.0, discard=False)["line"] == ""
    assert engine.item == "/film.mkv"


@pytest.mark.parametrize("op", [[], {}, ["status"]])
def test_a_non_string_op_is_a_bad_request(op):
    errors = []
    handler = SimpleNamespace(
        server=SimpleNamespace(session_participant=lambda _t: "guest", _session_key=lambda _t: "key"),
        _cookie_token=lambda: "token", _error=lambda status, _message: errors.append(status))
    portal_transcript.respond(handler, {"op": op})
    assert errors == [400]
