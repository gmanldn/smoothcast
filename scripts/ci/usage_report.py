#!/usr/bin/env python3
"""Aggregate explicitly supplied redacted JSONL agent-usage records offline.

One attempt per line: ``issue``, ``attempt_id``, ``model``, ``provider``,
``input_tokens``, ``output_tokens``, ``sha``, ``acceptance_state``, plus the
optional ``cached_input_tokens``, ``cache_write_tokens``, ``reasoning_tokens``,
``billed_cost`` with ``currency``, ``tool_calls``, ``retries`` and ``date``
(YYYY-MM-DD attempt day, used for opened-vs-completed per day) and
``qualified_date`` (YYYY-MM-DD exact-SHA qualification day of a completed
attempt; lag = qualified_date minus the issue's first completed date).

``acceptance_state`` may also be ``blocked``; work_status splits issues into
accepted, awaiting_verification (no qualified_date), blocked and open.

``input_tokens`` is the provider-billed input total and must already include
whichever cache categories the provider bills; the cache and reasoning fields
are informational subsets and are never added again. Missing optional values
report as unavailable (``null`` with a nonzero count), never as zero. No
network, credentials, prompt contents or background collection.
Outcome metrics describe supplied records, not independent closure evidence.
Verified metrics require a completed attempt with its own qualified_date;
all supplied attempt costs remain in the denominator.
Multiple attempts may be legitimate collaboration; model-level issue counts
can overlap and must not be summed as global completions.
"""
from __future__ import annotations

import argparse
import json
import datetime
import math
from pathlib import Path
import sys

ACCEPTANCE_STATES = ("completed", "failed", "abandoned", "in_progress", "blocked")
MIN_VERIFIED_SAMPLE = 5
REQUIRED_TEXT_FIELDS = ("attempt_id", "model", "provider", "sha")
REQUIRED_INT_FIELDS = ("input_tokens", "output_tokens")
OPTIONAL_INT_FIELDS = ("cached_input_tokens", "cache_write_tokens",
                       "reasoning_tokens", "tool_calls", "retries")
ALLOWED_FIELDS = frozenset(
    {"issue", "acceptance_state", "billed_cost", "currency", "date", "qualified_date",
     *REQUIRED_TEXT_FIELDS, *REQUIRED_INT_FIELDS, *OPTIONAL_INT_FIELDS}
)


class UsageError(ValueError):
    """Invalid usage records or unreadable input."""


def _reject_constant(name: str) -> float:
    raise UsageError(f"non-finite number {name}")


def _text(record: dict, field: str) -> str:
    value = record[field]
    if not isinstance(value, str) or not value.strip():
        raise UsageError(f"{field} must be non-empty text")
    return value


def _count(record: dict, field: str) -> int:
    value = record[field]
    if type(value) is not int or value < 0:
        raise UsageError(f"{field} must be a non-negative integer")
    return value


def parse_record(raw: object) -> dict:
    if not isinstance(raw, dict):
        raise UsageError("record must be a JSON object")
    unknown = sorted(set(raw) - ALLOWED_FIELDS)
    if unknown:
        raise UsageError("unknown field(s): " + ", ".join(unknown))
    parsed: dict = {}
    issue = raw.get("issue")
    if type(issue) is not int or issue < 1:
        raise UsageError("issue must be a positive integer")
    parsed["issue"] = issue
    for field in REQUIRED_TEXT_FIELDS:
        if field not in raw:
            raise UsageError(f"missing required field: {field}")
        parsed[field] = _text(raw, field)
    state = raw.get("acceptance_state")
    if state not in ACCEPTANCE_STATES:
        raise UsageError("acceptance_state must be one of: "
                         + ", ".join(ACCEPTANCE_STATES))
    parsed["acceptance_state"] = state
    for field in REQUIRED_INT_FIELDS:
        if field not in raw:
            raise UsageError(f"missing required field: {field}")
        parsed[field] = _count(raw, field)
    for field in OPTIONAL_INT_FIELDS:
        if field in raw:
            parsed[field] = _count(raw, field)
    if parsed.get("reasoning_tokens", 0) > parsed["output_tokens"]:
        raise UsageError("reasoning_tokens must be a subset of output_tokens")
    for field in ("cached_input_tokens", "cache_write_tokens"):
        if parsed.get(field, 0) > parsed["input_tokens"]:
            raise UsageError(f"{field} must be a subset of input_tokens")
    for field in ("date", "qualified_date"):
        if field in raw:
            day = raw[field]
            try:
                if type(day) is not str or len(day) != 10:
                    raise ValueError
                datetime.date.fromisoformat(day)
            except ValueError:
                raise UsageError(f"{field} must be YYYY-MM-DD") from None
            parsed[field] = day
    has_cost, has_currency = "billed_cost" in raw, "currency" in raw
    if has_cost != has_currency:
        raise UsageError("billed_cost and currency must appear together")
    if has_cost:
        cost = raw["billed_cost"]
        if type(cost) not in (int, float) or not math.isfinite(cost) or cost < 0:
            raise UsageError("billed_cost must be a finite non-negative number")
        currency = _text(raw, "currency").upper()
        if len(currency) != 3 or not currency.isalpha():
            raise UsageError("currency must be a three-letter code")
        parsed["billed_cost"] = cost
        parsed["currency"] = currency
    return parsed


