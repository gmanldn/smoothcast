"""Decoder fallback ladder (Refs #8200, parent #8178). Pure, no I/O.

Order: direct, lossless remux, selective stream conversion, full bounded
transcode. When every rung has failed the result is an explicit UNRESOLVED gap
(candidate for an isolated libVLC evaluation), never a silent refusal counted
as a pass. Rungs that need a capability (e.g. subtitle burn-in) are skipped
with a recorded reason, not tried blindly.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Mapping

LADDER = ("direct", "remux", "selective", "transcode")
UNRESOLVED = "unresolved"
# Fidelity cost per rung; a lower rung must never be chosen over a working higher one.
FIDELITY = {"direct": "lossless", "remux": "lossless",
            "selective": "partial re-encode", "transcode": "full re-encode",
            UNRESOLVED: "none"}
# User-visible explanation shown when a rung is chosen (what changes, if anything).
REASONS = {
    "direct": "Playing the original file unchanged.",
    "remux": "Repackaging into a compatible container; audio and video are not re-encoded.",
    "selective": "Re-encoding only the streams the target cannot decode; the rest are copied.",
    "transcode": "Re-encoding the whole stream; quality may be reduced.",
    UNRESOLVED: "No automatic option can play this; it is recorded as an unresolved gap.",
}


@dataclass(frozen=True)
class FallbackStep:
    rung: str          # one of LADDER or UNRESOLVED
    fidelity: str
    skipped: tuple     # ((rung, reason), ...) rungs passed over
    note: str
    reason: str = ""   # user-visible, per rung


def next_step(failed: Iterable[str], *, unavailable: Mapping[str, str] | None = None,
              limit: int = len(LADDER)) -> FallbackStep:
    """Pick the first rung not yet failed or unavailable.

    *failed*: rungs that already failed to play (unknown names are ignored).
    *unavailable*: rung -> reason it cannot be attempted. *limit* bounds how
    many rungs may ever be tried (hostile values clamp to the ladder size).
    """
    done = {r for r in failed if r in LADDER}
    blocked = {r: str(why)[:120] for r, why in (unavailable or {}).items() if r in LADDER}
    n = limit if isinstance(limit, int) and not isinstance(limit, bool) else len(LADDER)
    n = max(0, min(n, len(LADDER)))
    skipped = []
    for rung in LADDER[:n]:
        if rung in done:
            continue
        if rung in blocked:
            skipped.append((rung, blocked[rung]))
            continue
        return FallbackStep(rung, FIDELITY[rung], tuple(skipped),
                            f"Trying {rung} after {len(done)} failed attempt(s).", REASONS[rung])
    return FallbackStep(UNRESOLVED, FIDELITY[UNRESOLVED], tuple(skipped),
                        "Every permitted rung failed or was unavailable; recorded as an unresolved gap.", REASONS[UNRESOLVED])
