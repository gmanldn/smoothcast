"""Headless, fail-closed CI verdict: no real GitHub queries or desktop."""
from __future__ import annotations

from contextlib import redirect_stdout, redirect_stderr
from io import StringIO
import importlib.util
from pathlib import Path
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "smoothcast_head_verdict", ROOT / "scripts" / "ci" / "head_verdict.py"
)
assert SPEC is not None and SPEC.loader is not None
verdict = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(verdict)
HEAD = "a" * 40
NEW_HEAD = "b" * 40


def _job(name: str, conclusion: str = "success", status: str = "completed"):
    return {"name": name, "status": status, "conclusion": conclusion}


def _gate(*, status="completed", conclusion="success", sha=HEAD):
    return {
        "name": verdict.GATE, "id": 123, "run_attempt": 1,
        "head_sha": sha, "head_branch": "develop", "event": "push",
        "status": status, "conclusion": conclusion,
        "html_url": "https://github.com/gmanldn/smoothcast/actions/runs/123",
    }


def _external(name: str, *, status="completed", conclusion="success"):
    return {
        "name": name, "id": 124 if name == "CodeQL" else 125,
        "head_sha": HEAD, "head_branch": "develop", "event": "push",
        "status": status, "conclusion": conclusion,
    }


def _jobs():
    return [_job(verdict.VERDICT_JOB)]


def _api(*, runs=None, jobs=None, changed=False, missing=False):
    calls = []
    def read(path):
        calls.append(path)
        if path.endswith("/git/ref/heads/develop"):
            if missing:
                raise verdict.VerdictError("develop deleted")
            return {"object": {"sha": NEW_HEAD if changed and calls.count(path) > 1
                                else HEAD}}
        if "/actions/runs?" in path:
            return {"workflow_runs": runs if runs is not None else [
                _gate(), _external("CodeQL"),
                _external("Portal Security Regressions"),
            ]}
        if "/jobs?" in path:
            return {"jobs": jobs if jobs is not None else _jobs()}
        raise AssertionError(f"unexpected API request: {path}")
    read.calls = calls
    return read


