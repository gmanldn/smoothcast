"""Baseline-relative qualification verdict (#3697). Pure: no network, git or GitHub."""
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts" / "ci"))

import promote_test as pt  # noqa: E402
import qualify_baseline as qb  # noqa: E402

LINUX, MAC, WIN = qb.REQUIRED_JOBS
VERDICT = qb.AGGREGATE_JOBS[0]
GREEN = {LINUX: "success", MAC: "success", WIN: "success"}


def junit(*bad, good=("t::ok",)):
    cases = "".join(f'<testcase classname="{i.split("::")[0]}" name="{i.split("::")[1]}"/>' for i in good)
    cases += "".join(f'<testcase classname="{i.split("::")[0]}" name="{i.split("::")[1]}"><failure/></testcase>'
                     for i in bad)
    return f'<testsuites><testsuite>{cases}</testsuite></testsuites>'.encode()


def test_temporary_macos_advisory_never_excuses_other_required_jobs():
    from release_qualification import macos_native_advisory
    assert all(macos_native_advisory(v) for v in ("2.6.739", "2.7.0", "2.7.639", "2.8.0", "3.0.0"))
    assert not any(macos_native_advisory(v) for v in ("garbage", "", "2.7", "2.7.x", "v2.7.1", "2.7.1\n"))
    jobs = {name: "success" for name in qb.STRICT_RELEASE_JOBS if name != MAC}
    jobs[qb.MACOS_ADVISORY_JOB] = "failure"
    assert not qb.strict_required_failures(jobs, macos_advisory=True)
    assert qb.strict_required_failures(jobs) == [f"{MAC}: missing/unfinished"]
    for job in (LINUX, WIN, "Verify / Setup contract (macos-15)",
                "Verify / Installed wheel contract (macos-15)",
                "Browser journeys (release evidence)"):
        red = dict(jobs, **{job: "failure"})
        assert qb.strict_required_failures(red, macos_advisory=True) == [f"{job}: failure"]
    reports = {job: frozenset() for job in jobs if qb.artifact_name(job, "")}
    assert qb.evaluate(jobs, reports, None, strict=True, macos_advisory=True).ok
    assert not qb.evaluate(jobs, reports, None, strict=True).ok
    assert not qb.evaluate(jobs, dict(reports, **{WIN: None}), None,
                           strict=True, macos_advisory=True).ok


def test_junit_failures_take_failures_and_errors_only():
    raw = (b'<testsuite><testcase classname="a.b" name="x"><failure/></testcase>'
           b'<testcase classname="a.b" name="y"><error/></testcase>'
           b'<testcase classname="a.b" name="z"><skipped/></testcase>'
           b'<testcase classname="a.b" name="w"/></testsuite>')
    assert qb.junit_failures(raw) == {"a.b::x", "a.b::y"}


@pytest.mark.parametrize("raw", [b"<nope/>", b"not xml", b"<testsuite/>", b"<!DOCTYPE x><testsuite/>",
                                 b"<testsuite>\0</testsuite>"])
def test_unreadable_or_empty_junit_is_an_error_never_zero_failures(raw):
    with pytest.raises(qb.BaselineError):
        qb.junit_failures(raw)


def test_all_green_has_no_failing_ids_and_needs_no_baseline():
    verdict = qb.evaluate(GREEN, {LINUX: frozenset(), MAC: frozenset(), WIN: frozenset()}, None)
    assert verdict.ok and verdict.known_red == 0 and verdict.failing == {}


def test_failures_inside_the_baseline_pass_and_are_counted():
    base = {LINUX: frozenset({"a::1", "a::2"}), WIN: frozenset({"a::1"})}
    jobs = dict(GREEN, **{LINUX: "failure", WIN: "failure", VERDICT: "failure"})
    junit_ids = {LINUX: frozenset({"a::1"}), MAC: frozenset(), WIN: frozenset({"a::1"})}
    verdict = qb.evaluate(jobs, junit_ids, base)
    assert verdict.ok and verdict.known_red == 2
    assert verdict.failing == {LINUX: {"a::1"}, WIN: {"a::1"}}  # the next baseline shrinks to this


def test_a_new_failing_id_blocks_even_when_others_are_known():
    base = {LINUX: frozenset({"a::1"})}
    jobs = dict(GREEN, **{LINUX: "failure"})
    verdict = qb.evaluate(jobs, {LINUX: frozenset({"a::1", "a::new"}), MAC: frozenset(), WIN: frozenset()}, base)
    assert not verdict.ok and verdict.new == {LINUX: ["a::new"]}
    assert "1 new failing test id(s)" in verdict.reasons[-1]


def test_ids_are_keyed_per_lane_so_linux_red_does_not_excuse_windows():
    base = {LINUX: frozenset({"a::1"})}
    jobs = dict(GREEN, **{WIN: "failure"})
    verdict = qb.evaluate(jobs, {LINUX: frozenset(), MAC: frozenset(), WIN: frozenset({"a::1"})}, base)
    assert not verdict.ok and verdict.new == {WIN: ["a::1"]}


@pytest.mark.parametrize("conclusion", ["cancelled", "timed_out", "action_required", None])
def test_crash_timeout_cancel_never_get_a_free_pass(conclusion):
    jobs = dict(GREEN, **{LINUX: conclusion})
    verdict = qb.evaluate(jobs, {LINUX: None}, {LINUX: frozenset({"a::1"})})
    assert not verdict.ok and any("not a test failure" in r for r in verdict.reasons)


