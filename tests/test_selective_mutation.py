"""Mutation gate for the selective staging tree builder (#4696): every guard must be tested."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "ci"))
import selective_mutation as sm


# The unmutated tree, then one case per mutant. Each is a whole run of the git-backed
# cases; all of them in one case outran the 180 s limit on hosted macOS (run 51594839167).
@pytest.mark.parametrize("mutant", [None, *sm.MUTANTS],
                         ids=["unmutated", *(m[0] for m in sm.MUTANTS)])
def test_baseline_passes_and_every_mutant_is_killed(mutant):
    if mutant is None:
        assert sm.run_tests(None) == []
        return
    mutated = sm.mutate(sm.SOURCE.read_text(encoding="utf-8"), *mutant[1:])
    assert sm.run_tests(mutated, first_failure=True), (
        "a guard in selective_tree.py has no test; add one that fails without it")


def test_the_harness_detects_a_surviving_mutant():
    original = sm.SOURCE.read_text(encoding="utf-8")
    # Mutating a comment-free docstring word changes no behaviour, so it must survive.
    assert sm.run_tests(original.replace("Only regular files are supported.", "Only regular files work.")) == []


def test_a_mutant_stopped_at_its_first_failure_policy_still_reports_survivors(monkeypatch):
    benign = ("benign", "Only regular files are supported.", "Only regular files work.")
    monkeypatch.setattr(sm, "MUTANTS", [benign, sm.MUTANTS[0]])
    assert sm.survivors() == ["benign"]


def test_anchor_must_be_unique():
    with pytest.raises(ValueError):
        sm.mutate("a a", "a", "b")
    with pytest.raises(ValueError):
        sm.mutate("a", "z", "b")
