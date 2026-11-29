"""CLI smoke for the disk-backed production upload benchmark (#573)."""
import json
from pathlib import Path
import subprocess
import sys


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
