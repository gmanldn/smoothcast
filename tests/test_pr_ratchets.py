"""A new ratchet hit holds a PR; red that develop already has does not (#2108)."""
from __future__ import annotations

import importlib
from pathlib import Path
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts" / "ci"), str(ROOT / "scripts")]
import pr_ratchets

RATCHET = '''from pathlib import Path


def test_debt_budget():
    hits = sorted(p.name for p in Path(__file__).parent.parent.glob("*.debt"))
    assert hits == [], f"debt: {hits}"
'''


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True,
                          check=True).stdout.strip()


def _commit(repo: Path, *names: str) -> str:
    for name in names:
        (repo / name).write_text("x")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "step", "--allow-empty")
    return _git(repo, "rev-parse", "HEAD")


@pytest.fixture
def repo(tmp_path, monkeypatch):
    # The hermetic HOME hides user-site packages from the child pytest.
    monkeypatch.setenv("PYTHONPATH", str(Path(pytest.__file__).resolve().parents[1]))
    repo = tmp_path / "repo"
    (repo / "tests").mkdir(parents=True)
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "a@b.c")
    _git(repo, "config", "user.name", "t")
    (repo / "tests" / "test_debt.py").write_text(RATCHET)
    (repo / "tests" / "static_ratchets.txt").write_text("# list\ntests/test_debt.py\n")
    return repo


def test_new_hit_holds_the_pr(repo, capsys):
    base = _commit(repo)
    _commit(repo, "mine.debt")
    assert pr_ratchets.check(repo, base) == 1
    assert "NEW ratchet hit" in capsys.readouterr().out


def test_red_already_on_develop_does_not_hold_an_unrelated_pr(repo, capsys):
    base = _commit(repo, "old.debt")
    _commit(repo, "unrelated.txt")
    assert pr_ratchets.check(repo, base) == 0
    assert "already red on develop" in capsys.readouterr().out


def test_adding_to_a_red_ratchet_holds_and_dropping_it_from_the_list_does_not_hide_it(repo):
    base = _commit(repo, "old.debt")
    (repo / "tests" / "static_ratchets.txt").write_text("tests/test_other.py\n")
    (repo / "tests" / "test_other.py").write_text("def test_ok():\n    assert 1 + 1 == 2\n")
    _commit(repo, "mine.debt")
    assert pr_ratchets.check(repo, base) == 1


def test_run_that_names_no_test_holds(repo):
    base = _commit(repo)
    assert pr_ratchets.check(repo, base, runner=lambda tree, files: (3, "crash", {})) == 1


def test_collection_error_is_a_hit_only_when_new():
    assert pr_ratchets.new_hits({"tests/test_a.py": ()}, {}) == ["tests/test_a.py"]
    assert pr_ratchets.new_hits({"tests/test_a.py": ()}, {"tests/test_a.py": ()}) == []


def test_the_job_is_wired_into_the_workflow_the_coordinator_reads():
    yaml = pytest.importorskip("yaml")
    workflow = yaml.safe_load((ROOT / ".github/workflows/pr-identity.yml").read_text(encoding="utf-8"))
    steps = workflow["jobs"]["ratchets"]["steps"]
    assert any("scripts/ci/pr_ratchets.py" in step.get("run", "") for step in steps)


@pytest.mark.parametrize("codes, verdict", [
    ((0, 0), "ok"), ((1, 0), "red"), ((0, 1), "red"), ((None, 0), "unverified"), ((2, 0), "unverified"),
    ((1, None), "red")])
def test_ship_runs_the_hosted_ratchets_before_queueing(monkeypatch, codes, verdict):
    agent = importlib.import_module("agent")
    left, ran = list(codes), []

    def check(cmd, timeout):
        ran.append(cmd[1:])
        code = left.pop(0)
        if code is None:
            return None, "no permit"
        return subprocess.CompletedProcess(cmd, code, stdout="NEW ratchet hit" if code else "", stderr=""), ""

    monkeypatch.setattr(agent, "run_headless_check", check)
    status, proven, _report = agent.debt_ratchets("b" * 40)
    assert status == verdict
    assert bool(proven) == (verdict == "ok")
    assert ran[0][:3] == ["scripts/ci/weak_test_delta.py", "--base", "b" * 40]
    assert len(ran[0][-1]) == 40  # weak_test_delta refuses "HEAD"
    assert ran[1] == ["scripts/ci/pr_ratchets.py", "--base", "b" * 40]  # always tried too


@pytest.mark.parametrize("code, out, verdict", [
    (1, "ratchet run exit 9 named no failing test; holding", "unverified"),
    (0, "already red on develop, not holding: tests/test_a.py::test_a", "baseline")])
def test_ship_does_not_call_an_unproven_or_baseline_run_red_or_clean(monkeypatch, code, out, verdict):
    agent = importlib.import_module("agent")
    codes = [subprocess.CompletedProcess([], 0, stdout="", stderr=""),
             subprocess.CompletedProcess([], code, stdout=out, stderr="")]
    monkeypatch.setattr(agent, "run_headless_check", lambda cmd, timeout: (codes.pop(0), ""))
    status, proven, _report = agent.debt_ratchets("b" * 40)
    assert (status, proven) == (verdict, set())
