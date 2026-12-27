"""#9212: the start-latency ratchet logic. Timings are taken by the script, not here."""
from __future__ import annotations

from pathlib import Path
from runpy import run_path

ROOT = Path(__file__).resolve().parents[1]
bench = run_path(str(ROOT / "scripts" / "ci" / "start_latency_benchmark.py"))
BASELINE = {"runner": "a", "medians_s": {"film:start": 4.0}}


def test_a_median_may_grow_by_a_quarter_and_no_more():
    assert bench["regressions"](BASELINE, {"film:start": 5.0}, "a") == []
    assert bench["regressions"](BASELINE, {"film:start": 5.01}, "a")


def test_a_missing_measurement_or_another_runner_is_not_a_pass():
    assert bench["regressions"](BASELINE, {}, "a") == ["film:start: not measured"]
    assert "not comparable" in bench["regressions"](BASELINE, {"film:start": 1.0}, "b")[0]


def test_a_recorded_baseline_covers_every_measured_case():
    expected = {f"{name}:{label}" for name in bench["FILES"] for label in bench["STARTS"]}
    assert len(expected) == 6
    if bench["BASELINE"].is_file():
        import json

        assert set(json.loads(bench["BASELINE"].read_text("utf-8"))["medians_s"]) == expected
