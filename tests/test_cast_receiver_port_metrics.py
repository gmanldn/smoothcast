"""#5601: every headless cast leaves one privacy-safe start-up and stall record.

The desktop path fed ``reliability_metrics``; the headless daemon never did, so the
session record stopped receiving entries. Values come from the receiver status
samples the port already observes: no new receiver I/O.
"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import cast_receiver_port


class Session:
    mode = "transcode"

    def __init__(self, fail=False, software=False):
        self.fail, self.used_software_fallback = fail, software

    def start_transcode(self, *args, **kwargs):
        if self.fail:
            raise RuntimeError("encoder refused")

    def stop(self, device, *, send_stop=True):
        return True


class Rig:
    def __init__(self, monkeypatch, plan):
        self.now = 100.0
        self.records = []
        sessions = iter(plan)
        self.port = cast_receiver_port.CastReceiverPort(
            "127.0.0.1:1", session_factory=lambda: Session(**next(sessions)))
        self.port._metrics_clock = lambda: self.now
        monkeypatch.setattr(self.port, "_connect", lambda: "Living Room TV")
        monkeypatch.setattr(cast_receiver_port.streamer, "ffprobe", lambda path: object())
        monkeypatch.setattr(cast_receiver_port.error_log, "log", lambda *a, **k: None)
        monkeypatch.setattr(cast_receiver_port.reliability_metrics, "append",
                            lambda summary, *a, **k: self.records.append(summary))

    def sample(self, state, after, active=True):
        self.now += after
        self.port.observe({"player_state": state, "current_time": 1.0}, active)


@pytest.fixture
def rig(monkeypatch):
    return lambda *plan: Rig(monkeypatch, plan or ({},))


def test_a_normal_cast_records_start_up_and_outcome(rig):
    r = rig({})
    assert r.port.load("/private/path/film.mp4")
    r.sample("BUFFERING", 0.5)
    r.sample("PLAYING", 0.7)       # first confirmed PLAYING 1.2 s after the accepted play
    r.sample("PLAYING", 3.0)
    r.port.stop()
    (summary,) = r.records
    assert summary["first_playing_ms"] == 1200
    assert summary["outcome"] == "stopped" and summary["mode"] == "transcode"
    assert summary["encoder"] == "hardware" and summary["rebuffer_count"] == 0
    assert summary["playing_ms"] == 3000 and summary["buffering_ms"] == 700


def test_a_software_encode_is_recorded_as_such(rig):
    r = rig({"software": True})
    r.port.load("a.mp4")
    r.port.stop()
    assert r.records[0]["encoder"] == "software"


def test_a_cast_that_never_starts_has_no_first_playing(rig):
    r = rig({})
    r.port.load("a.mp4")
    r.sample("BUFFERING", 0.0)
    r.now += 30.0                  # buffering for 30 s, never reaching PLAYING
    r.port.stop()
    assert r.records[0]["first_playing_ms"] is None
    assert r.records[0]["buffering_ms"] == 30000


def test_a_rebuffer_after_playing_is_counted_once(rig):
    r = rig({})
    r.port.load("a.mp4")
    r.sample("PLAYING", 1.0)
    r.sample("BUFFERING", 2.0)
    r.sample("BUFFERING", 2.0)
    r.sample("PLAYING", 1.0)
    r.port.stop()
    assert r.records[0]["rebuffer_count"] == 1
    assert r.records[0]["buffering_ms"] == 3000


def test_samples_of_a_stream_that_is_not_ours_are_ignored(rig):
    r = rig({})
    r.port.load("a.mp4")
    r.sample("PLAYING", 1.0, active=False)
    r.port.stop()
    assert r.records[0]["first_playing_ms"] is None


def test_a_refused_load_records_a_failed_attempt(rig):
    r = rig({"fail": True})
    assert r.port.load("a.mp4") is False
    (summary,) = r.records
    assert summary["outcome"] == "failed" and summary["first_playing_ms"] is None


def test_loading_another_item_closes_the_previous_record_as_replaced(rig):
    r = rig({}, {})
    r.port.load("a.mp4")
    r.sample("PLAYING", 1.0)
    r.port.load("b.mp4")
    assert [s["outcome"] for s in r.records] == ["replaced"]
    r.port.stop()
    assert [s["outcome"] for s in r.records] == ["replaced", "stopped"]


def test_a_finished_item_records_completed(rig):
    r = rig({})
    r.port.load("a.mp4")
    r.sample("PLAYING", 1.0)
    r.port.retire()
    assert r.records[0]["outcome"] == "completed"


def test_the_record_carries_no_path_title_or_receiver_identity(rig):
    r = rig({})
    r.port.load("/home/someone/secret title.mp4")
    r.port.stop()
    text = repr(r.records)
    for private in ("secret", "someone", "127.0.0.1", "Living Room"):
        assert private not in text


def test_an_unwritable_record_never_breaks_the_stop(rig, monkeypatch):
    r = rig({})
    monkeypatch.setattr(cast_receiver_port.reliability_metrics, "append",
                        lambda *a, **k: (_ for _ in ()).throw(OSError("disk full")))
    r.port.load("a.mp4")
    assert r.port.stop() is True


def play(r, *positions, every=5.0, state="PLAYING"):
    """The TV's answers, one every five seconds."""
    for position in positions:
        r.now += every
        r.port.observe({"player_state": state, "current_time": position,
                        "status_stamp": r.now}, True)