class VerdictTests(unittest.TestCase):
    def test_exact_head_all_triggered_checks_green(self):
        api = _api()
        result = verdict.inspect(api=api)
        self.assertEqual(result["verdict"], "green")
        self.assertEqual(result["software"], "passed")
        self.assertEqual(result["release"], "not_applicable")
        self.assertEqual(result["run"], 123)
        self.assertEqual(result["checks"], {
            "CodeQL": "passed", "Portal Security Regressions": "passed",
        })
        self.assertEqual(api.calls[0], api.calls[-1])
        self.assertEqual(len(api.calls), 4)

    def test_patch_administration_failure_is_not_a_software_regression(self):
        for status, conclusion, expected in (
            ("completed", "failure", "failed"),
            ("queued", None, "pending"),
            ("completed", "success", "passed"),
        ):
            with self.subTest(status=status, conclusion=conclusion):
                result = verdict.inspect(api=_api(runs=[
                    _gate(), _external(verdict.PATCH_WORKFLOW,
                                       status=status, conclusion=conclusion),
                ]))
                self.assertEqual(result["software"], "passed")
                self.assertEqual(result["release"], expected)
                self.assertEqual(result["verdict"],
                                 "green" if expected == "passed" else expected)
                self.assertEqual(result["software_qualified"], expected == "passed")

    def test_patch_success_never_masks_security_failure(self):
        result = verdict.inspect(api=_api(runs=[
            _gate(), _external(verdict.PATCH_WORKFLOW),
            _external("CodeQL", conclusion="failure"),
        ]))
        self.assertEqual(result["software"], "failed")
        self.assertEqual(result["release"], "passed")
        self.assertFalse(result["software_qualified"])

    def test_verdict_job_failure_blocks_verification(self):
        jobs = _jobs()
        jobs[0]["conclusion"] = "failure"
        result = verdict.inspect(api=_api(jobs=jobs))
        self.assertEqual(result["software"], "failed")
        self.assertEqual(result["verdict"], "failed")

    def test_pending_workflow_or_external_security_scan_blocks(self):
        result = verdict.inspect(api=_api(runs=[
            _gate(status="in_progress", conclusion=None),
            _external("CodeQL", status="queued", conclusion=None),
        ]))
        self.assertEqual(result["software"], "pending")
        self.assertEqual(result["verdict"], "pending")

    def test_cancelled_old_sha_is_never_accepted_as_current(self):
        result = verdict.inspect(api=_api(runs=[
            _gate(sha=NEW_HEAD), _external("CodeQL")
        ]))
        self.assertEqual(result["verdict"], "unknown")
        self.assertEqual(result["run"], None)
        self.assertIn("no push Develop regression gate", result["blockers"][0])

    def test_manual_workflow_dispatch_is_not_push_qualification(self):
        manual = _gate()
        manual["event"] = "workflow_dispatch"
        result = verdict.inspect(api=_api(runs=[manual]))
        self.assertIsNone(result["run"])
        self.assertEqual(result["verdict"], "unknown")

    def test_failed_gate_run_blocks_even_when_verdict_job_looks_green(self):
        result = verdict.inspect(api=_api(runs=[_gate(conclusion="failure")]))
        self.assertEqual(result["software"], "failed")
        self.assertFalse(result["software_qualified"])

    def test_develop_head_moves_during_poll(self):
        result = verdict.inspect(api=_api(changed=True))
        self.assertEqual(result["verdict"], "stale")
        self.assertIn(NEW_HEAD, result["blockers"][0])

    def test_explicit_stale_head_avoids_running_checks(self):
        api = _api()
        result = verdict.inspect(expected_sha=NEW_HEAD, api=api)
        self.assertEqual(result["verdict"], "stale")
        self.assertEqual(len(api.calls), 1)

    def test_unknown_missing_or_duplicate_job_never_passes(self):
        jobs = _jobs()
        result = verdict.inspect(api=_api(jobs=jobs[1:]))
        self.assertEqual(result["verdict"], "pending")
        with self.assertRaises(verdict.VerdictError):
            verdict.inspect(api=_api(jobs=jobs + [jobs[0]]))

    def test_deleted_branch_and_malformed_api_fail_closed(self):
        with self.assertRaises(verdict.VerdictError):
            verdict.inspect(api=_api(missing=True))
        with self.assertRaises(verdict.VerdictError):
            verdict.inspect(api=lambda _path: {"unrelated": "payload"})
        with self.assertRaises(verdict.VerdictError):
            verdict.inspect(repository="../../elsewhere", api=_api())

    def test_newest_workflow_id_beats_older_high_attempt_retry(self):
        older = _gate()
        older["id"] = 122
        older["run_attempt"] = 12
        newer = _gate()
        newer["id"] = 123
        newer["run_attempt"] = 1
        result = verdict.inspect(api=_api(runs=[older, newer]))
        self.assertEqual(result["run"], 123)
        self.assertTrue(result["software_qualified"])

    def test_software_only_rejects_failed_or_missing_required_gates(self):
        for jobs in ([], [_job(verdict.VERDICT_JOB, "failure")] ):
            result = verdict.inspect(api=_api(
                runs=[_gate(conclusion="failure")], jobs=jobs,
            ))
            self.assertFalse(result["software_qualified"])
            with patch.object(verdict, "inspect", return_value=result):
                with redirect_stdout(StringIO()):
                    self.assertNotEqual(verdict.main(["--software-only"]), 0)

    def test_software_only_rejects_pending_and_security_scan_failure(self):
        queued = verdict.inspect(api=_api(runs=[
            _gate(status="in_progress", conclusion=None),
            _external("CodeQL", status="in_progress", conclusion=None),
        ]))
        failed_scan = verdict.inspect(api=_api(runs=[
            _gate(conclusion="failure"), _external("CodeQL", conclusion="failure")
        ], jobs=[_job(verdict.VERDICT_JOB, "failure")]))
        for result in (queued, failed_scan):
            self.assertFalse(result["software_qualified"])
            with patch.object(verdict, "inspect", return_value=result):
                with redirect_stdout(StringIO()):
                    self.assertNotEqual(verdict.main(["--software-only"]), 0)

    def test_software_only_rejects_stale_and_unexplained_failed_run(self):
        stale = verdict.inspect(api=_api(changed=True))
        unexplained = verdict.inspect(api=_api(
            runs=[_gate(conclusion="failure")],
            jobs=_jobs(),
        ))
        for result in (stale, unexplained):
            self.assertFalse(result["software_qualified"])
            with patch.object(verdict, "inspect", return_value=result):
                with redirect_stdout(StringIO()):
                    self.assertNotEqual(verdict.main(["--software-only"]), 0)

    def test_software_only_requires_completed_exact_sha_gate(self):
        queued = verdict.inspect(api=_api(
            runs=[_gate(status="in_progress", conclusion=None)],
            jobs=_jobs(),
        ))
        self.assertFalse(queued["software_qualified"])
        self.assertEqual(queued["verdict"], "pending")

    def test_cli_exit_status_and_compact_json(self):
        data = verdict.inspect(api=_api())
        out, err = StringIO(), StringIO()
        with patch.object(verdict, "inspect", return_value=data):
            with redirect_stdout(out), redirect_stderr(err):
                self.assertEqual(verdict.main(["--json"]), 0)
        self.assertIn('"verdict":"green"', out.getvalue())
        self.assertIn('"software_qualified":true', out.getvalue())
        self.assertEqual(err.getvalue(), "")
        data["verdict"] = "failed"
        with patch.object(verdict, "inspect", return_value=data):
            with redirect_stdout(StringIO()):
                self.assertEqual(verdict.main([]), 1)


