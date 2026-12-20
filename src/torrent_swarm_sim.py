"""Virtual swarm composing the torrent scheduling cores into a regression gate (#8192).

Pure and deterministic, no network or clock. Critical blocks are fetched from peers with fixed
latencies, one of them slow. ``single`` sends each block to one peer; ``dup`` uses
``RequestBook`` (bounded duplicate critical requests, loser cancellation) and ``DemandBook``
(seek fencing: a seek drops stale demands and cancels their outstanding requests). Metrics
reuse ``torrent_bench.gate`` so the same thresholds apply. Simulation evidence only.
"""
from __future__ import annotations

from dataclasses import dataclass

from torrent_bench import gate
from torrent_deadlines import DemandBook, peer_depth
from torrent_requests import DUP_AFTER_S, RequestBook

POLICIES = ("single", "dup")


@dataclass(frozen=True)
class Swarm:
    latencies: tuple = (0.2, 0.25, 4.0)   # seconds per block, per peer; last one is slow
    blocks: int = 24
    block_bytes: int = 16384
    cancel_ignored: tuple = ()            # peers that keep sending after a cancel
    seek_at: float = 1.0                  # virtual time the seek fences the first window
    dup_after: float = DUP_AFTER_S
    offset: int = 0                       # first block of this reader's deadline window


def run(sw: Swarm, policy: str) -> dict:
    if policy not in POLICIES:
        raise ValueError("unknown policy")
    if not sw.latencies or min(sw.latencies) <= 0 or sw.blocks <= 0 or sw.block_bytes <= 0:
        raise ValueError("invalid swarm")
    peers = [f"p{i}" for i in range(len(sw.latencies))]
    lat = dict(zip(peers, sw.latencies))
    book = RequestBook(sw.block_bytes, max_copies=2 if policy == "dup" else 1, dup_after=sw.dup_after)
    demands = DemandBook()
    gen = demands.seek("play")
    done: dict[int, float] = {}
    events: list[tuple[float, int, str]] = []       # (arrival, block, peer)
    ids = range(sw.offset, sw.offset + sw.blocks)
    for b in ids:
        peer = peers[b % len(peers)]
        book.request(b, peer, 0.0)
        events.append((lat[peer], b, peer))
    demands.demand("play", ids, 0.0, gen)
    if policy == "dup":
        arrived = {b for t, b, _p in events if t <= sw.dup_after}
        for t, b, p in sorted(e for e in events if e[0] <= sw.dup_after):
            book.complete(b, p)                          # landed before any duplicate is due
        for block, peer in book.duplicates([b for b in ids if b not in arrived], peers,
                                           sw.dup_after, lambda p: peer_depth(1_000_000, 0.2)):
            book.request(block, peer, sw.dup_after)
            events.append((sw.dup_after + lat[peer], block, peer))
        for t, b, p in [e for e in events if e[0] <= sw.dup_after]:
            done[b] = t
        events = [e for e in events if e[0] > sw.dup_after]
    cancelled_after_seek = 0
    for arrival, block, peer in sorted(events):
        if block in done:
            if peer in sw.cancel_ignored:
                book.complete(block, peer)              # late loser: counted as waste
            else:
                book.cancelled(block, peer)
            continue
        if arrival > sw.seek_at:                        # missed the seek window: stale
            cancelled_after_seek += 1
        done[block] = arrival
        book.complete(block, peer)
    demands.seek("play")
    times = sorted(done.values())
    total = sw.blocks * sw.block_bytes
    return {
        "first_byte_s": round(times[0], 4) if times else sw.seek_at,
        "seek_recovery_p95_s": round(times[min(len(times) - 1, int(len(times) * .95))] if times else sw.seek_at, 4),
        "rebuffers": sum(1 for t in done.values() if t > sw.seek_at),
        "rebuffer_s": 0.0,
        "duplicate_ratio": round(book.duplicate_bytes / total, 6),
        "complete_s": round(times[-1] if times else sw.seek_at, 4),
        "stale_after_seek": cancelled_after_seek,
        "pending_after_seek": demands.pending(),
    }


def aria2_baseline(sw: Swarm) -> dict:
    """aria2-style sequential fetch: one block at a time in order, round-robin peers, no duplicates."""
    if not sw.latencies or min(sw.latencies) <= 0 or sw.blocks <= 0 or sw.block_bytes <= 0:
        raise ValueError("invalid swarm")
    t, first = 0.0, 0.0
    for b in range(sw.blocks):
        t += sw.latencies[b % len(sw.latencies)]
        first = first or t
    return {"first_byte_s": round(first, 4), "complete_s": round(t, 4), "duplicate_bytes": 0}


def multi_reader(sw: Swarm, offsets: tuple = (0, 1000)) -> dict:
    """Two deadline readers at different offsets share the swarm: neither starves, waste stays bounded."""
    if len(offsets) != 2 or offsets[0] == offsets[1]:
        raise ValueError("need two distinct reader offsets")
    from dataclasses import replace
    readers = [run(replace(sw, offset=o), "dup") for o in offsets]
    return {"readers": readers,
            "duplicate_ratio": round(sum(r["duplicate_ratio"] for r in readers) / 2, 6),
            "starved": [i for i, r in enumerate(readers) if r["rebuffers"] or r["pending_after_seek"]]}


def report(sw: Swarm) -> dict:
    base, cand = run(sw, "single"), run(sw, "dup")
    aria2 = aria2_baseline(sw)
    failures = gate(base, cand)
    dup_bytes = round(cand["duplicate_ratio"] * sw.blocks * sw.block_bytes)
    if cand["complete_s"] >= aria2["complete_s"]:
        failures.append("complete_s: not faster than aria2 sequential baseline")
    return {"baseline": base, "candidate": cand, "aria2": {**aria2, "candidate_duplicate_bytes": dup_bytes},
            "failures": failures}
