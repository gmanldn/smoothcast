"""Core liveness heartbeat independent of the GTK loop (#1993).

Headless only: no GTK, no sockets, no receivers. The process-global beat is
retired around every test so no thread or state file outlives a case.
"""
from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path

import pytest

import core_liveness
import sc_core
from test_core_purity import CORE

SRC = Path(__file__).resolve().parents[1] / "src"
BEAT_S = 0.05          # beat age is counted on a test clock that moves this much per beat
AGE_LIMIT_MS = 100     # a current beat is at most one interval old (stale after three)
HANG_S = 30.0          # only stops a dead beat thread from hanging the run


class _CountedBeat:
    """A running beat on a clock that advances one interval per beat.

    Sleeping a fixed time and expecting N beats measures the runner's scheduler:
    hosted macOS delayed a 50 ms timer by more than 100 ms (run 51594839167).
    Here the test waits for the beats themselves, and ages are counted in beats.
    """

    def __init__(self):
        self.now = 1000.0
        self.beaten = threading.Semaphore(0)
        self.beat = core_liveness.CoreLiveness(interval_s=BEAT_S, path=None,
                                               clock=lambda: self.now)
        self.beat._publish = self._published        # runs on the beat thread, after each beat
        self.beat.start()

    def _published(self):
        self.now += BEAT_S
        self.beaten.release()

    def wait(self, beats):
        for _ in range(beats):
            assert self.beaten.acquire(timeout=HANG_S), "the beat thread stopped beating"


def test_heartbeat_stays_current_while_the_gui_loop_is_blocked():
    counted = _CountedBeat()
    try:
        counted.wait(3)                          # this thread stands in for a wedged GTK loop
        snapshot = counted.beat.snapshot()
        assert snapshot["alive"] is True
        assert snapshot["beat_age_ms"] is not None
        assert snapshot["beat_age_ms"] < AGE_LIMIT_MS
        assert snapshot["seq"] >= 3              # it kept beating while blocked
        assert snapshot["uptime_s"] >= 0
    finally:
        counted.beat.stop()


def test_snapshot_stays_current_when_the_gui_never_posts_a_beat():
    counted = _CountedBeat()
    try:
        for _ in range(3):
            counted.wait(1)
            snapshot = counted.beat.snapshot()
            assert snapshot["alive"] is True
            assert snapshot["gui_age_ms"] is None     # never inferred without a post
            assert snapshot["beat_age_ms"] < AGE_LIMIT_MS
    finally:
        counted.beat.stop()


def test_a_stalled_gui_is_visible_while_the_core_stays_current():
    counted = _CountedBeat()
    try:
        counted.beat.post_gui_beat()
        counted.wait(5)                          # the GTK loop stops posting
        snapshot = counted.beat.snapshot()
        assert snapshot["alive"] is True
        assert snapshot["beat_age_ms"] < AGE_LIMIT_MS
        assert snapshot["gui_age_ms"] >= 150     # "core alive, GUI busy"
    finally:
        counted.beat.stop()


def test_a_failing_mirror_never_ages_the_beat():
    beat = core_liveness.CoreLiveness(interval_s=10.0, path=None)
    seen = []

    def failing_publish() -> None:
        seen.append(1)
        raise OSError("state dir unavailable")

    beat._publish = failing_publish
    before = beat.seq
    beat.beat()                                  # must not raise
    assert seen == [1]
    assert beat.seq == before + 1                # the in-memory beat advanced first
    assert beat.errors == 1 and "OSError" in beat.last_error


def test_a_bad_clock_tick_is_recorded_and_never_raises():
    beat = core_liveness.CoreLiveness(interval_s=10.0, path=None)

    def bad_clock() -> float:
        raise RuntimeError("clock unavailable")

    beat._clock = bad_clock
    beat.beat()
    assert beat.errors == 1
    snapshot = beat.snapshot()
    assert snapshot["alive"] is False and snapshot["reason"] == "unavailable"


def test_mirror_file_is_bounded_atomic_and_owner_only(tmp_path):
    path = tmp_path / "state" / core_liveness.FILE_NAME
    beat = core_liveness.CoreLiveness(interval_s=0.01, path=path).start()
    try:
        time.sleep(0.05)
    finally:
        beat.stop()
    assert path.is_file()
    assert path.stat().st_size <= core_liveness.MAX_FILE_BYTES
    if os.name != "nt":
        assert path.stat().st_mode & 0o077 == 0          # owner-only
    record = json.loads(path.read_text(encoding="utf-8"))
    assert record["schema"] == core_liveness.FILE_SCHEMA
    assert set(record) == {"schema", "epoch", "seq", "at", "interval_s", "pid"}
    leftovers = [item.name for item in path.parent.iterdir() if item.name.endswith(".tmp")]
    assert leftovers == [], "an atomic publish must not leave temp files behind"


