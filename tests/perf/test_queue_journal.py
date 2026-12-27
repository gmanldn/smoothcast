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

SLACK = float(os.environ.get("SMOOTHCAST_PERF_SLACK") or 1.0)


@pytest.mark.perf
@pytest.mark.skipif(not os.environ.get("SMOOTHCAST_PERF"),
                    reason="performance gates run with SMOOTHCAST_PERF=1")
def test_queue_edit_latency_meets_the_budgets_and_the_baseline():
    baseline = json.loads(qjb.BASELINE.read_text(encoding="utf-8"))
    report = qjb.run(qjb.default_runner())
    print("\n" + json.dumps(report, indent=2))
    assert qjb.evaluate(report, baseline, slack=SLACK) == []
