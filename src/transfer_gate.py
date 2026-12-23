"""Measured transfer benchmark gates and redaction-safe trend projection."""
from __future__ import annotations

# Absolute gates (#573). The invariant list below stays hardware-independent so
# the default smoke never flakes; these bounds are deliberately generous, catch a
# catastrophic regression on any runner, and are applied only when the caller asks
# for them. Fairness is dimensionless, so its bound is runner-independent; latency
# is bounded per payload size because a larger payload legitimately takes longer.
FAIRNESS_MIN = 0.8
LATENCY_P95_MS = {"64k": 750.0, "2m": 3000.0, "64m": 20000.0, "1g": 120000.0}


def absolute_gate(summary: dict, size_label: str | None) -> list[str]:
    """Absolute latency and fairness gate (#573); only measured values are judged.

    A metric the run cannot measure is never treated as passing: callers report
    it through :func:`gate_coverage` instead, so a green gate is never vacuous.
    """
    bad = []
    fairness = summary.get("fairness")
    if fairness is not None and fairness < FAIRNESS_MIN:
        bad.append(f"fairness {fairness} < gate {FAIRNESS_MIN}")
    limit = LATENCY_P95_MS.get(size_label or "")
    p95 = (summary.get("operation_ms") or {}).get("p95")
    if limit is not None and p95 is not None and p95 > limit:
        bad.append(f"p95 operation latency {p95} ms > gate {limit} ms")
    return bad


def gate_coverage(summary: dict, size_label: str | None) -> list[str]:
    """Gate inputs this run could not measure, so a passing gate is never vacuous."""
    missing = []
    if summary.get("fairness") is None:
        missing.append("fairness")
    if (LATENCY_P95_MS.get(size_label or "") is not None
            and (summary.get("operation_ms") or {}).get("p95") is None):
        missing.append("p95 operation latency")
    return missing


def trend_line(scenario: str, size_label: str | None, summary: dict) -> dict:
    """Compact, redaction-safe per-run trend record for CI logs and history (#573)."""
    latency = summary.get("operation_ms") or {}
    return {"scenario": scenario, "size": size_label,
            "p50_ms": latency.get("p50"), "p95_ms": latency.get("p95"),
            "p99_ms": latency.get("p99"), "fairness": summary.get("fairness"),
            "mib_s": summary.get("mib_s"), "corrupt_bytes": summary.get("corrupt_bytes")}