def test_idle_mirror_is_throttled_to_one_write_per_ten_seconds(monkeypatch, tmp_path):
    """#3626: the in-memory beat is 1 Hz but the disk mirror is at most 0.1 Hz."""
    path = tmp_path / "state" / core_liveness.FILE_NAME
    writes = []
    monkeypatch.setattr(core_liveness, "_replace_atomically",
                        lambda target, payload: writes.append(json.loads(payload)))
    now = [1000.0]
    beat = core_liveness.CoreLiveness(path=path, interval_s=0.05,
                                      clock=lambda: now[0], wall=lambda: now[0])
    beat.beat()                                   # the first beat mirrors at once
    assert len(writes) == 1
    assert writes[0]["interval_s"] == core_liveness.MIRROR_INTERVAL_S
    for step in range(1, 200):                    # up to +9.95 s of 1 Hz idle beats
        now[0] = 1000.0 + step / 20.0
        beat.beat()
    assert len(writes) == 1, "an idle run must not rewrite once per beat"
    now[0] = 1000.0 + 200 / 20.0                  # exactly +10 s: the mirror point
    beat.beat()
    assert len(writes) == 2
    assert beat.seq == 201                        # the in-memory beat still advanced


def test_stale_missing_and_corrupt_reads_report_not_alive(tmp_path):
    path = tmp_path / core_liveness.FILE_NAME
    assert core_liveness.read_beat(path)["reason"] == "missing"

    beat = core_liveness.CoreLiveness(interval_s=1.0, path=path,
                                      wall=lambda: 1_700_000_000.0)
    beat.beat()
    fresh = core_liveness.read_beat(path, now=1_700_000_000.4)
    assert (fresh["alive"], fresh["reason"], fresh["seq"]) == (True, "current", 1)
    assert fresh["age_ms"] == 400
    assert fresh["interval_s"] == core_liveness.MIRROR_INTERVAL_S

    # The mirror interval, not the 1 s in-memory beat, sets the cycle length, so
    # the staleness window is 3 x 10 s; a just-beaten record is live at +29 s.
    assert core_liveness.read_beat(path, now=1_700_000_029.0)["alive"] is True
    stale = core_liveness.read_beat(path, now=1_700_000_030.5)
    assert stale["alive"] is False and stale["reason"] == "stale"
    assert stale["seq"] == 1                      # reported, but never as alive

    path.write_text("not json", encoding="utf-8")
    assert core_liveness.read_beat(path)["reason"] == "corrupt"

    path.write_bytes(b"{" + b" " * (core_liveness.MAX_FILE_BYTES + 10))
    assert core_liveness.read_beat(path)["reason"] == "corrupt"

    path.write_text(json.dumps({"schema": 1, "seq": 2}), encoding="utf-8")
    assert core_liveness.read_beat(path)["reason"] == "corrupt"   # no usable time

    assert core_liveness.read_beat(None)["reason"] == "disabled"


def test_the_process_global_beat_mirrors_jank_watchdog_shape(tmp_path):
    assert core_liveness.current() is None
    assert core_liveness.snapshot() == {"alive": False, "seq": 0, "age_ms": None,
                                       "interval_s": core_liveness.INTERVAL_S,
                                       "reason": "not-running"}
    core_liveness.post_gui_beat()                     # a no-op before start

    first = core_liveness.start(interval_s=0.02, path=tmp_path / "beat.json")
    assert core_liveness.current() is first
    assert core_liveness.start(interval_s=0.02, path=tmp_path / "other.json") is first
    snapshot = core_liveness.snapshot()
    assert snapshot["alive"] is True and snapshot["seq"] >= 1
    assert snapshot["gui_age_ms"] is None
    core_liveness.post_gui_beat()
    assert core_liveness.snapshot()["gui_age_ms"] is not None

    core_liveness.stop()
    assert core_liveness.current() is None
    assert core_liveness.snapshot()["alive"] is False
    core_liveness.stop()                              # idempotent
    assert core_liveness.snapshot()["reason"] == "not-running"


