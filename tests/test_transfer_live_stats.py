"""Live transfer stats on the web queue (#570): host rate window/elapsed and the page's rendered line."""
from __future__ import annotations

import shutil
import subprocess
import sys
import threading
import types
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import link_acquisition as la  # noqa: E402
import portal  # noqa: E402

SCRIPT = portal._HTML.split("<script>", 1)[1].split("</script>", 1)[0]


def _host(monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(la.time, "monotonic", lambda: clock[0])
    host = types.SimpleNamespace(_lock=threading.RLock(), _revision=0)
    host._change = types.MethodType(la.LinkJobs._change, host)
    job = la._Job(id="a" * 24, owner="o", request="r", source=la.Source("magnet", "0" * 40))
    return host, job, clock


def test_rate_survives_progress_lines_faster_than_the_window(monkeypatch):
    """Regression: lines <0.25 s apart used to keep the rate permanently unknown."""
    host, job, clock = _host(monkeypatch)
    MB = 1024 * 1024
    for step in range(1, 31):  # 10 lines per second, 2 MiB/s
        la.LinkJobs._progress(host, job, step * MB // 5, 100 * MB)
        clock[0] += 0.1
    assert job.rate is not None and abs(job.rate - 2 * MB) < 0.15 * MB


def test_rate_unknown_before_a_window_and_after_restart(monkeypatch):
    host, job, clock = _host(monkeypatch)
    la.LinkJobs._progress(host, job, 1000, 5000)
    assert job.rate is None
    clock[0] += 0.4
    la.LinkJobs._progress(host, job, 2000, 5000)
    assert job.rate is None  # still inside the window: unknown, not zero
    clock[0] += 1.0
    la.LinkJobs._progress(host, job, 3000, 5000)
    assert job.rate and job.rate > 0
    la.LinkJobs._progress(host, job, 10, 5000)  # source restarted
    assert job.rate is None


def test_snapshot_elapsed_ticks_then_freezes(monkeypatch):
    host, job, clock = _host(monkeypatch)
    jobs = la.LinkJobs.__new__(la.LinkJobs)
    jobs._lock, jobs._jobs = host._lock, {job.id: job}
    jobs._revision = 0
    job.stage = "downloading"
    job.started_at = 100.0
    clock[0] = 165.0
    assert jobs.snapshot()[0]["elapsed"] == 65.0
    host._change(job, stage="ready")
    clock[0] = 900.0
    assert jobs.snapshot()[0]["elapsed"] == 65.0


def _node(source):
    if not shutil.which("node"):
        pytest.skip("Node.js required")
    return subprocess.run(["node", "-"], input=source, check=True, text=True, timeout=30,
                          stdout=subprocess.PIPE).stdout


def test_transfer_line_renders_elapsed_rate_bytes_eta_and_honest_unknowns():
    clock = SCRIPT[SCRIPT.index("function clock("):SCRIPT.index("// Format only recognisable")]
    start = SCRIPT.index("function fileUnits(")
    units = SCRIPT[start:SCRIPT.index("\n}\n", start) + 3]
    line = SCRIPT[SCRIPT.index("function transferLine("):SCRIPT.index("// Client-side meter")]
    # transferMeters is hoisted above the queue renderers (fb8cf6319): declare it here and
    # take only the meter function.
    meter = ("const transferMeters=new Map();\n"
             + SCRIPT[SCRIPT.index("// Client-side meter"):SCRIPT.index("function fileUnits(")])
    harness = r"""
const assert=require("node:assert/strict");
""" + clock + units + line + meter + r"""
const MB=1048576;
const full=transferLine(100*MB,300*MB,2*MB,83);
console.log(full);
assert.equal(full,"1:23 elapsed · 2.0 MiB/s · 100 MiB / 300 MiB · about 1:40 left");
const unknownRate=transferLine(100*MB,300*MB,null,5);
console.log(unknownRate);
assert.equal(unknownRate,"0:05 elapsed · — MiB/s · 100 MiB / 300 MiB");
const noTotal=transferLine(50*MB,null,MB,3725);
console.log(noTotal);
assert.equal(noTotal,"1:02:05 elapsed · 1.0 MiB/s · 50 MiB so far (total unknown)");
assert.ok(!/left/.test(noTotal)&&!/ 0\.0 MiB/.test(unknownRate));
assert.equal(transferLine(null,null,null,null),"— MiB/s · Waiting for progress");
let m=meterTransfer("a",0,0);assert.equal(m.rate,null);
m=meterTransfer("a",MB,500);assert.equal(m.rate,null);
m=meterTransfer("a",2*MB,1000);assert.equal(m.rate,2*MB);assert.equal(m.elapsed,1);
m=meterTransfer("a",4*MB,2000);assert.equal(m.rate,2*MB);
m=meterTransfer("a",0,3000);assert.equal(m.rate,null);
"""
    print(_node(harness))