def load_records(path: Path) -> list[dict]:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise UsageError(f"cannot read {path}: {exc.strerror or exc}") from None
    records: list[dict] = []
    seen: dict[str, int] = {}
    for number, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        try:
            parsed = parse_record(json.loads(line, parse_constant=_reject_constant))
        except (UsageError, ValueError) as exc:
            raise UsageError(f"line {number}: {exc}") from None
        if parsed["attempt_id"] in seen:
            raise UsageError(
                f"line {number}: duplicate attempt_id {parsed['attempt_id']!r} "
                f"(first seen on line {seen[parsed['attempt_id']]})")
        seen[parsed["attempt_id"]] = number
        records.append(parsed)
    return records


def _metric(records: list[dict], field: str) -> tuple[int | None, int]:
    present = [record[field] for record in records if field in record]
    if not present:
        return None, len(records)
    return sum(present), len(records) - len(present)


def _costs(records: list[dict]) -> tuple[dict[str, float], int]:
    totals: dict[str, float] = {}
    for record in records:
        if "billed_cost" in record:
            totals[record["currency"]] = totals.get(record["currency"], 0) + record["billed_cost"]
    return totals, sum(1 for record in records if "billed_cost" not in record)


def _verified_issues(records: list[dict]) -> set[int]:
    """Qualification belongs to the completed attempt, not another attempt."""
    return {r["issue"] for r in records
            if r["acceptance_state"] == "completed" and "qualified_date" in r
            and ("date" not in r or r["qualified_date"] >= r["date"])}


def _outcomes(records: list[dict]) -> dict:
    """Describe supplied attempts; never infer duplicate work or verified closure."""
    states = {state: {"attempts": 0, "billed_tokens": 0}
              for state in ACCEPTANCE_STATES}
    counts: dict[int, int] = {}
    completed: set[int] = set()
    for record in records:
        state = record["acceptance_state"]
        states[state]["attempts"] += 1
        states[state]["billed_tokens"] += record["input_tokens"] + record["output_tokens"]
        issue = record["issue"]
        counts[issue] = counts.get(issue, 0) + 1
        if state == "completed":
            completed.add(issue)
    verified = _verified_issues(records)
    billed = sum(s["billed_tokens"] for s in states.values())
    unsuccessful = states["failed"]["billed_tokens"] + states["abandoned"]["billed_tokens"]
    return {
        "by_state": states,
        "completed_tickets": len(completed),
        "verified_tickets": len(verified),
        "verified_tickets_per_million_tokens": len(verified) * 1_000_000 / billed if billed else None,
        "tokens_per_verified_ticket": billed / len(verified) if verified else None,
        "completed_tickets_per_million_tokens": len(completed) * 1_000_000 / billed if billed else None,
        "failed_abandoned_token_share": unsuccessful / billed if billed else None,
        "multi_attempt_issues": sum(count > 1 for count in counts.values()),
        # Share of supplied issues; attempt order is not recorded, so "first
        # pass" means exactly one attempt and it completed.
        "first_pass_acceptance_rate":
            sum(counts[n] == 1 for n in completed) / len(counts) if counts else None,
        "rework_rate":
            sum(count > 1 for count in counts.values()) / len(counts) if counts else None,
        "single_attempt_completed_issues": sum(counts[n] == 1 for n in completed),
    }


def _daily(records: list[dict]) -> dict:
    """Issues first seen vs issues completed per supplied day; undated records are unavailable."""
    first: dict[int, str] = {}
    done: dict[int, str] = {}
    for record in sorted((r for r in records if "date" in r), key=lambda r: r["date"]):
        first.setdefault(record["issue"], record["date"])
        if record["acceptance_state"] == "completed":
            done.setdefault(record["issue"], record["date"])
    days = sorted(set(first.values()) | set(done.values()))
    return {
        "days": [{"date": day,
                  "opened": sum(v == day for v in first.values()),
                  "completed": sum(v == day for v in done.values())} for day in days],
        "undated_attempts": sum("date" not in r for r in records),
    }


