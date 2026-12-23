#!/usr/bin/env python3
"""Nightly soundness audit of affected-test selection (#2106).

    python3 scripts/ci/selector_audit.py [--report audit.json]

Takes the two newest hosted full runs (JUnit of qualify-test/Verify), finds the
test files that turned red between them, and reports every one the selector
would not have picked for the commits in between: a selector miss. Runs no tests.

Exit 0 audited without misses, 1 misses, 2 NOT AUDITED (no comparable evidence
is never reported as "no misses"). A flaky test can show as a miss: check it.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import subprocess
import sys
import tempfile

SCRIPTS = Path(__file__).resolve().parents[1]
ROOT = SCRIPTS.parent
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(SCRIPTS / "ci"))
import batch_certify as bc
import fast_gate
import impact_select as imp

REPO = "gmanldn/smoothcast"
FULL_SHARE = 0.8        # a run covering fewer of the tree's test files is focused, not full
RUNS = 8                # per workflow
ALLOCATOR = "[sc-auto-patch]"


class NotAudited(Exception):
    pass


def _git(*args: str, cwd: Path = ROOT) -> str:
    done = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, timeout=300)
    if done.returncode:
        raise NotAudited(f"git {args[0]} failed: {done.stderr.strip()[:200]}")
    return done.stdout


def misses(tests: list[str], previous, newest, picked: set[str], excused: set[str]) -> tuple[list[str], list[str]]:
    """(test files newly red in *newest*, those among them that were not *picked*)."""
    fresh = [t for t in tests if newest.status(t) == "red" and previous.status(t) != "red"
             and t not in excused]
    return fresh, [t for t in fresh if t not in picked]


def is_full(run, tests: list[str], share: float = FULL_SHARE) -> bool:
    return bool(tests) and sum(run.status(t) != "uncovered" for t in tests) >= share * len(tests)


def full_pair(runs, tests_at, is_ancestor):
    """The newest full run and the newest older full run it descends from."""
    newest = None
    for run in runs:            # newest first
        if not is_full(run, tests_at(run.sha)):
            continue
        if newest is None:
            newest = run
        elif run.sha != newest.sha and is_ancestor(run.sha, newest.sha):
            return run, newest
    raise NotAudited("fewer than two comparable full runs with JUnit")


def changed_between(old: str, new: str) -> list[str]:
    """Source changes in old..new, without the coordinator's generated version commits."""
    out = _git("log", "--no-merges", "--name-only", "--format=%x00%s", f"{old}..{new}")
    changed: set[str] = set()
    for record in out.split("\0")[1:]:
        subject, *files = record.split("\n")
        if ALLOCATOR not in subject:
            changed.update(f for f in files if f)
    return sorted(changed)


def picked_for(changed: list[str], tree: Path) -> tuple[set[str], set[str], dict]:
    """(the selector's picks, the narrower named picks, what the selector did).

    A miss is judged against ``impact_select.select``, fail-closed full runs
    included: a full selection cannot miss, and the report says it was full.
    The named picks (guards, direct importers, ``agent.tests_for``) are what ship
    runs or ranks first; reds outside them are advisory, not selector misses.
    """
    import agent
    texts = {f"tests/{p.name}": p.read_text(errors="replace")
             for p in (tree / "tests").glob("test_*.py")}
    idx = imp.build_index(tree)
    selection = imp.select(changed, tree, idx=idx)
    named = set(fast_gate.EARLY_WARNING_TESTS)
    for path in changed:
        named.update(t for t in idx._rdeps.get(path, ()) if t in texts)
        # tests_for runs a slow regex per (file, test): offer it only the tests
        # that could match, which leaves its picks unchanged.
        stem = Path(path).stem
        near = {name: text for name, text in texts.items()
                if stem in text or name == path or Path(name).stem.startswith(f"test_{stem}")}
        named.update(agent.tests_for([path], near))
    verdict = {"selection_full": selection.full, "selection_reason": selection.reason,
               "shared_fixture_files": len(idx.shared), "indexed_files": len(idx.records)}
    return {*selection.tests, *selection.deferred}, named, verdict


def quarantined() -> set[str]:
    try:
        entries = json.loads((ROOT / "tests" / "quarantine.json").read_text())["entries"]
        return {key.split("::")[0] for key in entries}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return set()


def audit(runs) -> dict:
    def tests_at(sha: str) -> list[str]:
        names = _git("ls-tree", "-r", "--name-only", sha, "--", "tests").splitlines()
        return [n for n in names if Path(n).name.startswith("test_") and n.endswith(".py")]

    def is_ancestor(old: str, new: str) -> bool:
        return subprocess.run(["git", "merge-base", "--is-ancestor", old, new], cwd=ROOT,
                              capture_output=True, timeout=60).returncode == 0

    previous, newest = full_pair(runs, tests_at, is_ancestor)
    changed = changed_between(previous.sha, newest.sha)
    if not changed:
        raise NotAudited("no source change between the two newest full runs")
    with tempfile.TemporaryDirectory(prefix="sc-audit-") as tmp:
        tree = Path(tmp) / "tree"
        _git("worktree", "add", "--detach", "-q", str(tree), newest.sha)
        try:
            picked, named, verdict = picked_for(changed, tree)
        finally:
            _git("worktree", "remove", "--force", str(tree))
    tests = tests_at(newest.sha)
    excused = quarantined()
    fresh, missed = misses(tests, previous, newest, picked, excused)
    dates = [_git("show", "-s", "--format=%cI", run.sha).strip() for run in (previous, newest)]
    return {"from": previous.sha, "from_date": dates[0], "to": newest.sha, "to_date": dates[1],
            "run": newest.url, "changed": len(changed), "picked": len(picked), **verdict,
            "newly_red": fresh, "missed": missed,
            "miss_rate": round(len(missed) / len(fresh), 3) if fresh else 0.0,
            "outside_named_picks": misses(tests, previous, newest, named, excused)[1]}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--report", type=Path)
    args = parser.parse_args(argv)
    try:
        with tempfile.TemporaryDirectory(prefix="sc-audit-runs-") as cache:
            result = audit(bc.fetch_hosted_runs(REPO, Path(cache), RUNS))
        code = 1 if result["missed"] else 0
    except (NotAudited, OSError, subprocess.SubprocessError) as exc:
        result, code = {"not_audited": str(exc)}, 2
    text = json.dumps(result, indent=2)
    print(text)
    if args.report:
        args.report.write_text(text + "\n", encoding="utf-8")
    return code


if __name__ == "__main__":
    sys.exit(main())