def test_failed_job_without_junit_or_with_clean_junit_blocks():
    jobs = dict(GREEN, **{LINUX: "failure"})
    assert "no JUnit evidence" in qb.evaluate(jobs, {LINUX: None}, {}).reasons[0]
    clean = qb.evaluate(jobs, {LINUX: frozenset()}, {LINUX: frozenset({"a::1"})})
    assert not clean.ok and "no failing test" in clean.reasons[0]


def test_a_failed_verify_job_has_no_junit_so_it_blocks():
    jobs = dict(GREEN, **{"Verify / Type check (mypy)": "failure"})
    verdict = qb.evaluate(jobs, {}, {LINUX: frozenset({"a::1"})})
    assert not verdict.ok and "Type check (mypy): failed with no JUnit evidence" in verdict.reasons[0]


def test_a_missing_required_lane_blocks():
    jobs = {LINUX: "success", MAC: "success"}
    verdict = qb.evaluate(jobs, {}, {})
    assert not verdict.ok and f"required lane missing: {WIN}" in verdict.reasons[0]


def test_aggregate_verdict_failure_alone_is_unexplained_and_blocks():
    verdict = qb.evaluate(dict(GREEN, **{VERDICT: "failure"}), {}, {})
    assert not verdict.ok and "no attributed test failure" in verdict.reasons[0]


def test_no_baseline_at_the_test_tip_is_strict():
    jobs = dict(GREEN, **{LINUX: "failure"})
    verdict = qb.evaluate(jobs, {LINUX: frozenset({"a::1"}), MAC: frozenset(), WIN: frozenset()}, None)
    assert not verdict.ok and any("strict rule applies" in r for r in verdict.reasons)


def test_strict_flag_blocks_any_failure_even_inside_the_baseline():
    jobs = dict(GREEN, **{LINUX: "failure"})
    ids = {LINUX: frozenset({"a::1"}), MAC: frozenset(), WIN: frozenset()}
    assert qb.evaluate(jobs, ids, {LINUX: frozenset({"a::1"})}).ok
    strict = qb.evaluate(jobs, ids, {LINUX: frozenset({"a::1"})}, strict=True)
    assert not strict.ok and strict.new == {LINUX: ["a::1"]}


def test_baseline_roundtrips_deterministically_and_rejects_garbage():
    text = qb.render_baseline("a" * 40, {WIN: {"b::2", "a::1"}, LINUX: set(), MAC: ["c::3"]})
    assert text == qb.render_baseline("a" * 40, {MAC: ["c::3"], WIN: ["a::1", "b::2"]})
    assert qb.parse_baseline(text) == {MAC: {"c::3"}, WIN: {"a::1", "b::2"}}
    assert qb.parse_baseline(None) is None
    for bad in ("{}", "[]", "nope", '{"schema": 2, "lanes": {}}', '{"schema": 1, "lanes": []}'):
        with pytest.raises(qb.BaselineError):
            qb.parse_baseline(bad)


def test_the_baseline_may_never_widen():
    old = {LINUX: frozenset({"a::1"})}
    assert qb.widened(old, {LINUX: frozenset({"a::1"})}) == {}
    assert qb.widened(old, {LINUX: frozenset()}) == {}
    assert qb.widened(old, {LINUX: frozenset({"a::1", "a::2"}), WIN: frozenset({"w::1"})}) == {
        LINUX: ["a::2"], WIN: ["w::1"]}


def test_artifact_names_follow_the_regression_workflow_uploads():
    sha = "f" * 40
    assert qb.artifact_name(LINUX, sha) == f"regressions-{sha}-ubuntu-24.04"
    assert qb.artifact_name("Regressions / Regression suite (isolated GTK)", sha) == f"regressions-{sha}-isolated-gtk"
    assert qb.artifact_name("Verify / Lint", sha) is None
    assert qb.artifact_name("Verify / Portable regressions (Python 3.10)", sha) == f"verify-{sha}-py3.10"
    assert qb.artifact_name("Verify / Focused behavioural contracts", sha) == f"verify-{sha}-focused-contracts"
    workflow = (Path(__file__).resolve().parents[1] / ".github/workflows/verify.yml").read_text(encoding="utf-8")
    assert "name: verify-${{ needs.scope.outputs.revision }}-py${{ matrix.python-version }}" in workflow
    assert "name: verify-${{ needs.scope.outputs.revision }}-focused-contracts" in workflow
    # Setup contract lanes attribute their failures by JUnit too (#3763).
    for os_name in ("ubuntu-24.04", "macos-15", "windows-2025"):
        assert (qb.artifact_name(f"Verify / Setup contract ({os_name})", sha)
                == f"verify-{sha}-setup-{os_name}")
    assert "name: verify-${{ needs.scope.outputs.revision }}-setup-${{ matrix.os }}" in workflow
    setup = workflow.split("\n  setup-contract:\n", 1)[1].split("\n  installed-artifact:", 1)[0]
    assert setup.count("--junitxml=setup-junit/") == 4
    assert "if: always()" in setup
    assert (qb.artifact_name("Verify / Search performance gates", sha)
            == f"verify-{sha}-search-performance")
    assert "name: verify-${{ needs.scope.outputs.revision }}-search-performance" in workflow
    assert "--junitxml=search-performance.xml" in workflow


