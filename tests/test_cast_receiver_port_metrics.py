"""#5601: every headless cast leaves one privacy-safe start-up and stall record.

The desktop path fed ``reliability_metrics``; the headless daemon never did, so the
session record stopped receiving entries. Values come from the receiver status
samples the port already observes: no new receiver I/O.
"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import cast_receiver_port  # noqa: E402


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
