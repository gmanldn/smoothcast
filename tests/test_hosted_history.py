"""The qualify-run history loader is authenticated and fails closed (PROMOTION_SHIELD §2)."""
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts" / "ci"))
import hosted_history as hh
import result_cache as rc

SHA = "a" * 40
REPO = hh.REPOSITORY


def run(id_=1, **over):
    base = {"id": id_, "run_attempt": 1, "head_sha": SHA, "status": "completed",
            "path": hh.WORKFLOW_PATH, "event": "workflow_dispatch",
            "repository": {"full_name": REPO}, "head_repository": {"full_name": REPO}}
    base.update(over)
    return base


def job(name="Browser shard 1", conclusion="success", id_=10, status="completed"):
    return {"id": id_, "name": name, "conclusion": conclusion, "status": status,
            "labels": ["ubuntu-latest"], "completed_at": "2026-12-13T15:00:00Z"}


def feed(runs, jobs_by_run):
    def fetch(endpoint):
        if "/workflows/" in endpoint:
            return {"workflow_runs": runs}
        rid = int(endpoint.split("/runs/")[1].split("/")[0])
        return {"jobs": jobs_by_run[rid]}
    return fetch


def test_success_failure_and_cancel_map_to_outcomes_and_cancel_is_incomplete():
    rows = hh.load(feed([run()], {1: [job(conclusion="success", id_=1),
                                      job("b", "failure", 2), job("c", "cancelled", 3)]}))
    assert [(r.case, r.outcome, r.complete) for r in rows] == [
        ("Browser shard 1", "passed", True), ("b", "failed", True), ("c", "incomplete", False)]
    assert all(isinstance(r, rc.HostedObservation) and r.valid() for r in rows)


def test_runs_of_another_workflow_repo_or_event_are_ignored():
    runs = [run(1, path=".github/workflows/other.yml"), run(2, event="pull_request"),
            run(3, head_repository={"full_name": "fork/smoothcast"}), run(4)]
    rows = hh.load(feed(runs, {4: [job()]}))
    assert [r.run_id for r in rows] == [4]


def test_any_api_error_or_unfinished_job_means_no_history_at_all():
    def boom(endpoint):
        raise OSError("api down")
    assert hh.load(boom) is None
    assert hh.load(feed([run()], {1: [job(status="in_progress")]})) is None
    assert hh.load(feed([run(), run(2)], {1: [job()]})) is None  # run 2 jobs lookup raises KeyError


def test_malformed_job_fields_fail_closed_instead_of_dropping_the_row():
    bad = job()
    bad["completed_at"] = "not a time"
    assert hh.load(feed([run()], {1: [bad]})) is None


def _reuse(rows):
    first = rows[0]
    return rc.reusable_hosted_observation(
        rows, case=first.case, input_key=first.input_key,
        environment_key=first.environment_key, selector_key=first.selector_key,
        now=first.completed_at + 3600, verify=lambda r: True)


def test_a_green_for_one_input_is_reusable_only_while_no_later_red_shadows_it():
    green = job(conclusion="success", id_=1)
    older = job(conclusion="success", id_=1)
    older["completed_at"] = "2026-12-13T14:00:00Z"
    later_red = job(conclusion="failure", id_=2)
    only_green = hh.load(feed([run(1)], {1: [green]}))
    assert _reuse(only_green).outcome == "passed"
    shadowed = hh.load(feed([run(1), run(2)], {1: [older], 2: [later_red]}))
    assert len({r.input_key for r in shadowed}) == 1
    got = _reuse(shadowed)
    assert got is None or got.outcome != "passed"


# --- shield slice 2 (#7576): per-case rows keyed by import closure, never the head SHA ---
import hashlib
import json

CASES = {"tests/test_a.py::test_ok", "tests/test_b.py::test_red"}


def case_data(cases=CASES, keys=None):
    phases = {"tests/test_a.py::test_ok": [["setup", "passed"], ["call", "passed"], ["teardown", "passed"]],
              "tests/test_b.py::test_red": [["setup", "passed"], ["call", "failed"], ["teardown", "passed"]]}
    raw = json.dumps({"version": 1, "case_receipt": {
        "version": 1, "exitstatus": 1, "collected": sorted(cases),
        "phases": {c: phases[c] for c in cases}}}).encode()
    keys = keys if keys is not None else {c: hashlib.sha256(c.encode()).hexdigest() for c in cases}
    return raw, hashlib.sha256(raw).hexdigest(), set(cases), keys.get


def test_case_rows_are_keyed_by_import_closure_not_the_run_head_sha():
    rows = hh.case_rows(run(), job(), case_data())
    assert {r.case: r.outcome for r in rows} == {
        "tests/test_a.py::test_ok": "passed", "tests/test_b.py::test_red": "failed"}
    assert all(r.valid() and r.input_key != hh._key("sha", SHA) for r in rows)
    assert len({r.input_key for r in rows}) == 2


def test_a_case_without_an_import_closure_key_gets_no_row_so_it_is_never_reused():
    raw, digest, expected, _ = case_data()
    only_ok = {"tests/test_a.py::test_ok": "c" * 64}
    rows = hh.case_rows(run(), job(), (raw, digest, expected, only_ok.get))
    assert [r.case for r in rows] == ["tests/test_a.py::test_ok"]


def test_a_receipt_whose_digest_or_collection_does_not_match_means_no_history():
    raw, digest, expected, keys = case_data()
    assert hh.case_rows(run(), job(), (raw, "0" * 64, expected, keys)) is None
    assert hh.case_rows(run(), job(), (raw, digest, expected | {"tests/x.py::t"}, keys)) is None


def test_load_adds_case_rows_only_when_a_case_source_is_given_and_fails_closed():
    feed_ = feed([run()], {1: [job(id_=1)]})
    plain = hh.load(feed_)
    assert [r.case for r in plain] == ["Browser shard 1"]
    both = hh.load(feed_, case_source=lambda r, j: case_data())
    assert {r.case for r in both} == {"Browser shard 1", *CASES}
    assert hh.load(feed_, case_source=lambda r, j: None) == plain          # job without a receipt
    raw, _, expected, keys = case_data()
    assert hh.load(feed_, case_source=lambda r, j: (raw, "0" * 64, expected, keys)) is None

    def broken(r, j):
        raise OSError("artifact download failed")
    assert hh.load(feed_, case_source=broken) is None


def test_a_later_red_case_row_shadows_an_older_pass_for_the_same_closure_key():
    key = "d" * 64
    same_key = {c: key for c in CASES}.get
    raw, digest, expected, _ = case_data()
    old = hh.case_rows(run(1), job(id_=1), (raw, digest, expected, same_key))
    red = json.dumps({"version": 1, "case_receipt": {
        "version": 1, "exitstatus": 1, "collected": sorted(CASES),
        "phases": {c: [["setup", "passed"], ["call", "failed"], ["teardown", "passed"]]
                   for c in CASES}}}).encode()
    later_job = dict(job(id_=2), completed_at="2026-12-14T15:00:00Z")
    new = hh.case_rows(run(2), later_job, (red, hashlib.sha256(red).hexdigest(), expected, same_key))
    ok = next(r for r in old if r.case == "tests/test_a.py::test_ok")

    def lookup(rows):
        return rc.reusable_hosted_observation(
            rows, case=ok.case, input_key=key, environment_key=ok.environment_key,
            selector_key=ok.selector_key, now=ok.completed_at + 3 * 86400, verify=lambda r: True)

    assert lookup(old).run_id == 1          # the pass alone is reusable
    assert lookup(old + new) is None        # the later red hides it: rerun