class MalformedCountTests(unittest.TestCase):
    """Garbage counts/ids/urls from GitHub must fail closed, never raise TypeError."""

    def test_null_or_string_total_count_is_ignored_not_fatal(self):
        for bad in (None, "50", True, -1, 1.5, [], {}):
            def read(path, bad=bad):
                base = _api()(path)
                if "/actions/runs?" in path or "/jobs?" in path:
                    base["total_count"] = bad
                return base
            self.assertEqual(verdict.inspect(api=read)["verdict"], "green", bad)

    def test_oversized_integer_total_count_still_refuses(self):
        def read(path):
            base = _api()(path)
            if "/jobs?" in path:
                base["total_count"] = 101
            return base
        with self.assertRaises(verdict.VerdictError):
            verdict.inspect(api=read)

    def test_boolean_none_or_huge_run_id_is_a_verdict_error(self):
        for bad in (True, None, [], "x", float("inf")):
            gate = _gate()
            gate["id"] = bad
            with self.assertRaises(verdict.VerdictError, msg=repr(bad)):
                verdict.inspect(api=_api(runs=[gate]))

    def test_non_string_html_url_falls_back_to_canonical(self):
        gate = _gate()
        gate["html_url"] = {"x": 1}
        result = verdict.inspect(api=_api(runs=[gate, _external("CodeQL"),
                                                _external("Portal Security Regressions")]))
        self.assertTrue(result["url"].endswith("/actions/runs/123"))

    def test_non_dict_run_entries_and_null_status_never_pass(self):
        runs = [None, 7, "x", _gate(status=None, conclusion=None)]
        result = verdict.inspect(api=_api(runs=runs))
        self.assertNotEqual(result["verdict"], "green")

    def test_patch_policy_pass_with_no_suites_run_is_untested_not_qualified(self):
        """#3555: a PATCH-class gate passes by policy (29 Nov 2026) with every suite skipped."""
        jobs = [_job("Classify release bump"), _job("Regression suite (${{ matrix.os }})", "skipped"),
                _job("Regression suite (isolated GTK)", "skipped"),
                _job("Windows artifact qualification (native and Wine)", "skipped"),
                _job(verdict.PATCH_VERDICT_JOB)]
        result = verdict.inspect(api=_api(jobs=jobs))
        self.assertEqual(result["verdict"], "green")  # the policy pass itself is unchanged
        self.assertEqual(result["suites"], "not_run")
        self.assertFalse(result["software_qualified"])
        with patch.object(verdict, "inspect", return_value=result):
            out = StringIO()
            with redirect_stdout(out):
                self.assertEqual(verdict.main(["--software-only"]), 2)  # untested, not failed
            self.assertIn("not qualified (no suites run)", out.getvalue())
        full = verdict.inspect(api=_api())
        self.assertEqual(full["suites"], "ran")
        self.assertTrue(full["software_qualified"])

    def test_gate_workflow_labels_the_patch_free_pass_honestly(self):
        text = (ROOT / ".github" / "workflows" / "develop-regressions.yml").read_text("utf-8")
        self.assertIn(verdict.PATCH_VERDICT_JOB, text)
        self.assertIn("this run is not test evidence", text)
        self.assertIn("'Exact-SHA regression verdict'", text)  # full runs keep the name auto_update reads
