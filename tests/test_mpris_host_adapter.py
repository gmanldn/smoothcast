"""MPRIS HostAdapter over HeadlessOwner (GTK-free, fake receiver and fake bus only)."""
import subprocess
import sys
from pathlib import Path

import headless_owner as ho
import mpris_host_adapter as mha
import mpris_service as ms

SRC = Path(__file__).resolve().parents[1] / "src"


class Receiver:
    name = "fake-tv"

    def __init__(self):
        self.calls = []

    def _do(self, *call):
        self.calls.append(call)
        return True

    def load(self, media): return self._do("load", media)
    def pause(self): return self._do("pause")
    def resume(self): return self._do("resume")
    def stop(self): return self._do("stop")
    def seek(self, position): return self._do("seek", position)
    def set_volume(self, level): return self._do("volume", level)


def make(items=("a.mp4", "b.mp4", "c.mp4")):
    r = Receiver()
    o = ho.HeadlessOwner(port=r)
    for i in items:
        o.handle("queue.add", {"media": i})
    return o, r, mha.HostAdapter(o)


def test_owner_step_moves_through_queue_and_refuses_edges():
    o, r, _ = make()
    assert o.step(1)["reason"] == "not_playing"
    o.handle("play", {"media": "b.mp4"})
    assert o.step(1)["accepted"] and o.snapshot()["playback"]["item"] == "c.mp4"
    assert o.step(1)["reason"] == "no_such_item"
    assert o.step(-1)["accepted"] and o.step(-1)["accepted"]
    assert o.snapshot()["playback"]["item"] == "a.mp4"
    assert o.step(-1)["reason"] == "no_such_item"
    assert [c for c in r.calls if c[0] == "load"] == [
        ("load", "b.mp4"), ("load", "c.mp4"), ("load", "b.mp4"), ("load", "a.mp4")]


def test_owner_step_receiver_rejection_follows_the_play_failure_path():
    """step shares play's ordered LOAD (#3343): a rejected LOAD releases ownership
    (never held for media that did not start) and reports why, like a rejected play."""
    o, r, _ = make()
    o.handle("play", {"media": "a.mp4"})
    r.load = lambda media: False
    assert o.step(1)["reason"] == "receiver_rejected"
    playback = o.snapshot()["playback"]
    assert (playback["owner"], playback["status"], playback["item"]) == (None, "idle", None)
    assert o.last_error == "The receiver did not accept the media."


def test_commands_map_to_owner():
    o, r, a = make()
    a.play()  # nothing playing: starts the first queued item
    assert o.snapshot()["playback"]["status"] == "playing"
    a.pause()
    assert o.snapshot()["playback"]["status"] == "paused"
    a.play()
    assert o.snapshot()["playback"]["status"] == "playing"
    a.play_pause()
    assert o.snapshot()["playback"]["status"] == "paused"
    a.play_pause()
    a.next()
    assert o.snapshot()["playback"]["item"] == "b.mp4"
    a.previous()
    assert o.snapshot()["playback"]["item"] == "a.mp4"
    a.seek_to(12.5)
    a.set_volume(0.4)
    a.stop()
    assert o.snapshot()["playback"]["owner"] is None
    assert [c[0] for c in r.calls][-3:] == ["seek", "volume", "stop"]
    assert ("seek", 12.5) in r.calls and ("volume", 0.4) in r.calls


def test_refused_commands_never_raise():
    a = mha.HostAdapter(ho.HeadlessOwner())  # no receiver
    for call in (a.play, a.pause, a.play_pause, a.stop, a.next, a.previous):
        call()
    a.seek_to(3)
    a.set_volume(1.0)


def test_snapshot_reflects_owner_state():
    o, _, a = make(("/m/a.mp4", "/m/b.mp4", "/m/c.mp4"))
    idle = a.snapshot()
    assert idle.playback_status == "Stopped" and not idle.can_pause and idle.can_play
    o.handle("play", {"media": "/m/b.mp4"})
    snap = a.snapshot()
    assert snap.playback_status == "Playing" and snap.title == "b.mp4"
    assert snap.can_pause and snap.can_seek and snap.can_go_next and snap.can_go_previous
    o.handle("pause", {})
    assert a.snapshot().playback_status == "Paused"


def test_no_receiver_cannot_play():
    snap = mha.HostAdapter(ho.HeadlessOwner()).snapshot()
    assert not snap.can_play and snap.playback_status == "Stopped"


def test_start_with_fake_bus_round_trip():
    o, _, a = make()

    class Bus:
        def publish(self, service): self.service = service
        def emit_properties_changed(self, *args): pass
        def close(self): pass

    try:
        service = ms.start(ms.Ports(state=a, commands=a), bus=Bus())
        assert service is not None
        service.invoke("org.mpris.MediaPlayer2.Player", "Play")
        assert o.snapshot()["playback"]["status"] == "playing"
    finally:
        ms.stop()


def test_module_does_not_import_gi():
    code = ("import sys; sys.modules['gi']=None; sys.path.insert(0, %r);"
            "import mpris_host_adapter" % str(SRC))
    subprocess.run([sys.executable, "-c", code], check=True)
