"""CLI smoke for the disk-backed production upload benchmark (#573)."""
import json
from pathlib import Path
import subprocess
import sys

from scripts.ci import bench_mesh_transfers as bench

ROOT = Path(__file__).resolve().parents[1]


def test_disk_backed_scenario_measures_flush_and_cleans_upload(tmp_path):
    report_path = tmp_path / "report.json"
    subprocess.run([
        sys.executable, "scripts/ci/bench_mesh_transfers.py",
        "--size", "64m", "--scenario", "disk-backed-upload",
        "--output", str(report_path),
    ], cwd=ROOT, check=True, timeout=30)

    report = json.loads(report_path.read_text(encoding="utf-8"))
    run = report["runs"][0]
    assert run["scenario"] == "disk-backed-upload"
    assert run["summary"]["corrupt_bytes"] == 0
    assert run["summary"]["fsyncs"] >= 14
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
