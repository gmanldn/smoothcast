"""Display-only readiness forecast for a transfer row (#5158).

Separates time until playback can begin from time until the whole file is durable.
It never replaces verified-ready state, never probes, and answers a range or
``unknown`` instead of false precision. Callers pass measured numbers only.
"""
from __future__ import annotations

MARGIN = 0.3            # rate uncertainty either side of the recent effective throughput
MAX_SAMPLE_AGE_S = 30   # older throughput evidence is not a basis for an estimate
LEGS = ("source", "link", "storage", "preparation")


def _count(value) -> bool:
    return type(value) is int and 0 <= value < 2**63


def _range(need: int, rate: int) -> tuple[int, int]:
    if need <= 0:
        return (0, 0)
    lo = need / (rate * (1 + MARGIN))
    hi = need / (rate * (1 - MARGIN))
    return (int(lo), int(hi) + 1)


def _bottleneck(leg_bps) -> str | None:
    measured = {k: v for k, v in (leg_bps or {}).items()
                if k in LEGS and type(v) is int and v > 0}
    return min(measured, key=measured.get) if measured else None


def forecast(*, total_bytes, verified_bytes, startup_bytes, rate_bps, sample_age_s,
             stalled: bool = False, leg_bps: dict | None = None) -> dict:
    unknown = {"state": "unknown", "start_s": None, "complete_s": None, "bottleneck": None}
    if not _count(verified_bytes) or (total_bytes is not None and (
            not _count(total_bytes) or verified_bytes > total_bytes)):
        return unknown
    if startup_bytes is not None and (not _count(startup_bytes) or (
            total_bytes is not None and startup_bytes > total_bytes)):
        return unknown
    done = total_bytes is not None and verified_bytes >= total_bytes
    started = startup_bytes is not None and verified_bytes >= startup_bytes
    rate_ok = (not stalled and type(rate_bps) is int and rate_bps > 0
               and isinstance(sample_age_s, (int, float)) and not isinstance(sample_age_s, bool)
               and 0 <= sample_age_s <= MAX_SAMPLE_AGE_S)
    if not rate_ok and not done:
        return unknown
    start = (0, 0) if started else (
        _range(startup_bytes - verified_bytes, rate_bps) if startup_bytes is not None else None)
    complete = None if total_bytes is None else (
        (0, 0) if done else _range(total_bytes - verified_bytes, rate_bps))
    return {"state": "ready" if started or done else "estimate", "start_s": start,
            "complete_s": complete, "bottleneck": _bottleneck(leg_bps) if rate_ok else None}
