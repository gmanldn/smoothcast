"""The qualify-run history loader is authenticated and fails closed (PROMOTION_SHIELD §2)."""
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts" / "ci"))
import hosted_history as hh  # noqa: E402
import result_cache as rc  # noqa: E402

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
