"""CLI smoke for the disk-backed production upload benchmark (#573)."""
import json
import os
from pathlib import Path
import subprocess
import sys
import time

from scripts.ci import bench_mesh_transfers as bench

ROOT = Path(__file__).resolve().parents[1]


def test_disk_backed_scenario_measures_flush_and_cleans_upload(tmp_path):
    report_path = tmp_path / "report.json"
    done = subprocess.run([
        sys.executable, "scripts/ci/bench_mesh_transfers.py",
        "--size", "64m", "--scenario", "disk-backed-upload",
        "--output", str(report_path),
    ], cwd=ROOT, timeout=60, capture_output=True, text=True, encoding="utf-8",
        errors="replace")
    # Surface the script's own output: a bare CalledProcessError hides the cause.
    # Exit 1 means a measured invariant failed; the details live only in the report file.
    detail = ""
    if report_path.exists():
        runs = json.loads(report_path.read_text(encoding="utf-8")).get("runs", [])
        detail = json.dumps([{"invariants": r.get("invariants"), "summary": r.get("summary")}
                             for r in runs], indent=1, default=str)[:3000]
    assert done.returncode == 0, (
        f"bench exited {done.returncode}\n{done.stdout[-1500:]}\n{done.stderr[-3000:]}\n{detail}")

    report = json.loads(report_path.read_text(encoding="utf-8"))
    run = report["runs"][0]
    assert run["scenario"] == "disk-backed-upload"
    assert run["summary"]["corrupt_bytes"] == 0
    # Windows cannot fsync a directory (portal_uploads skips it), so it does the five
    # directory syncs POSIX does and nothing else differs: 9 there against 14 (#2142).
    assert run["summary"]["fsyncs"] >= (9 if os.name == "nt" else 14)
    assert run["summary"]["leaked_fds"] == 0
    assert run["measurements"]["fsync_samples"] == run["summary"]["fsyncs"]
    assert run["measurements"]["durable_bytes"] == 64 * 1024**2
    assert run["measurements"]["files_after_cleanup"] == 0
    assert run["invariants"] == []


def test_integrity_count_includes_every_concurrent_client():
    expected = b"same payload"
    results = [expected, expected, b"wrong payload"]
    # `_corrupt_bytes` reports changed bytes per client, so each corrupted
    # client must be counted once rather than summing its byte magnitude.
    assert sum(bench._corrupt_bytes(result, expected) > 0 for result in results) == 1


def test_baseline_key_requires_same_size_and_full_configuration():
    first = {"scenario": "guests-playing", "size_bytes": 2048,
             "configuration": {"seed": 573, "clients": 4, "rtt_ms": 1,
                               "bandwidth_mbps": 10, "drop_first_upload": False}}
    other_size = {**first, "size_bytes": 4096}
    other_rtt = {**first, "configuration": {**first["configuration"], "rtt_ms": 10}}
    legacy = {"scenario": "guests-playing", "size_bytes": 2048}
    assert bench._baseline_key(first) != bench._baseline_key(other_size)
    assert bench._baseline_key(first) != bench._baseline_key(other_rtt)
    assert bench._baseline_key(legacy) is None
    active = {**first, "scenario": "active-hls-upload",
              "configuration": {**first["configuration"], "player_buffer_s": 2.0,
                                 "inject_player_stall_ms": 0.0}}
    other_buffer = {**active, "configuration": {**active["configuration"],
                                                 "player_buffer_s": 1.0}}
    assert bench._baseline_key(active) != bench._baseline_key(other_buffer)

    encoder = {"scenario": "production-encoder", "size_bytes": 5237,
               "configuration": {"seed": 573, "source_duration_s": 8,
                                 "source_resolution": "320x180", "quality": "balanced",
                                 "software_encode": True}}
    unrelated_transport = {**encoder, "configuration": {
        **encoder["configuration"], "clients": 16, "rtt_ms": 100}}
    other_quality = {**encoder, "configuration": {
        **encoder["configuration"], "quality": "high"}}
    assert bench._baseline_key(encoder) == bench._baseline_key(unrelated_transport)
    assert bench._baseline_key(encoder) != bench._baseline_key(other_quality)


def test_active_hls_upload_exercises_production_handlers_without_starvation(tmp_path):
    source = tmp_path / "seeded.bin"
    bench.generate_payload(source, 64 * 1024, 573)
    result = bench.run_scenario(
        "active-hls-upload", source, 3, 0, 0, False, tmp_path / "work", 573)

    assert result["summary"]["corrupt_bytes"] == 0
    assert result["summary"]["stalls"] == 0
    assert result["measurements"]["upload_clients"] == 3
    assert result["measurements"]["segments_read"] == bench.HLS_SEGMENT_COUNT
    assert result["measurements"]["time_to_first_segment_s"] is not None
    assert result["measurements"]["two_segment_prebuffer_s"] is not None
    assert result["measurements"]["files_after_cleanup"] == 0
    assert "no decoder or receiver ran" in " ".join(result["measurement_limits"])


