"""Live queue-journal gate (#9375): 2,000 moves, one and eight writers, real disk.

Opt-in (``SMOOTHCAST_PERF=1``), like the other gates here; compared against
docs/queue-journal-baseline.json when that was recorded on the same kind of runner.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "ci"))
import queue_journal_benchmark as qjb
from perf.gate import SKIP_UNLESS_PERF

SLACK = float(os.environ.get("SMOOTHCAST_PERF_SLACK") or 1.0)


@pytest.mark.perf
@SKIP_UNLESS_PERF
def test_queue_edit_latency_meets_the_budgets_and_the_baseline():
    baseline = json.loads(qjb.BASELINE.read_text(encoding="utf-8"))

    def measure(runner):
        report = qjb.run(runner)
        print("\n" + json.dumps(report, indent=2))
        return report

    _report, problems = qjb.gate(qjb.default_runner(), baseline, slack=SLACK, measure=measure)
    assert problems == []