def test_sc_core_owns_the_core_beat_lifecycle():
    ports = sc_core.CorePorts(lambda: False, lambda _address: None, dict, dict)
    coordinator = sc_core.ScCore(ports=ports, resolve=lambda: None)
    coordinator.start()
    try:
        beat = core_liveness.current()
        assert beat is not None and core_liveness.snapshot()["alive"] is True
        assert beat._thread is not None
        assert beat._thread.name == "smoothcast-core-liveness"
        assert beat._thread.daemon is True
    finally:
        coordinator.stop()
    assert core_liveness.current() is None
    assert core_liveness.snapshot()["alive"] is False


def test_sc_core_retains_the_beat_while_a_generation_cannot_stop(monkeypatch):
    import threading

    window = type("Window", (), {
        "_closing": False, "_mesh": None, "session": None, "tracker": None,
        "external": False, "device_state": "", "_device": lambda self: None,
    })()
    coordinator = sc_core.ScCore(window, resolve=lambda: None, interval_s=0.01)
    entered, release = threading.Event(), threading.Event()
    monkeypatch.setattr(sc_core, "JOIN_TIMEOUT_S", 0.01)
    coordinator.start()
    thread = coordinator._thread

    def blocked_tick() -> None:
        entered.set()
        release.wait(5)

    coordinator.tick = blocked_tick
    try:
        assert entered.wait(4), "the coordinator never entered its tick"
        coordinator.stop()
        assert coordinator.running is True             # retained generation
        assert core_liveness.snapshot()["alive"] is True, \
            "a still-executing core must not look dead"
        assert core_liveness.current() is not None
    finally:
        release.set()
        coordinator.tick = lambda: None
        if thread is not None:
            thread.join(2)
        monkeypatch.setattr(sc_core, "JOIN_TIMEOUT_S", 2.0)
        coordinator.stop()
    assert core_liveness.current() is None


def test_the_module_is_gtk_and_transport_free_and_declared_core():
    from import_purity import modules_loaded_by_import
    banned = {"gi", "socket", "subprocess", "http", "urllib", "ssl", "asyncio"}
    # Python <= 3.11's pathlib itself imports urllib.parse (string helpers, no transport), so
    # judge only what core_liveness adds above pathlib's own floor in the same interpreter.
    loaded = modules_loaded_by_import("core_liveness") - modules_loaded_by_import("pathlib")
    assert not loaded & banned, sorted(loaded & banned)
    assert "core_liveness" in CORE, "declare the new core module in the purity ratchet"


@pytest.mark.parametrize(("key", "value"), [
    ("schema", True), ("schema", 2), ("seq", False), ("seq", 0),
    ("seq", core_liveness.MAX_SEQ + 1), ("seq", "1"), ("pid", 0),
    ("pid", True), ("epoch", "nothex!!"), ("epoch", ""), ("at", "100"),
    ("at", float("nan")), ("at", float("inf")), ("at", 10 ** 350),
    ("interval_s", False), ("interval_s", -1), ("interval_s", 3601),
    ("interval_s", float("nan")), ("interval_s", float("inf")),
])
def test_malformed_mirror_never_reports_alive(tmp_path, key, value):
    path = tmp_path / core_liveness.FILE_NAME
    record = {"schema": core_liveness.FILE_SCHEMA, "epoch": "abcdef01",
              "seq": 1, "pid": os.getpid(), "at": 100.0, "interval_s": 1.0}
    record[key] = value
    path.write_text(json.dumps(record), encoding="utf-8")
    result = core_liveness.read_beat(path, now=100.1)
    assert result["alive"] is False
    assert result["reason"] == "corrupt"


@pytest.mark.parametrize("now", [float("nan"), float("inf"), 10 ** 350, True])
def test_invalid_reader_clock_is_not_alive(tmp_path, now):
    path = tmp_path / core_liveness.FILE_NAME
    beat = core_liveness.CoreLiveness(path=path, wall=lambda: 100.0)
    beat.beat()
    result = core_liveness.read_beat(path, now=now)
    assert result["alive"] is False
    assert result["reason"] == "corrupt"


def test_extreme_finite_age_is_bounded(tmp_path):
    path = tmp_path / core_liveness.FILE_NAME
    beat = core_liveness.CoreLiveness(path=path, wall=lambda: 100.0)
    beat.beat()
    result = core_liveness.read_beat(path, now=1e300)
    assert result["alive"] is False
    assert result["reason"] == "stale"
    assert result["age_ms"] == core_liveness.MAX_AGE_MS
