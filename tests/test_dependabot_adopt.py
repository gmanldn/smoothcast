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
            "files": [{"path": "pyproject.toml"}], "commits": [{"authors": BOT, "oid": HEAD}],
            "statusCheckRollup": [{"name": "ci", "conclusion": "SUCCESS"},
                                  {"name": adopter.UNALLOCATED_CHECK, "conclusion": "FAILURE"}]}
    return {**made, **changes}


@pytest.mark.parametrize("changes", [
    {"author": {"login": "someone"}},
    {"isCrossRepository": True},
    {"files": [{"path": "src/cast_path.py"}]},
    {"commits": [{"authors": BOT, "oid": HEAD}, {"authors": [{"login": "someone"}]}]},
    {"statusCheckRollup": [{"name": "ci", "conclusion": "FAILURE"}]},
    {"statusCheckRollup": [{"name": "ci", "status": "IN_PROGRESS", "conclusion": ""}]},
    {"statusCheckRollup": []},
])
def test_untrusted_or_unfinished_prs_are_left_alone(changes):
    assert adopter.eligible(row())
    assert not adopter.eligible(row(**changes))


def test_develop_merge_is_tolerated_but_only_the_bot_commit_is_carried():
    merged = [{"authors": BOT, "oid": HEAD},
              {"authors": [{"login": "someone"}], "oid": "d" * 40,
               "messageHeadline": "Merge branch 'develop' into dependabot/pip/x"}]
    assert adopter.eligible(row(commits=merged)) and adopter.bot_head(merged) == HEAD


def test_merged_adoption_closes_the_original_and_its_ticket():
    calls = []

    def read(*args):
        if args[:2] == ("issue", "list"):
            return [{"number": 99, "title": "deps: adopt Dependabot PR #7"}]
        return [{"number": 120, "headRefName": "sc/issue-99-dependabot-7"}]

    waiting = {7}
    adopter.settle(gh=lambda *a: calls.append(a), read=read, repo="o/r", waiting=waiting,
                   log=lambda *a: None)
    assert [c[:3] for c in calls] == [("pr", "close", "7"), ("issue", "close", "99")]
    assert not waiting


def run(adopted_heads=(), merge=lambda base, head: "tree"):
    calls = []

    def gh(*args):
        calls.append(args)
        if args[:2] == ("pr", "list"):
            if "merged" in args:
                return "[]"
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
