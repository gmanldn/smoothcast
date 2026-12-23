"""Rank identify candidates against what the stream itself reports (#7969)."""
from __future__ import annotations


def rank_by_runtime(found: list[dict], observed) -> list[dict]:
    """Stable re-rank: candidates whose catalogue length is nearest the stream's own come first.

    Without a usable observed length, or for candidates with no length, order is unchanged.
    """
    if type(observed) not in (int, float) or not 0 < observed < 7 * 86400:
        return found

    def gap(row):
        runtime = row.get("runtime")
        return abs(runtime - observed) if type(runtime) in (int, float) and runtime > 0 else float("inf")
    return sorted(found, key=gap)
