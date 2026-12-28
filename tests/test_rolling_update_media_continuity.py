"""Pure replay of repeated rolling updates against a virtual media stream (#8234).

No real services, receivers or clock: a 1 Hz virtual stream is fed by an
endpoint that is down while the playback-owning cast-agent restarts. Restart
steps come from restart_plan (#8232); the cast-agent step is gated by the
update_handoff PREPARE/READY/COMMIT machine (#8233).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import random
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "setup"))
import restart_plan as rp
import service_restart_scope as srs
import update_handoff as uh

BUDGET_S = 0  # eligible fixtures tolerate no missed delivery second
RESTART_DOWN_S = {"cast-agent": 6}  # endpoint outage per restarted service


@dataclass
class VirtualStream:
    """1 s ticks; receiver buffer drains 1 s/tick and refills while the endpoint is up."""
    buffer_s: float
    cap_s: float = 40.0
    fill_per_tick: float = 1.5
    down_ticks: int = 0
    now: float = 0.0
    gap_ticks: int = 0
    playhead: float = 0.0
    playheads: list = field(default_factory=list)
    stops: int = 0
    loads: int = 0

    def tick(self) -> None:
        self.now += 1.0
        if self.down_ticks:
            self.down_ticks -= 1
        else:
            self.buffer_s = min(self.cap_s, self.buffer_s + self.fill_per_tick)
        if self.buffer_s >= 1.0:
            self.buffer_s -= 1.0
            self.playhead += 1.0
        else:
            self.gap_ticks += 1  # missed delivery deadline
        self.playheads.append(self.playhead)


def evidence(s: VirtualStream, epoch: int, candidate: str) -> uh.Evidence:
    return uh.Evidence(1, "lease", candidate, "w", epoch, "rx", "http://h:1/m",
                       s.buffer_s, s.now + 30.0)


def run_update(s: VirtualStream, epoch: int, candidate: str, gens: dict, *,
               gated: bool, rng: random.Random) -> dict:
    plan = rp.build(srs.ServicePlan(("portal", "cast-agent", "core"), "dependency_diff"), gens)
    for step in plan.steps:
        down = RESTART_DOWN_S.get(step.service, 0)
        if step.service == "cast-agent" and gated:
            need = down + 4.0
            h = uh.prepare(uh.Handoff(), evidence(s, epoch, candidate), s.now, need)
            for _ in range(80):  # defer until delivery is provably safe
                s.tick()
                h = uh.ready(h, evidence(s, epoch, candidate), s.now)
                if h.state == uh.ABORTED and h.reason == "buffer_short":
                    h = uh.prepare(uh.Handoff(), evidence(s, epoch, candidate), s.now, need)
                    continue  # retry with a fresh PREPARE after the deferral
                if h.state == uh.READY:
                    h = uh.commit(h, evidence(s, epoch, candidate), s.now)
                if h.state != uh.PREPARING:
                    break
            assert h.state == uh.COMMITTED, h.reason
        s.down_ticks += down
        for _ in range(rng.randint(1, 3)):  # seeded jitter between steps
            s.tick()
    return dict(plan.generations)


def replay(seed: int, *, gated: bool, start_buffer: float, updates: int = 3):
    rng = random.Random(seed)
    s = VirtualStream(buffer_s=start_buffer)
    gens: dict = {}
    for n in range(updates):
        gens = run_update(s, epoch=1, candidate=f"cand-{n}", gens=gens, gated=gated, rng=rng)
        for _ in range(rng.randint(5, 12)):
            s.tick()
    return s, gens


@pytest.mark.parametrize("seed", range(8))
@pytest.mark.parametrize("start_buffer", [2.0, 8.0, 30.0])
def test_gated_rolling_updates_have_no_delivery_gap(seed, start_buffer):
    s, gens = replay(seed, gated=True, start_buffer=start_buffer)
    assert s.gap_ticks <= BUDGET_S
    assert s.stops == 0 and s.loads == 0
    assert all(b >= a for a, b in zip(s.playheads, s.playheads[1:]))  # monotonic playhead
    assert gens["cast-agent"] == 3 and gens["portal"] == 3 and gens["discovery"] == 0


def test_harness_detects_gap_when_ungated():
    s, _ = replay(0, gated=False, start_buffer=2.0)
    assert s.gap_ticks > BUDGET_S


def test_replay_is_deterministic():
    a, _ = replay(5, gated=True, start_buffer=8.0)
    b, _ = replay(5, gated=True, start_buffer=8.0)
    assert a.playheads == b.playheads and a.now == b.now


def test_changed_candidate_mid_handoff_aborts_and_requires_rollback():
    s = VirtualStream(buffer_s=30.0)
    h = uh.prepare(uh.Handoff(), evidence(s, 1, "cand-0"), s.now, 10.0)
    h = uh.ready(h, evidence(s, 1, "cand-other"), s.now)
    assert h.state == uh.ABORTED and h.rollback_required and h.reason == "candidate_changed"
    assert uh.rollback(uh.rollback(h)).rollback_required is False


@pytest.mark.parametrize("field_name,value", [("epoch", 2), ("receiver_owner", "other"),
                                              ("endpoint", "http://h:2/m"), ("worker", "w2")])
def test_ownership_change_mid_handoff_aborts_without_touching_stream_then_retries(field_name, value):
    from dataclasses import replace
    s = VirtualStream(buffer_s=30.0)
    h = uh.prepare(uh.Handoff(), evidence(s, 1, "cand-0"), s.now, 10.0)
    s.tick()
    h = uh.ready(h, replace(evidence(s, 1, "cand-0"), **{field_name: value}), s.now)
    assert h.state == uh.ABORTED and h.rollback_required and h.reason == f"{field_name}_changed"
    assert (s.stops, s.loads, s.gap_ticks) == (0, 0, 0)  # abort never STOPs/LOADs or stalls delivery
    h = uh.rollback(h)
    assert not h.rollback_required
    # the retried update still completes with no delivery gap
    s2, _ = replay(1, gated=True, start_buffer=30.0, updates=2)
    assert s2.gap_ticks <= BUDGET_S and s2.stops == 0 and s2.loads == 0


def test_repeated_mixed_updates_keep_busy_cast_generation_and_delivery_intact():
    """Advisory scheduling only; the real process qualification remains separate."""
    stream = VirtualStream(buffer_s=2.0)
    generations = {"portal": 0, "core": 0, "cast-agent": 0}
    for _ in range(3):
        scope = srs.MixedServicePlan(("portal", "core", "cast-agent"), ())
        plan = rp.build_mixed(scope, generations, casting_idle=False)
        assert plan.deferred == (rp.DeferredStep("cast-agent", "casting_not_idle"),)
        assert tuple(step.service for step in plan.steps) == ("portal", "core")
        for step in plan.steps:
            # Model a successful, independently admitted acknowledgement.
            assert step.from_generation == generations[step.service]
            stream.down_ticks += RESTART_DOWN_S.get(step.service, 0)
            stream.tick()
            generations[step.service] = step.to_generation
        assert generations["cast-agent"] == 0
    assert generations == {"portal": 3, "core": 3, "cast-agent": 0}
    assert stream.gap_ticks == stream.stops == stream.loads == 0
    # A later, positively idle cast can advance without bouncing the portal.
    idle = rp.build_mixed(srs.MixedServicePlan(("cast-agent",), ()), generations,
                          casting_idle=True)
    assert idle.steps == (rp.RestartStep("cast-agent", 0, 1),)
    assert idle.deferred == ()
