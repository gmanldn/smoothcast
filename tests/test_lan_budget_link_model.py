"""Deterministic constrained-link model for LAN pacing (#1243 acceptance).

A fluid model, not RF proof: one bottleneck link with a queue, N bulk nodes and
a periodic urgent control probe whose RTT is base delay plus queueing delay.
Loopback or this model alone is never evidence of Wi-Fi performance.
"""
from __future__ import annotations

import pytest

from lan_budget import PeerBudget, Signals, max_min_share

LINK_BPS = 10_000_000
BASE_RTT = 0.005
DT = 0.1


def run(nodes: int, *, paced: bool, seconds: float = 60.0, stalled: int = 0,
        link_at=lambda t: LINK_BPS, buffer_low_until: float = 0.0):
    budget = PeerBudget(floor_bps=64 * 1024, ceiling_bps=100 * 1024 * 1024)
    queue = 0.0
    rtts, delivered, rates = [], {f"n{i}": 0.0 for i in range(nodes)}, []
    t = 0.0
    for _ in range(int(seconds / DT)):
        link = link_at(t)
        rate = budget.rate_bps if paced else 100 * 1024 * 1024
        active = {f"n{i}": 10**12 for i in range(stalled, nodes)}
        grants = max_min_share(active, rate)
        sent = sum(grants.values()) * DT
        queue = max(0.0, queue + sent - link * DT)
        queue = min(queue, 50_000_000.0)          # bounded drop-tail buffer
        out = min(sent, link * DT)
        share = out / max(sent, 1.0)
        for k, g in grants.items():
            delivered[k] += g * DT * share
        rtt = BASE_RTT + queue / link
        rtts.append(rtt)
        if paced:
            budget.observe(Signals(DT, int(out), rtt, buffer_healthy=t >= buffer_low_until))
        rates.append(budget.rate_bps)
        t += DT
    rtts.sort()
    return {"p95": rtts[int(len(rtts) * 0.95) - 1], "p99": rtts[int(len(rtts) * 0.99) - 1],
            "max": rtts[-1], "delivered": delivered, "rates": rates}


@pytest.mark.parametrize("nodes", [2, 5, 20])
def test_pacing_keeps_control_rtt_below_unpaced_and_within_slo(nodes):
    paced, unpaced = run(nodes, paced=True), run(nodes, paced=False)
    assert paced["p95"] < 0.1
    assert unpaced["p95"] > 1.0
    assert paced["p99"] < 0.1
    assert paced["max"] < unpaced["max"]


@pytest.mark.parametrize("nodes", [2, 5, 20])
def test_paced_bulk_still_makes_progress_and_is_fair(nodes):
    done = run(nodes, paced=True)["delivered"].values()
    assert min(done) > 0                                   # no starvation
    assert max(done) <= min(done) * 1.1 + 1                # max-min fairness
    assert sum(done) > 0.3 * LINK_BPS * 60                 # link not left idle


def test_stalled_peer_does_not_stop_the_others():
    result = run(5, paced=True, stalled=1)
    assert result["delivered"]["n0"] == 0
    assert all(result["delivered"][f"n{i}"] > 0 for i in range(1, 5))
    assert result["p95"] < 0.1


def test_budget_follows_changing_link_rate_and_stays_bounded():
    result = run(5, paced=True, seconds=120.0,
                 link_at=lambda t: LINK_BPS if t < 60 else LINK_BPS // 5)
    assert all(64 * 1024 <= r <= 100 * 1024 * 1024 for r in result["rates"])
    assert result["rates"][-1] < LINK_BPS            # settled under the degraded link
    assert result["p99"] < 0.5


def test_background_yields_when_buffer_low_and_recovers():
    result = run(5, paced=True, seconds=60.0, buffer_low_until=10.0)
    low = min(result["rates"][:100])
    assert low <= 64 * 1024 * 2
    assert result["rates"][-1] > low * 10                  # recovered, not starved