def test_a_picture_that_stands_still_while_the_tv_says_playing_is_a_rebuffer(rig):
    """31 December: 97 minutes with visible stalls recorded no rebuffer, because only a
    reported BUFFERING counted (#10650)."""
    r = rig({})
    r.port.load("a.mp4")
    play(r, 5, 10, 15)             # steady
    play(r, 17, 22, 27)            # three seconds lost, then steady again
    play(r, 27, 27, 30, 35, 40)    # twelve seconds lost across several reports: one stall
    r.port.stop()
    (summary,) = r.records
    assert summary["rebuffer_count"] == 2
    assert summary["buffering_ms"] == 15000 and summary["playing_ms"] == 35000
    assert summary["stall_ratio"] == 0.3


def test_each_stall_is_logged_with_its_time(rig, monkeypatch):
    r, lines = rig({}), []
    monkeypatch.setattr(cast_receiver_port.error_log, "log", lambda message, **_kw: lines.append(message))
    r.port.load("/private/film.mp4")
    play(r, 5, 7, 12, 17)
    r.sample("BUFFERING", 1.0)
    r.sample("BUFFERING", 1.0)
    assert lines == ["The TV stopped to buffer during playback (it reported playing).",
                     "The TV stopped to buffer during playback (it reported buffering)."]


@pytest.mark.parametrize("case", ["late answer", "moved back at the TV", "our seek", "paused",
                                  "same report again", "half speed", "small jitter"])
def test_ordinary_playback_is_not_called_a_rebuffer(rig, monkeypatch, case):
    r = rig({})
    r.port.load("a.mp4")
    play(r, 100, 105)
    if case == "late answer":      # the computer was busy: the next one is on time
        play(r, 110, every=8.0)
        play(r, 115, 117, every=2.0)
        play(r, 122)
    elif case == "moved back at the TV":
        play(r, 60, 65, 70)
    elif case == "our seek":
        monkeypatch.setattr(r.port, "_command", lambda *a: True)
        assert r.port.seek(107.0)
        play(r, 107, 112, 117)
    elif case == "paused":
        play(r, 106, 106, 106, state="PAUSED")
        play(r, 107, 112, 117)
    elif case == "same report again":  # a volume change delivers the cached status again
        for _ in range(3):
            r.now += 5
            r.port.observe({"player_state": "PLAYING", "current_time": 105, "status_stamp": 110.0}, True)
        play(r, 125, 130)
    elif case == "half speed":
        for position in (107.5, 110.0, 112.5):
            r.now += 5
            r.port.observe({"player_state": "PLAYING", "current_time": position,
                            "playback_rate": 0.5, "status_stamp": r.now}, True)
    else:
        play(r, 109.4, 114.9, 119.5, 125)
    r.port.stop()
    assert r.records[0]["rebuffer_count"] == 0 and r.records[0]["buffering_ms"] == 0


def test_a_stall_the_tv_reports_late_is_one_rebuffer(rig):
    r = rig({})
    r.port.load("a.mp4")
    play(r, 5, 5, 5)
    r.sample("BUFFERING", 1.0)
    r.sample("PLAYING", 1.0)
    r.port.stop()
    assert r.records[0]["rebuffer_count"] == 1


