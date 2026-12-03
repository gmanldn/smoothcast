"""Local reliability metrics have explicit timing and privacy bounds."""
from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import sys

import pytest
from types import SimpleNamespace

import reliability_metrics as metrics

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import reliability_benchmark


def test_session_sli_events_use_monotonic_intervals_and_confirmed_playing():
    session = metrics.SessionMetrics("cast", started=10.0, wall_time=1_700_000_000)
    session.mode = "transcode"
    session.encoder = "software"
    session.observe_state("BUFFERING", now=11.0)
    session.observe_state("PLAYING", now=12.0)
    session.begin_seek(now=13.0)
    session.confirm_seek(now=13.25)
    session.observe_state("BUFFERING", now=17.0)
    session.observe_state("PLAYING", now=20.0)
    summary = session.finish("completed", now=25.0)

    assert summary["first_playing_ms"] == 2000
    assert summary["playing_ms"] == 10_000
    assert summary["buffering_ms"] == 4_000
    assert summary["stall_ratio"] == 0.2857
    assert summary["rebuffer_count"] == 1
    assert summary["seek_latency_ms"] == [250.0]
    assert summary["outcome"] == "completed"


def test_unknown_or_unconfirmed_measurements_remain_unknown():
    session = metrics.SessionMetrics("other", started=1.0, wall_time=1_700_000_000)
    session.observe_state("GARBAGE", now=4.0)
    summary = session.finish("failed", now=5.0)
    assert summary["protocol"] == "cast"
    assert summary["first_playing_ms"] is None
    assert summary["stall_ratio"] is None
    assert summary["recovery_ms"] is None
    assert summary["cpu_peak_percent"] is None


def test_store_is_allowlisted_bounded_by_age_and_redacts_private_fields(tmp_path):
    path = tmp_path / "reliability.json"
    wall = datetime(2026, 11, 21, tzinfo=timezone.utc).timestamp()
    for i in range(metrics.MAX_SUMMARIES + 5):
        session = metrics.SessionMetrics("dlna", started=10.0, wall_time=wall + i)
        summary = session.finish("completed", now=11.0)
        summary["path"] = "/home/alice/Movies/private-film.mkv"
        summary["receiver_ip"] = "192.168.1.77"
        metrics.append(summary, path, now=wall + i)
    rows = metrics.recent(path, now=wall + metrics.MAX_SUMMARIES + 5)
    assert len(rows) == metrics.MAX_SUMMARIES
    blob = json.dumps(rows)
    assert "/home/alice" not in blob
    assert "192.168.1.77" not in blob
    assert all("path" not in row and "receiver_ip" not in row for row in rows)
    dashboard = metrics.dashboard_summary(
        path, now=wall + metrics.MAX_SUMMARIES + 5,
    )
    assert dashboard["sample_count"] == metrics.MAX_SUMMARIES
    assert dashboard["protocols"]["dlna"] == metrics.MAX_SUMMARIES
    assert "private-film" not in json.dumps(dashboard)


def test_store_uses_private_posix_mode(tmp_path):
    path = tmp_path / "reliability.json"
    summary = metrics.SessionMetrics(
        "cast", started=10.0, wall_time=1_700_000_000,
    ).finish("completed", now=11.0)
    metrics.append(summary, path)
    assert path.stat().st_mode & 0o777 == 0o600


def test_store_prunes_expired_summaries_and_rejects_invalid_values(tmp_path):
    path = tmp_path / "reliability.json"
    old_wall = datetime(2025, 1, 1, tzinfo=timezone.utc).timestamp()
    old = metrics.SessionMetrics("cast", started=1, wall_time=old_wall).finish(
        "completed", now=2,
    )
    metrics.append(old, path, now=old_wall)
    assert metrics.recent(path, now=old_wall + (metrics.MAX_AGE_DAYS + 1) * 86400) == []

    invalid = dict(old, protocol="cast", stall_ratio=4.2)
    try:
        metrics.append(invalid, path)
    except ValueError:
        pass
    else:
        raise AssertionError("invalid SLI sample was stored")


def test_fakecast_benchmark_uses_a_profile_matched_wide_tolerance():
    result = reliability_benchmark.measure(
        3, runner=iter((20, 30, 40)).__next__,
        runner_profile={"runner": "ci", "machine": "x86_64", "python": "3.13"},
    )
    assert result["median_playing_ms"] == 30
    profile = result["profile"]
    assert reliability_benchmark.compare(result, None)["status"] == "baseline-pending"
    baseline = {"profile": profile, "median_playing_ms": 30}
    assert reliability_benchmark.compare(result, baseline)["status"] == "pass"
    slower = dict(result, median_playing_ms=61)
    assert reliability_benchmark.compare(slower, baseline)["status"] == "regression"
    mismatch = dict(baseline, profile={"runner": "other"})
    assert reliability_benchmark.compare(result, mismatch)["status"] == "profile-mismatch"