def test_active_hls_upload_detects_an_injected_stall(tmp_path):
    source = tmp_path / "seeded.bin"
    bench.generate_payload(source, 64 * 1024, 574)
    result = bench.run_scenario(
        "active-hls-upload", source, 1, 0, 0, False, tmp_path / "work", 574,
        player_buffer_s=0.01, inject_player_stall_ms=30)

    assert result["summary"]["stalls"] > 0
    assert result["measurements"]["simulated_stall_seconds"] > 0
    assert any("active playback stalled" in item for item in result["invariants"])


def test_production_encoder_is_an_opt_in_scenario(tmp_path, monkeypatch):
    observed = []
    monkeypatch.setattr(
        bench, "_production_encoder",
        lambda work_dir, seed: observed.append((work_dir, seed)) or {"scenario": "production-encoder"},
    )
    result = bench.run_scenario(
        "production-encoder", tmp_path / "no-payload-needed", 1, 0, 0,
        False, tmp_path / "production", 42,
    )

    assert "production-encoder" not in bench.SCENARIOS
    assert "production-encoder" in bench.OPTIONAL_SCENARIOS
    assert result == {"scenario": "production-encoder"}
    assert observed == [(tmp_path / "production", 42)]


def test_active_hls_upload_detects_a_stalled_producer(tmp_path):
    source = tmp_path / "seeded.bin"
    bench.generate_payload(source, 64 * 1024, 575)
    result = bench.run_scenario(
        "active-hls-upload", source, 1, 0, 0, False, tmp_path / "work", 575,
        player_buffer_s=0.01, inject_slow_producer_ms=40)

    assert result["summary"]["stalls"] > 0
    assert result["measurements"]["injected_slow_producer_ms"] == 40
    assert result["measurements"]["segments_read"] == bench.HLS_SEGMENT_COUNT
    assert result["summary"]["corrupt_bytes"] == 0
    assert result["measurements"]["files_after_cleanup"] == 0
    assert any("active playback stalled" in item for item in result["invariants"])


def test_slow_producer_clock_starts_with_the_player_not_the_thread(tmp_path, monkeypatch):
    """A player that starts late on a loaded host must still see the injected stall.

    Only the first segment may exist before the player's first request; every later one is
    published on the producer's own 40 ms cadence measured from the player's start.
    """
    import server as hls_server  # the module the benchmark imports lazily

    real_server, real_publish = hls_server.ThreadingHTTPServer, bench._publish_benchmark_segment
    real_urlopen = bench.urllib.request.urlopen
    published, requested = [], []

    def late_server(*args, **kwargs):  # after the producer thread started, before the player
        time.sleep(bench.HLS_SEGMENT_COUNT * 0.040 + 0.5)
        return real_server(*args, **kwargs)

    def publish(path, payload):
        published.append(time.perf_counter())
        return real_publish(path, payload)

    def urlopen(*args, **kwargs):
        requested.append(time.perf_counter())
        return real_urlopen(*args, **kwargs)

    monkeypatch.setattr(hls_server, "ThreadingHTTPServer", late_server)
    monkeypatch.setattr(bench, "_publish_benchmark_segment", publish)
    monkeypatch.setattr(bench.urllib.request, "urlopen", urlopen)
    source = tmp_path / "seeded.bin"
    bench.generate_payload(source, 64 * 1024, 575)
    result = bench.run_scenario(
        "active-hls-upload", source, 1, 0, 0, False, tmp_path / "work", 575,
        player_buffer_s=0.01, inject_slow_producer_ms=40)

    assert len(published) == bench.HLS_SEGMENT_COUNT and requested
    assert all(at > requested[0] for at in published[1:]), "producer ran ahead of the player"
    assert result["summary"]["stalls"] > 0


def test_explain_is_read_only_and_redacted(tmp_path):
    report = tmp_path / "r.json"
    report.write_text(json.dumps({"machine": "host 192.168.1.5", "runs": [{
        "scenario": "node-copy", "size_label": "2m",
        "summary": {"mib_s": 1.0, "retransmitted": 5,
                    "operation_ms": {"p50": 1, "p95": 2, "p99": 3}},
        "bottleneck_hypothesis": "see 'movie night.mp4' on 10.0.0.2",
        "invariants": []}]}), encoding="utf-8")
    out = bench.explain(report)
    text = json.dumps(out)
    assert "192.168" not in text and "10.0.0.2" not in text and "movie" not in text
    assert out["runs"][0]["latency_ms"] == {"p50": 1, "p95": 2, "p99": 3}
    assert out["runs"][0]["fallback"] == "retried after injected disconnect"