def preparation_timing_fixture(monkeypatch):
    r = Rig(monkeypatch, ({},))

    def resolve(media):
        r.now += 0.8
        return None

    def probe(path):
        r.now += 1.2
        return object()

    def connect():
        r.now += 0.5
        return "Living Room TV"

    r.port.bind_mesh_source(resolve)
    monkeypatch.setattr(cast_receiver_port.streamer, "ffprobe", probe)
    monkeypatch.setattr(r.port, "_connect", connect)
    return r


def test_startup_measurement_includes_resolution_probe_and_connection(monkeypatch):
    r = preparation_timing_fixture(monkeypatch)
    assert r.port.load("film.mp4")
    r.sample("PLAYING", 0.5)
    r.port.stop()
    (summary,) = r.records
    assert summary["first_playing_ms"] == 3000


@pytest.mark.parametrize("stage", ["resolve", "probe", "connect"])
def test_failed_preparation_is_recorded_once_without_false_readiness(rig, monkeypatch, stage):
    r = rig({})

    def fail(*args, **kwargs):
        r.now += 2
        raise RuntimeError("fixture refused")

    if stage == "resolve":
        r.port.bind_mesh_source(fail)
    elif stage == "probe":
        monkeypatch.setattr(cast_receiver_port.streamer, "ffprobe", fail)
    else:
        monkeypatch.setattr(r.port, "_connect", fail)
    assert not r.port.load("film.mp4")
    (summary,) = r.records
    assert summary["outcome"] == "failed"
    assert summary["first_playing_ms"] is None and summary["duration_ms"] == 2000


def test_failed_new_probe_does_not_finish_active_metrics(rig, monkeypatch):
    r = rig({})
    assert r.port.load("old.mp4")
    r.sample("PLAYING", 1)

    def fail(*args, **kwargs):
        raise RuntimeError("fixture refused")

    monkeypatch.setattr(cast_receiver_port.streamer, "ffprobe", fail)
    assert not r.port.load("new.mp4")
    assert [s["outcome"] for s in r.records] == ["failed"]
    r.port.stop()
    assert [s["outcome"] for s in r.records] == ["failed", "stopped"]
    assert r.records[-1]["first_playing_ms"] == 1000


def test_cancelled_preparation_is_interrupted_not_failed(rig):
    r = rig({})
    r.port.begin_load()
    r.port.cancel_load()
    assert not r.port.load("film.mp4")
    (summary,) = r.records
    assert summary["outcome"] == "interrupted" and summary["first_playing_ms"] is None


def test_recovery_position_uses_exact_loaded_hls_url_and_source_timeline():
    from types import SimpleNamespace
    from receiver_watch import RecoveryEvidence

    port = cast_receiver_port.CastReceiverPort("127.0.0.1:1")
    evidence = RecoveryEvidence("app-session", 7, "http://host/old.m3u8", 14.5)
    state = SimpleNamespace(mode="transcode", file="film.mp4", stream_url=evidence.content_id,
                            offset=20.0, duration=120.0, speed=2.0)
    port._session = SimpleNamespace(state=state)
    assert port.recovery_position("film.mp4", evidence) == 49.0
    assert port.recovery_position("another.mp4", evidence) is None
    state.stream_url = "http://host/replacement.m3u8"
    assert port.recovery_position("film.mp4", evidence) is None
    state.stream_url = evidence.content_id
    port.begin_load()
    assert port.recovery_position("film.mp4", evidence) is None


@pytest.mark.parametrize("rate,delta", [(0.5, 2.5), (0, 0), (True, 0), ("unknown", 0)])
def test_return_to_normal_speed_does_not_report_false_rebuffer(rig, rate, delta):
    r = rig({})
    assert r.port.load("a.mp4")
    play(r, 5, 10)
    for position in (10 + delta, 10 + 2 * delta):
        r.now += 5
        r.port.observe({"player_state": "PLAYING", "current_time": position,
                        "playback_rate": rate, "status_stamp": r.now}, True)
    play(r, 15 + 2 * delta, 20 + 2 * delta)
    r.port.stop()
    assert r.records[0]["rebuffer_count"] == 0
    assert r.records[0]["buffering_ms"] == 0
