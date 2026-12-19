"""#3062: one-click failure recovery on the web room, GUI-free rules plus controller wiring."""
from __future__ import annotations

from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import actions
import portal_commands
import portal_status_view
import web_recovery
from test_cast_retry_action import fail, make_window


def failed_window(message="Receiver is offline"):
    w = make_window()
    fail(w, message)
    w._cast_feedback = {"receiver": "Living Room", "state": "failed", "message": message}
    return w


def test_offer_is_public_view_without_path():
    w = failed_window()
    offer = w._retry.web_offer()
    assert offer["kind"] == "retry" and offer["label"] == "Try again" and "path" not in offer
    assert portal_status_view._recovery_offer(w) == offer


def test_web_recover_reenters_normal_cast_path_once():
    w = failed_window()
    token = w._retry.web_offer()["token"]
    assert w._retry.web_recover(token) is None
    w._cast_path.assert_called_once_with(Path("/media/film.mkv"), 125.0)
    assert w._retry.web_recover(token) == web_recovery.STALE  # one click, one attempt
    assert w._retry.web_offer() is None


def test_convert_and_other_receiver_options():
    w = failed_window("probe timed out")
    assert w._retry.web_offer()["kind"] in ("retry", "alternate_encoding")
    other = make_window()
    fail(other, "No supported format for this receiver")
    offer = other._retry.web_offer()
    assert offer["kind"] == "alternate_target" and offer["device"] == "Kitchen"
    assert other._retry.web_recover(offer["token"]) is None
    assert other.cfg["device"] == "Kitchen"


@pytest.mark.parametrize("state", [dict(busy=True), dict(session=SimpleNamespace(active=lambda: True))])
def test_no_offer_and_no_run_while_other_work_is_active(state):
    w = failed_window()
    token = w._retry.web_offer()["token"]
    for key, value in state.items():
        setattr(w, key, value)
    assert w._retry.web_offer() is None
    assert "not retrying" in w._retry.web_recover(token)
    w._cast_path.assert_not_called()


def test_stale_token_and_newer_failure_refused():
    w = failed_window()
    old = w._retry.web_offer()["token"]
    fail(w)
    assert w._retry.web_recover(old) == web_recovery.STALE
    assert w._retry.web_recover(999) == web_recovery.STALE


def test_no_offer_without_failed_feedback():
    w = failed_window()
    w._cast_feedback = {"receiver": "Living Room", "state": "confirmed"}
    assert portal_status_view._recovery_offer(w) is None


def test_recover_is_a_fenced_registered_action_with_validated_token():
    assert "recover" in actions.ENVELOPE_ACTIONS
    assert portal_commands._payload("recover", {"token": 3}) == {"token": 3}
    for bad in ({}, {"token": "1"}, {"token": True}, {"token": 0}, {"token": 2**40}):
        with pytest.raises(portal_commands.CommandError):
            portal_commands._payload("recover", bad)


def test_room_page_renders_and_sends_the_recovery_offer():
    import portal
    import portal_page_js
    page = portal._page().decode("utf-8")
    assert 'id="recoverCast"' in page
    script = portal_page_js.JS
    assert "s.cast_recovery" in script
    assert 'act("recover",undefined,{token})' in script