def test_committed_baseline_is_comparable_and_clean():
    baseline = json.loads((ROOT / "docs" / "mesh-transfer-baseline.json").read_text(encoding="utf-8"))
    runs = baseline["runs"]
    assert {run["scenario"] for run in runs} >= set(bench.SCENARIOS)
    for run in runs:
        assert bench._baseline_key(run) is not None
        assert run["invariants"] == []
        assert run["summary"]["corrupt_bytes"] == 0


def test_benchmark_segment_is_invisible_until_complete(tmp_path, monkeypatch):
    target = tmp_path / "segment-00000000000000000000000000000000-00000.ts"
    payload = b"a" * 32768 + b"b" * 32768
    observed = []
    original = Path.write_bytes

    def split_write(path, data):
        if path.parent != tmp_path:
            return original(path, data)
        with path.open("wb") as stream:
            stream.write(data[:len(data) // 2])
            stream.flush()
            observed.append(path.stat().st_size)
            assert not target.exists(), "published segment visible during a partial write"
            stream.write(data[len(data) // 2:])
        return len(data)

    monkeypatch.setattr(Path, "write_bytes", split_write)
    bench._publish_benchmark_segment(target, payload)
    assert observed == [32768]
    assert target.read_bytes() == payload
    assert list(tmp_path.iterdir()) == [target]


def test_absolute_gate_flags_slow_latency_and_unfair_shares():
    metrics = bench.transfer_metrics
    healthy = {"fairness": 1.0, "operation_ms": {"p50": 10.0, "p95": 50.0, "p99": 90.0}}
    assert metrics.absolute_gate(healthy, "2m") == []
    assert metrics.gate_coverage(healthy, "2m") == []

    unfair = {"fairness": 0.4, "operation_ms": {"p95": metrics.LATENCY_P95_MS["2m"] + 1}}
    failures = metrics.absolute_gate(unfair, "2m")
    assert any("fairness" in item for item in failures)
    assert any("p95 operation latency" in item for item in failures)


def test_gate_coverage_reports_unmeasured_inputs_without_failing():
    metrics = bench.transfer_metrics
    # The synthetic encoder start measures neither per-client shares nor percentiles.
    encoder = {"fairness": None, "operation_ms": {}}
    assert metrics.absolute_gate(encoder, "synthetic-source") == []
    assert metrics.gate_coverage(encoder, "synthetic-source") == ["fairness"]


def test_trend_line_is_compact_and_keeps_unknown_as_null():
    metrics = bench.transfer_metrics
    line = metrics.trend_line("node-copy", "2m", {
        "operation_ms": {"p50": 1.0, "p95": 2.0, "p99": 3.0},
        "fairness": 0.99, "mib_s": 12.5, "corrupt_bytes": 0})
    assert line == {"scenario": "node-copy", "size": "2m", "p50_ms": 1.0, "p95_ms": 2.0,
                    "p99_ms": 3.0, "fairness": 0.99, "mib_s": 12.5, "corrupt_bytes": 0}
    assert metrics.trend_line("production-encoder", "synthetic-source", {})["p95_ms"] is None


def test_gate_is_opt_in_and_trend_lines_are_reported(tmp_path):
    def run(*extra):
        report_path = tmp_path / "report.json"
        done = subprocess.run(
            [sys.executable, "scripts/ci/bench_mesh_transfers.py",
             "--size", "64k", "--scenario", "node-copy", "--output", str(report_path), *extra],
            cwd=ROOT, timeout=60, capture_output=True, text=True, encoding="utf-8",
            errors="replace")
        return done, json.loads(report_path.read_text(encoding="utf-8"))

    plain, report = run()
    assert plain.returncode == 0, plain.stderr[-800:]
    assert report["gate"]["enabled"] is False
    assert "gate_failures" not in report["runs"][0]

    gated, report = run("--gate", "--trend")
    assert gated.returncode == 0, gated.stdout[-800:] + gated.stderr[-800:]
    assert report["gate"]["enabled"] is True
    assert report["gate"]["fairness_min"] == bench.transfer_metrics.FAIRNESS_MIN
    gated_run = report["runs"][0]
    assert gated_run["gate_failures"] == []
    assert gated_run["gate_coverage"] == []
    assert report["trend"] and set(report["trend"][0]) == {
        "scenario", "size", "p50_ms", "p95_ms", "p99_ms", "fairness", "mib_s", "corrupt_bytes"}
    assert "trend " in gated.stderr and '"p95_ms"' in gated.stderr
