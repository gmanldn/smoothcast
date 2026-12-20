"""Deterministic virtual-time swarm benchmark and regression gate (#8197).

Pure model, no network or clock: a seeded swarm delivers pieces under peer
throughput, loss and corrupt-block faults; a policy chooses the next piece
(``sequential`` or ``demand`` which jumps to the playhead on seek). Reports
first-byte, seek-recovery, rebuffer and duplicate-byte metrics so a baseline
and a candidate run can be compared against explicit regression thresholds.
This is simulation evidence only, never a hardware or live-swarm claim.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
import random

POLICIES = ("sequential", "demand")


@dataclass(frozen=True)
class Scenario:
    seed: int = 1
    pieces: int = 200
    piece_bytes: int = 262144
    peer_bps: int = 2_000_000
    peers: int = 4
    loss: float = 0.05
    corrupt: float = 0.02
    seeks: tuple = (0.5, 0.9)      # fractions of the file, one seek per entry
    play_bps: int = 600_000        # playback consumption rate
    seek_after: float = 10.0       # virtual seconds between seeks


def _validate(s: Scenario, policy: str) -> None:
    if policy not in POLICIES:
        raise ValueError("unknown policy")
    if (s.pieces <= 0 or s.piece_bytes <= 0 or s.peer_bps <= 0 or s.peers <= 0
            or s.play_bps <= 0 or s.seek_after <= 0
            or not 0 <= s.loss < 1 or not 0 <= s.corrupt < 1
            or any(not 0 <= f < 1 for f in s.seeks)):
        raise ValueError("invalid scenario")


def run(s: Scenario, policy: str) -> dict:
    """Simulate one scenario; identical inputs always give identical output."""
    _validate(s, policy)
    rng = random.Random(f"{s.seed}:{s.pieces}:{policy}")
    step = s.piece_bytes * s.peers / s.peer_bps    # seconds per round of `peers` pieces
    have, t, wasted = set(), 0.0, 0
    head, first_byte = 0, None
    seeks = [int(f * s.pieces) for f in s.seeks]
    seek_times = [(i + 1) * s.seek_after for i in range(len(seeks))]
    play_at, stalls, stall_time, recov = 0, 0, 0.0, []
    pending_seek = None
    play_clock, stalled = 0.0, False
    piece_play = s.piece_bytes / s.play_bps
    while len(have) < s.pieces and t < 1e6:
        t += step
        for _ in range(s.peers):
            want = next((p for p in range(head, s.pieces) if p not in have), None)
            if want is None:
                want = next((p for p in range(s.pieces) if p not in have), None)
            if want is None:
                break
            if rng.random() < s.loss:
                continue
            if rng.random() < s.corrupt:
                wasted += s.piece_bytes
                continue
            have.add(want)
            if first_byte is None and want == 0:
                first_byte = t
            if want == head:
                head = want + 1
        # playback advances while the playhead piece is verified
        while play_clock + piece_play <= t:
            if play_at in have:
                play_clock += piece_play
                play_at += 1
                stalled = False
                if play_at >= s.pieces:
                    break
            else:
                if not stalled:
                    stalls, stalled = stalls + 1, True
                stall_time += t - play_clock
                play_clock = t
                break
        if pending_seek is not None and play_at in have:
            recov.append(t - pending_seek)
            pending_seek = None
        if seek_times and t >= seek_times[0] and pending_seek is None:
            seek_times.pop(0)
            play_at = seeks.pop(0)
            play_clock = t
            pending_seek = t
            if policy == "demand":
                head = play_at
    total = s.pieces * s.piece_bytes
    return {
        "first_byte_s": round(first_byte if first_byte is not None else t, 4),
        "seek_recovery_p95_s": round(_pct(recov, 95), 4),
        "rebuffers": stalls,
        "rebuffer_s": round(stall_time, 4),
        "duplicate_ratio": round(wasted / total, 6),
        "complete_s": round(t, 4),
    }


def _pct(values, pct):
    if not values:
        return 0.0
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(len(ordered) * pct / 100))]


# Lower is better for every metric; value is the allowed ratio over baseline
# plus an absolute slack so a zero baseline does not forbid noise-free equality.
THRESHOLDS = {
    "first_byte_s": (1.10, 0.05),
    "seek_recovery_p95_s": (1.10, 0.05),
    "rebuffers": (1.0, 0),
    "rebuffer_s": (1.10, 0.05),
    "duplicate_ratio": (1.25, 0.001),
    "complete_s": (1.10, 0.5),
}


def gate(baseline: dict, candidate: dict, thresholds: dict | None = None) -> list[str]:
    """Return regression failures of candidate versus baseline; empty means pass."""
    failures = []
    for name, (ratio, slack) in (thresholds or THRESHOLDS).items():
        if name not in baseline or name not in candidate:
            failures.append(f"{name}: missing metric")
        elif candidate[name] > baseline[name] * ratio + slack:
            failures.append(f"{name}: {candidate[name]} exceeds {baseline[name]} x{ratio}+{slack}")
    return failures


def report(s: Scenario, baseline_policy: str = "sequential", candidate_policy: str = "demand") -> dict:
    base, cand = run(s, baseline_policy), run(s, candidate_policy)
    return {"scenario": asdict(s), "baseline": base, "candidate": cand, "failures": gate(base, cand)}


# Named fault profiles; every one is seeded so results are reproducible.
SCENARIOS = {
    "clean": Scenario(loss=0.0, corrupt=0.0),
    "lossy": Scenario(loss=0.25),
    "corrupt_heavy": Scenario(corrupt=0.15),
    "slow_peers": Scenario(peer_bps=500_000, peers=2),
    "single_peer": Scenario(peers=1, peer_bps=1_000_000),
    "peer_stall": Scenario(peers=1, peer_bps=300_000, loss=0.4),  # peer slower than playback
    # one job's share of peer bandwidth while a second concurrent job competes
    "concurrent_jobs": Scenario(peers=2, peer_bps=1_000_000),
    # multi-file torrent: only the playing file's piece range is modelled; the
    # other files' pieces are never requested, so no bytes are wasted on them
    "multi_file": Scenario(pieces=80, seeks=(0.5,)),
    # tail/displaced moov: the player jumps to the end for the index, then back
    "tail_moov": Scenario(seeks=(0.98, 0.01), seek_after=5.0),
    "seek_burst": Scenario(seeks=(0.3, 0.6, 0.8, 0.95), seek_after=3.0),
}


def matrix(scenarios: dict | None = None) -> dict:
    """Run baseline vs candidate on every profile; ``failures`` maps name to regressions."""
    out = {name: report(s) for name, s in (scenarios or SCENARIOS).items()}
    return {"profiles": out,
            "failures": {n: r["failures"] for n, r in out.items() if r["failures"]}}
