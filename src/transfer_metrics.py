"""Transfer benchmark metrics (#573): pure aggregation, fairness, baseline gate, bottleneck hypothesis, redaction."""
from __future__ import annotations

import math
import re

from transfer_gate import (FAIRNESS_MIN as FAIRNESS_MIN, LATENCY_P95_MS as LATENCY_P95_MS,
                           absolute_gate as absolute_gate, gate_coverage as gate_coverage,
                           trend_line as trend_line)

MIB = 1024 * 1024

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
    # A run that measured no operation latencies must stay unknown, never 0 ms:
    # a zero percentile would let gate_coverage report a measured p95 and pass a
    # real latency bound vacuously (contract in absolute_gate/gate_coverage).
    samples = [x for x in latency if isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)]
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
            "operation_ms": {f"p{p}": percentile(samples, p) for p in (50, 95, 99)} if samples else None,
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
