"""Literal-value guards for the low-end capacity policy (#428 vehicle; module from #515).

A single-mutant sweep found thresholds, cache bounds and defaults that no test
pinned with literal numbers: the 0..10000 speed range, the 2048-byte cache
limit, the 30-day and 2-hour lifetimes, the 1.3x headroom and the auto-quality
default.
"""
from __future__ import annotations

import json
import logging
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import low_end_policy as low  # noqa: E402

KEY = "machine-1"
DAY = 24 * 3600


def _write(path, *, schema=1, machine=KEY, at=1000.0, fps=40.0, pad_to=None):
    text = json.dumps({"schema": schema, "machine": machine, "at": at, "fps": fps})
    if pad_to is not None:
        text += " " * (pad_to - len(text.encode()))
    path.write_text(text, encoding="utf-8")
    return path


@pytest.mark.parametrize(("value", "expected"), [
    (0, None), (-1, None), (0.001, 0.001), (1, 1.0), (9999.9, 9999.9), (10000, None),
    (float("inf"), None), (float("nan"), None), (True, None), ("40", None), (None, None)])
def test_speed_range_is_open_zero_to_ten_thousand(value, expected):
    assert low._valid_fps(value) == expected


def test_cache_file_size_limit_is_2048_bytes_inclusive(tmp_path):
    ok = _write(tmp_path / "ok.json", pad_to=2048)
    assert ok.stat().st_size == 2048 and low._record(ok, KEY, now=1001.0) is not None
    big = _write(tmp_path / "big.json", pad_to=2049)
    assert big.stat().st_size == 2049 and low._record(big, KEY, now=1001.0) is None


@pytest.mark.parametrize("bad", [dict(schema=2), dict(schema=0), dict(machine="other"), dict(at="1000"), dict(fps=0),
                                 dict(fps="fast"), dict(fps=10000)])
def test_record_with_any_wrong_field_is_ignored(tmp_path, bad):
    assert low._record(_write(tmp_path / "c.json", **bad), KEY, now=1001.0) is None


def test_a_good_measurement_lives_thirty_days_and_a_failed_one_two_hours(tmp_path):
    good = _write(tmp_path / "g.json", at=1000.0, fps=40.0)
    assert low._record(good, KEY, now=1000.0 + 30 * DAY) is not None
    assert low._record(good, KEY, now=1000.0 + 30 * DAY + 1) is None
    failed = _write(tmp_path / "f.json", at=1000.0, fps=None)
    assert low._record(failed, KEY, now=1000.0 + 7200) is not None
    assert low._record(failed, KEY, now=1000.0 + 7201) is None


def test_a_record_from_the_future_or_the_same_instant(tmp_path):
    path = _write(tmp_path / "t.json", at=1000.0)
    assert low._record(path, KEY, now=1000.0) is not None
    assert low._record(path, KEY, now=999.0) is None


def test_persist_writes_the_documented_record_and_refuses_bad_speeds(tmp_path):
    path = tmp_path / "p.json"
    assert low.persist(41.5, path=path, identity=KEY, now=123.0)
    stored = json.loads(path.read_text())
    assert {k: stored[k] for k in ("schema", "machine", "fps", "at")} == {
        "schema": 1, "machine": KEY, "fps": 41.5, "at": 123.0}
    assert low.cached_speed(path, identity=KEY, now=124.0) == 41.5
    assert low.persist(None, path=path, identity=KEY, now=125.0)
    assert json.loads(path.read_text())["fps"] is None
    assert low.persist(float("inf"), path=path, identity=KEY, now=126.0) is False
    assert json.loads(path.read_text())["at"] == 125.0


@pytest.mark.parametrize(("speed", "fps", "expected"), [
    (39.0, 30.0, "balanced"), (38.99, 30.0, "saver"),
    (39.0, 60.0, "balanced"), (38.99, 60.0, "saver"),          # output is capped at 30 fps
    (31.3, 24.0, "balanced"), (31.1, 24.0, "saver"),
    (39.0, 0, "balanced"), (38.99, -5, "saver"), (39.0, float("nan"), "balanced"), (38.99, "x", "saver"),
    (None, 30.0, "saver"), (0, 30.0, "saver"), (float("inf"), 30.0, "saver")])
def test_tier_threshold_is_one_point_three_times_the_output_rate(speed, fps, expected):
    assert low.choose_tier(speed, SimpleNamespace(fps=fps)) == expected
    assert low.choose_tier(39.0, object()) == "balanced"       # no fps attribute: 30 fps


def test_auto_quality_is_the_default_and_manual_choices_win(tmp_path):
    cache = tmp_path / "q.json"
    low.persist(100.0, path=cache, identity=KEY, now=1.0)
    clip = SimpleNamespace(fps=30.0, is_audio_only=False)
    import time
    real = time.time
    time.time = lambda: 2.0
    try:
        assert low.effective_quality({}, clip, path=cache, identity=KEY) == "balanced"
        slow = tmp_path / "s.json"
        low.persist(5.0, path=slow, identity=KEY, now=1.0)
        assert low.effective_quality({}, clip, path=slow, identity=KEY) == "saver"       # auto, no setting
        assert low.effective_quality({"quality": "high", "quality_auto": False}, clip, path=slow, identity=KEY) == "high"
        assert low.effective_quality({"quality": "weird", "quality_auto": False}, clip, path=slow, identity=KEY) == "balanced"
        audio = SimpleNamespace(fps=30.0, is_audio_only=True)
        assert low.effective_quality({"quality": "saver"}, audio, path=cache, identity=KEY) == "saver"
        assert low.effective_quality({"quality": "weird"}, audio, path=cache, identity=KEY) == "balanced"
        assert low.effective_quality({"quality": "saver"}, object(), path=cache, identity=KEY) == "balanced"
    finally:
        time.time = real


