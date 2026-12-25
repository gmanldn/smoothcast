"""Headless retry resumes at the desktop's position, not 0:00 (#3631, #3062, #2007).

The desktop retries a failed cast at ``tracker.value()`` (``cast_recovery`` plan
position) and starts the transcode there (``start_transcode(media, offset)`` → ffmpeg
``-ss``); the HLS clock then restarts at zero. These tests drive the real
``CastReceiverPort``, ``ReceiverWatch`` and ``HeadlessOwner`` with fakes only.
"""
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import cast_receiver_port  # noqa: E402
import headless_owner as ho  # noqa: E402
import receiver_watch as rw  # noqa: E402
import streamer  # noqa: E402


def session_state(info, offset, speed):
    """The real record, so a field the port starts reading cannot go missing here."""
    return streamer.SessionState(file=str(info.path), mode="transcode", offset=offset,
                                 duration=info.duration, device="tv", title=info.path.name,
                                 speed=speed)


class Session:
    speed = 1.0

    def __init__(self, log):
        self.log, self.state = log, None

    def start_transcode(self, info, offset, **_kwargs):
        self.log.append(("start", offset))
        self.state = session_state(info, offset, self.speed)

    def progress(self):
        # The encoder is 10 s past source second 800, so that target sits in the live window.
        return SimpleNamespace(out_time=46.0 / self.speed + 10.0, done=False)

    def stop(self, device, *, send_stop=True):
        self.log.append(("stop", send_stop))


def make_port(monkeypatch, duration=3600.0):
    log, commands = [], []
    port = cast_receiver_port.CastReceiverPort("127.0.0.1:1", session_factory=lambda: Session(log))
    monkeypatch.setattr(port, "_connect", lambda: "dev")
    monkeypatch.setattr(port, "_device", "dev")
    monkeypatch.setattr(cast_receiver_port.streamer, "ffprobe",
                        lambda path: SimpleNamespace(path=path, duration=duration))
    monkeypatch.setattr(cast_receiver_port.castctl, "command",
                        lambda device, *args, **_kw: commands.append(args) or (True, ""))
    return port, log, commands


def playing(seconds, content="ours", state="PLAYING"):
    return {"player_state": state, "current_time": seconds, "content_id": content}


# -- the port: start offset, source clock, seek -------------------------------------------
def test_load_starts_the_transcode_at_the_requested_source_second(monkeypatch):
    port, log, _ = make_port(monkeypatch)
    assert port.load("a.mkv", 754.0)
    assert log == [("start", 754.0)]
    assert port.position() == 754.0  # nothing confirmed yet: the place it starts from
    assert port.load("b.mkv") and log[-1] == ("start", 0.0)  # a plain play still starts at 0


def test_receiver_time_maps_back_to_source_time_and_freezes_when_not_playing(monkeypatch):
    port, _, _ = make_port(monkeypatch)
    port.load("a.mkv", 754.0)
    port.observe(playing(10.0), True)
    assert port.position() == 764.0
    port.observe({"player_state": "OFFLINE"}, False)  # link gone: last confirmed second
    frozen = port.position()
    time.sleep(0.05)
    assert port.position() == frozen
    port.observe(playing(20.0, state="PAUSED"), True)
    paused = port.position()
    time.sleep(0.05)
    assert paused == port.position() == 774.0  # a paused stream never creeps forward


def test_a_sample_without_a_position_is_ignored(monkeypatch):
    port, _, _ = make_port(monkeypatch)
    port.load("a.mkv", 100.0)
    port.observe({"player_state": "PLAYING"}, True)
    port.observe(playing(float("nan")), True)
    assert port.position() == 100.0


def test_missing_duration_does_not_prevent_recovery_position(monkeypatch):
    port, _, _ = make_port(monkeypatch, duration=0.0)
    assert port.load("a.mkv", 100.0)
    port.observe(playing(10.0), True)
    assert port.position() == 110.0
    assert port.duration() is None


def test_seek_is_source_time_on_a_resumed_stream(monkeypatch):
    port, log, commands = make_port(monkeypatch)
    owner = ho.HeadlessOwner(port=port)
    assert owner._play(port, "a.mkv", start=754.0)["accepted"]
    assert port.playback_display("a.mkv") is not None  # the fake session is this item's
    assert owner.handle("seek", {"position": 800.0})["accepted"]
    assert commands[-1] == ("seek", "46.0")  # inside the stream
    assert owner.handle("seek", {"position": 100.0})["accepted"]
    assert log[-1] == ("start", 100.0)  # before it: a new LOAD under the same owner
    assert owner.handle("seek", {"position": 130.0})["accepted"]
    assert commands[-1] == ("seek", "30.0")


@pytest.mark.parametrize("speed", [0.5, 2.0])
def test_seek_and_position_map_between_stream_and_source_seconds_at_any_rate(monkeypatch, speed):
    monkeypatch.setattr(Session, "speed", speed)
    port, _log, commands = make_port(monkeypatch)
    owner = ho.HeadlessOwner(port=port)
    assert owner._play(port, "a.mkv", start=754.0)["accepted"]
    assert owner.handle("seek", {"position": 800.0})["accepted"]
    assert commands[-1] == ("seek", str(46.0 / speed))
    assert port.position() == 800.0  # the acknowledged target, before any sample
    port.observe(playing(100.0), True)
    assert port.position() == 754.0 + 100.0 * speed


