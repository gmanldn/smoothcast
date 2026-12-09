"""Transfer benchmark metrics (#573): pure aggregation, fairness, baseline gate, bottleneck hypothesis, redaction."""
from __future__ import annotations

import math
import re

MIB = 1024 * 1024

# Absolute gates (#573). The invariant list below stays hardware-independent so
# the default smoke never flakes; these bounds are deliberately generous, catch a
# catastrophic regression on any runner, and are applied only when the caller asks
# for them. Fairness is dimensionless, so its bound is runner-independent; latency
# is bounded per payload size because a larger payload legitimately takes longer.
FAIRNESS_MIN = 0.8
LATENCY_P95_MS = {"64k": 750.0, "2m": 3000.0, "64m": 20000.0, "1g": 120000.0}


def percentile(values: list[float], p: float) -> float:
    """Nearest-rank percentile; empty -> 0."""
    v = sorted(x for x in values if isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x))
    if not v:
        return 0.0
    k = max(1, math.ceil(p / 100 * len(v)))
    return float(v[min(k, len(v)) - 1])


def jain(xs: list[float]) -> float | None:
    """Jain's fairness index; missing samples are unknown, zero delivery is 0."""
    xs = [x for x in xs if x >= 0]
    if not xs:
        return None
    s = sum(xs)
    return 0.0 if s == 0 else (s * s) / (len(xs) * sum(x * x for x in xs))


def summarise(run: dict) -> dict:
    """Summarise measured transfer data; unknown or inapplicable values stay None."""
    el = max(float(run.get("elapsed_s") or 0), 1e-9)
    b = float(run.get("bytes") or 0)
    link = run.get("link_bps")
    latency = list(run.get("operation_ms", run.get("chunk_ms", [])) or [])
    fds_before, fds_after = run.get("fds_before"), run.get("fds_after")
    leaked_fds = (int(fds_after) - int(fds_before)
                  if isinstance(fds_before, int) and isinstance(fds_after, int) else None)
    stalls = run.get("stalls")
    client_bytes = run.get("per_client_bytes")
    fairness = jain(list(client_bytes)) if isinstance(client_bytes, (list, tuple)) else None
    corrupt = run.get("corrupt_bytes")
    retransmitted = run.get("retransmitted")
    return {"mib_s": round(b / MIB / el, 3), "link_fraction": round(b / el * 8 / link, 3) if link else None,
            "ttfb_s": run.get("ttfb_s"), "playable_s": run.get("playable_s"),
            "operation_ms": {f"p{p}": percentile(latency, p) for p in (50, 95, 99)},
            "fairness": round(fairness, 3) if fairness is not None else None,
            "corrupt_bytes": int(corrupt) if isinstance(corrupt, (int, float)) else None,
            "retransmitted": int(retransmitted) if isinstance(retransmitted, (int, float)) else None,
            "cpu_pct": run.get("cpu_pct"), "rss_mb": run.get("rss_mb"), "fsyncs": run.get("fsyncs"),
            "leaked_fds": leaked_fds, "stalls": int(stalls) if isinstance(stalls, int) else None}


def invariants(s: dict) -> list[str]:
    """Hard faults only: independent of hardware speed, so CI is never flaky."""
    bad = []
    if s["corrupt_bytes"] is None:
        bad.append("integrity not measured")
    elif s["corrupt_bytes"]:
        bad.append(f"corrupt bytes: {s['corrupt_bytes']}")
    if s["leaked_fds"] is not None and s["leaked_fds"] > 0:
        bad.append(f"leaked file descriptors: {s['leaked_fds']}")
    if s["stalls"] is not None and s["stalls"] > 0:
        bad.append(f"active playback stalled {s['stalls']} time(s)")
    if s["fairness"] is not None and s["fairness"] < 0.5:
        bad.append(f"unfair shares (Jain {s['fairness']})")
    return bad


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


def compare(base: dict, now: dict, tolerance: float = 0.25) -> list[str]:
    """Regression vs a runner-labelled baseline: throughput may not drop, latency may not grow, by more than tolerance."""
    out = []
    if base.get("mib_s") and now["mib_s"] < base["mib_s"] * (1 - tolerance):
        out.append(f"throughput {now['mib_s']} MiB/s < baseline {base['mib_s']} by more than {int(tolerance * 100)}%")
    b99 = (base.get("operation_ms", base.get("chunk_ms")) or {}).get("p99")
    current_latency = now.get("operation_ms", now.get("chunk_ms", {})) or {}
    if b99 and current_latency.get("p99", 0) > b99 * (1 + tolerance):
        out.append(f"p99 operation latency {current_latency['p99']} ms > baseline {b99}")
    return out


def bottleneck(run: dict) -> str:
    """One-line hypothesis separating disk, network, CPU and receiver."""
    s = summarise(run)
    if (run.get("cpu_pct") or 0) >= 90:
        return "CPU: the machine is saturated; transcoding or hashing is the limit."
    if s["link_fraction"] is not None and s["link_fraction"] >= 0.8:
        return "Network: the link is nearly full."
    if run.get("fsync_ms_p95", 0) and run["fsync_ms_p95"] > 50:
        return "Disk: writes are waiting on the drive."
    if s["stalls"]:
        return "Receiver: it ran out of data faster than the source could supply."
    return "No single bottleneck stands out."


def redact(report: dict) -> dict:
    """Strip client filenames and IPs from diagnostics."""
    def clean(v):
        if isinstance(v, str):
            v = re.sub(r"\b\d{1,3}(?:\.\d{1,3}){3}\b", "<ip>", v)
            v = re.sub(r"\b[0-9a-fA-F:]{2,}:[0-9a-fA-F:]{2,}\b", "<ip>", v)
            ext = r"\.(?:mp4|mkv|mp3|flac|webm|mov|avi|m4a|ts)"
            v = re.sub(r"([\"'])[^\"']*" + ext + r"\1", "<file>", v, flags=re.I)     # quoted names may hold spaces
            return re.sub(r"[\w.\-()]+" + ext + r"\b", "<file>", v, flags=re.I)
        if isinstance(v, dict):
            return {k: clean(x) for k, x in v.items()}
        if isinstance(v, list):
            return [clean(x) for x in v]
        return v
    return clean(report)
