"""#8686: qualify-test runs on a commit's candidate ref are closure evidence; nothing else loosens."""
from __future__ import annotations

import json
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import agent  # noqa: E402
from ci import closure_evidence as E  # noqa: E402

SHA = "a" * 40
OTHER = "b" * 40
CANDIDATE = f"candidate/2.8.480-{SHA[:12]}"
WORKFLOW = ".github/workflows/qualify-test.yml"
RUN_URL = f"https://github.com/{agent.REPO}/actions/runs/77"
JOURNEY = "tests.test_major_browser_journeys_settings"
ACCEPTED = ["develop", CANDIDATE]
REFUSED = ["main", "test", "sc/issue-1-x", "candidate/", f"candidate/{SHA[:12]}",
           f"candidate/2.8.480-{OTHER[:12]}", f"{CANDIDATE}/x", f"{CANDIDATE}0",
           f"x/{CANDIDATE}", f"refs/heads/{CANDIDATE}", f"candidate/latest-{SHA[:12]}", None]
JOBS = {
    **{f"Regressions / Regression suite ({runner})": "success" for runner in E.PLATFORMS.values()},
    agent.QUALIFY_PROMOTE_JOB: "success",
}


def _run(branch, **change):
    return {"id": 77, "head_sha": SHA, "head_branch": branch, "event": "workflow_dispatch",
            "status": "completed", "conclusion": "success", "path": WORKFLOW,
            "run_attempt": 2, **change}


def _gh(run, jobs=JOBS):
    def gh(endpoint, *rest):
        if "/workflows/" in endpoint:
            # GitHub filters server-side: a branch= parameter would hide candidate runs.
            wanted = f"branch={run['head_branch']}"
            hidden = "branch=" in endpoint and wanted not in endpoint
            rows = [] if hidden or agent.QUALIFY_WORKFLOW not in endpoint else [run]
            return {"workflow_runs": rows, "total_count": len(rows)}
        if "/jobs" in endpoint:
            return {"jobs": [{"name": n, "status": "completed", "conclusion": c} for n, c in jobs.items()]}
        return run
    return gh


def _verdicts(monkeypatch, run, jobs=JOBS):
    monkeypatch.setattr(agent, "gh", _gh(run, jobs))
    return (agent.qualification_run(SHA), agent.snapshot_run(SHA, 77),
            agent.snapshot_attempt_matches(SHA, 77, 2))


@pytest.mark.parametrize("branch", ACCEPTED)
def test_develop_and_own_candidate_runs_are_evidence(monkeypatch, branch):
    assert _verdicts(monkeypatch, _run(branch)) == (RUN_URL, RUN_URL, True)


@pytest.mark.parametrize("branch", REFUSED)
def test_other_branches_are_refused(monkeypatch, branch):
    assert _verdicts(monkeypatch, _run(branch)) == (None, None, False)


@pytest.mark.parametrize("branch", ACCEPTED)
def test_wrong_sha_is_refused(monkeypatch, branch):
    assert _verdicts(monkeypatch, _run(branch, head_sha=OTHER)) == (None, None, False)


@pytest.mark.parametrize("conclusion", ["failure", "skipped", "cancelled", None])
def test_candidate_run_still_needs_every_platform_lane_and_promotion(monkeypatch, conclusion):
    for name in JOBS:
        jobs = {key: value for key, value in JOBS.items() if key != name}
        if conclusion:
            jobs[name] = conclusion
        monkeypatch.setattr(agent, "gh", _gh(_run(CANDIDATE), jobs))
        assert agent.qualification_run(SHA) is None, (name, conclusion)


