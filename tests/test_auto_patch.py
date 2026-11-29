"""Offline policy checks for automatic post-integration PATCH allocation."""
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "ci"))
import auto_patch


def source(version):
    return "\n".join(f"{key} = {value}" for key, value in
                     zip(("MAJOR", "MINOR", "PATCH"), version))


@pytest.mark.parametrize("before,after,wanted", [
    ((2, 3, 571), (2, 3, 571), True),
    ((2, 3, 571), (2, 3, 572), False),
    ((2, 3, 571), (2, 4, 0), False),
    ((2, 3, 571), (3, 0, 0), False),
])
def test_version_changing_tip_needs_no_second_bump(before, after, wanted):
    def git(*args):
        return {("rev-parse", "tip^"): "parent",
                ("show", "parent:src/version.py"): source(before),
                ("show", "tip:src/version.py"): source(after)}[args]
    assert auto_patch.needs_patch("tip", git) is wanted


def test_workflow_is_serialised_and_never_pushes_develop():
    text = (Path(__file__).resolve().parents[1] / ".github/workflows/auto-patch.yml").read_text()
    assert "group: smoothcast-develop-patch-writer" in text
    assert "cancel-in-progress: false" in text
    assert '--base develop --head "$branch"' in text
    assert '--match-head-commit "$head"' in text
    assert 'git merge-base --is-ancestor "$head" origin/develop' in text
    assert 'git push origin "$head:refs/heads/$branch"' in text
