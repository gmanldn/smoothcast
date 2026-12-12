"""Boundary guards for the reliability summary validator, store limits and seek confirmation."""
from __future__ import annotations

import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import reliability_metrics as m  # noqa: E402

NOW = 1_700_000_000.0
STARTED = "2023-11-14T22:13:20+00:00"


def summary(**over):
    base = {
        "schema": 1, "started_at": STARTED, "duration_ms": 10, "protocol": "cast", "mode": "direct",
        "encoder": "software", "outcome": "completed", "first_playing_ms": 5, "playing_ms": 8,
        "buffering_ms": 2, "stall_ratio": 0.2, "rebuffer_count": 0, "seek_latency_ms": [],
        "recovery_ms": None, "cpu_peak_percent": 10.5, "rss_peak_bytes": 100, "disk_written_bytes": 0,
        "orphan_processes": 0,
    }
    base.update(over)
    return base


def test_the_baseline_summary_is_accepted_and_unknown_keys_are_dropped():
    safe = m._safe_summary(summary(title="secret", ip="10.0.0.1"))
    assert safe is not None and "title" not in safe and "ip" not in safe
    assert set(safe) == set(summary())


@pytest.mark.parametrize(("key", "good", "bad"), [
    ("stall_ratio", [0, 0.0, 1, 1.0, 0.5], [-0.001, 1.001, True, "0.5", float("nan"), 2]),
    ("cpu_peak_percent", [0, 0.0, 250.5, 1], [-0.001, True, "5", float("inf"), float("nan")]),
    ("duration_ms", [0, 1], [-1, True, 1.5, "1", None]),
    ("rebuffer_count", [0, 3], [-1, True, 1.0, None]),
    ("first_playing_ms", [None, 0, 4], [-1, True, 1.5]),
    ("orphan_processes", [None, 0, 2], [-1, True, 0.5]),
    ("seek_latency_ms", [[], [0], [1.5], [0.0] * 20], [None, [-1], [True], [float("nan")], [float("inf")], ["1"], [0] * 21, "x"]),
])
def test_numeric_field_bounds_are_exact(key, good, bad):
    for value in good:
        assert m._safe_summary(summary(**{key: value})) is not None, (key, value)
    for value in bad:
        assert m._safe_summary(summary(**{key: value})) is None, (key, value)


@pytest.mark.parametrize("bad", [
    dict(schema=2), dict(protocol="x"), dict(mode="x"), dict(outcome="x"), dict(protocol=None),
    dict(started_at="2023-11-14T22:13:20"), dict(started_at="nope")])
def test_identity_fields_and_timestamps_are_validated(bad):
    assert m._safe_summary(summary(**bad)) is None


def test_unknown_encoder_is_normalised_not_rejected():
    assert m._safe_summary(summary(encoder="quantum"))["encoder"] == "unknown"
    assert m._safe_summary(summary(encoder=7))["encoder"] == "unknown"
    assert m._safe_summary(summary(encoder="hardware"))["encoder"] == "hardware"


def test_store_size_limit_is_exactly_128_KiB(tmp_path):
    assert m.MAX_FILE_BYTES == 128 * 1024 and m.MAX_SUMMARIES == 100 and m.MAX_AGE_DAYS == 30
    path = tmp_path / "r.json"
    m.append(summary(), path, now=NOW)
    size = path.stat().st_size
    pad = m.MAX_FILE_BYTES - size
    doc = json.loads(path.read_text())
    doc["pad"] = ""
    base = len(json.dumps(doc).encode())
    doc["pad"] = "x" * (m.MAX_FILE_BYTES - base)
    path.write_text(json.dumps(doc))
    assert path.stat().st_size == m.MAX_FILE_BYTES and pad > 0
    assert len(m.recent(path, now=NOW)) == 1
    path.write_text(json.dumps(doc) + " ")
    assert path.stat().st_size == m.MAX_FILE_BYTES + 1
    assert m.recent(path, now=NOW) == []


def test_sessions_older_than_thirty_days_are_dropped_and_the_cap_is_one_hundred(tmp_path):
    path = tmp_path / "a.json"
    edge = "2023-10-15T22:13:20+00:00"          # exactly 30 days before NOW
    older = "2023-10-15T22:13:19+00:00"
    m.append(summary(started_at=edge), path, now=NOW - 1)
    m.append(summary(started_at=older), path, now=NOW - 1)
    kept = [row["started_at"] for row in m.recent(path, now=NOW)]
    assert kept == [edge]
    many = tmp_path / "many.json"
    for i in range(101):
        m.append(summary(duration_ms=i), many, now=NOW)
    rows = m.recent(many, now=NOW)
    assert len(rows) == 100 and rows[0]["duration_ms"] == 1 and rows[-1]["duration_ms"] == 100


def test_append_rejects_an_invalid_summary_and_writes_nothing(tmp_path):
    path = tmp_path / "bad.json"
    with pytest.raises(ValueError, match="Invalid"):
        m.append(summary(schema=9), path, now=NOW)
    assert not path.exists()