def _qualification(records: list[dict]) -> dict:
    """Days from first dated completion to exact-SHA qualification, per completed issue."""
    done: dict[int, str] = {}
    qualified: dict[int, str] = {}
    for record in records:
        if record["acceptance_state"] != "completed":
            continue
        if "date" in record:
            done[record["issue"]] = min(done.get(record["issue"], record["date"]), record["date"])
        if ("qualified_date" in record
                and ("date" not in record or record["qualified_date"] >= record["date"])):
            qualified[record["issue"]] = min(
                qualified.get(record["issue"], record["qualified_date"]), record["qualified_date"])
    lags = sorted((datetime.date.fromisoformat(qualified[i])
                   - datetime.date.fromisoformat(done[i])).days for i in done if i in qualified)
    return {
        "qualified_issues": len(lags),
        "unavailable_issues": len({r["issue"] for r in records
                                   if r["acceptance_state"] == "completed"}) - len(lags),
        "lag_days_mean": sum(lags) / len(lags) if lags else None,
        "lag_days_max": lags[-1] if lags else None,
    }


def _work_status(records: list[dict]) -> dict:
    """Exclusive per-issue split: accepted (completed and exact-SHA qualified),
    awaiting_verification (completed, no qualified_date), blocked (no completion,
    some attempt blocked), open (the rest). Source-integrated = accepted + awaiting."""
    issues = {r["issue"] for r in records}
    done = {r["issue"] for r in records if r["acceptance_state"] == "completed"}
    accepted = _verified_issues(records)
    blocked = {r["issue"] for r in records
               if r["acceptance_state"] == "blocked"} - done
    return {
        "source_integrated": len(done),
        "accepted": len(accepted),
        "awaiting_verification": len(done - accepted),
        "blocked": len(blocked),
        "open": len(issues - done - blocked),
    }


def _summary(records: list[dict]) -> dict:
    billed = sum(record["input_tokens"] + record["output_tokens"] for record in records)
    completed = sorted({record["issue"] for record in records
                        if record["acceptance_state"] == "completed"})
    unavailable: dict[str, int] = {}
    summary: dict = {
        "attempts": len(records),
        "issues": len({record["issue"] for record in records}),
        "completed_tickets": len(completed),
        "billed_tokens": billed,
        "input_tokens": sum(record["input_tokens"] for record in records),
        "output_tokens": sum(record["output_tokens"] for record in records),
        "tokens_per_completed_ticket": {
            "numerator": billed,
            "denominator": len(completed),
            "value": billed / len(completed) if completed else None,
        },
    }
    for field in ("cached_input_tokens", "cache_write_tokens", "reasoning_tokens",
                  "tool_calls", "retries"):
        value, missing = _metric(records, field)
        summary[field] = value
        unavailable[field] = missing
    costs, missing_cost = _costs(records)
    summary["billed_cost"] = costs or None
    unavailable["billed_cost"] = missing_cost
    summary["unavailable"] = unavailable
    summary["outcomes"] = _outcomes(records)
    summary["daily"] = _daily(records)
    summary["qualification"] = _qualification(records)
    summary["work_status"] = _work_status(records)
    return summary


def aggregate(records: list[dict], cohort: str) -> dict:
    summary = _summary(records)
    # One grouping pass instead of rescanning all records for every ticket/model.
    issue_groups: dict[int, list[dict]] = {}
    model_groups: dict[tuple[str, str], list[dict]] = {}
    for record in records:
        issue_groups.setdefault(record["issue"], []).append(record)
        model_groups.setdefault((record["model"], record["provider"]), []).append(record)
    by_issue: list[dict] = []
    for issue, group in sorted(issue_groups.items()):
        costs, _ = _costs(group)
        by_issue.append({
            "issue": issue,
            "attempts": len(group),
            "states": sorted({record["acceptance_state"] for record in group}),
            "completed": any(record["acceptance_state"] == "completed" for record in group),
            "billed_tokens": sum(r["input_tokens"] + r["output_tokens"] for r in group),
            "billed_cost": costs or None,
        })
    by_model: list[dict] = []
    for (model, provider), group in sorted(model_groups.items()):
        costs, _ = _costs(group)
        by_model.append({
            "model": model,
            "provider": provider,
            "attempts": len(group),
            "billed_tokens": sum(r["input_tokens"] + r["output_tokens"] for r in group),
            "input_tokens": sum(r["input_tokens"] for r in group),
            "output_tokens": sum(r["output_tokens"] for r in group),
            "billed_cost": costs or None,
            "outcomes": _outcomes(group),
        })
    return {"cohort": cohort, **summary, "by_issue": by_issue, "by_model": by_model}


