"""Offline checks for the redacted agent-usage report (#853)."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "usage_report", ROOT / "scripts" / "ci" / "usage_report.py"
)
usage = importlib.util.module_from_spec(spec)
spec.loader.exec_module(usage)


def _record(**overrides):
    record = {
        "issue": 1,
        "attempt_id": "a1",
        "model": "small",
        "provider": "p1",
        "input_tokens": 100,
        "output_tokens": 50,
        "sha": "abc1234",
        "acceptance_state": "completed",
    }
    record.update(overrides)
    return record


FIXTURE = [
    _record(attempt_id="a1", input_tokens=100, output_tokens=50,
            cached_input_tokens=30, cache_write_tokens=10,
            billed_cost=1.5, currency="USD", tool_calls=3, retries=0),
    _record(attempt_id="a2", input_tokens=40, output_tokens=20,
            billed_cost=0.5, currency="USD", tool_calls=2),
    _record(issue=2, attempt_id="a3", model="big", provider="p2",
            input_tokens=200, output_tokens=80, cached_input_tokens=20,
            billed_cost=2.0, currency="EUR"),
    _record(issue=3, attempt_id="a4", input_tokens=10, output_tokens=5,
            acceptance_state="failed"),
]


def _write(tmp_path, records, name="usage.jsonl"):
    path = tmp_path / name
    path.write_text("\n".join(json.dumps(record) for record in records) + "\n",
                    encoding="utf-8")
    return path


def _report(tmp_path, records, cohort="A"):
    path = _write(tmp_path, records)
    assert usage.main(["--input", str(path), "--cohort", cohort, "--json"]) == 0
    return path


def test_totals_and_denominator_are_hand_calculated(tmp_path, capsys):
    _report(tmp_path, FIXTURE)
    report = json.loads(capsys.readouterr().out)
    assert report["cohort"] == "A"
    assert report["attempts"] == 4
    assert report["issues"] == 3
    assert report["completed_tickets"] == 2          # issue 1 repeated attempt counts once
    assert report["billed_tokens"] == 505            # 150 + 60 + 280 + 15
    assert report["input_tokens"] == 350
    assert report["output_tokens"] == 155
    assert report["tokens_per_completed_ticket"] == {
        "numerator": 505, "denominator": 2, "value": 252.5}
    assert report["cached_input_tokens"] == 50       # subset, never added to billed
    assert report["cache_write_tokens"] == 10
    assert report["reasoning_tokens"] is None        # never present: unknown, not zero
    assert report["tool_calls"] == 5
    assert report["retries"] == 0
    assert report["billed_cost"] == {"EUR": 2.0, "USD": 2.0}
    assert report["unavailable"] == {
        "cached_input_tokens": 2, "cache_write_tokens": 3, "reasoning_tokens": 4,
        "tool_calls": 2, "retries": 3, "billed_cost": 1}
    assert report["by_issue"][0] == {
        "issue": 1, "attempts": 2, "states": ["completed"], "completed": True,
        "billed_tokens": 210, "billed_cost": {"USD": 2.0}}
    assert report["by_issue"][2]["issue"] == 3
    assert report["by_issue"][2]["completed"] is False
    assert [m["model"] for m in report["by_model"]] == ["big", "small"]  # deterministic order
    assert report["by_model"][1]["provider"] == "p1"
    assert report["by_model"][1]["billed_tokens"] == 225
    assert report["by_model"][0] == {
        "model": "big", "provider": "p2", "attempts": 1, "billed_tokens": 280,
        "input_tokens": 200, "output_tokens": 80, "billed_cost": {"EUR": 2.0},
        "outcomes": usage._outcomes([FIXTURE[2]])}


def test_failed_and_abandoned_attempts_stay_in_spend(tmp_path, capsys):
    _report(tmp_path, [
        _record(attempt_id="a1", input_tokens=100, output_tokens=0,
                billed_cost=1.0, currency="USD"),
        _record(attempt_id="a2", input_tokens=900, output_tokens=100,
                acceptance_state="abandoned", billed_cost=9.0, currency="USD"),
        _record(attempt_id="a3", input_tokens=50, output_tokens=50,
                acceptance_state="failed"),
    ])
    report = json.loads(capsys.readouterr().out)
    assert report["completed_tickets"] == 1
    assert report["billed_tokens"] == 1200
    assert report["billed_cost"] == {"USD": 10.0}
    assert report["tokens_per_completed_ticket"]["value"] == 1200


def test_zero_completed_tickets_report_a_null_ratio(tmp_path, capsys):
    _report(tmp_path, [_record(attempt_id="a1", acceptance_state="failed")])
    report = json.loads(capsys.readouterr().out)
    assert report["completed_tickets"] == 0
    assert report["tokens_per_completed_ticket"]["denominator"] == 0
    assert report["tokens_per_completed_ticket"]["value"] is None


@pytest.mark.parametrize("record,message", [
    (_record(input_tokens=-1), "input_tokens"),
    (_record(input_tokens=True), "input_tokens"),
    (_record(issue=0), "issue"),
    (_record(attempt_id=" "), "attempt_id"),
    (_record(acceptance_state="done"), "acceptance_state"),
    (_record(reasoning_tokens=51), "reasoning_tokens"),
    (_record(cached_input_tokens=101), "cached_input_tokens"),
    (_record(billed_cost=1.0), "currency"),
    (_record(currency="USD"), "billed_cost"),
    (_record(currency="us"), "currency"),
    (_record(billed_cost=float("inf"), currency="USD"), "non-finite"),
    (_record(prompt="SECRET"), "unknown field"),
    (_record(sha=""), "sha"),
])
def test_invalid_records_are_rejected_with_context(tmp_path, capsys, record, message):
    path = _write(tmp_path, [record])
    assert usage.main(["--input", str(path)]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "line 1" in captured.err and message in captured.err
    assert "SECRET" not in captured.err


def test_nan_and_malformed_and_duplicate_lines_are_rejected(tmp_path, capsys):
    path = tmp_path / "usage.jsonl"
    path.write_text('{"input_tokens": NaN}\nnot json\n', encoding="utf-8")
    assert usage.main(["--input", str(path)]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "line 1" in captured.err and "non-finite" in captured.err

    duplicate = _write(tmp_path, [_record(), _record(input_tokens=1)], "dupe.jsonl")
    assert usage.main(["--input", str(duplicate)]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "duplicate attempt_id 'a1'" in captured.err
    assert "line 2" in captured.err and "line 1" in captured.err


def test_missing_file_and_empty_input_are_handled(tmp_path, capsys):
    assert usage.main(["--input", str(tmp_path / "absent.jsonl")]) == 2
    assert "cannot read" in capsys.readouterr().err

    empty = tmp_path / "empty.jsonl"
    empty.write_text("\n\n", encoding="utf-8")
    assert usage.main(["--input", str(empty), "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["attempts"] == 0
    assert report["billed_tokens"] == 0
    assert report["tokens_per_completed_ticket"]["value"] is None


def test_json_output_is_deterministic_and_order_independent(tmp_path, capsys):
    path = _write(tmp_path, FIXTURE)
    assert usage.main(["--input", str(path), "--json"]) == 0
    first = capsys.readouterr().out
    assert usage.main(["--input", str(path), "--json"]) == 0
    assert capsys.readouterr().out == first

    shuffled = _write(tmp_path, list(reversed(FIXTURE)), "shuffled.jsonl")
    assert usage.main(["--input", str(shuffled), "--json"]) == 0
    assert capsys.readouterr().out == first


def test_human_summary_is_bounded_and_names_the_denominator(tmp_path, capsys):
    path = _write(tmp_path, FIXTURE)
    assert usage.main(["--input", str(path), "--cohort", "B"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 5
    assert "first-pass acceptance" in lines[2] and "rework" in lines[2]
    assert "cohort B" in lines[0]
    assert "2 completed tickets" in lines[0]
    assert "failed/abandoned attempts included" in lines[0]
    assert "per completed ticket 252.5" in lines[1]
    assert "EUR 2.0, USD 2.0" in lines[3]
    assert "reasoning_tokens=4" in lines[3]


def test_outcome_metrics_distinguish_retries_from_collaboration():
    records = [
        _record(attempt_id="a", input_tokens=100, output_tokens=0),
        _record(attempt_id="b", input_tokens=300, output_tokens=0,
                acceptance_state="failed"),
        _record(attempt_id="c", model="big", provider="p2",
                input_tokens=100, output_tokens=0),
        _record(issue=2, attempt_id="d", input_tokens=200, output_tokens=0,
                acceptance_state="abandoned"),
        _record(issue=3, attempt_id="e", input_tokens=100, output_tokens=0,
                acceptance_state="in_progress"),
        _record(issue=4, attempt_id="f", input_tokens=200, output_tokens=0),
    ]
    report = usage.aggregate(records, "parallel")
    outcomes = report["outcomes"]
    assert outcomes["by_state"] == {
        "completed": {"attempts": 3, "billed_tokens": 400},
        "failed": {"attempts": 1, "billed_tokens": 300},
        "abandoned": {"attempts": 1, "billed_tokens": 200},
        "in_progress": {"attempts": 1, "billed_tokens": 100},
        "blocked": {"attempts": 0, "billed_tokens": 0},
    }
    assert outcomes["completed_tickets"] == 2
    assert outcomes["completed_tickets_per_million_tokens"] == 2000
    assert outcomes["failed_abandoned_token_share"] == 0.5
    assert outcomes["multi_attempt_issues"] == 1
    assert outcomes["single_attempt_completed_issues"] == 1
    assert sum(m["outcomes"]["completed_tickets"] for m in report["by_model"]) == 3
    assert sum(m["outcomes"]["by_state"]["failed"]["billed_tokens"]
               for m in report["by_model"]) == 300


def test_outcome_zero_denominator_and_no_completions():
    empty = usage.aggregate([], "empty")["outcomes"]
    assert empty["completed_tickets_per_million_tokens"] is None
    assert empty["failed_abandoned_token_share"] is None
    assert empty["multi_attempt_issues"] == 0
    failed = usage.aggregate([_record(acceptance_state="failed")], "failed")["outcomes"]
    assert failed["completed_tickets_per_million_tokens"] == 0
    assert failed["failed_abandoned_token_share"] == 1


def test_baseline_comparison_reports_deltas_sample_and_missing(tmp_path, capsys):
    base = _write(tmp_path, [
        _record(attempt_id="b1", input_tokens=200, output_tokens=0,
                billed_cost=2.0, currency="USD"),
    ], "before.jsonl")
    candidate = _write(tmp_path, [
        _record(attempt_id="c1", input_tokens=100, output_tokens=0),
        _record(attempt_id="c2", input_tokens=100, output_tokens=0),
    ], "after.jsonl")
    assert usage.main(["--input", str(candidate), "--cohort", "after",
                       "--baseline", str(base), "--baseline-cohort", "before",
                       "--json"]) == 0
    comparison = json.loads(capsys.readouterr().out)["comparison"]
    assert comparison["baseline"]["cohort"] == "before"
    assert comparison["candidate"]["cohort"] == "after"
    assert comparison["baseline"]["attempts"] == 1
    assert comparison["candidate"]["attempts"] == 2
    assert comparison["baseline"]["completed_tickets"] == 1
    assert comparison["candidate"]["completed_tickets"] == 1
    assert comparison["baseline"]["tokens_per_completed_ticket"] == 200
    assert comparison["candidate"]["tokens_per_completed_ticket"] == 200
    assert comparison["baseline"]["unavailable"]["billed_cost"] == 0
    assert comparison["candidate"]["unavailable"]["billed_cost"] == 2
    assert comparison["delta"] == {
        "attempts": 1, "issues": 0, "completed_tickets": 0, "billed_tokens": 0,
        "tokens_per_completed_ticket": 0, "tokens_per_completed_ticket_ratio": 1,
        "tokens_per_verified_ticket": None, "tokens_per_verified_ticket_ratio": None,
        "completed_tickets_per_million_tokens": 0.0,
    }


def test_comparison_ratio_is_null_when_either_side_has_no_completion(tmp_path, capsys):
    base = _write(tmp_path, [_record(attempt_id="b1", acceptance_state="failed")],
                  "before.jsonl")
    candidate = _write(tmp_path, [_record(attempt_id="c1")], "after.jsonl")
    assert usage.main(["--input", str(candidate), "--baseline", str(base), "--json"]) == 0
    comparison = json.loads(capsys.readouterr().out)["comparison"]
    assert comparison["baseline"]["tokens_per_completed_ticket"] is None
    assert comparison["delta"]["tokens_per_completed_ticket"] is None
    assert comparison["delta"]["tokens_per_completed_ticket_ratio"] is None


def test_single_cohort_output_has_no_comparison_key(tmp_path, capsys):
    _report(tmp_path, FIXTURE)
    assert "comparison" not in json.loads(capsys.readouterr().out)


def test_human_comparison_line_is_added_only_with_a_baseline(tmp_path, capsys):
    base = _write(tmp_path, [_record(attempt_id="b1", input_tokens=300, output_tokens=0)],
                  "before.jsonl")
    candidate = _write(tmp_path, [_record(attempt_id="c1", input_tokens=150, output_tokens=0)],
                       "after.jsonl")
    assert usage.main(["--input", str(candidate), "--cohort", "after",
                       "--baseline", str(base), "--baseline-cohort", "before"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 6
    assert lines[5].startswith("comparison before -> after:")
    assert "billed tokens -150" in lines[5]
    assert "per-completed-ticket delta -150.0 (0.50x)" in lines[5]
    out = usage.compare(usage.aggregate(usage.load_records(base), "b"),
                        usage.aggregate(usage.load_records(candidate), "c"))
    assert out["delta"]["completed_tickets_per_million_tokens"] == pytest.approx(3333.333, abs=0.01)


def test_first_pass_and_rework_rates_cover_supplied_issues():
    records = [
        _record(issue=1, attempt_id="x1"),
        _record(issue=2, attempt_id="x2", acceptance_state="failed"),
        _record(issue=2, attempt_id="x3"),
        _record(issue=3, attempt_id="x4", acceptance_state="in_progress"),
    ]
    out = usage.aggregate(records, "c")["outcomes"]
    assert out["first_pass_acceptance_rate"] == pytest.approx(1 / 3)
    assert out["rework_rate"] == pytest.approx(1 / 3)
    empty = usage.aggregate([], "c")["outcomes"]
    assert empty["first_pass_acceptance_rate"] is None and empty["rework_rate"] is None


def test_daily_opened_vs_completed_and_undated_unavailable():
    u = usage
    base = dict(model="m", provider="p", sha="s", input_tokens=1, output_tokens=1)
    recs = [u.parse_record({**base, "issue": 1, "attempt_id": "a", "acceptance_state": "failed", "date": "2026-12-01"}),
            u.parse_record({**base, "issue": 1, "attempt_id": "b", "acceptance_state": "completed", "date": "2026-12-02"}),
            u.parse_record({**base, "issue": 2, "attempt_id": "c", "acceptance_state": "completed"})]
    daily = u.aggregate(recs, "x")["daily"]
    assert daily["days"] == [{"date": "2026-12-01", "opened": 1, "completed": 0},
                             {"date": "2026-12-02", "opened": 0, "completed": 1}]
    assert daily["undated_attempts"] == 1
    with __import__("pytest").raises(u.UsageError):
        u.parse_record({**base, "issue": 1, "attempt_id": "d", "acceptance_state": "failed", "date": "yesterday"})


def test_qualification_lag_and_unavailable():
    u = usage
    base = dict(model="m", provider="p", sha="s", input_tokens=1, output_tokens=1,
                acceptance_state="completed")
    recs = [u.parse_record({**base, "issue": 1, "attempt_id": "a", "date": "2026-12-01",
                            "qualified_date": "2026-12-04"}),
            u.parse_record({**base, "issue": 2, "attempt_id": "b", "date": "2026-12-01"})]
    qual = u.aggregate(recs, "x")["qualification"]
    assert qual == {"qualified_issues": 1, "unavailable_issues": 1,
                    "lag_days_mean": 3.0, "lag_days_max": 3}
    assert "qualification lag mean 3.0d" in u._human(u.aggregate(recs, "x"))
    with __import__("pytest").raises(u.UsageError):
        u.parse_record({**base, "issue": 1, "attempt_id": "c", "qualified_date": "soon"})


def test_work_status_splits_accepted_awaiting_blocked_open():
    u = usage
    base = dict(model="m", provider="p", sha="s", input_tokens=1, output_tokens=1)
    recs = [u.parse_record({**base, "issue": 1, "attempt_id": "a", "acceptance_state": "completed",
                            "qualified_date": "2026-12-02"}),
            u.parse_record({**base, "issue": 2, "attempt_id": "b", "acceptance_state": "completed"}),
            u.parse_record({**base, "issue": 3, "attempt_id": "c", "acceptance_state": "blocked"}),
            u.parse_record({**base, "issue": 3, "attempt_id": "d", "acceptance_state": "failed"}),
            u.parse_record({**base, "issue": 4, "attempt_id": "e", "acceptance_state": "in_progress"}),
            u.parse_record({**base, "issue": 2, "attempt_id": "f", "acceptance_state": "blocked"})]
    report = u.aggregate(recs, "x")
    assert report["work_status"] == {"source_integrated": 2, "accepted": 1,
                                     "awaiting_verification": 1, "blocked": 1, "open": 1}
    assert report["outcomes"]["by_state"]["blocked"]["attempts"] == 2
    assert "work status: 2 source-integrated (1 accepted, 1 awaiting verification); 1 blocked; 1 open" in u._human(report)


def test_verified_throughput_counts_only_qualified_completed_attempts():
    records = [
        _record(issue=1, attempt_id="a", qualified_date="2026-12-03", date="2026-12-02"),
        _record(issue=1, attempt_id="b", acceptance_state="failed"),
        _record(issue=2, attempt_id="c"),
        _record(issue=2, attempt_id="d", acceptance_state="failed", qualified_date="2026-12-03"),
        _record(issue=3, attempt_id="e", date="2026-12-03", qualified_date="2026-12-02"),
    ]
    report = usage.aggregate(records, "qualified")
    outcomes = report["outcomes"]
    assert outcomes["completed_tickets"] == 3
    assert outcomes["verified_tickets"] == 1
    assert outcomes["tokens_per_verified_ticket"] == 750
    assert outcomes["verified_tickets_per_million_tokens"] == pytest.approx(1_000_000 / 750)
    assert report["work_status"]["accepted"] == 1
    assert report["work_status"]["awaiting_verification"] == 2
    assert report["by_model"][0]["outcomes"]["verified_tickets"] == 1


def test_comparison_with_no_candidate_completion_does_not_divide_none():
    base = usage.aggregate([_record(qualified_date="2026-12-03")], "before")
    candidate = usage.aggregate([_record(acceptance_state="failed")], "after")
    delta = usage.compare(base, candidate)["delta"]
    assert delta["tokens_per_completed_ticket_ratio"] is None
    assert delta["tokens_per_verified_ticket_ratio"] is None
    assert delta["tokens_per_verified_ticket"] is None


def test_verified_comparison_uses_total_attempt_cost():
    base = usage.aggregate([_record(input_tokens=300, output_tokens=0,
                                    qualified_date="2026-12-03")], "before")
    candidate = usage.aggregate([_record(input_tokens=150, output_tokens=0,
                                         qualified_date="2026-12-04")], "after")
    result = usage.compare(base, candidate)
    assert result["delta"]["tokens_per_verified_ticket"] == -150
    assert result["delta"]["tokens_per_verified_ticket_ratio"] == .5
    assert result["candidate"]["verified_tickets"] == 1


def test_comparability_flags_confounders_and_withholds_target_verdict():
    def agg(model, n):
        recs = [_record(attempt_id=f"{model}{i}", issue=i, model=model,
                        input_tokens=100, output_tokens=0) for i in range(n)]
        return usage.aggregate(recs, model)
    result = usage.compare(agg("m1", 2), agg("m2", 2))["comparability"]
    provider = _record()["provider"]
    assert result["models_only_baseline"] == [f"m1/{provider}"]
    assert result["models_only_candidate"] == [f"m2/{provider}"]
    assert "model mix differs between windows" in result["confounders"]
    assert any("fewer than" in c for c in result["confounders"])
    assert result["target_50pct_met"] is None
