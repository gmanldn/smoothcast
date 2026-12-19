"""`agent.py ship` refuses a test removal before queueing it (#8387)."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import agent  # noqa: E402

SCRIPT = ROOT / "scripts" / "ci" / "ship_retention.py"
BODY = "def test_one():\n    assert 1\n\n\ndef test_two():\n    assert 2\n"


def _git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), "-c", "user.email=a@b.c", "-c", "user.name=t", *args],
                          capture_output=True, text=True, check=True).stdout.strip()


def _repo(tmp_path, new_body):
    _git(tmp_path, "init", "-q")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_a.py").write_text(BODY)
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-qm", "base")
    _git(tmp_path, "update-ref", "refs/remotes/origin/develop", "HEAD")
    (tmp_path / "tests" / "test_a.py").write_text(new_body)
    _git(tmp_path, "commit", "-qam", "change")
    return subprocess.run([sys.executable, str(SCRIPT)], cwd=tmp_path, capture_output=True, text=True)


def test_a_removed_test_scope_is_refused_before_queueing(tmp_path):
    out = _repo(tmp_path, "def test_one():\n    assert 1\n")
    assert out.returncode == 1 and "test_two" in out.stdout and "would hold" in out.stdout


def test_an_added_test_passes(tmp_path):
    assert _repo(tmp_path, BODY + "\n\ndef test_three():\n    assert 3\n").returncode == 0


def test_the_gate_runs_only_when_tests_changed():
    names = [n for n, _ in agent.plan_checks(["tests/test_a.py"], {})]
    assert "test-retention" in names
    assert "test-retention" not in [n for n, _ in agent.plan_checks(["src/x.py"], {})]