def test_failed_setup_contract_with_junit_is_attributed_not_soft():
    job = "Verify / Setup contract (macos-15)"
    verdict = qb.evaluate({LINUX: "success", MAC: "success", WIN: "success", job: "failure"},
                          {LINUX: frozenset(), MAC: frozenset(), WIN: frozenset(),
                           job: frozenset({"tests.test_x::test_y"})}, {})
    assert verdict.new == {job: ["tests.test_x::test_y"]}
    assert not verdict.soft


# ---- promote_test wiring: injected API and artefact directory, never real GitHub ----

def test_run_jobs_pages_and_refuses_truncation():
    pages = {1: {"jobs": [{"name": f"j{i}", "conclusion": "success"} for i in range(100)]},
             2: {"jobs": [{"name": "last", "conclusion": "failure"}]}}
    get = lambda path: pages[int(path.rsplit("page=", 1)[1])]  # noqa: E731
    jobs = pt.run_jobs("o/r", 9, get=get)
    assert len(jobs) == 101 and jobs["last"] == "failure"
    with pytest.raises(pt.PromoteError):
        pt.run_jobs("o/r", 9, get=lambda path: {"jobs": [{"name": path, "conclusion": "x"}] * 100})
    with pytest.raises(pt.PromoteError):
        pt.run_jobs("o/r", 9, get=lambda path: {})


def test_load_junit_reads_per_lane_artifacts_and_marks_bad_ones_missing(tmp_path):
    sha = "e" * 40
    (tmp_path / f"regressions-{sha}-ubuntu-24.04").mkdir()
    (tmp_path / f"regressions-{sha}-ubuntu-24.04" / "regression-results.xml").write_bytes(junit("m::t"))
    (tmp_path / f"regressions-{sha}-ubuntu-24.04" / "regression-exit.txt").write_text("1\n")
    (tmp_path / f"regressions-{sha}-macos-15").mkdir()
    (tmp_path / f"regressions-{sha}-macos-15" / "regression-results.xml").write_bytes(b"<garbage")
    (tmp_path / f"regressions-{sha}-macos-15" / "regression-exit.txt").write_text("1\n")
    loaded = pt.load_junit({LINUX: "failure", MAC: "failure", WIN: "failure", "Verify / Lint": "success"},
                           sha, str(tmp_path))
    assert loaded == {LINUX: {"m::t"}, MAC: None, WIN: None}


def _args(**over):
    base = dict(strict=False, run_id=7, evidence_dir="d", seed_baseline=False, repo="o/r")
    base.update(over)
    return type("A", (), base)()


def _stub(monkeypatch, *, tip, snapshot, jobs, failing):
    monkeypatch.setattr(pt, "read_at", lambda rev, path: {"tip": tip, "snap": snapshot}[rev])
    monkeypatch.setattr(pt, "run_jobs", lambda repo, run_id: jobs)
    monkeypatch.setattr(pt, "load_junit", lambda j, sha, d: failing)


FAIL_LANES = {"regressions": "failure", "verify": "success"}


def test_judge_promotes_on_subset_and_blocks_a_new_id(monkeypatch):
    tip = qb.render_baseline("t", {LINUX: {"a::1", "a::2"}})
    jobs = dict(GREEN, **{LINUX: "failure"})
    _stub(monkeypatch, tip=tip, snapshot=None, jobs=jobs,
          failing={LINUX: frozenset({"a::1"}), MAC: frozenset(), WIN: frozenset()})
    assert pt.judge(_args(), "snap", "tip", FAIL_LANES).ok
    _stub(monkeypatch, tip=tip, snapshot=None, jobs=jobs,
          failing={LINUX: frozenset({"a::9"}), MAC: frozenset(), WIN: frozenset()})
    assert not pt.judge(_args(), "snap", "tip", FAIL_LANES).ok


def test_judge_refuses_a_snapshot_file_that_widens_the_baseline(monkeypatch):
    tip = qb.render_baseline("t", {LINUX: {"a::1"}})
    wide = qb.render_baseline("s", {LINUX: {"a::1", "a::2"}})
    jobs = dict(GREEN, **{LINUX: "failure"})
    _stub(monkeypatch, tip=tip, snapshot=wide, jobs=jobs, failing={LINUX: frozenset({"a::1"})})
    verdict = pt.judge(_args(), "snap", "tip", FAIL_LANES)
    assert not verdict.ok and "widens the baseline" in verdict.reasons[0]


def test_seed_is_explicit_and_missing_baseline_is_strict(monkeypatch):
    snap = qb.render_baseline("s", {LINUX: {"a::1"}})
    jobs = dict(GREEN, **{LINUX: "failure"})
    failing = {LINUX: frozenset({"a::1"}), MAC: frozenset(), WIN: frozenset()}
    _stub(monkeypatch, tip=None, snapshot=snap, jobs=jobs, failing=failing)
    assert not pt.judge(_args(), "snap", "tip", FAIL_LANES).ok
    assert pt.judge(_args(seed_baseline=True), "snap", "tip", FAIL_LANES).ok


