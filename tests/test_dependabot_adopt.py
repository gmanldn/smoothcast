"""#8743: green Dependabot PRs become ordinary ticket PRs; anything else is left alone.

Offline: git and gh are stubbed.
"""
from __future__ import annotations

import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "ci"))

import dependabot_adopt as adopter  # noqa: E402

HEAD = "a" * 40
BOT = [{"login": "dependabot[bot]"}]


def row(**changes):
    made = {"number": 7, "title": "build(deps): bump x", "author": {"login": "app/dependabot"},
            "baseRefName": "develop", "headRefName": "dependabot/pip/x", "headRefOid": HEAD,
            "isCrossRepository": False, "isDraft": False,
            "files": [{"path": "pyproject.toml"}], "commits": [{"authors": BOT}],
            "statusCheckRollup": [{"name": "ci", "conclusion": "SUCCESS"},
                                  {"name": adopter.UNALLOCATED_CHECK, "conclusion": "FAILURE"}]}
    return {**made, **changes}


@pytest.mark.parametrize("changes", [
    {"author": {"login": "someone"}},
    {"isCrossRepository": True},
    {"files": [{"path": "src/cast_path.py"}]},
    {"commits": [{"authors": BOT}, {"authors": [{"login": "someone"}]}]},
    {"statusCheckRollup": [{"name": "ci", "conclusion": "FAILURE"}]},
    {"statusCheckRollup": [{"name": "ci", "status": "IN_PROGRESS", "conclusion": ""}]},
    {"statusCheckRollup": []},
])
def test_untrusted_or_unfinished_prs_are_left_alone(changes):
    assert adopter.eligible(row())
    assert not adopter.eligible(row(**changes))


def run(adopted_heads=(), merge=lambda base, head: "tree"):
    calls = []

    def gh(*args):
        calls.append(args)
        if args[:2] == ("pr", "list"):
            if "--author" in args:
                return json.dumps([row()])
            return json.dumps([{"headRefName": name} for name in adopted_heads])
        if args[:2] == ("issue", "list"):
            return "[]"
        return "https://github.com/o/r/issues/99\n" if args[0] == "issue" else ""

    def git(*args):
        calls.append(args)
        return "b" * 40 if args[0] == "rev-parse" else ""

    done = adopter.adopt(gh=gh, git=git, merge_tree=merge, commit_tree=lambda *a: "c" * 40,
                         repo="o/r", label="ready", log=lambda *a: None)
    return done, calls


def test_green_bump_is_recut_labelled_and_never_forced():
    done, calls = run()
    assert done == [7]
    push = next(c for c in calls if c[0] == "push")
    assert push == ("push", "origin", "c" * 40 + ":refs/heads/sc/issue-99-dependabot-7")
    created = next(c for c in calls if c[:2] == ("pr", "create"))
    assert created[created.index("--label") + 1] == "ready"


def test_already_adopted_or_conflicting_prs_create_nothing():
    def conflict(base, head):
        raise RuntimeError("conflict")

    for done, calls in (run(adopted_heads=["sc/issue-5-dependabot-7"]), run(merge=conflict)):
        assert done == []
        assert not [c for c in calls if c[0] == "push" or c[:2] == ("issue", "create")]