def _cohort_brief(report: dict) -> dict:
    """Bounded per-cohort header so a delta is never read without its sample size."""
    ratio = report["tokens_per_completed_ticket"]
    return {
        "cohort": report["cohort"],
        "attempts": report["attempts"],
        "issues": report["issues"],
        "completed_tickets": report["completed_tickets"],
        "billed_tokens": report["billed_tokens"],
        "tokens_per_completed_ticket": ratio["value"],
        "completed_tickets_per_million_tokens":
            report["outcomes"]["completed_tickets_per_million_tokens"],
        "verified_tickets": report["outcomes"]["verified_tickets"],
        "tokens_per_verified_ticket": report["outcomes"]["tokens_per_verified_ticket"],
        "verified_tickets_per_million_tokens": report["outcomes"]["verified_tickets_per_million_tokens"],
        "unavailable": report["unavailable"],
    }


def _comparability(baseline: dict, candidate: dict) -> dict:
    """Confounders and the 50% verified-token target, from supplied records only."""
    base_models = {(m["model"], m["provider"]) for m in baseline["by_model"]}
    cand_models = {(m["model"], m["provider"]) for m in candidate["by_model"]}
    notes: list[str] = []
    if base_models != cand_models:
        notes.append("model mix differs between windows")
    for side, report in (("baseline", baseline), ("candidate", candidate)):
        if report["outcomes"]["verified_tickets"] < MIN_VERIFIED_SAMPLE:
            notes.append(f"{side} has fewer than {MIN_VERIFIED_SAMPLE} verified tickets")
        if any(report["unavailable"].values()):
            notes.append(f"{side} has missing provider data")
    base = baseline["outcomes"]["tokens_per_verified_ticket"]
    cand = candidate["outcomes"]["tokens_per_verified_ticket"]
    reduction = None if not base or cand is None else 1 - cand / base
    return {
        "models_only_baseline": sorted(f"{m}/{p}" for m, p in base_models - cand_models),
        "models_only_candidate": sorted(f"{m}/{p}" for m, p in cand_models - base_models),
        "verified_token_reduction": reduction,
        "target_50pct_met": None if reduction is None or notes else reduction >= 0.5,
        "confounders": notes,
    }


def compare(baseline: dict, candidate: dict) -> dict:
    """Deterministic before/after deltas for two aggregate reports (#1818).

    ``candidate`` is the later window. Each side keeps its own sample size and
    missing-provider counts, and any unavailable ratio stays ``null``, so a
    difference is never mistaken for a measured change. Reports supplied
    records only; it infers no closure or duplicate-work verdict.
    """
    base_ratio = baseline["tokens_per_completed_ticket"]["value"]
    cand_ratio = candidate["tokens_per_completed_ticket"]["value"]
    ratio_delta = None if base_ratio is None or cand_ratio is None else cand_ratio - base_ratio
    base_rate = baseline["outcomes"]["completed_tickets_per_million_tokens"]
    cand_rate = candidate["outcomes"]["completed_tickets_per_million_tokens"]
    base_verified = baseline["outcomes"]["tokens_per_verified_ticket"]
    cand_verified = candidate["outcomes"]["tokens_per_verified_ticket"]
    return {
        "baseline": _cohort_brief(baseline),
        "candidate": _cohort_brief(candidate),
        "comparability": _comparability(baseline, candidate),
        "delta": {
            "attempts": candidate["attempts"] - baseline["attempts"],
            "issues": candidate["issues"] - baseline["issues"],
            "completed_tickets": candidate["completed_tickets"] - baseline["completed_tickets"],
            "billed_tokens": candidate["billed_tokens"] - baseline["billed_tokens"],
            "tokens_per_completed_ticket": ratio_delta,
            "tokens_per_completed_ticket_ratio": (cand_ratio / base_ratio)
            if base_ratio and cand_ratio is not None else None,
            "tokens_per_verified_ticket": None if base_verified is None or cand_verified is None
            else cand_verified - base_verified,
            "tokens_per_verified_ticket_ratio": (cand_verified / base_verified)
            if base_verified and cand_verified is not None else None,
            "completed_tickets_per_million_tokens":
                None if base_rate is None or cand_rate is None else cand_rate - base_rate,
        },
    }