def test_judge_strict_or_no_evidence_or_non_failure_lane_never_passes(monkeypatch):
    assert not pt.judge(_args(strict=True), "s", "t", FAIL_LANES).ok
    assert not pt.judge(_args(run_id=None), "s", "t", FAIL_LANES).ok
    with pytest.raises(pt.PromoteError):
        pt.judge(_args(), "s", "t", {"regressions": "cancelled", "verify": "success"})


@pytest.mark.parametrize("minor,patch,advisory", [(6, 742, True), (7, 0, True), (7, 1, True), (8, 0, True)])
def test_strict_red_report_preserves_exact_job_failures(monkeypatch, minor, patch, advisory):
    sha = "a" * 40
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "2")
    identity = {"id": 7, "head_sha": sha, "head_branch": "develop", "run_attempt": 2}
    calls = []

    def get(endpoint):
        calls.append(endpoint)
        return identity

    monkeypatch.setattr(pt, "api", get)
    jobs = dict.fromkeys(qb.STRICT_RELEASE_JOBS, "success")
    jobs[WIN] = "failure"
    jobs[MAC] = "failure"
    jobs["Verify / Ruff lint"] = "failure"
    jobs[qb.MACOS_ADVISORY_JOB] = "failure"

    def job_list(repo, run, attempt, candidate):
        assert (repo, run, attempt, candidate) == ("o/r", 7, 2, sha)
        return jobs

    monkeypatch.setattr(pt, "strict_run_jobs", job_list)
    monkeypatch.setattr(pt, "read_at", lambda rev, path: f"MAJOR = 2\nMINOR = {minor}\nPATCH = {patch}\n")
    result = pt.strict_red_report(_args(strict=True), sha, ["verify: cancelled"])
    assert not result.ok and not result.new
    assert f"{WIN}: failure" in result.reasons
    assert "Verify / Ruff lint: failure" in result.reasons
    assert (f"{MAC}: failure" in result.reasons) is not advisory
    assert f"{qb.MACOS_ADVISORY_JOB}: failure" not in result.reasons
    assert "verify: cancelled" in result.reasons
    assert calls == ["repos/o/r/actions/runs/7"] * 2


@pytest.mark.parametrize("stale_at", [1, 2])
def test_strict_red_report_does_not_attribute_stale_job_metadata(monkeypatch, stale_at):
    sha = "a" * 40
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "2")
    identity = {"id": 7, "head_sha": sha, "head_branch": "develop", "run_attempt": 2}
    calls = []

    def get(_endpoint):
        calls.append(1)
        return dict(identity, run_attempt=3) if len(calls) == stale_at else identity

    monkeypatch.setattr(pt, "api", get)
    monkeypatch.setattr(pt, "strict_run_jobs", lambda *args: {WIN: "failure"})
    monkeypatch.setattr(pt, "read_at", lambda *args: "MAJOR = 2\nMINOR = 7\nPATCH = 0\n")
    verdict = pt.strict_red_report(_args(strict=True), sha, [])
    assert not verdict.ok
    assert any("unavailable or stale" in reason for reason in verdict.reasons)
    assert f"{WIN}: failure" not in verdict.reasons


def test_strict_red_report_without_attempt_remains_red(monkeypatch):
    monkeypatch.delenv("GITHUB_RUN_ATTEMPT", raising=False)
    monkeypatch.setattr(pt, "api", lambda *args: pytest.fail("no identity, no API lookup"))
    verdict = pt.strict_red_report(_args(strict=True), "a" * 40, [])
    assert not verdict.ok and not verdict.new
    assert any("unavailable or stale" in reason for reason in verdict.reasons)


def test_issue_body_lists_new_ids_bounded_and_the_reasons():
    new = {LINUX: [f"m::t{i}" for i in range(60)]}
    body = pt.issue_body(sha="1" * 40, test="2" * 40, behind=3, run_url="u", lanes={"verify": "failure"},
                         new_failures=new, reasons=["60 new failing test id(s) not in the baseline"])
    assert "`m::t0`" in body and "`m::t39`" in body and "`m::t40`" not in body
    assert "... and 20 more" in body and "60 new failing" in body


def test_baseline_mode_wording_never_claims_all_lanes_passed():
    comment = pt.tested_comment(issue=4, sha="1" * 40, previous="2" * 40, version="v1.0.1",
                                run_url="R", known_red=7)
    assert "no new failures against the baseline (7 known-red" in comment
    assert "passed every qualification lane" not in comment
    body = pt.pr_body(sha="1" * 40, previous="2" * 40, version="v1", previous_version="v0",
                      subjects=[], total=0, run_url="R", lanes={}, known_red=7)
    assert "not an all-green claim" in body


def test_promote_exits_blocked_without_touching_test(monkeypatch, capsys):
    sha, test = "a" * 40, "b" * 40
    monkeypatch.setattr(pt, "remote_tip", lambda branch: sha if branch == "develop" else test)
    monkeypatch.setattr(pt, "is_ancestor", lambda old, new: (old, new) in {(test, sha), (sha, sha)})
    monkeypatch.setattr(pt, "judge", lambda *a: qb.Verdict(False, ["1 new failing test id(s)"]))
    monkeypatch.setattr(pt, "api", lambda *a, **k: pytest.fail("test must not be written"))
    code = pt.main(["promote", "--sha", sha, "--run-url", "u", "--lane", "regressions=failure",
                    "--lane", "verify=success", "--run-id", "5", "--evidence-dir", "d"])
    assert code == pt.BLOCKED and "blocked: 1 new failing" in capsys.readouterr().out


