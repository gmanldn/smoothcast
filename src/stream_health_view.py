"""Plain-text rows for the stream-health console (#49 slice). Pure, GTK-free.

Renders only what ``StreamHealth.snapshot`` measured; an unmeasured value reads
"not measured", never a guess. The GTK console and the portal both consume rows.
"""
from __future__ import annotations

import math


def _num(value: object) -> bool:
    """True for a real, finite, non-negative measurement (not bool, nan, inf or a string)."""
    try:
        return type(value) in (int, float) and math.isfinite(float(value)) and value >= 0
    except OverflowError:
        return False


def _count(value: object) -> int:
    return value if type(value) is int and value >= 0 else 0


def _stat(stat: dict | None, unit: str, scale: float = 1.0, digits: int = 0) -> str:
    if not isinstance(stat, dict) or not all(_num(stat.get(k)) for k in ("last", "median", "p95", "samples")):
        return "not measured"

    def f(value: float) -> str:
        return f"{value / scale:.{digits}f}"

    return f"{f(stat['last'])} {unit} (median {f(stat['median'])}, p95 {f(stat['p95'])}, n={stat['samples']})"


def rows(snapshot: dict | None, receiver: dict | None = None) -> list[tuple[str, str]]:
    """Format HLS server measurements plus independently observed receiver state."""
    measured = dict(snapshot) if isinstance(snapshot, dict) else {}
    if isinstance(receiver, dict):
        for key in ("decoder", "recoveries"):
            if key in receiver:
                measured[key] = receiver[key]
    if not measured:
        return [("Stream health", "not measured")]
    failed, ok = _count(measured.get("segments_failed")), _count(measured.get("segments_ok"))
    rate = measured.get("failure_rate")
    rate = rate if _num(rate) and rate <= 1 else None
    seg = (f"{ok} ok, {failed} failed" + (f" ({rate * 100:.1f}% failing)" if rate else "")
           if ok or failed else "not measured")
    return [
        ("Throughput", _stat(measured.get("throughput_kbps"), "Mbit/s", 1000.0, 1)),
        ("HLS latency", _stat(measured.get("latency_ms"), "ms")),
        ("Decoder", str(measured.get("decoder") or "unknown")),
        ("Segments", seg),
        ("Recoveries", str(measured.get("recoveries", 0))),
    ]


def recent_events(snapshot: dict | None, limit: int = 10) -> list[str]:
    events = (snapshot if isinstance(snapshot, dict) else {}).get("recent_events")
    if not isinstance(events, list):
        return []
    return [f"{e.get('kind', '?')}: {e.get('detail', '')}".rstrip(": ") for e in events[-limit:] if isinstance(e, dict)]