def test_stop_and_retire_drop_the_position(monkeypatch):
    port, _, _ = make_port(monkeypatch)
    port.load("a.mkv", 60.0)
    port.retire()
    assert port.position() is None and port.duration() is None


# -- the status watch only feeds our stream ---------------------------------------------
def test_watch_samples_only_our_content_and_freezes_on_an_outcome():
    events, samples = [], []
    watch = rw.ReceiverWatch(events.append)
    watch.on_sample = lambda info, active: samples.append((info.get("current_time"), active))
    watch.feed(playing(500.0, content="theirs"))  # before our LOAD: the baseline
    watch.arm("a")
    watch.feed(playing(500.0, content="theirs"))  # still the other app
    assert samples == []
    watch.feed(playing(1.0))  # our content plays
    watch.feed({"player_state": "UNKNOWN", "current_time": 99.0, "content_id": "ours"})
    watch.feed(playing(2.0))
    watch.feed(playing(3.0, content="theirs"))  # taken over: an outcome, frozen not moved
    assert samples == [(1.0, True), (2.0, True), (3.0, False)]
    assert [e.kind for e in events] == [rw.LOST]


# -- the owner: recovery retries where playback stopped ------------------------------------
class ResumingReceiver:
    name = "tv"

    def __init__(self):
        self.calls, self.ok, self.place = [], True, None

    def load(self, media, start=0.0):
        self.calls.append(("load", media, start))
        return self.ok

    def position(self):
        return self.place

    def duration(self):
        return 3600.0

    def stop(self): return True
    def pause(self): return True
    def resume(self): return True
    def seek(self, position): return True
    def set_volume(self, level): return True


class Status:
    def __init__(self, on_event):
        self.on_event, self.on_sample = on_event, None

    def observe_samples(self, on_sample): self.on_sample = on_sample
    def arm(self, item, *, generation=None): pass
    def disarm(self): pass
    def start(self, device): pass
    def close(self): pass


def test_a_lost_stream_is_retried_at_its_last_confirmed_second():
    r, made = ResumingReceiver(), []
    o = ho.HeadlessOwner(port=r, status=lambda cb: made.append(Status(cb)) or made[-1])
    assert o.handle("play", {"media": "a"})["accepted"] and r.calls == [("load", "a", 0.0)]
    r.place = 754.0
    made[0].on_event(rw.WatchEvent(rw.LOST, "a", "The receiver stopped answering."))
    offer = o.recovery_offer()
    assert offer["kind"] == "retry"
    assert o.recover(offer["token"]) is None
    assert r.calls[-1] == ("load", "a", 754.0)


def test_a_failed_resume_offers_the_same_place_again():
    r = ResumingReceiver()
    made = []
    o = ho.HeadlessOwner(port=r, status=lambda cb: made.append(Status(cb)) or made[-1])
    o.handle("play", {"media": "a"})
    r.place = 300.0
    made[0].on_event(rw.WatchEvent(rw.LOST, "a", "The receiver stopped answering."))
    r.ok, r.place = False, None  # the retried stream never started: nothing confirmed
    planned, real = [], o.recovery.failed
    o.recovery.failed = lambda *a, **k: planned.append(k["position"]) or real(*a, **k)
    assert o.recover(o.recovery.pending.token)  # refused again by the TV
    assert r.calls[-1] == ("load", "a", 300.0)
    assert planned == [300.0]  # planned at the requested place, never 0:00


def test_status_samples_reach_the_current_port():
    r, made, seen = ResumingReceiver(), [], []
    r.observe = lambda info, active: seen.append((info, active))
    ho.HeadlessOwner(port=r, status=lambda cb: made.append(Status(cb)) or made[-1])
    made[0].on_sample({"current_time": 5.0}, True)
    assert seen == [({"current_time": 5.0}, True)]


def test_async_recover_queues_an_offset_for_only_the_failed_item():
    r, made, work = ResumingReceiver(), [], []
    o = ho.HeadlessOwner(port=r, spawn=work.append,
                         status=lambda cb: made.append(Status(cb)) or made[-1])
    assert o.handle("play", {"media": "a"})["accepted"]
    work.pop(0)()
    r.place = 321.0
    made[0].on_event(rw.WatchEvent(rw.LOST, "a", "The receiver stopped answering."))
    work.pop(0)()
    assert o.recover(o.recovery_offer()["token"]) is None
    work.pop(0)()
    assert r.calls == [("load", "a", 0.0), ("load", "a", 321.0)]


def test_next_starts_at_zero():
    r = ResumingReceiver()
    o = ho.HeadlessOwner(port=r)
    for item in ("a", "b"):
        o.handle("queue.add", {"media": item})
    o.handle("play", {"media": "a"})
    r.place = 900.0  # a position on the old item never carries to the next one
    assert o.step(1)["accepted"]
    assert r.calls[-1] == ("load", "b", 0.0)



def test_explicit_start_reaches_the_load():
    receiver = ResumingReceiver()
    owner = ho.HeadlessOwner(port=receiver)
    assert owner.handle("play", {"media": "resume.mkv", "start": 420.0})["accepted"]
    assert receiver.calls == [("load", "resume.mkv", 420.0)]