# ---- the baseline travels develop-ward as a PR, never onto test ----

def _baseline_api(calls, *, branch_exists=False):
    def call(path, method="GET", payload=None, ok_missing=False):
        calls.append((method, path, payload))
        if path.endswith("/git/refs"):
            return None if branch_exists else {}
        if "/contents/" in path and method == "GET":
            return {"sha": "blob"}
        if path.endswith("/pulls"):
            return {"number": 42}
        return {}
    return call


def _file(ids):
    return qb.render_baseline("s" * 40, {LINUX: ids})


def test_baseline_pr_shrinks_through_a_develop_pr_and_never_touches_test(monkeypatch):
    monkeypatch.setattr(pt, "read_at", lambda rev, path: _file(["a::1", "a::2"]))
    calls = []
    number = pt.baseline_update_pr("o/r", "a" * 40, {LINUX: frozenset({"a::1"})}, call=_baseline_api(calls))
    assert number == 42
    put = next(c for c in calls if c[0] == "PUT")
    assert put[2]["branch"] == "sc/test-baseline-" + "a" * 12 and put[2]["sha"] == "blob"
    assert qb.parse_baseline(__import__("base64").b64decode(put[2]["content"]).decode()) == {LINUX: frozenset({"a::1"})}
    assert next(c for c in calls if c[1].endswith("/pulls"))[2]["base"] == "develop"
    assert not any("heads/test" in c[1] for c in calls)


def test_baseline_pr_skips_unchanged_and_unseeded_and_refuses_growth(monkeypatch):
    calls = []
    monkeypatch.setattr(pt, "read_at", lambda rev, path: _file(["a::1"]))
    assert pt.baseline_update_pr("o/r", "a" * 40, {LINUX: frozenset({"a::1"})}, call=_baseline_api(calls)) is None
    with pytest.raises(pt.PromoteError):
        pt.baseline_update_pr("o/r", "a" * 40, {LINUX: frozenset({"a::1", "a::9"})}, call=_baseline_api(calls))
    monkeypatch.setattr(pt, "read_at", lambda rev, path: None)
    assert pt.baseline_update_pr("o/r", "a" * 40, {}, call=_baseline_api(calls)) is None
    assert calls == []


def test_baseline_pr_empties_the_file_when_everything_is_green(monkeypatch):
    monkeypatch.setattr(pt, "read_at", lambda rev, path: _file(["a::1"]))
    calls = []
    assert pt.baseline_update_pr("o/r", "a" * 40, {}, call=_baseline_api(calls)) == 42
    assert next(c for c in calls if c[0] == "PUT")[2]["message"].endswith("0 known-red id(s)")


def test_a_failed_baseline_write_only_warns_after_test_moved(monkeypatch, capsys):
    sha, test = "a" * 40, "b" * 40
    monkeypatch.setattr(pt, "remote_tip", lambda branch: sha if branch == "develop" else test)
    monkeypatch.setattr(pt, "is_ancestor", lambda old, new: (old, new) in {(test, sha), (sha, sha)})
    monkeypatch.setattr(pt, "judge", lambda *a: qb.Verdict(True, [], {}, {LINUX: frozenset({"a::1"})}, 1))
    monkeypatch.setattr(pt, "git", lambda *a: {"rev-list": "1", "log": "a subject"}[a[0]] if a[0] != "show" else 'MAJOR = 1\nMINOR = 2\nPATCH = 3')
    monkeypatch.setattr(pt, "set_output", lambda **k: None)
    seen = []
    def fake_api(path, method="GET", payload=None, ok_missing=False):
        seen.append((method, path))
        if path.endswith("/pulls") and method == "POST":
            return {"number": 7, "head": {"sha": sha}, "base": {"ref": "test"}}
        if "/pulls?" in path:
            return []
        if "git/ref/heads/test" in path:
            return {"object": {"sha": sha}}
        if "/pulls/7" in path:
            return {"merged": True}
        return {}
    monkeypatch.setattr(pt, "api", fake_api)
    monkeypatch.setattr(pt, "_tracking_issues", lambda repo: [])
    monkeypatch.setattr(pt, "baseline_update_pr", lambda *a: (_ for _ in ()).throw(pt.PromoteError("boom")))
    code = pt.main(["promote", "--sha", sha, "--run-url", "u", "--lane", "regressions=failure",
                    "--lane", "verify=success", "--run-id", "5", "--evidence-dir", "d", "--baseline-pr",
                    "--merge-wait", "1"])
    assert code == 0 and "baseline PR was not opened: boom" in capsys.readouterr().out
    assert ("PATCH", "repos/gmanldn/smoothcast/git/refs/heads/test") in seen


def test_seed_writes_the_failing_set_and_refuses_unreadable_evidence(monkeypatch, tmp_path):
    jobs = dict(GREEN, **{LINUX: "failure", "Regressions / Regression suite (isolated GTK)": "skipped"})
    monkeypatch.setattr(pt, "run_jobs", lambda repo, run_id: jobs)
    monkeypatch.setattr(pt, "load_junit", lambda j, sha, d: {LINUX: frozenset({"a::1"}), MAC: frozenset(), WIN: frozenset()})
    out = tmp_path / "baseline.json"
    args = ["seed", "--sha", "a" * 40, "--run-id", "9", "--evidence-dir", "d", "--baseline-out", str(out)]
    assert pt.main(args) == 0
    assert qb.parse_baseline(out.read_text()) == {LINUX: frozenset({"a::1"})}
    monkeypatch.setattr(pt, "load_junit", lambda j, sha, d: {LINUX: None})
    assert pt.main(args) == 1