def test_probe_children_run_at_low_priority_and_text_decoding_follows_the_flag(monkeypatch):
    seen = {}

    class Child:
        returncode = 3
        def communicate(self, timeout=None):
            return b"out\xff", b"err"
        def kill(self):
            seen["killed"] = True

    def popen(args, **kwargs):
        seen["kwargs"] = kwargs
        return Child()

    monkeypatch.setattr(low.subprocess, "Popen", popen)
    monkeypatch.setattr(low.process_priority, "launch_kwargs", lambda flag: seen.setdefault("launch", flag) and {"marker": 1})
    monkeypatch.setattr(low.process_priority, "lower", lambda child, flag: seen.setdefault("lower", flag))
    done = low._priority_runner(["x"], capture_output=True, text=True, timeout=5)
    assert seen["launch"] is True and seen["lower"] is True and seen["kwargs"]["marker"] == 1
    assert (done.returncode, done.stdout, done.stderr) == (3, "out�", "err")
    raw = low._priority_runner(["x"], capture_output=True, text=False, timeout=5)
    assert (raw.stdout, raw.stderr) == (b"out\xff", b"err")


class _Future:
    def add_done_callback(self, fn):
        self.callback = fn


class _Runtime:
    def __init__(self, accept=True, run=True):
        self.accept, self.run = accept, run
        self.work = None

    def scope(self, deadline=None):
        self.deadline = deadline
        return "scope"

    def submit(self, lane, scope, work):
        if not self.accept:
            return None
        self.lane = lane
        if self.run:
            work(scope)
        return _Future()


def test_probe_failure_is_cached_as_failed_logged_and_releases_the_worker(monkeypatch, tmp_path, caplog):
    runtime = _Runtime()
    monkeypatch.setattr(low.task_runtime, "shared", lambda: runtime)
    monkeypatch.setattr(low, "_running", False)

    def boom(**kwargs):
        raise RuntimeError("no ffmpeg")

    monkeypatch.setattr(low.benchmark, "run_probe", boom)
    path = tmp_path / "probe.json"
    with caplog.at_level(logging.WARNING):
        assert low.schedule_probe(enabled=True, path=path, identity=KEY) is True
    assert runtime.lane == "cpu" and runtime.deadline == 50.0
    assert json.loads(path.read_text())["fps"] is None
    assert any("RuntimeError" in r.getMessage() for r in caplog.records)
    assert low._running is False
    assert low.schedule_probe(enabled=True, path=path, identity=KEY) is False      # fresh failure is not retried
    assert low.schedule_probe(enabled=False, path=tmp_path / "x.json", identity=KEY) is False


def test_a_rejected_submission_releases_the_single_worker_slot(monkeypatch, tmp_path):
    monkeypatch.setattr(low.task_runtime, "shared", lambda: _Runtime(accept=False))
    monkeypatch.setattr(low, "_running", False)
    assert low.schedule_probe(enabled=True, path=tmp_path / "r.json", identity=KEY) is False
    assert low._running is False


def test_only_one_probe_runs_at_a_time(monkeypatch, tmp_path):
    runtime = _Runtime(run=False)
    monkeypatch.setattr(low.task_runtime, "shared", lambda: runtime)
    monkeypatch.setattr(low, "_running", False)
    assert low.schedule_probe(enabled=True, path=tmp_path / "a.json", identity=KEY) is True
    assert low._running is True
    assert low.schedule_probe(enabled=True, path=tmp_path / "b.json", identity=KEY) is False
    monkeypatch.setattr(low, "_running", False)


def test_a_sub_one_fps_source_is_judged_at_its_own_rate_not_replaced_by_30():
    clip = SimpleNamespace(fps=0.5)
    assert low.choose_tier(1.0, clip) == "balanced"      # needs only 0.65
    assert low.choose_tier(0.6, clip) == "saver"


def test_state_path_is_a_fixed_file_in_the_cache_directory(monkeypatch, tmp_path):
    monkeypatch.setattr(low.paths, "cache_dir", lambda: tmp_path)
    assert low.state_path() == tmp_path / "low-end-probe.json"


def test_machine_key_is_a_stable_opaque_digest_of_the_hardware_and_tool_identity(monkeypatch):
    import hashlib
    monkeypatch.setattr(low.platform, "system", lambda: "Linux")
    monkeypatch.setattr(low.platform, "machine", lambda: "x86_64")
    monkeypatch.setattr(low.platform, "processor", lambda: "cpu")
    monkeypatch.setattr(low.os, "cpu_count", lambda: 2)
    monkeypatch.setattr(low.media_tools, "find_media_tool", lambda name: None)
    expected = hashlib.sha256(b"Linux\0x86_64\x002\0cpu\0ffmpeg-unavailable").hexdigest()
    assert low.machine_key() == expected
    monkeypatch.setattr(low.os, "cpu_count", lambda: 4)
    assert low.machine_key() != expected