def _human(report: dict) -> str:
    ratio = report["tokens_per_completed_ticket"]
    per_ticket = "unavailable (0 completed tickets)" if ratio["value"] is None else f"{ratio['value']}"
    costs = ("unavailable" if report["billed_cost"] is None else
             ", ".join(f"{currency} {report['billed_cost'][currency]}"
                       for currency in sorted(report["billed_cost"])))
    missing = ", ".join(f"{field}={count}" for field, count in report["unavailable"].items())
    outcomes = report["outcomes"]
    rate = outcomes["completed_tickets_per_million_tokens"]
    share = outcomes["failed_abandoned_token_share"]
    throughput = "unavailable" if rate is None else f"{rate:.2f}"
    unsuccessful = "unavailable" if share is None else f"{share:.1%}"
    first_pass = outcomes["first_pass_acceptance_rate"]
    rework = outcomes["rework_rate"]
    lines = [
        f"cohort {report['cohort']}: {report['attempts']} attempts, {report['issues']} issues, "
        f"{report['completed_tickets']} completed tickets (failed/abandoned attempts included)",
        f"billed tokens {report['billed_tokens']} "
        f"(input {report['input_tokens']}, output {report['output_tokens']}); "
        f"per completed ticket {per_ticket}; completions/million tokens {throughput}; "
        f"failed/abandoned token share {unsuccessful}; multi-attempt issues "
        f"{outcomes['multi_attempt_issues']}",
        f"first-pass acceptance {'unavailable' if first_pass is None else f'{first_pass:.1%}'}; "
        f"rework {'unavailable' if rework is None else f'{rework:.1%}'}",
        f"cost {costs}; unavailable {missing}",
    ]
    daily = report["daily"]
    if daily["days"]:
        lines.append("per day opened/completed: " + ", ".join(
            f"{d['date']} {d['opened']}/{d['completed']}" for d in daily["days"])
            + f"; undated attempts {daily['undated_attempts']}")

    qual = report["qualification"]
    lag = ("unavailable" if qual["lag_days_mean"] is None
           else f"mean {qual['lag_days_mean']:.1f}d, max {qual['lag_days_max']}d")
    if qual["qualified_issues"]:
        lines.append(f"qualification lag {lag} ({qual['qualified_issues']} qualified, "
                     f"{qual['unavailable_issues']} unavailable)")

    work = report["work_status"]
    lines.append(f"work status: {work['source_integrated']} source-integrated "
                 f"({work['accepted']} accepted, {work['awaiting_verification']} "
                 f"awaiting verification); {work['blocked']} blocked; {work['open']} open; "
                 f"tokens/verified ticket: {outcomes['tokens_per_verified_ticket']}; "
                 f"verified/million tokens: {outcomes['verified_tickets_per_million_tokens']}")

    comparison = report.get("comparison")
    if comparison is not None:
        delta = comparison["delta"]
        per_ticket_delta = ("unavailable" if delta["tokens_per_completed_ticket"] is None
                            else f"{delta['tokens_per_completed_ticket']:+.1f}")
        ratio = delta["tokens_per_completed_ticket_ratio"]
        ratio_text = "unavailable" if ratio is None else f"{ratio:.2f}x"
        lines.append(
            f"comparison {comparison['baseline']['cohort']} -> "
            f"{comparison['candidate']['cohort']}: billed tokens {delta['billed_tokens']:+d}, "
            f"completed {delta['completed_tickets']:+d}, per-completed-ticket delta "
            f"{per_ticket_delta} ({ratio_text}); sample "
            f"{comparison['baseline']['attempts']} vs "
            f"{comparison['candidate']['attempts']} attempts")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True,
                        help="redacted JSONL usage records (one attempt per line)")
    parser.add_argument("--cohort", default="default",
                        help="workflow cohort label for A/B comparison")
    parser.add_argument("--baseline", type=Path, default=None,
                        help="second redacted JSONL usage file to compare --input against")
    parser.add_argument("--baseline-cohort", default="baseline",
                        help="cohort label for the --baseline file (before window)")
    parser.add_argument("--json", action="store_true", help="deterministic JSON output")
    args = parser.parse_args(argv)
    try:
        report = aggregate(load_records(args.input), args.cohort)
        if args.baseline is not None:
            report["comparison"] = compare(
                aggregate(load_records(args.baseline), args.baseline_cohort), report)
    except UsageError as exc:
        print(f"usage-report: {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(report, indent=2, sort_keys=True))
    else:
        print(_human(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
