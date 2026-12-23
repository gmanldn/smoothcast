"""The daemon's restart_scope handling (#3393, #2007)."""
from __future__ import annotations

import threading

import headless_owner
import headless_restart
import local_api
import sc_core
import sc_core_steps


class Rx:
    name = "fake"

    def __init__(self) -> None:
        self.calls: list[str] = []

    def load(self, media):
        self.calls.append("load")
        return True

    def stop(self):
        self.calls.append("stop")
        return True

    pause = resume = lambda self: True
    seek = set_volume = lambda self, _value: True


def _playing():
    rx = Rx()
    owner = headless_owner.HeadlessOwner(port=rx)
    assert owner.handle("play", {"media": "/m/a.wav"})["accepted"] is True
    return owner, rx


def test_scope_none_is_accepted_and_leaves_live_playback_alone():
    owner, rx = _playing()
    reply = headless_restart.restart(owner, "none")
    assert reply == {"accepted": True, "command": "restart", "scope": "none", "restarting": False}
    assert rx.calls == ["load"]
    assert owner.room.snapshot()["playback"]["status"] == "playing"


def test_scope_core_never_interrupts_a_live_cast():
    owner, rx = _playing()
    assert headless_restart.restart(owner, "core") == {
        "accepted": False, "reason": "live_cast", "command": "restart"}
    assert rx.calls == ["load"]


def test_scope_core_when_idle_is_refused_honestly_and_unknown_scopes_are_bad():
    owner = headless_owner.HeadlessOwner(port=Rx())
    assert headless_restart.restart(owner, "core")["reason"] == "core_restart_unavailable"
    assert headless_restart.restart(owner, "everything")["reason"] == "bad_arguments"


def test_the_scopes_match_the_update_classifier():
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "setup"))
    import restart_scope
    assert (headless_restart.SCOPE_NONE, headless_restart.SCOPE_CORE) == (
        restart_scope.SCOPE_NONE, restart_scope.SCOPE_CORE)


def test_local_api_validates_restart_and_the_handler_routes_it():
    assert local_api.parse_request({"v": 1, "cmd": "restart", "args": {"scope": "none"}})[:2] == (
        "restart", {"scope": "none"})
    assert local_api.parse_request({"v": 1, "cmd": "restart", "args": {}})["ok"] is False
    owner, rx = _playing()
    core = sc_core.ScCore(ports=sc_core_steps.make_ports(threading.Event())).start()
    try:
        handle = sc_core_steps.make_handler(core, owner)
        assert handle("restart", {"scope": "none"})["accepted"] is True
        assert rx.calls == ["load"]
    finally:
        core.stop()