def test_append_refuses_a_store_that_would_exceed_the_size_limit(tmp_path, monkeypatch):
    monkeypatch.setattr(m, "MAX_FILE_BYTES", 300)
    path = tmp_path / "s.json"
    with pytest.raises(ValueError, match="size limit"):
        m.append(summary(), path, now=NOW)
    assert not path.exists()


def test_append_reports_a_failed_write(tmp_path, monkeypatch):
    monkeypatch.setattr(m.store.Store, "write", lambda self, doc: False)
    with pytest.raises(OSError, match="could not write"):
        m.append(summary(), tmp_path / "w.json", now=NOW)


class Owner:
    external = False

    def __init__(self):
        self._active_metrics = m.SessionMetrics("cast", started=0.0)


def seeking(target=100.0, at=0.0):
    owner = Owner()
    m.begin_seek(owner, target, now=at)
    return owner


def latencies(owner):
    return owner._active_metrics._seek_latency_ms


def test_seek_constants():
    assert (m.SEEK_TOLERANCE_S, m.SEEK_TIMEOUT_S) == (3.0, 15.0)


@pytest.mark.parametrize("target", [True, "5", None, float("inf"), float("nan")])
def test_begin_seek_ignores_a_non_finite_or_non_numeric_target(target):
    owner = Owner()
    m.begin_seek(owner, target, now=1.0)
    assert owner._active_metrics._seek_started is None


def test_confirm_seek_tolerance_is_three_seconds_inclusive():
    owner = seeking()
    m.confirm_seek(owner, "PLAYING", {"current_time": 100.0 + 2 + 3.01}, now=2.0)
    assert latencies(owner) == []
    m.confirm_seek(owner, "PLAYING", {"current_time": 100.0 + 2 + 3.0}, now=2.0)
    assert len(latencies(owner)) == 1


def test_confirm_seek_timeout_is_fifteen_seconds_inclusive():
    owner = seeking()
    m.confirm_seek(owner, "PLAYING", {"current_time": 115.0}, now=15.0)
    assert len(latencies(owner)) == 1
    late = seeking()
    m.confirm_seek(late, "PLAYING", {"current_time": 116.0}, now=15.01)
    assert latencies(late) == [] and late._active_metrics._seek_started is None


def test_confirm_seek_ignores_time_going_backwards_and_other_states():
    owner = seeking(at=5.0)
    m.confirm_seek(owner, "PLAYING", {"current_time": 100.0}, now=4.0)
    assert latencies(owner) == [] and owner._active_metrics._seek_started == 5.0
    m.confirm_seek(owner, "BUFFERING", {"current_time": 100.0}, now=5.0)
    m.confirm_seek(owner, "PLAYING", None, now=5.0)
    owner.external = True
    m.confirm_seek(owner, "PLAYING", {"current_time": 100.0}, now=5.0)
    owner.external = False
    m.confirm_seek(owner, "PLAYING", {"current_time": True}, now=5.0)
    m.confirm_seek(owner, "PLAYING", {"current_time": float("nan")}, now=5.0)
    assert latencies(owner) == []
    m.confirm_seek(owner, "PLAYING", {"current_time": 100.0}, now=5.0)
    assert len(latencies(owner)) == 1


def test_confirm_seek_without_a_started_seek_or_target_does_nothing():
    owner = Owner()
    m.confirm_seek(owner, "PLAYING", {"current_time": 1.0}, now=1.0)
    owner._active_metrics._seek_started = 0.0
    m.confirm_seek(owner, "PLAYING", {"current_time": 1.0}, now=1.0)
    assert latencies(owner) == []


def test_legacy_migration_copies_once_keeps_the_source_and_never_overwrites(tmp_path):
    legacy = tmp_path / "old" / "reliability.json"
    legacy.parent.mkdir()
    legacy.write_bytes(b'{"x": 1}')
    target = tmp_path / "new" / "deep" / "reliability.json"
    assert m.migrate_legacy(target, legacy) is True
    assert target.read_bytes() == b'{"x": 1}' and legacy.exists()
    assert (target.parent.stat().st_mode & 0o777) == 0o700
    assert m.migrate_legacy(target, legacy) is False
    assert m.migrate_legacy(legacy, legacy) is False
    assert m.migrate_legacy(tmp_path / "t2.json", tmp_path / "missing.json") is False


def test_legacy_migration_size_limit_is_exact(tmp_path):
    legacy = tmp_path / "l.json"
    legacy.write_bytes(b"x" * m.MAX_FILE_BYTES)
    assert m.migrate_legacy(tmp_path / "ok.json", legacy) is True
    legacy.write_bytes(b"x" * (m.MAX_FILE_BYTES + 1))
    assert m.migrate_legacy(tmp_path / "big.json", legacy) is False
    assert not (tmp_path / "big.json").exists()
