"""Exact-file Ruff baselines (#5831): a baselined rule may not gain hits in any file."""
from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("ruff_baseline", ROOT / "scripts" / "ci" / "ruff_baseline.py")
ruff_baseline = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ruff_baseline)


@pytest.mark.parametrize("rule", ["B023", "BLE001", "RUF100"])
def test_rule_gains_no_new_hits(rule):
    baseline = ruff_baseline.load().get(rule)
    assert baseline is not None, f"no {rule} baseline: python3 scripts/ci/ruff_baseline.py --write {rule}"
    bad = ruff_baseline.regressions(rule, ruff_baseline.counts(rule), baseline)
    assert not bad, (f"{rule} gained hits (file: now, allowed). Fix the code rather than raising "
                     f"the baseline: {bad}")


def test_regressions_flags_growth_and_new_files_only():
    base = {"a.py": 2, "b.py": 1}
    assert ruff_baseline.regressions("X", {"a.py": 2, "b.py": 0}, base) == {}
    assert ruff_baseline.regressions("X", {"a.py": 3}, base) == {"a.py": (3, 2)}
    assert ruff_baseline.regressions("X", {"new.py": 1}, base) == {"new.py": (1, 0)}
