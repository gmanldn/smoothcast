"""#10650: a cast that is held or refused leaves its reason in the log."""
from types import SimpleNamespace

import pytest

import error_log
import headless_portal as hp
from portal_errors import PortalRequestError
from test_headless_takeover import ANN, BOB, Rig
from test_link_cast_now import TARGET, Session, deliver_for


@pytest.fixture
def lines(monkeypatch):
    found = []
    monkeypatch.setattr(error_log, "log", lambda message, **_kw: found.append(message))
    return found


def room(rig):
    host = hp.HeadlessPortalHost(rig.owner, cfg={}, save=lambda cfg: None)
    rig.owner.on_change = None
    host._portal = SimpleNamespace(server=Session("guest"))
    host._portal_upload_path = lambda payload: payload["path"]
    host._portal_upload_target = lambda: {"target_id": "0" * 64, "active": False}
    return host


def test_a_cast_waiting_for_another_persons_is_logged_as_held(lines):
    rig = Rig()
    rig.cast(ANN, "/private/ann.mp4")
    assert not lines
    assert rig.cast(BOB, "/private/bob.mp4")["waiting"]
    assert lines == ["Cast held: another person's cast is starting or has just taken the TV; "
                     "it can take over in 10 s."]


def test_a_cast_without_a_receiver_says_why(lines):
    rig = Rig()
    rig.owner.detach()
    assert not rig.owner.handle("play", {"media": "/private/a.mp4"})["accepted"]
    assert lines == ["Cast refused: no_receiver_owner."]


def test_a_refused_press_and_a_refused_download_cast_say_why(lines):
    host = room(Rig())
    deliver_for(host, "/private/new.mp4", adder="guest", clicker="guest")  # the device has changed
    assert lines == ["Cast now refused (409): The playback device changed. Confirm Play to Device again."]
    with pytest.raises(PortalRequestError):
        host._portal_handle("queue_play", {"id": "gone", "_portal_auth_key": "guest", "cast_target": TARGET})
    assert lines[1:] == ["Cast refused (queue_play, 404): That queue item is no longer here"]
    assert not any("private" in line for line in lines)