def test_fakecast_benchmark_reports_descriptive_metrics_observer_overhead():
    overhead = reliability_benchmark.observer_overhead(iterations=100, repeats=3)
    assert overhead["iterations_per_sample"] == 100
    assert overhead["repeats"] == 3
    assert overhead["noop_ns_per_event"] >= 0
    assert overhead["instrumented_ns_per_event"] >= 0
    assert isinstance(overhead["incremental_ns_per_event"], float)


def test_overhead_probe_is_bounded():
    import pytest

    with pytest.raises(ValueError, match="bounds"):
        reliability_benchmark.observer_overhead(iterations=0)


def test_committed_benchmark_baseline_matches_runner_and_gate():
    baseline = json.loads(
        (Path(__file__).resolve().parents[1]
         / "docs/reliability-baseline-ubuntu-24.04.json").read_text(encoding="utf-8")
    )
    assert baseline["profile"] == {
        "runner": "ubuntu-24.04-py3.13", "machine": "x86_64", "python": "3.13",
    }
    result = reliability_benchmark.measure(
        3, runner=lambda: 91.0, runner_profile=baseline["profile"],
    )
    assert reliability_benchmark.compare(result, baseline)["status"] == "pass"


def test_session_helpers_keep_ui_state_in_memory_and_submit_storage_to_worker(monkeypatch):
    owner = SimpleNamespace()
    stored = []
    jobs = []
    monkeypatch.setattr(metrics, "append", lambda summary: stored.append(summary))

    def run(work, *, done=None, failed=None, domain=None):
        jobs.append(domain)
        try:
            result = work()
        except Exception as exc:
            if failed:
                failed(str(exc))
        else:
            if done:
                done(result)

    metrics.start_attempt(owner, "cast")
    session = SimpleNamespace(mode="transcode", used_software_fallback=True)
    metrics.accept_attempt(owner, session, run)
    metrics.observe(owner, "PLAYING")
    metrics.finish_active(owner, "completed", run)

    assert jobs == ["media"]
    assert len(stored) == 1
    assert stored[0]["mode"] == "transcode"
    assert stored[0]["encoder"] == "software"
    assert stored[0]["first_playing_ms"] is not None


def test_malformed_records_do_not_hide_valid_reliability_samples(tmp_path):
    path = tmp_path / "reliability.json"
    wall = datetime(2026, 11, 26, tzinfo=timezone.utc).timestamp()
    valid = metrics.SessionMetrics("cast", started=10, wall_time=wall).finish(
        "completed", now=11,
    )
    malformed = [
        dict(valid, protocol=[]),
        dict(valid, mode={}),
        dict(valid, outcome=[]),
        dict(valid, cpu_peak_percent=float("nan")),
        dict(valid, cpu_peak_percent=float("inf")),
        dict(valid, seek_latency_ms=[float("nan")]),
        dict(valid, seek_latency_ms=[float("inf")]),
    ]
    repaired = dict(valid, encoder=[], cpu_peak_percent=1.5, seek_latency_ms=[0, 5.2])
    path.write_text(json.dumps({
        "schema": metrics.SCHEMA_VERSION, "sessions": [valid, *malformed, repaired],
    }), encoding="utf-8")
    rows = metrics.recent(path, now=wall)
    assert rows == [valid, dict(repaired, encoder="unknown")]
    assert metrics.dashboard_summary(path, now=wall)["sample_count"] == 2
    metrics.append(valid, path, now=wall)
    assert len(json.loads(path.read_text(encoding="utf-8"),
                          parse_constant=lambda value: (_ for _ in ()).throw(ValueError(value))
                          )["sessions"]) == 3


def test_corrupt_store_is_quarantined_and_the_next_sample_recovers(tmp_path):
    path = tmp_path / "reliability.json"
    path.write_text("{not json", encoding="utf-8")
    assert metrics.recent(path) == []  # corrupt reads as empty, never raises
    assert (tmp_path / "reliability.json.corrupt").exists()
    summary = metrics.SessionMetrics(
        "cast", started=1, wall_time=1_700_000_000,
    ).finish("completed", now=2)
    metrics.append(summary, path)
    assert metrics.dashboard_summary(path, now=1_700_000_010)["sample_count"] == 1


def test_default_path_uses_paths_layer(tmp_path, monkeypatch):
    monkeypatch.setattr(metrics.paths, "config_dir", lambda: tmp_path / "cfg")
    monkeypatch.setattr(metrics, "_MIGRATED", True)
    assert metrics.default_path() == tmp_path / "cfg" / "reliability.json"


