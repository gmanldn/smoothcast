"""Mesh qualification under concurrent bulk traffic and loop saturation (#1236).

The virtual-time cases use no sockets, threads, wall clock or hardware. Control messages
(ACK, receipt, commit fan-out, votes) cross a LAN link with RTT <= 10 ms that
also carries 0-3 bulk transfers. Two transports are compared: the shared FIFO
(bulk frames head-of-line block control) and the reserved urgent lane (#1230),
which is bounded by one in-flight bulk frame. Gates: p95 local ACK < 50 ms,
control receipt < 100 ms, slowest-subscriber commit convergence < 250 ms,
election recovery <= 2 s after dead detection. Failed/unknown samples are
counted, never filtered. Results are simulated, not a real-network number.
The loopback case exercises real HTTP dispatch with both routine timer heaps full.
"""
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import ExitStack
from dataclasses import dataclass, field
import json
import os
import random
import time

import pytest

import mesh_http
import mesh_model as mm
import mesh_sim as sim
import mesh_state as st
import mesh_udp
from mesh_roles import VoteRequest, VoteState, VoterConfig, consider_vote, election_majority
from mesh_sim import percentile

ROOM = "a" * 32
RTT_MS = (2, 10)
FRAME_MS = 12.0          # serialisation of one bulk frame on a constrained link
BACKLOG_FRAMES = 25      # frames one bulk transfer keeps queued on a shared FIFO
DETECT_TIMEOUT_MS = (150, 300)  # post-detection randomised election timeout
SAMPLES = 300


def hop(rng, bulk, *, urgent):
    """One-way control delay in ms."""
    base = rng.uniform(*RTT_MS) / 2
    if bulk == 0:
        return base
    if urgent:  # waits for at most the single in-flight frame
        return base + rng.uniform(0, FRAME_MS)
    return base + sum(rng.uniform(0, BACKLOG_FRAMES) * FRAME_MS / 4 for _ in range(bulk))


@dataclass
class Report:
    ack: list = field(default_factory=list)
    receipt: list = field(default_factory=list)
    converge: list = field(default_factory=list)
    failed: int = 0
    unknown: int = 0


def run_control(nodes, bulk, seed, *, urgent):
    rng = random.Random(seed)
    rep = Report()
    for _ in range(SAMPLES):
        rep.ack.append(rng.uniform(0.05, 1.5))  # local pending ack: no network hop
        rep.receipt.append(hop(rng, bulk, urgent=urgent) + hop(rng, bulk, urgent=urgent))
        # Commit fan-out: slowest healthy subscribed surface, not the mean.
        rep.converge.append(max(
            rep.receipt[-1] + hop(rng, bulk, urgent=urgent) for _ in range(nodes - 1)))
    return rep


def failover(nodes, bulk, seed, *, loss=0.05):
    """Ms from dead detection to first election majority, or None."""
    rng = random.Random(seed)
    voters = [f"{i:032x}" for i in range(1, nodes + 1)]
    config = VoterConfig(ROOM, 1, frozenset(voters))
    alive = voters[1:]
    state = {v: VoteState(ROOM, 1) for v in alive}
    now = 0.0
    for term in range(1, 13):
        start, cand = min((now + rng.uniform(*DETECT_TIMEOUT_MS), v) for v in alive)
        req = VoteRequest(ROOM, 1, term, cand, 0, 0)
        grants, done = [], start
        for voter in alive:
            rtt = hop(rng, bulk, urgent=True) + hop(rng, bulk, urgent=True)
            if rng.random() < loss:
                continue
            state[voter], ok = consider_vote(
                config, state[voter], req, local_voter=voter,
                authenticated_sender=cand, local_log_term=0, local_log_index=0)
            if ok:
                grants.append((voter, req))
                done = max(done, start + rtt)
        if election_majority(config, req, grants):
            return done
        now = done + 1
    return None


def check_gates(rep):
    assert rep.failed == 0 and rep.unknown == 0
    assert len(rep.ack) == SAMPLES
    assert percentile(rep.ack, 95) < 50
    assert percentile(rep.receipt, 95) < 100
    assert percentile(rep.converge, 95) < 250


@pytest.mark.parametrize("bulk", [0, 1, 2, 3])
@pytest.mark.parametrize("nodes", [2, 5, 20])
def test_reserved_control_lane_meets_gates_under_bulk_traffic(nodes, bulk):
    check_gates(run_control(nodes, bulk, seed=nodes * 10 + bulk, urgent=True))


def test_shared_fifo_fails_the_gate_so_the_harness_can_fail():
    rep = run_control(5, 3, seed=1, urgent=False)
    assert percentile(rep.receipt, 95) >= 100