def test_live_promoter_and_explicit_advisories_do_not_block_baseline(monkeypatch):
    baseline = qb.render_baseline("t", {LINUX: {"a::1"}})
    jobs = dict(GREEN, **{LINUX: "failure", "Promote test or record red": None,
                         "Mark covered tickets tested": None,
                         "Browser journeys (advisory evidence)": "failure",
                         "Close verified tickets (advisory)": "cancelled",
                         "Verify / Startup import budget (non-blocking)": "failure"})
    ids = {LINUX: frozenset({"a::1"}), MAC: frozenset(), WIN: frozenset()}
    _stub(monkeypatch, tip=baseline, snapshot=baseline, jobs=jobs, failing=ids)
    verdict = pt.judge(_args(), "snap", "tip", FAIL_LANES)
    assert verdict.ok and verdict.known_red == 1
    jobs["Verify / Newly added mandatory gate"] = "failure"
    assert not pt.judge(_args(), "snap", "tip", FAIL_LANES).ok


def test_required_skipped_and_missing_success_receipt_are_blocking():
    jobs = dict(GREEN, **{LINUX: "failure", WIN: "skipped"})
    ids = {LINUX: frozenset({"a::1"}), MAC: frozenset(), WIN: frozenset()}
    verdict = qb.evaluate(jobs, ids, {LINUX: frozenset({"a::1"})})
    assert not verdict.ok and any("required lane skipped" in r for r in verdict.reasons)
    jobs[WIN] = "success"
    del ids[WIN]
    verdict = qb.evaluate(jobs, ids, {LINUX: frozenset({"a::1"})})
    assert not verdict.ok and any("successful suite has no JUnit" in r for r in verdict.reasons)


def test_skipped_optional_lane_needs_no_artifact(tmp_path):
    assert pt.load_junit({"Regressions / Regression suite (isolated GTK)": "skipped"},
                         "a" * 40, str(tmp_path)) == {}


@pytest.mark.parametrize("candidate,failed,expected", [
    ({"a::1", "a::2"}, {"a::1"}, True),
    ({"a::1"}, {"a::1"}, True),
    ({"a::1", "a::2", "a::3"}, {"a::1"}, False),
    ({"a::1", "a::2"}, {"a::3"}, False),
    (None, {"a::1"}, False),
])
def test_owner_pinned_bootstrap_never_admits_new_debt(monkeypatch, candidate, failed, expected):
    approved = qb.render_baseline("a" * 40, {LINUX: {"a::1", "a::2"}})
    snapshot = qb.render_baseline("b" * 40, {LINUX: candidate}) if candidate is not None else None
    files = {pt._BOOTSTRAP_TEST: None, pt._BOOTSTRAP_BASELINE: approved, "snap": snapshot}
    monkeypatch.setattr(pt, "read_at", lambda rev, path: files[rev])
    monkeypatch.setattr(pt, "run_jobs", lambda repo, run_id: dict(GREEN, **{LINUX: "failure"}))
    monkeypatch.setattr(pt, "load_junit", lambda *a: {
        LINUX: frozenset(failed), MAC: frozenset(), WIN: frozenset()})
    assert pt.judge(_args(), "snap", pt._BOOTSTRAP_TEST, FAIL_LANES).ok is expected


def test_pinned_bootstrap_cannot_excuse_mypy_or_missing_receipt(monkeypatch):
    approved = qb.render_baseline("a" * 40, {LINUX: {"a::1"}})
    files = {pt._BOOTSTRAP_TEST: None, pt._BOOTSTRAP_BASELINE: approved, "snap": approved}
    monkeypatch.setattr(pt, "read_at", lambda rev, path: files[rev])
    monkeypatch.setattr(pt, "run_jobs", lambda repo, run_id: dict(
        GREEN, **{LINUX: "failure", "Verify / Type check (mypy)": "failure"}))
    monkeypatch.setattr(pt, "load_junit", lambda *a: {
        LINUX: frozenset({"a::1"}), MAC: frozenset(), WIN: frozenset()})
    assert not pt.judge(_args(), "snap", pt._BOOTSTRAP_TEST, FAIL_LANES).ok
    monkeypatch.setattr(pt, "run_jobs", lambda repo, run_id: dict(GREEN, **{LINUX: "failure"}))
    monkeypatch.setattr(pt, "load_junit", lambda *a: {
        LINUX: frozenset({"a::1"}), MAC: None, WIN: frozenset()})
    assert not pt.judge(_args(), "snap", pt._BOOTSTRAP_TEST, FAIL_LANES).ok


