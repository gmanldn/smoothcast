"""#5618: real-git proof that prepare() chains a second candidate on top of the first."""
from __future__ import annotations

from pathlib import Path
import re
import subprocess
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "ci"))
import integration_queue as q  # noqa: E402
from check_pr_identity import validate  # noqa: E402

VERSION = "src/version.py"
START_PATCH = 5


def _git(repo, *args):
    return subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True).stdout.strip()


def _patch(sha):
    return int(re.search(r"^PATCH = (\d+)$", _git(".", "show", f"{sha}:{VERSION}"), re.M).group(1))


@pytest.fixture
def fixture(tmp_path, monkeypatch):
    """develop at PATCH 5 plus two independent ticket sources, both branched from develop."""
    r = tmp_path / "r"
    (r / "src").mkdir(parents=True)
    _git(r, "init", "-q", "-b", "develop")
    _git(r, "config", "user.email", "t@example.invalid")
    _git(r, "config", "user.name", "T")
    (r / VERSION).write_text(f"MAJOR = 2\nMINOR = 7\nPATCH = {START_PATCH}\n")
    (r / "a.py").write_text("a = 0\n")
    (r / "b.py").write_text("b = 0\n")
    _git(r, "add", ".")
    _git(r, "commit", "-qm", "root")
    base = _git(r, "rev-parse", "HEAD")
    heads = []
    for name in ("a", "b"):
        _git(r, "checkout", "-q", "-b", f"ticket-{name}", base)
        (r / f"{name}.py").write_text(f"{name} = 1\n")
        _git(r, "commit", "-qam", f"ticket {name}")
        heads.append(_git(r, "rev-parse", "HEAD"))
    _git(r, "checkout", "-q", "develop")
    monkeypatch.chdir(r)
    return base, heads[0], heads[1]


def test_chained_candidate_takes_next_patch_and_validates(fixture):
    base, head_a, head_b = fixture
    cand_a = q.prepare(base, head_a, "sc/issue-1-a")
    assert _patch(cand_a) == START_PATCH + 1
    # Chain: the younger ticket is prepared against candidate A as if A were develop.
    cand_b = q.prepare(cand_a, head_b, "sc/issue-2-b")
    assert _patch(cand_b) == START_PATCH + 2
    validate(cand_a, cand_b, "sc/issue-2-b")
    # The chain carries both tickets' source and A's allocation.
    assert _git(".", "show", f"{cand_b}:a.py") == "a = 1"
    assert _git(".", "show", f"{cand_b}:b.py") == "b = 1"
    assert _git(".", "merge-base", "--is-ancestor", cand_a, cand_b) == ""
