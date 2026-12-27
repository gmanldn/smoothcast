"""Plain ``reconcile --close-tested`` against faked GitHub; nothing real is called (#9313)."""
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import agent

E = agent.closure_evidence
SHA, SOURCE = "c" * 40, "a" * 40
ADVISORY = "Regressions / Native macOS advisory (2.7.0)"
LINUX = "Regressions / Regression suite (ubuntu-24.04)"
WINDOWS = "Regressions / Regression suite (windows-2025)"
GREEN = {LINUX: "success", ADVISORY: "success", WINDOWS: "success",
         "Regressions / Regression suite (isolated GTK)": "skipped",
         agent.QUALIFY_PROMOTE_JOB: "success"}


def _github(monkeypatch, *, jobs=GREEN, run=None, broken=(), tickets=(1,), required="tests/test_core.py"):
    """One qualification run, its artifacts and the queue; returns the closed numbers."""
    meta = {"id": 77, "head_sha": SHA, "head_branch": "develop", "event": "push",
            "status": "completed", "conclusion": "success", "run_attempt": 1,
            "path": ".github/workflows/qualify-test.yml", **(run or {})}
    rows = [{"name": n, "status": "completed", "conclusion": c} for n, c in jobs.items()]
    closed: list[int] = []

    def gh(*args):
        endpoint = args[-1]
        if args[0] == "-X":
            return {"id": 1}
        if "-f" in args:
            return {"id": 1}
        if "/issues?" in endpoint:
            page = int(endpoint.rsplit("&page=", 1)[1]) if "&page=" in endpoint else 1
            return [{"number": n} for n in tickets[(page - 1) * 100:page * 100]]
        if "/workflows/qualify-test.yml/runs" in endpoint:
            return {"workflow_runs": [meta]}
        if "/workflows/" in endpoint:
            return {"workflow_runs": [], "total_count": 0}
        if "/jobs?" in endpoint:
            return {"jobs": rows, "total_count": len(rows)}
        return meta

    def cli(args, **kwargs):
        if args[1] == "api":
            obj = {"jobs": rows, "total_count": len(rows)} if "/jobs?" in args[2] else meta
            return SimpleNamespace(returncode=0, stdout=json.dumps(obj))
        dest = Path(args[args.index("--dir") + 1])
        bad = dest.name in broken
        (dest / "regression-exit.txt").write_text("1" if bad else "0")
        (dest / "regression-identity.txt").write_text(f"{SHA} 77 {meta['run_attempt']}")
        (dest / "regression-results.xml").write_text(
            '<testsuite><testcase classname="tests.test_core" name="test_a">'
            + ("<failure/>" if bad else "") + "</testcase></testsuite>")
        return SimpleNamespace(returncode=0)

    real = E.fetch_snapshot_reports
    monkeypatch.setattr(E, "fetch_snapshot_reports", lambda r, s, i: real(r, s, i, run=cli))
    monkeypatch.setattr(E, "fetch_reports", lambda *a: pytest.fail("reader that skips macOS receipts"))
    monkeypatch.setattr(agent, "gh", gh)
    monkeypatch.setattr(agent, "git", lambda *a, **kw: SHA if a[0] == "rev-parse" else "")
    monkeypatch.setattr(agent, "_ancestor", lambda *a: True)
    monkeypatch.setattr(agent, "recent_comments", lambda: [])
    monkeypatch.setattr(agent, "latest_ticket_commits", lambda *a: {})
    monkeypatch.setattr(agent, "_closure_ready", lambda n, *a, **kw: (
        SOURCE, f"Required tests: {required}\n<!-- sc-await-tests v1 issue={n} sha={SOURCE} "
                f"acceptance={'f' * 64} -->"))
    monkeypatch.setattr(agent, "cmd_claim", lambda a: 0)
    monkeypatch.setattr(agent, "release", lambda *a: None)
    monkeypatch.setattr(agent, "close_issue", closed.append)
    return closed


def _reconcile(*extra):
    return agent.cmd_reconcile(agent.build_parser().parse_args(["reconcile", "--close-tested", *extra]))


@pytest.mark.parametrize("extra", [(), ("--tested-sha", SHA)])
def test_all_green_advisory_macos_run_closes(monkeypatch, extra):
    closed = _github(monkeypatch)
    assert _reconcile(*extra) == 0
    assert closed == [1]


@pytest.mark.parametrize("change", [
    {"jobs": {**GREEN, ADVISORY: "failure"}},
    {"jobs": {**GREEN, ADVISORY: "skipped"}},
    {"jobs": {k: v for k, v in GREEN.items() if k != ADVISORY}},
    {"jobs": {**GREEN, "Browser shard (3)": "failure"}},
    {"jobs": {**GREEN, LINUX: "failure"}},
    {"jobs": {**GREEN, agent.QUALIFY_PROMOTE_JOB: "skipped"}},
    {"run": {"run_attempt": 2}},
    {"run": {"conclusion": "failure"}},
    {"run": {"head_branch": "feature"}},
    # Green job names over a red or unproven suite: nothing closes, not even linux-only.
    {"broken": ("macos",), "required": "linux:tests/test_core.py"},
    {"broken": ("windows",), "required": "linux:tests/test_core.py"},
])
def test_plain_form_refuses_anything_short_of_all_green(monkeypatch, change):
    closed = _github(monkeypatch, **change)
    assert _reconcile() == 0
    assert closed == []


def test_workflow_form_refuses_macos_ticket_on_the_same_red_evidence(monkeypatch):
    closed = _github(monkeypatch, broken=("macos",))
    assert _reconcile("--tested-sha", SHA, "--run-id", "77") == 0
    assert closed == []


def test_plain_form_honours_an_explicit_hold(monkeypatch):
    closed = _github(monkeypatch, tickets=(1, 2))
    assert _reconcile("--hold", "1") == 0
    assert closed == [2]


def test_plain_form_reviews_every_page_of_candidates(monkeypatch):
    closed = _github(monkeypatch, tickets=tuple(range(1, 136)))
    assert _reconcile("--hold", ",".join(map(str, range(1, 131)))) == 0
    assert closed == [131, 132, 133, 134, 135]
