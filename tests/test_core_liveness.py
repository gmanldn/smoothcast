"""The always-up core liveness heartbeat, independent of the GTK loop (#1993)."""
from __future__ import annotations

import os
from pathlib import Path
import stat
import threading
import time

import pytest

import core_liveness


@pytest.fixture(autouse=True)
def _clean_singleton():
    core_liveness.stop()
    yield
    core_liveness.stop()


def _core(tmp_path, **overrides):
    return core_liveness.CoreLiveness(
        interval_s=overrides.pop("interval_s", 0.1),
        heartbeat_path=overrides.pop("heartbeat_path", tmp_path / "core-liveness.json"),
        **overrides)


def _await(predicate, timeout=2.0):
    deadline = time.monotonic() + timeout
    while not predicate() and time.monotonic() < deadline:
        time.sleep(0.01)
    return predicate()


def test_the_module_is_gtk_free():
    source = Path(core_liveness.__file__).read_text(encoding="utf-8")
    assert "import gi" not in source
    assert "from gi" not in source


def test_heartbeat_advances_and_reports_alive(tmp_path):
    core = _core(tmp_path).start()
    try:
        assert core.running is True
        first = core.snapshot()
        assert _await(lambda: core.snapshot()["seq"] > first["seq"])
        second = core.snapshot()
        assert second["alive"] is True
        assert second["beat_age_ms"] is not None and second["beat_age_ms"] < 1000
        assert second["interval_s"] == 0.1
        assert second["uptime_s"] >= 0
    finally:
        core.stop()
    assert core.running is False


def test_heartbeat_stays_alive_when_the_gui_never_beats(tmp_path):
    # A wedged GTK loop never posts a GUI beat; the core heartbeat must still
    # advance and stay alive independently of it.
    core = _core(tmp_path).start()
    try:
        blocked = threading.Thread(target=lambda: time.sleep(0.2), daemon=True)
        blocked.start()
        blocked.join()
        snap = core.snapshot()
        assert snap["alive"] is True
        assert snap["gui_age_ms"] is None
        assert snap["beat_age_ms"] < core_liveness.STALE_AFTER_S * 1000
    finally:
        core.stop()


def test_beat_gui_is_optional_and_reported(tmp_path):
    core = _core(tmp_path).start()
    try:
        assert core.snapshot()["gui_age_ms"] is None
        core.beat_gui()
        assert core.snapshot()["gui_age_ms"] is not None
    finally:
        core.stop()


def test_a_bad_tick_never_raises_or_stops_the_heartbeat(tmp_path):
    def boom():
        raise RuntimeError("clock fault")

    core = core_liveness.CoreLiveness(clock=boom, interval_s=0.05,
                                      heartbeat_path=tmp_path / "cl.json")
    core._tick()                                   # must not raise
    core.start()                                   # a broken clock must not stop startup
    try:
        time.sleep(0.1)                            # every tick faults internally
        assert core._thread is not None and core._thread.is_alive()
    finally:
        core.stop()


def test_a_failed_publish_never_breaks_liveness(tmp_path):
    # A *file* where the heartbeat's parent directory should be makes every
    # publish raise; the in-memory heartbeat must stay authoritative.
    blocker = tmp_path / "blocker"
    blocker.write_text("not a directory")
    core = _core(tmp_path, heartbeat_path=blocker / "core-liveness.json").start()
    try:
        assert _await(lambda: core.snapshot()["seq"] >= 2)
        assert core.snapshot()["alive"] is True
        assert core._thread is not None and core._thread.is_alive()
    finally:
        core.stop()


def test_heartbeat_file_is_bounded_atomic_and_owner_only(tmp_path):
    path = tmp_path / "core-liveness.json"
    core = _core(tmp_path, heartbeat_path=path).start()
    try:
        assert _await(lambda: (core_liveness.read_heartbeat(path) or {}).get("seq", 0) >= 1)
        raw = path.read_bytes()
        assert len(raw) <= core_liveness.MAX_BYTES
        assert [p.name for p in tmp_path.iterdir() if p.name.endswith(".tmp")] == []
        if os.name == "posix":
            assert stat.S_IMODE(path.stat().st_mode) == 0o600
        beat = core_liveness.read_heartbeat(path)
        assert beat is not None
        assert isinstance(beat["at"], float)
        assert beat["pid"] == os.getpid()
    finally:
        core.stop()
    assert not path.exists()                       # a clean stop removes the file


def test_a_stale_published_heartbeat_is_not_alive(tmp_path):
    path = tmp_path / "core-liveness.json"
    path.write_text('{"seq": 9, "at": 1000.0, "interval_s": 1.0}')
    fresh = 1000.0 + core_liveness.STALE_AFTER_S * 0.5
    stale = 1000.0 + core_liveness.STALE_AFTER_S + 1.0
    assert core_liveness.heartbeat_age_ms(core_liveness.read_heartbeat(path), fresh) > 0
    assert core_liveness.file_alive(path, now_wall=fresh) is True
    assert core_liveness.file_alive(path, now_wall=stale) is False


def test_absent_oversize_or_malformed_files_are_not_alive(tmp_path):
    missing = tmp_path / "missing.json"
    assert core_liveness.read_heartbeat(missing) is None
    assert core_liveness.file_alive(missing, now_wall=time.time()) is False
    big = tmp_path / "big.json"
    big.write_bytes(b"x" * (core_liveness.MAX_BYTES + 1))
    assert core_liveness.read_heartbeat(big) is None
    junk = tmp_path / "junk.json"
    junk.write_text("[1, 2, 3]")
    assert core_liveness.read_heartbeat(junk) is None
    assert core_liveness.heartbeat_age_ms({"at": "soon"}, 1.0) is None


def test_module_singleton_attaches_once_and_stops():
    core = core_liveness.start(heartbeat_path=None, interval_s=0.05)
    try:
        assert core_liveness.current() is core
        assert core_liveness.start(heartbeat_path=None, interval_s=0.05) is core
        assert core_liveness.snapshot() is not None
        core_liveness.beat_gui()
        assert core_liveness.snapshot()["gui_age_ms"] is not None
    finally:
        core_liveness.stop()
    assert core_liveness.current() is None
    assert core_liveness.snapshot() is None