def _transport(branch, head_sha=SHA, outcome="", missing=""):
    """gh stand-in: run metadata, jobs and the artifacts of one qualify-test run."""
    rows = [{"name": f"Regressions / Regression suite ({runner})", "status": "completed",
             "conclusion": "failure" if platform == "windows" and outcome in ("<failure/>", "<error/>")
             else "success"}
            for platform, runner in E.PLATFORMS.items()]

    def run(args, **kwargs):
        if args[1] == "api":
            obj = ({"jobs": rows, "total_count": len(rows)} if "/jobs?" in args[2]
                   else _run(branch, head_sha=head_sha))
            return SimpleNamespace(returncode=0, stdout=json.dumps(obj))
        dest = Path(args[args.index("--dir") + 1])
        if args[args.index("--name") + 1].startswith("browser-journeys-"):
            (dest / E.BROWSER_IDENTITY).write_text(f"{SHA} 77 2")
            (dest / E.BROWSER_XML).write_text(
                f'<testsuite><testcase classname="{JOURNEY}" name="test_one"/></testsuite>')
            return SimpleNamespace(returncode=0)
        failed = dest.name == "windows" and outcome in ("<failure/>", "<error/>")
        name = "test_unrelated" if dest.name == "windows" and missing else "test_example"
        body = outcome if dest.name == "windows" else ""
        (dest / "regression-exit.txt").write_text("1" if failed else "0")
        (dest / "regression-identity.txt").write_text(f"{SHA} 77 2")
        (dest / "regression-results.xml").write_text(
            f'<testsuite><testcase classname="tests.test_core" name="{name}">{body}</testcase></testsuite>')
        return SimpleNamespace(returncode=0)
    return run


def _reports(transport):
    return E.fetch_snapshot_reports("gmanldn/smoothcast", SHA, 77, run=transport)


@pytest.mark.parametrize("branch", ACCEPTED)
def test_candidate_artifacts_prove_named_portable_and_browser_tests(branch):
    reports = _reports(_transport(branch))
    assert E.check(reports, "tests/test_core.py::test_example").count("1 required cases passed") == 3
    fresh: dict = {}
    selector = "linux:tests/test_major_browser_journeys_settings.py::test_one"
    E.add_browser_report(fresh, "gmanldn/smoothcast", SHA, 77, selector, run=_transport(branch))
    assert E.check(fresh, selector) == "linux: 1 required cases passed"


@pytest.mark.parametrize("branch,head_sha", [*((b, SHA) for b in REFUSED), (CANDIDATE, OTHER), ("develop", OTHER)])
def test_artifacts_from_other_branch_or_sha_are_refused(branch, head_sha):
    with pytest.raises(E.EvidenceError, match="identity"):
        _reports(_transport(branch, head_sha))
    fresh: dict = {}
    selector = "linux:tests/test_major_browser_journeys_settings.py::test_one"
    E.add_browser_report(fresh, "gmanldn/smoothcast", SHA, 77, selector,
                         run=_transport(branch, head_sha))
    with pytest.raises(E.EvidenceError, match="no browser-journeys evidence"):
        E.check(fresh, selector)


@pytest.mark.parametrize("fault,why", [
    ({"outcome": "<skipped/>"}, "skipped"), ({"outcome": "<failure/>"}, "failure"),
    ({"outcome": "<error/>"}, "error"), ({"missing": "yes"}, "missing"),
])
def test_candidate_named_test_must_pass_on_every_platform(fault, why):
    with pytest.raises(E.EvidenceError, match=f"windows.*{why}"):
        E.check(_reports(_transport(CANDIDATE, **fault)), "tests/test_core.py::test_example")


def test_repeated_tests_options_accumulate_on_the_required_tests_line():
    base = ["finish", "--done", "d", "--next", "none"]
    args = agent.build_parser().parse_args(
        [*base, "--tests", "tests/test_a.py", "--tests", "tests/test_b.py::test_x\ntests/test_c.py"])
    assert args.tests == "tests/test_a.py tests/test_b.py::test_x tests/test_c.py"
    assert [module for _, module, _ in E.selectors(args.tests)] == [
        "tests.test_a", "tests.test_b", "tests.test_c"]
    assert agent.build_parser().parse_args(base).tests == ""
