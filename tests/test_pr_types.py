"""A new type error holds a PR before it merges; one that develop already has does not (#10773)."""
from __future__ import annotations

from pathlib import Path
import re
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts" / "ci"))
import pr_types

OLD = 'src/a.py:7: error: Module has no attribute "WinDLL"  [attr-defined]\n'
MOVED = OLD.replace(":7:", ":19:")
NEW = 'src/a.py:30: error: Incompatible return value type (got "str", expected "int")  [return-value]\n'
TOTAL = "Found 1 error in 1 file (checked 9 source files)\n"


@pytest.fixture
def repo(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    for args in (["init", "-q"], ["-c", "user.email=a@b.c", "-c", "user.name=t", "commit", "-qm", "base", "--allow-empty"]):
        subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)
    return repo


@pytest.mark.parametrize("head, base, verdict", [
    ((0, "Success"), None, 0),                              # clean: develop is not checked at all
    ((1, NEW + TOTAL), (0, "Success"), 1),
    ((1, MOVED + TOTAL), (1, OLD + TOTAL), 0),              # develop's own, on another line
    ((1, MOVED + NEW), (1, OLD), 1),
    ((1, OLD + MOVED), (1, OLD), 1),                        # the same words a second time are a second error
    ((2, "mypy: error: no such option"), None, 1),          # a run that checked nothing is no pass
], ids=["clean", "new", "old", "old and new", "twice", "no verdict"])
def test_only_a_new_error_holds_the_pr(repo, head, base, verdict):
    asked = []

    def runner(tree):
        asked.append(tree)
        assert tree.is_dir()
        answer = head if tree == repo else base
        assert answer is not None, "develop was checked without need"
        return answer
    assert pr_types.check(repo, "HEAD", runner=runner) == verdict
    assert len(asked) == (1 if base is None else 2)
    listed = subprocess.run(["git", "worktree", "list"], cwd=repo, capture_output=True, text=True, check=True).stdout
    assert len(listed.splitlines()) == 1                    # the copy of develop is gone


def test_every_pr_is_checked_with_the_same_mypy_as_the_full_run():
    yaml = pytest.importorskip("yaml")

    def job(workflow, name):
        text = (ROOT / ".github" / "workflows" / workflow).read_text(encoding="utf-8")
        return yaml.safe_load(text)["jobs"][name]

    def facts(job):
        python = next(step["with"]["python-version"] for step in job["steps"] if "setup-python" in step.get("uses", ""))
        return job["runs-on"], python, re.findall(r"mypy==[\d.]+", "\n".join(step.get("run", "") for step in job["steps"]))
    full, pull = job("verify.yml", "typecheck"), job("pr-identity.yml", "ratchets")
    assert facts(pull) == facts(full) and len(facts(full)[2]) == 1
    assert any("scripts/ci/pr_types.py" in step.get("run", "") for step in pull["steps"])
    assert "if" not in pull                                 # on every PR, drafts too