@pytest.mark.parametrize("conclusion,receipt,accepted", [
    ("failure", b"1\n", True),
    ("success", b"0\n", True),
    ("failure", None, False),
    ("failure", b"2\n", False),
    ("failure", b"3\n", False),
    ("failure", b"4\n", False),
    ("failure", b"5\n", False),
    ("failure", b"130\n", False),
    ("failure", b"0\n", False),
    ("success", b"1\n", False),
    ("failure", b"\xff", False),
])
@pytest.mark.parametrize("job", [WIN, "Verify / Focused behavioural contracts"])
def test_native_receipt_rejects_partial_or_inconsistent_junit(tmp_path, conclusion, receipt, accepted, job):
    sha = "f" * 40
    directory = tmp_path / qb.artifact_name(job, sha)
    directory.mkdir()
    ids = {"m::t"} if conclusion == "failure" else set()
    (directory / "regression-results.xml").write_bytes(junit(*ids))
    if receipt is not None:
        (directory / "regression-exit.txt").write_bytes(receipt)
    result = pt.load_junit({job: conclusion}, sha, str(tmp_path))
    assert result[job] == (frozenset(ids) if accepted else None)


@pytest.mark.parametrize("receipt,accepted", [
    ("correct", True), ("missing", False), ("wrong-sha", False),
    ("wrong-run", False), ("wrong-attempt", False), ("oversized", False),
    ("malformed", False),
])
def test_strict_native_report_requires_exact_attempt_receipt(tmp_path, receipt, accepted):
    sha = "a" * 40
    directory = tmp_path / qb.artifact_name(WIN, sha)
    directory.mkdir()
    (directory / "regression-results.xml").write_bytes(junit())
    (directory / "regression-exit.txt").write_text("0\n")
    identities = {
        "correct": f"{sha} 7 2\n",
        "wrong-sha": f"{'b' * 40} 7 2\n",
        "wrong-run": f"{sha} 8 2\n",
        "wrong-attempt": f"{sha} 7 1\n",
        "oversized": f"{sha} 7 2" + " " * 129,
        "malformed": f"{sha} 7",
    }
    if receipt != "missing":
        (directory / "regression-identity.txt").write_text(identities[receipt])
    result = pt.load_junit({WIN: "success"}, sha, str(tmp_path), native_identity=(7, 2))
    assert result[WIN] == (frozenset() if accepted else None)
    verdict = qb.evaluate({WIN: "success"}, result, None, strict=True, required=[WIN])
    assert verdict.ok is accepted
    # Historical baseline staging intentionally retains its existing contract.
    assert pt.load_junit({WIN: "success"}, sha, str(tmp_path))[WIN] == frozenset()


def test_strict_native_report_refuses_symlink_receipt(tmp_path, monkeypatch):
    sha = "a" * 40
    directory = tmp_path / qb.artifact_name(WIN, sha)
    directory.mkdir()
    (directory / "regression-results.xml").write_bytes(junit())
    (directory / "regression-exit.txt").write_text("0\n")
    receipt = directory / "regression-identity.txt"
    receipt.write_text(f"{sha} 7 2\n")
    original = Path.is_symlink
    monkeypatch.setattr(Path, "is_symlink", lambda self: self == receipt or original(self))
    assert pt.load_junit({WIN: "success"}, sha, str(tmp_path), native_identity=(7, 2))[WIN] is None


@pytest.mark.parametrize("job", [
    "Verify / Focused behavioural contracts",
    "Verify / Search performance gates",
    "Verify / Portable regressions (Python 3.10)",
    "Verify / Portable regressions (Python 3.13)",
    "Verify / Setup contract (ubuntu-24.04)",
    "Verify / Setup contract (macos-15)",
    "Verify / Setup contract (windows-2025)",
])
def test_strict_verify_report_requires_current_attempt(tmp_path, job):
    sha = "a" * 40
    directory = tmp_path / qb.artifact_name(job, sha)
    directory.mkdir()
    (directory / "results.xml").write_bytes(junit())
    (directory / "regression-exit.txt").write_text("0\n")
    identity = directory / "verify-identity.txt"
    assert pt.load_junit({job: "success"}, sha, str(tmp_path), native_identity=(7, 2))[job] is None
    identity.write_text(f"{sha} 7 1\n")
    assert pt.load_junit({job: "success"}, sha, str(tmp_path), native_identity=(7, 2))[job] is None
    identity.write_text(f"{sha} 7 2\n")
    assert pt.load_junit({job: "success"}, sha, str(tmp_path), native_identity=(7, 2))[job] == frozenset()


def test_verify_artifacts_publish_attempt_receipts_and_overwrite():
    workflow = (ROOT / ".github/workflows/verify.yml").read_text(encoding="utf-8")
    for artifact in ("focused-contracts", "search-performance", "py${{ matrix.python-version }}",
                     "setup-${{ matrix.os }}"):
        marker = "name: verify-${{ needs.scope.outputs.revision }}-" + artifact
        upload = workflow.split(marker, 1)[1].split("retention-days:", 1)[0]
        assert "verify-identity.txt" in upload
        assert "overwrite: true" in upload
    assert workflow.count("Bind successful Verify JUnit to this run attempt") == 4


def test_strict_workflow_passes_native_attempt_to_junit_reader():
    workflow = (ROOT / ".github/workflows/qualify-test.yml").read_text(encoding="utf-8")
    assert 'native_identity=(run_id, attempt)' in workflow


