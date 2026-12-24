"""A receiver move never disturbs the playing cast or its source timeline (#9085).

No mid-cast move between receivers is wired (``follow_me`` has no caller): choosing another
receiver is refused until Stop, so the source is never stopped for an unconfirmed target.
"""
import pytest

import cast_contract
import cast_first_paint
import headless_owner
import headless_position
import headless_portal as hp
from portal_errors import PortalRequestError

TARGET = cast_contract.Device("Den TV", "192.168.0.32", 8009, "Google TV", "Google", "u-2")


class Receiver:
    def __init__(self, name, rate=1.0):
        self.name, self.rate, self.calls = name, rate, []
        self.clock = headless_position.StreamClock()

    def load(self, media, start=0.0):
        self.calls.append("load")
        self.clock.start(start, 7200.0, self.rate, confirmed=False)
        return True

    def playback_display(self, media):
        return self.clock.display()

    def duration_for(self, media):
        return 7200.0

    def stop(self):
        self.calls.append("stop")
        return True

    def pause(self): return True
    def resume(self): return True
    def seek(self, position): return True
    def set_volume(self, level): return True

    def close(self):
        self.calls.append("close")

    def view(self):
        return {"host": "192.168.0.31", "state": "PLAYING", "has_info": True, "active": True}


def _world(monkeypatch, rate):
    monkeypatch.setattr(headless_position.time, "monotonic", lambda: 100.0)
    source, made, work = Receiver("192.168.0.31:8009", rate), [], []

    def factory(address):
        made.append(Receiver(address))
        return made[-1]

    owner = headless_owner.HeadlessOwner(port=source, spawn=work.append)
    host = hp.HeadlessPortalHost(owner, cfg={}, save=lambda cfg: None,
                                 port_factory=factory, scan_source=lambda: ([TARGET], []))
    monkeypatch.setattr(host.receivers, "_cast", [TARGET])
    cast_first_paint.note(host, "/m/film.mp4", 7200.0)
    assert owner.handle("play", {"media": "/m/film.mp4", "start": 1800.0})["accepted"]
    return owner, host, source, made, work


def _timeline(host):
    status = host.status()
    return {key: status[key] for key in
            ("state", "position", "source_start", "duration", "rate", "receiver", "starting")}


@pytest.mark.parametrize("rate", [0.5, 2.0])
@pytest.mark.parametrize("loaded", [False, True], ids=["preparing", "playing"])
def test_refused_move_keeps_the_source_and_its_timeline(monkeypatch, rate, loaded):
    owner, host, source, made, work = _world(monkeypatch, rate)
    if loaded:
        work.pop()()
        source.clock.observe({"player_state": "PLAYING", "current_time": 60.0}, True)
        assert host.status()["position"] == 1800.0 + 60.0 * rate
        assert host.status()["rate"] == rate
    before, calls = _timeline(host), list(source.calls)
    assert before["source_start"] == 1800.0 and before["duration"] == 7200.0
    with pytest.raises(PortalRequestError) as refused:
        host.receivers.select("cast:192.168.0.32:8009")
    assert refused.value.status == 409
    assert owner.bound_port() is source and source.calls == calls
    assert _timeline(host) == before
    assert made[-1].calls == ["close"]  # the candidate is released, never loaded
