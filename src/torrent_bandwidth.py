"""Playback-first bandwidth arbitration for queue downloads (#8193).

Pure policy: given the observed throughput, verified playable seconds and a job list, decide a
rate limit (bytes/s, 0 = unthrottled) and a reason for each job. Active playback is protected
with a safety margin; background jobs are throttled only while the buffer is short and are
restored once it recovers (hysteresis, so limits do not churn). The next queue item may be
prefetched within a bounded byte budget, but only with explicit consent. No GTK, process,
network or disk dependency.
"""
from __future__ import annotations

from dataclasses import dataclass

LOW_BUFFER_S = 20.0       # below this, background jobs are throttled
HIGH_BUFFER_S = 45.0      # at or above this, background throttling is lifted
SAFETY_MARGIN = 1.25      # reserve this multiple of the playback bitrate
WARM_FLOOR_BPS = 16 * 1024  # keep throttled connections alive
PREFETCH_SHARE = 0.25     # share of spare bandwidth the next item may use


@dataclass(frozen=True)
class Job:
    job_id: str
    role: str  # "playing" | "next" | "background"
    paused: bool = False
    prefetched_bytes: int = 0


@dataclass(frozen=True)
class Decision:
    job_id: str
    limit_bps: int
    priority: int
    reason: str


def next_throttled(buffer_s: float, was_throttled: bool) -> bool:
    """Hysteresis: enter below LOW, leave only at or above HIGH."""
    if buffer_s < LOW_BUFFER_S:
        return True
    if buffer_s >= HIGH_BUFFER_S:
        return False
    return was_throttled


def arbitrate(jobs: list[Job], *, throughput_bps: int, buffer_s: float,
              playback_bps: int, was_throttled: bool = False,
              prefetch_consent: bool = False, prefetch_budget_bytes: int = 0) -> list[Decision]:
    """One decision per job, ordered playing, next, background."""
    throttled = next_throttled(buffer_s, was_throttled)
    throughput = max(0, int(throughput_bps))
    reserve = int(max(0, playback_bps) * SAFETY_MARGIN)
    spare = max(0, throughput - reserve)
    order = {"playing": 0, "next": 1, "background": 2}
    out: list[Decision] = []
    for job in sorted(jobs, key=lambda j: order.get(j.role, 2)):
        pri = order.get(job.role, 2)
        if job.paused:
            out.append(Decision(job.job_id, 0, pri, "paused"))
        elif job.role == "playing":
            out.append(Decision(job.job_id, 0, pri, "playback"))
        elif job.role == "next":
            if not prefetch_consent:
                out.append(Decision(job.job_id, WARM_FLOOR_BPS, pri, "prefetch-no-consent"))
            elif job.prefetched_bytes >= prefetch_budget_bytes:
                out.append(Decision(job.job_id, WARM_FLOOR_BPS, pri, "prefetch-budget-spent"))
            elif throttled:
                out.append(Decision(job.job_id, WARM_FLOOR_BPS, pri, "buffer-low"))
            else:
                out.append(Decision(job.job_id, max(WARM_FLOOR_BPS, int(spare * PREFETCH_SHARE)),
                                    pri, "prefetch"))
        elif throttled:
            out.append(Decision(job.job_id, WARM_FLOOR_BPS, pri, "buffer-low"))
        else:
            out.append(Decision(job.job_id, 0, pri, "buffer-healthy"))
    return out


def telemetry(decisions: list[Decision], *, throughput_bps: int, buffer_s: float) -> dict:
    """JSON-safe mesh-visible snapshot: observed rate, buffered seconds, priority and reason."""
    return {
        "throughput_bps": max(0, int(throughput_bps)),
        "buffer_s": round(max(0.0, float(buffer_s)), 1),
        "jobs": [{"job_id": d.job_id, "limit_bps": d.limit_bps, "priority": d.priority,
                  "reason": d.reason} for d in decisions],
    }


DEFAULT_DOWNLOAD_LIMIT = "8M"


def download_limit_arg(playback=None, *, job_id: str = "bg", default: str = DEFAULT_DOWNLOAD_LIMIT) -> str:
    """aria2 ``--max-overall-download-limit`` value for a background queue download.

    ``playback`` is None unless a playback job is active, or a mapping with ``throughput_bps``,
    ``buffer_s``, ``playback_bps`` and optionally ``was_throttled``. Without it, or when the
    arbiter leaves the job unthrottled, ``default`` is returned unchanged.
    """
    if not playback:
        return default
    try:
        decision = arbitrate([Job(job_id, "background")], throughput_bps=playback["throughput_bps"],
                             buffer_s=playback["buffer_s"], playback_bps=playback["playback_bps"],
                             was_throttled=bool(playback.get("was_throttled")))[0]
    except (KeyError, TypeError, ValueError):
        return default
    return str(decision.limit_bps) if decision.limit_bps else default