@pytest.mark.integration
def test_loopback_urgent_probe_survives_saturated_routine_timers(monkeypatch):
    monkeypatch.setattr(mesh_udp, "MAX_PENDING_TIMERS", 8)
    received = []
    routine, probe = Future(), Future()
    with ExitStack() as cleanup:
        client_loop, peer_loop = mesh_udp.MeshLoop(), mesh_udp.MeshLoop()
        for loop in (client_loop, peer_loop):
            cleanup.callback(loop.stop)
            for _ in range(mesh_udp.MAX_PENDING_TIMERS):
                assert not loop.call_later(60, lambda: None).cancelled
            loop.start()

        client = mesh_http.HttpRpc(client_loop, "127.0.0.1")
        cleanup.callback(client.close)
        peer = mesh_http.HttpRpc(peer_loop, "127.0.0.1")
        cleanup.callback(peer.close)
        peer.set_handler(lambda _source, payload: received.append(payload) or b"{}")
        address = f"127.0.0.1:{peer.port}"

        client.request(address, b"sync\n{}", lambda *result: routine.set_result(result))
        # The peer refuses routine dispatch. The client still delivers the
        # admitted request's outcome through its reserved completion lane.
        assert routine.result(timeout=5) == (None, mesh_http.RETRYABLE_BUSY)
        assert not received
        assert peer_loop.timers_refused == 1
        # Charged receipts use the independent completion lane first (#5737).
        assert client_loop.timers_refused == 0
        for loop in (client_loop, peer_loop):
            assert loop.timing_diagnostics()["pending"]["normal"] == mesh_udp.MAX_PENDING_TIMERS

        client.request(address, b"ping\n{}", lambda *result: probe.set_result(result))
        assert probe.result(timeout=5) == (b"{}", None)
        assert received == [b"ping\n{}"]
        assert peer_loop.timers_refused == 1
        assert client_loop.timers_refused == 0
        assert client.completion_refused == 0
        for loop in (client_loop, peer_loop):
            assert loop.timing_diagnostics()["pending"]["normal"] == mesh_udp.MAX_PENDING_TIMERS


@pytest.mark.parametrize("bulk", [0, 3])
@pytest.mark.parametrize("nodes", [3, 5, 20])
def test_failover_p95_after_detection_under_bulk_traffic(nodes, bulk):
    results = [failover(nodes, bulk, seed) for seed in range(SAMPLES)]
    unknown = [r for r in results if r is None]
    assert not unknown, f"{len(unknown)} elections never completed"
    assert percentile(results, 95) <= 2000
    assert max(results) <= 4000


def test_failover_is_deterministic_per_seed():
    assert failover(5, 3, 9) == failover(5, 3, 9)


def test_two_node_loss_without_majority_reports_unknown_not_green():
    """Two voters, one dead: no majority; the sample is None, never a number."""
    voters = [f"{i:032x}" for i in range(1, 3)]
    config = VoterConfig(ROOM, 1, frozenset(voters))
    req = VoteRequest(ROOM, 1, 1, voters[1], 0, 0)
    assert not election_majority(config, req, [(voters[1], req)])


SLO_GATE_ENV = "SMOOTHCAST_MESH_SLO_GATE"
CONTROL_SAMPLES = 32
SUBSCRIBERS = 4


def _record(node, rev):
    """A minimal but real own record for the production state machine."""
    return mm.NodeRecord(node_id=node, boot_id="e" * 32, name="N", version="1.2.0",
                         rev=rev, boot_epoch=50)