def test_legacy_store_migrates_once_and_keeps_source(tmp_path):
    legacy = tmp_path / "old" / "reliability.json"
    legacy.parent.mkdir()
    legacy.write_bytes(b'{"schema":1}')
    target = tmp_path / "new" / "reliability.json"
    assert metrics.migrate_legacy(target, legacy) is True
    assert target.read_bytes() == b'{"schema":1}'
    assert legacy.exists()
    legacy.write_bytes(b"changed")
    assert metrics.migrate_legacy(target, legacy) is False
    assert target.read_bytes() == b'{"schema":1}'
    assert metrics.migrate_legacy(tmp_path / "x" / "r.json", tmp_path / "none.json") is False


def test_default_path_migrates_macos_legacy(tmp_path, monkeypatch):
    legacy = tmp_path / "Library" / "Application Support" / metrics.paths.APP_DIR / "reliability.json"
    legacy.parent.mkdir(parents=True)
    legacy.write_bytes(b"{}")
    monkeypatch.setattr(metrics.paths, "home", lambda: tmp_path)
    monkeypatch.setattr(metrics.paths, "config_dir", lambda: tmp_path / "cfg")
    monkeypatch.setattr(metrics, "sys_platform", lambda: "darwin")
    monkeypatch.setattr(metrics, "_MIGRATED", False)
    assert metrics.default_path().read_bytes() == b"{}"


def test_dashboard_summary_reports_success_rate(tmp_path):
    path = tmp_path / "reliability.json"
    assert metrics.dashboard_summary(path)["success_rate"] is None
    wall = 1_700_000_000
    for i, outcome in enumerate(("completed", "stopped", "failed", "interrupted")):
        summary = metrics.SessionMetrics("cast", started=10.0, wall_time=wall + i).finish(
            outcome, now=11.0)
        metrics.append(summary, path, now=wall + i)
    assert metrics.dashboard_summary(path, now=wall + 10)["success_rate"] == 0.5


# --- seek latency (#206) -------------------------------------------------

def _seek_owner(*, external=False, now=0.0):
    owner = SimpleNamespace(_active_metrics=metrics.SessionMetrics("cast", started=now),
                            external=external)
    return owner


def _samples(owner):
    return owner._active_metrics.finish("completed", now=100.0)["seek_latency_ms"]


def _pending(owner):
    return owner._active_metrics._seek_started is not None


def test_seek_confirmed_by_playing_near_target():
    owner = _seek_owner()
    metrics.begin_seek(owner, 60.0, now=10.0)
    metrics.confirm_seek(owner, "PLAYING", {"current_time": 60.5}, now=10.4)
    assert _samples(owner) == [pytest.approx(400.0)]
    assert not _pending(owner)
    metrics.confirm_seek(owner, "PLAYING", {"current_time": 60.9}, now=10.8)
    assert _samples(owner) == [pytest.approx(400.0)]


def test_seek_ignores_unconfirmed_observations_and_stays_pending():
    owner = _seek_owner()
    metrics.begin_seek(owner, 60.0, now=10.0)
    near = {"current_time": 60.2}
    for state, info in (("BUFFERING", near), ("PAUSED", near), ("PLAYING", {"current_time": 5.0}),
                        ("PLAYING", {}), ("PLAYING", {"current_time": float("nan")}),
                        ("PLAYING", {"current_time": True}), ("PLAYING", {"current_time": "60"}),
                        ("PLAYING", None)):
        metrics.confirm_seek(owner, state, info, now=10.5)
        assert _samples(owner) == []
        assert _pending(owner)
    owner.external = True
    metrics.confirm_seek(owner, "PLAYING", near, now=10.5)
    assert _samples(owner) == []


def test_second_seek_overwrites_the_first():
    owner = _seek_owner()
    metrics.begin_seek(owner, 60.0, now=10.0)
    metrics.begin_seek(owner, 20.0, now=12.0)
    metrics.confirm_seek(owner, "PLAYING", {"current_time": 60.0}, now=12.1)
    assert _samples(owner) == []
    metrics.confirm_seek(owner, "PLAYING", {"current_time": 20.3}, now=12.25)
    assert _samples(owner) == [pytest.approx(250.0)]


def test_seek_cancel_timeout_pause_and_finish_leave_no_sample():
    owner = _seek_owner()
    metrics.begin_seek(owner, 60.0, now=10.0)
    metrics.cancel_seek(owner)
    metrics.confirm_seek(owner, "PLAYING", {"current_time": 60.1}, now=10.2)
    assert _samples(owner) == []
    metrics.begin_seek(owner, 60.0, now=10.0)
    metrics.confirm_seek(owner, "PLAYING", {"current_time": 75.0}, now=25.5)
    assert not _pending(owner)
    metrics.confirm_seek(owner, "PLAYING", {"current_time": 75.0}, now=25.6)
    assert _samples(owner) == []
    metrics.begin_seek(owner, 60.0, now=30.0)
    metrics.observe(owner, "PAUSED")
    assert not _pending(owner)
    metrics.begin_seek(owner, 60.0, now=30.0)
    stored = []
    metrics.finish_active(owner, "stopped", lambda work, **_kw: stored.append(work))
    assert owner._active_metrics is None
    metrics.confirm_seek(owner, "PLAYING", {"current_time": 60.0}, now=30.1)


