"""Stable, collision-free fleet lane assignment over arbitrary candidate sets (#2565)."""
import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import agent  # noqa: E402


def candidates(seed, count):
    rng = random.Random(seed)
    paths = [f"src/m{n}.py" for n in range(12)]
    return [(1000 - n, n + 1, {}, set(rng.sample(paths, rng.choice([0, 1, 1, 2, 3]))), ())
            for n in range(count)]


def test_no_ticket_is_assigned_to_two_slots():
    for seed in range(60):
        for overlap in (False, True):
            lanes = agent.worker_lanes(candidates(seed, 50), allow_overlap=overlap)
            numbers = [c[1] for lane in lanes for c in lane]
            assert len(numbers) == len(set(numbers)), (seed, overlap)
            assert len(lanes) <= agent.WORKER_SLOTS


def test_strict_primaries_have_disjoint_scopes():
    for seed in range(60):
        lanes = agent.worker_lanes(candidates(seed, 50))
        known = [agent.lease_paths(lane[0][3]) for lane in lanes if agent.lease_paths(lane[0][3])]
        for i, a in enumerate(known):
            for b in known[i + 1:]:
                assert not a & b, seed


def test_assignment_is_deterministic_and_stable_when_lower_ranked_work_arrives():
    for seed in range(60):
        base = candidates(seed, 30)
        more = base + [(1, 900 + n, {}, {f"src/m{n}.py"}, ()) for n in range(12)]
        def known(cs):
            return [lane[0][1] for lane in agent.worker_lanes(cs) if agent.lease_paths(lane[0][3])]
        first = known(base)
        assert first == known(list(base)), seed
        # Known-scope slots keep their primary as lower-ranked tickets appear.
        assert known(more)[:len(first)] == first, seed


def test_tickets_beyond_the_lookahead_window_are_never_assigned():
    big = candidates(1, 300)
    lanes = agent.worker_lanes(big, allow_overlap=True)
    assert all(c[1] <= agent.WORKER_LOOKAHEAD for lane in lanes for c in lane)
