"""Pure streaming-engine qualification and decision record (#8191).

No network, clock or process spawning. Candidates (embedded TorrentPlayer Rust
worker, libtorrent, aria2 fallback) declare evidence flags and bench metrics
(from ``torrent_bench.run``); this module applies hard gates, scores the
qualified ones and emits a reproducible decision record. A candidate with a
missing or false gate is never selected, and ``fallback_only`` engines (aria2)
are never reported as streaming-ready. Simulation evidence is not a live claim.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import json

import torrent_bench

# Hard gates from the ticket: every one must be True to be eligible.
GATES = (
    "pinned_upstream_commit", "spdx_inventory", "sbom", "notices_retained",
    "sandbox_rules_preserved", "cancel_restart_proven", "resource_bounds_proven",
    "platform_fallback_proven", "ipc_decision_recorded",
)
CAPABILITIES = ("streaming", "prioritised_seek", "webseed", "trusted_tracker_only", "resume")
# Lower is better; weight is the share of the score.
METRIC_WEIGHTS = {"first_byte_s": 3, "seek_recovery_p95_s": 3, "rebuffer_s": 2,
                  "duplicate_ratio": 1, "complete_s": 1}
CAPABILITY_WEIGHT = 2


@dataclass(frozen=True)
class Candidate:
    name: str
    gates: dict = field(default_factory=dict)
    capabilities: tuple = ()
    metrics: dict = field(default_factory=dict)
    fallback_only: bool = False


def simulated_metrics(policy: str, scenario: torrent_bench.Scenario | None = None) -> dict:
    """Bench metrics for a piece-selection policy on the seeded virtual swarm."""
    return torrent_bench.run(scenario or torrent_bench.Scenario(), policy)


def assess(c: Candidate) -> dict:
    """Gate verdict for one candidate; missing evidence counts as failed."""
    failed = [g for g in GATES if c.gates.get(g) is not True]
    missing = [m for m in METRIC_WEIGHTS if m not in c.metrics]
    missing_caps = [k for k in CAPABILITIES if k not in c.capabilities]
    eligible = not failed and not c.fallback_only and not missing and "streaming" in c.capabilities
    return {"name": c.name, "eligible": eligible, "failed_gates": failed,
            "missing_metrics": missing, "missing_capabilities": missing_caps,
            "streaming_ready": eligible, "fallback_only": c.fallback_only}


def score(c: Candidate, field_best: dict) -> float:
    """0..100: metric ratio versus the best value in the field plus capability share."""
    total = sum(METRIC_WEIGHTS.values()) + CAPABILITY_WEIGHT
    pts = 0.0
    for m, w in METRIC_WEIGHTS.items():
        best, val = field_best[m], c.metrics[m]
        pts += w * (1.0 if val <= best else best / val if val > 0 else 0.0)
    pts += CAPABILITY_WEIGHT * sum(k in c.capabilities for k in CAPABILITIES) / len(CAPABILITIES)
    return round(100 * pts / total, 2)


def decide(candidates: list[Candidate]) -> dict:
    """Decision record: ranked eligible engines, rejections and the selection."""
    if not candidates or len({c.name for c in candidates}) != len(candidates):
        raise ValueError("candidates must be non-empty with unique names")
    verdicts = {c.name: assess(c) for c in candidates}
    ok = [c for c in candidates if verdicts[c.name]["eligible"]]
    ranked = []
    if ok:
        best = {m: min(c.metrics[m] for c in ok) for m in METRIC_WEIGHTS}
        ranked = sorted(((score(c, best), c.name) for c in ok), key=lambda t: (-t[0], t[1]))
    selected = ranked[0][1] if ranked else None
    return {
        "format": 1,
        "selected": selected,
        "default_switch_allowed": selected is not None,
        "ranking": [{"name": n, "score": s} for s, n in ranked],
        "rejected": {n: v for n, v in verdicts.items() if not v["eligible"]},
        "fallback": [c.name for c in candidates if c.fallback_only],
        "note": "simulation evidence only; no live-swarm or hardware claim",
    }


def render(record: dict) -> str:
    """Stable JSON text of a decision record (sorted keys, newline-terminated)."""
    return json.dumps(record, indent=2, sort_keys=True) + "\n"
