"""Conservative constant-rate finite-media buffer forecast for route planning.

This is a candidate estimate, not proof of playable buffered bytes. The caller
must verify source/session identity, actual availability and variable bitrate.
"""
from __future__ import annotations


def finite_deficit_bytes(size_bytes: int, bitrate_bps: int, *,
                         source_bps: int, target_bps: int, warm: bool) -> int | None:
    """Minimum initial bytes to cover a measured sustained transfer deficit.

    None means evidence is unavailable. Zero means no deficit in this model.
    For a constant-rate stream of length S, consumption rate R and bottleneck
    B, the worst cumulative shortfall is S*(R-B)/R when B<R. Round upwards
    using integer arithmetic; never invent throughput for an unmeasured leg.
    """
    counts = (size_bytes, bitrate_bps, source_bps, target_bps)
    if warm is not True or any(type(n) is not int or not 0 < n < 2**63 for n in counts):
        return None
    shortfall = max(0, bitrate_bps - min(source_bps, target_bps))
    return (size_bytes * shortfall + bitrate_bps - 1) // bitrate_bps
