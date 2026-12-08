"""JUnit cost profiling requires no product imports or test re-execution."""
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "ci"))
import junit_profile as jp  # noqa: E402


def test_rank_and_aggregate_cases(tmp_path):
    path = tmp_path / "report.xml"
    path.write_text("""<testsuites><testsuite>
        <testcase classname="tests.test_a.Class" time="2.5"><failure>SECRET</failure></testcase>
        <testcase classname="tests.test_b" time="5"/>
        <testcase classname="tests.test_a" time="4"><skipped/></testcase>
        </testsuite></testsuites>""")
    rows = jp.profile(path)
    assert rows == [("test_a", 6.5, 2, 1, 1), ("test_b", 5.0, 1, 0, 0)]
    summary = jp.render(rows, 1)
    assert "11.5 aggregate case-seconds" in summary
    assert "56.5%" in summary
    assert "test_b" not in summary and "SECRET" not in summary


@pytest.mark.parametrize("xml", [
    "<testsuite/>", "<wrong/>", "<testsuite>",
    "<!DOCTYPE x><testsuite/>",
    '<testsuite><testcase time="nan"/></testsuite>',
    '<testsuite><testcase time="-1"/></testsuite>',
])
def test_invalid_report_not_green(tmp_path, xml):
    path = tmp_path / "report.xml"
    path.write_text(xml)
    assert jp.main([str(path)]) == 1


def test_missing_and_unattributed(tmp_path):
    path = tmp_path / "report.xml"
    assert jp.main([str(path)]) == 1
    path.write_text('<testsuite><testcase classname="unsafe|name" time="0"/></testsuite>')
    assert jp.profile(path) == [("unattributed", 0.0, 1, 0, 0)]
    assert "0.0%" in jp.render(jp.profile(path))


def _job(ident, name, start, end, *, result="success", status="completed"):
    return {"id": ident, "name": name, "status": status, "conclusion": result,
            "started_at": start, "completed_at": end}


def test_hosted_cost_distinguishes_elapsed_from_parallel_runner_time(tmp_path):
    import json

    jobs = [
        _job(1, "Browser shard (1)", "2026-12-08T03:00:00Z", "2026-12-08T03:15:00Z"),
        _job(2, "Browser shard (2)", "2026-12-08T03:00:00Z", "2026-12-08T03:10:00Z", result="failure"),
        _job(3, "Aggregate", "2026-12-08T03:15:00Z", "2026-12-08T03:16:00Z"),
        _job(4, "Skipped", None, None, result="skipped"),
        _job(5, "Unfinished", "2026-12-08T03:16:00Z", None, result=None, status="in_progress"),
    ]
    path = tmp_path / "jobs.json"
    path.write_text(json.dumps({"total_count": len(jobs), "jobs": jobs}), encoding="utf-8")
    out = jp.job_cost(path, 2)
    assert "3 completed non-skipped jobs; 26.0 runner-minutes; 16.0 minutes" in out
    assert "| Browser shard (1) | 15.0 | success |" in out
    assert "| Browser shard (2) | 10.0 | failure |" in out
    assert "Aggregate" not in out and "Unfinished" not in out


@pytest.mark.parametrize("mutation", ["truncated", "duplicate", "reversed", "naive", "missing"])
def test_job_cost_refuses_invalid_or_partial_responses(tmp_path, mutation):
    import json

    row = _job(1, "Test", "2026-12-08T03:00:00Z", "2026-12-08T03:10:00Z")
    data = {"total_count": 1, "jobs": [row]}
    if mutation == "truncated":
        data["total_count"] = 2
    elif mutation == "duplicate":
        data = {"total_count": 2, "jobs": [row, row]}
    elif mutation == "reversed":
        row["completed_at"] = "2026-12-08T02:00:00Z"
    elif mutation == "naive":
        row["completed_at"] = "2026-12-08T03:10:00"
    else:
        row["completed_at"] = None
    path = tmp_path / "jobs.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    assert jp.main([str(path), "--jobs"]) == 1
