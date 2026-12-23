import json
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts" / "ci"))
sys.path.insert(0, str(ROOT / "scripts"))
import agent
import ship_report
import ship_telemetry as tel


def test_session_records_phases_retries_and_scrubbed_refusal(tmp_path, capsys):
    ring = tmp_path / "ring.jsonl"
    calls = {"n": 0}

    class Patch:
        @staticmethod
        def assign_shipment_patch():
            calls["n"] += 1

    def merge_origin_develop():
        # Windows clocks tick in ~15 ms steps: wait until the clock has visibly advanced.
        started = time.monotonic()
        time.sleep(0.01)
        while time.monotonic() - started < 0.03:  # three ticks of the coarsest clock
            time.sleep(0.005)

    ns = {"merge_origin_develop": merge_origin_develop, "ship_patch": Patch}

    def fn(_args):
        ns["merge_origin_develop"]()
        Patch.assign_shipment_patch()
        Patch.assign_shipment_patch()
        print("refused: /home/someone/secret/x token=abc123")
        return 6

    with tel.session("ship", ns, ring) as rec:
        fn(None)
        rec.exit_code = 6
    row = json.loads(ring.read_text())
    assert row["phases"]["rebase"] > 0 and row["retries"] == 1 and row["exit"] == 6
    assert "/home" not in row["refusal"] and "abc123" not in row["refusal"]
    assert ns["merge_origin_develop"] is merge_origin_develop  # restored
    assert Patch.assign_shipment_patch.__name__ == "assign_shipment_patch"


def test_ring_is_bounded(tmp_path):
    ring = tmp_path / "r.jsonl"
    for i in range(30):
        tel.append({"i": i, "pad": "x" * 500}, ring, limit=10)
    lines = ring.read_text().splitlines()
    assert len(lines) <= 30 and json.loads(lines[-1])["i"] == 29
    tel.append({"i": 99}, ring, limit=10)
    assert len(ring.read_text().splitlines()) <= 10


def test_report_percentiles_and_sinks():
    rows = [{"cmd": "ship", "total": t, "phases": {"checks": t * 0.8, "fetch": 1.0},
             "retries": 1, "exit": 0} for t in (10, 20, 100)]
    rows.append({"cmd": "finish", "total": 3, "phases": {}, "exit": 2,
                 "refusal": "local HEAD is not on develop"})
    s = ship_report.summarize(rows, [60, 600])
    assert s["phases"]["ship.checks"]["p50"] == 16.0
    assert s["top_sinks"][0] == "ship.checks"
    assert s["refusals"][0] == ("local HEAD is not on develop", 1)
    assert s["phases"]["pr.open_to_merge"]["p95"] == 600
    assert "top time sinks" in ship_report.render(s)


def test_report_summarizes_lease_conflicts_and_waits():
    rows = [
        {"cmd": "ship", "total": 5, "phases": {"checks": 1}, "lease": {
            "attempts": 1, "conflicts": 0, "waited": 0.0, "acquired": True}},
        {"cmd": "ship", "total": 40, "phases": {"checks": 1}, "exit": 3, "lease": {
            "attempts": 3, "conflicts": 3, "waited": 30.0, "acquired": False}},
        {"cmd": "ship", "total": 20, "phases": {"checks": 1}},
    ]
    lease = ship_report.summarize(rows)["lease"]
    assert lease["runs"] == 2 and lease["conflicted"] == 1 and lease["gave_up"] == 1
    assert lease["wait_p95"] == 30.0 and lease["wait_total"] == 30.0
    assert "1 hit a conflict, 1 gave up" in ship_report.render(ship_report.summarize(rows))


def test_session_records_lease_stats_in_the_ring(tmp_path):
    ns = {"agent_leases": type("M", (), {"LAST_STATS": {"attempts": 2, "conflicts": 1,
                                                        "waited": 15.0, "acquired": True}})}
    ns["agent_leases"].LAST_STATS.clear()
    ring = tmp_path / "ring.jsonl"
    with tel.session("ship", ns, ring):
        ns["agent_leases"].LAST_STATS.update(attempts=2, conflicts=1, waited=15.0, acquired=True)
    row = json.loads(ring.read_text().splitlines()[-1])
    assert row["lease"] == {"attempts": 2, "conflicts": 1, "waited": 15.0, "acquired": True}


def test_phases_are_exclusive_and_cover_the_whole_session(tmp_path, monkeypatch):
    ring = tmp_path / "ring.jsonl"
    clock, main = [100.0], threading.current_thread()
    monkeypatch.setattr(tel, "time", SimpleNamespace(monotonic=lambda: clock[0], time=time.time))

    def spin(seconds=0.05):
        if threading.current_thread() is main:  # overlapping threads cost no wall time
            clock[0] += seconds

    class Slots:
        @staticmethod
        def acquire():
            spin()

    ns = {"ship_slots": Slots, "git": lambda *args: spin()}
    ns["run_headless_check"] = lambda: (spin(), ns["git"]("fetch"), threading.Thread(
        target=ns["git"], args=("fetch",)).start())
    with tel.session("ship", ns, ring):
        Slots.acquire()
        tel.mark("guards")
        spin()
        ns["run_headless_check"]()
        spin()
    tel.mark("after")  # no session: ignored
    row = json.loads(ring.read_text())
    phases = row["phases"]
    assert {"slot_wait", "preflight", "guards", "checks", "fetch"} <= set(phases)
    assert "after" not in phases and row["calls"]["fetch"] == 1  # the worker thread is not counted
    assert abs(sum(phases.values()) - row["total"]) < 0.02  # no gap and nothing counted twice
    # One spin each: the fetch nested inside the check is taken out of "checks".
    assert phases["fetch"] == pytest.approx(0.05) and phases["checks"] == pytest.approx(0.05)
    assert ship_report.summarize([row, {"cmd": "ship", "total": 99, "phases": {}}])["coverage"] >= 0.95


def test_tests_for_finds_importers_behind_the_literal_prefilter():
    tests = {"tests/test_a.py": "x = 1\n  from widget import y\n",
             "tests/test_b.py": "import widget\n",
             "tests/test_c.py": "PATH = 'scripts/widget.py'\n",
             "tests/test_d.py": "# widget is only mentioned\n",
             "tests/test_widget_x.py": ""}
    assert agent.tests_for(["scripts/widget.py"], tests) == [
        "tests/test_widget_x.py", "tests/test_a.py", "tests/test_b.py", "tests/test_c.py"]
