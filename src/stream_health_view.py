"""Plain-text rows for the stream-health console (#49 slice). Pure, GTK-free.

Renders only what ``StreamHealth.snapshot`` measured; an unmeasured value reads
"not measured", never a guess. The GTK console and the portal both consume rows.
"""
from __future__ import annotations


def _num(value: object, whole: bool = False) -> int | float | None:
    """A sane non-negative measurement (an int when ``whole``), else None: no nan, inf, bool or str."""
    return value if type(value) in ((int,) if whole else (int, float)) and 0 <= value < 1e9 else None


def _stat(stat: dict | None, unit: str, scale: float = 1.0, digits: int = 0) -> str:
    if not isinstance(stat, dict) or any(_num(stat.get(k)) is None for k in ("last", "median", "p95", "samples")):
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
    failed, ok = (_num(measured.get(k), True) or 0 for k in ("segments_failed", "segments_ok"))
    rate = _num(measured.get("failure_rate"))
    rate = rate if rate is not None and rate <= 1 else None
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