def test_seek_helpers_are_noops_without_active_metrics():
    owner = SimpleNamespace(_active_metrics=None, external=False)
    metrics.begin_seek(owner, 5.0, now=1.0)
    metrics.confirm_seek(owner, "PLAYING", {"current_time": 5.0}, now=1.1)
    metrics.cancel_seek(owner)
    metrics.begin_seek(SimpleNamespace(), 5.0)
    assert owner._active_metrics is None


def test_only_last_twenty_seek_samples_are_kept_and_target_is_not_serialized():
    owner = _seek_owner()
    for i in range(25):
        metrics.begin_seek(owner, 10.0, now=float(i * 10))
        metrics.confirm_seek(owner, "PLAYING", {"current_time": 10.0}, now=i * 10 + 0.001 * (i + 1))
    samples = _samples(owner)
    assert len(samples) == 20
    assert samples[-1] == pytest.approx(25.0)
    summary = owner._active_metrics.finish("completed", now=300.0)
    assert "_seek_target" not in summary and "seek_target" not in summary
    assert metrics._safe_summary(json.loads(json.dumps(summary)))["seek_latency_ms"] == samples


def test_seek_to_times_only_in_place_seeks_and_failure_cancels(monkeypatch):
    from test_transport_serialization import fixture, run_job
    for mode, restart in (("direct", False), ("dlna", False), ("transcode", True)):
        window, jobs, cast, dlna = fixture(mode)
        cast.is_seekable.return_value = mode == "direct"
        window._active_metrics = metrics.SessionMetrics("cast", started=0.0)
        window.seek_to.__func__.__globals__["reliability_metrics"] = metrics
        window.seek_to(30)
        assert _pending(window) is (not restart), mode
        if restart:
            continue
        run_job(jobs)
        assert _pending(window)  # success keeps waiting for the PLAYING poll
        (cast.seek if mode == "direct" else dlna.seek).side_effect = RuntimeError("boom")
        window.seek_to(40)
        assert _pending(window)
        run_job(jobs)
        assert not _pending(window)
    window, jobs, cast, _ = fixture("direct")
    window._active_metrics = metrics.SessionMetrics("cast", started=0.0)
    window.seek_to.__func__.__globals__["reliability_metrics"] = metrics
    cast.seek.return_value = (False, "nope")
    window.seek_to(30)
    run_job(jobs)
    assert not _pending(window)
    window.busy = True
    metrics.begin_seek(window, 5.0, now=1.0)
    window.seek_to(50)
    assert window._active_metrics._seek_target == 5.0  # busy seek did not touch timing


def test_discovery_poll_confirms_exactly_once():
    from test_discovery_controller import make
    ctl, w, _log, _ran, _q = make()
    glb = type(ctl)._poll_done.__globals__
    glb["reliability_metrics"] = metrics
    glb["castctl"] = SimpleNamespace(
        player_state=lambda info: (info or {}).get("player_state", "UNKNOWN"),
        volume_percent=lambda info: None, volume_muted=lambda info: False)
    glb["state_labels"] = SimpleNamespace(
        present=lambda s: SimpleNamespace(short=s.lower()))
    calls = []
    real = metrics.confirm_seek
    glb["reliability_metrics"] = SimpleNamespace(
        observe=metrics.observe,
        confirm_seek=lambda *a, **k: calls.append(a[1]) or real(*a, **k))
    w._active_metrics = metrics.SessionMetrics("cast")
    w.external = False
    w.busy = False
    w._refresh_controls = lambda: None
    w._poll_misses = 0
    w._volume_user_ts = 0.0
    w._syncing = False
    w.tracker = SimpleNamespace(set_state=lambda playing: None)
    w.session = None
    w._url_cast_url = None
    w.volume_scale = SimpleNamespace(set_value=lambda v: None)
    w.mute_button = SimpleNamespace(set_active=lambda v: None)
    w._apply_volume_icon = lambda: None
    w._detect_external = lambda: None
    w._maybe_finished = lambda: None
    w._join_slate_observe = lambda info: None
    w._update_header_subtitle = lambda: None
    del w._poll_done  # use the real controller method below
    metrics.begin_seek(w, 30.0)
    ctl._poll_done({"player_state": "PLAYING", "current_time": 30.5})
    assert calls == ["PLAYING"]
    assert len(w._active_metrics._seek_latency_ms) == 1
    ctl._poll_done({"player_state": "PLAYING", "current_time": 31.5})
    assert len(w._active_metrics._seek_latency_ms) == 1