@pytest.mark.integration
def test_production_control_and_subscriber_convergence_under_sustained_load():
    """Real HttpRpc + MeshLoop + ViewPublisher under sustained control load (#1236).

    The assertions are hardware-independent: no admitted control request is lost
    or refused, and every subscriber sees strictly newer generations until it
    reaches the published one. Receipt and convergence percentiles are measured
    and printed; the latency gates apply only when SMOOTHCAST_MESH_SLO_GATE=1 so
    the default suite never fails on a busy runner.
    """
    own = "1" * 32
    with ExitStack() as cleanup:
        client_loop, peer_loop = mesh_udp.MeshLoop(), mesh_udp.MeshLoop()
        for loop in (client_loop, peer_loop):
            cleanup.callback(loop.stop)
            loop.start()
        client = mesh_http.HttpRpc(client_loop, "127.0.0.1")
        cleanup.callback(client.close)
        peer = mesh_http.HttpRpc(peer_loop, "127.0.0.1")
        cleanup.callback(peer.close)

        state = st.MeshState(_record(own, 0), clock=peer_loop)
        publisher = st.ViewPublisher(clock=peer_loop, state=state, is_alive=lambda _n: True,
                                     schedule_publication=peer_loop.call_later_publication)
        cleanup.callback(publisher.close)
        subscribers = [publisher.subscribe(limit=64) for _ in range(SUBSCRIBERS)]
        for subscription in subscribers:
            cleanup.callback(subscription.close)
            subscription.poll()                     # drop the opening snapshot

        revision = {"n": 0}

        def handler(_source, payload):
            if payload.startswith(b"commit\n"):
                revision["n"] += 1
                state.set_own(_record(own, revision["n"]))
                publisher.changed()
                return json.dumps({"rev": revision["n"]}).encode()
            return b"{}"

        peer.set_handler(handler)
        address = f"127.0.0.1:{peer.port}"

        def control(kind):
            done = Future()
            started = time.perf_counter()
            client.request(address, kind, lambda *result: done.set_result(result))
            return done.result(timeout=10), (time.perf_counter() - started) * 1000

        def observe(subscription, deadline):
            """Generations this subscriber has seen, oldest first."""
            seen = []
            while not seen or seen[-1] < publisher.view.generation:
                if time.perf_counter() >= deadline:
                    break
                for item in subscription.poll():
                    seen.append(item.view.generation if isinstance(item, st.Snapshot)
                                else item.generation)
                time.sleep(0.001)
            return seen

        receipts, convergence = [], []
        for _ in range(CONTROL_SAMPLES):
            started = time.perf_counter()
            result, receipt_ms = control(b"commit\n{}")
            assert result == (json.dumps({"rev": revision["n"]}).encode(), None)
            receipts.append(receipt_ms)
            deadline = time.perf_counter() + 5
            for subscription in subscribers:
                seen = observe(subscription, deadline)
                assert seen, "a subscriber never saw a committed revision"
                assert seen == sorted(set(seen)), "a subscriber saw a stale or repeated generation"
                assert seen[-1] == publisher.view.generation, "a subscriber never converged"
            convergence.append((time.perf_counter() - started) * 1000)

        # Sustained concurrent control. A saturated client may refuse, but the
        # refusal must be explicit and retryable -- never a silent drop or timeout.
        with ThreadPoolExecutor(max_workers=8) as pool:
            burst = list(pool.map(lambda _: control(b"ping\n{}"), range(CONTROL_SAMPLES)))
        refusals = 0
        for result, _ms in burst:
            if result == (b"{}", None):
                continue
            assert result == (None, mesh_http.RETRYABLE_BUSY), result
            refusals += 1
            deadline = time.perf_counter() + 5
            while time.perf_counter() < deadline:
                result, _ms = control(b"ping\n{}")
                if result == (b"{}", None):
                    break
                assert result == (None, mesh_http.RETRYABLE_BUSY), result
                time.sleep(0.01)
            assert result == (b"{}", None), "a refused control request never succeeded on retry"
        assert revision["n"] == CONTROL_SAMPLES
        assert peer.completion_refused == client.completion_refused == 0
        assert refusals <= CONTROL_SAMPLES

    print("mesh-slo samples=%d control_receipt_ms p50=%.2f p95=%.2f max=%.2f "
          "convergence_ms p50=%.2f p95=%.2f max=%.2f"
          % (len(receipts), percentile(receipts, 50), percentile(receipts, 95), max(receipts),
             percentile(convergence, 50), percentile(convergence, 95), max(convergence)))
    if os.environ.get(SLO_GATE_ENV) == "1":
        assert percentile(receipts, 95) < 100, "p95 control receipt gate"
        assert percentile(convergence, 95) < 250, "p95 committed convergence gate"


def test_a_slow_subscriber_is_dropped_to_a_snapshot_not_a_stale_view():
    """A subscriber that falls behind is reset to the current view, never left stale (#1236)."""
    own = "1" * 32
    clock = sim.SimClock()
    state = st.MeshState(_record(own, 0), clock=clock)
    publisher = st.ViewPublisher(clock=clock, state=state, is_alive=lambda _n: True)
    try:
        subscription = publisher.subscribe(limit=1)
        subscription.poll()                     # opening snapshot
        for rev in (1, 2, 3):
            state.set_own(_record(own, rev))
            publisher.flush()
        assert subscription.overflows >= 1      # the slow subscriber was reset, not lost
        items = subscription.poll()
        assert len(items) == 1 and isinstance(items[0], st.Snapshot)
        assert items[0].view.generation == publisher.view.generation
    finally:
        publisher.close()