def test_strict_release_verdict_requires_each_named_job():
    green = dict.fromkeys(qb.STRICT_RELEASE_JOBS, "success")
    assert set(qb.REQUIRED_JOBS) <= set(green)
    assert "Browser journeys (release evidence)" in green
    assert "Verify / Fake Cast reliability benchmark" in green
    assert set(qb.PACKAGE_JOBS) <= set(green)
    for platform in ("Linux", "macOS", "Windows UCRT64"):
        assert any(job.endswith("PyInstaller / " + platform) for job in qb.PACKAGE_JOBS)
    for lifecycle in ("install repair uninstall", "adverse conditions",
                      "A-B upgrade and downgrade rejection", "Wine lifecycle (hosted Linux)"):
        assert any(job.endswith("Windows MSI / " + lifecycle) for job in qb.PACKAGE_JOBS)
    assert qb.strict_required_failures(green) == []
    for job in green:
        missing = dict(green)
        missing.pop(job)
        assert qb.strict_required_failures(missing) == [f"{job}: missing/unfinished"]
        for outcome in ("failure", "skipped", "cancelled", "timed_out", None):
            red = dict(green, **{job: outcome})
            assert qb.strict_required_failures(red) == [f"{job}: {outcome or 'missing/unfinished'}"]


def test_new_strict_jobs_do_not_change_pre_release_baseline_staging():
    jobs = dict(GREEN, **{"Strict release qualification verdict": "failure",
                         "Browser journeys (release evidence)": "failure"})
    assert qb.gating_jobs(jobs) == GREEN


def test_browser_shards_are_individually_required_for_strict_release():
    green = dict.fromkeys(qb.STRICT_RELEASE_JOBS, "success")
    assert qb.BROWSER_SHARD_JOBS == tuple(f"Browser shard ({i})" for i in range(1, 9))
    for shard in qb.BROWSER_SHARD_JOBS:
        broken = dict(green, **{shard: "failure"})
        assert qb.strict_required_failures(broken) == [f"{shard}: failure"]
        # Pre-2.7 baseline staging still uses the existing aggregate policy.
        assert qb.gating_jobs(broken) == qb.gating_jobs(green)
        del broken[shard]
        assert qb.strict_required_failures(broken) == [f"{shard}: missing/unfinished"]
    unknown = dict(GREEN, **{"Browser shard (9)": "failure"})
    assert "Browser shard (9)" in qb.gating_jobs(unknown)


def test_focused_contracts_run_one_exhaustive_session_and_preserve_exit():
    workflow = (Path(__file__).resolve().parents[1] / ".github/workflows/verify.yml").read_text(encoding="utf-8")
    focused = workflow.split("  focused-contracts:", 1)[1].split("  mesh-protocol-contract:", 1)[0]
    assert focused.count("python -m pytest") == 1
    assert "--maxfail=0" in focused and "--junitxml=verify-focused.xml" in focused
    assert "tests/test_dlna_discovery_failures.py" in focused
    assert "tests/test_jank_watchdog.py" in focused
    assert "tests/test_portal_upload_faults.py" in focused
    assert "tests/test_demo_cli_guard.py || code=$?" in focused
    assert 'printf \'%s\\n\' "$code" > regression-exit.txt' in focused
    assert 'exit "$code"' in focused
    assert "if: always()" in focused and "if-no-files-found: error" in focused
    assert "verify-focused.xml\n            regression-exit.txt" in focused


def _attempt_job(name="lane", **updates):
    return dict({"name": name, "run_id": 9, "run_attempt": 2,
                 "head_sha": "a" * 40, "status": "completed",
                 "conclusion": "success"}, **updates)


def test_strict_run_jobs_uses_exact_attempt_and_ignores_unfinished_success():
    calls = []
    def get(path):
        calls.append(path)
        return {"total_count": 2, "jobs": [
            _attempt_job(), _attempt_job("pending", status="in_progress")]}
    assert pt.strict_run_jobs("o/r", 9, 2, "a" * 40, get=get) == {
        "lane": "success", "pending": None}
    assert calls == ["repos/o/r/actions/runs/9/attempts/2/jobs?per_page=100&page=1"]


@pytest.mark.parametrize("rows,count,reason", [
    ([_attempt_job(), _attempt_job()], 2, "ambiguous"),
    ([_attempt_job(run_attempt=1)], 1, "provenance"),
    ([_attempt_job(run_id=10)], 1, "provenance"),
    ([_attempt_job(head_sha="b" * 40)], 1, "provenance"),
    ([_attempt_job()], 2, "truncated"),
    ([_attempt_job()], 0, "unavailable"),
])
def test_strict_run_jobs_refuses_ambiguous_stale_or_partial_lists(rows, count, reason):
    with pytest.raises(pt.PromoteError, match=reason):
        pt.strict_run_jobs("o/r", 9, 2, "a" * 40,
                           get=lambda _: {"total_count": count, "jobs": rows})


def test_strict_run_jobs_complete_pagination():
    first = [_attempt_job(f"lane-{n}") for n in range(100)]
    def get(path):
        return {"total_count": 101, "jobs": (
            first if path.endswith("page=1") else [_attempt_job("final")])}
    assert len(pt.strict_run_jobs("o/r", 9, 2, "a" * 40, get=get)) == 101


def test_strict_run_jobs_refuses_count_change_between_pages():
    first = [_attempt_job(f"lane-{n}") for n in range(100)]
    def get(path):
        if path.endswith("page=1"):
            return {"total_count": 101, "jobs": first}
        return {"total_count": 102, "jobs": [_attempt_job("final")]}
    with pytest.raises(pt.PromoteError, match="changing"):
        pt.strict_run_jobs("o/r", 9, 2, "a" * 40, get=get)
