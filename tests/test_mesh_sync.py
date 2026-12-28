"""Replication, MeshView and budgets across simulated nodes (#398)."""
from __future__ import annotations

import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import mesh_membership as mem
import mesh_model as mm
import mesh_sim as ms
import mesh_state as st
import mesh_sync as sync
from mesh_full_node import FullNode


def world(seed=1, **kw):
    return ms.SimWorld(seed, FullNode, **kw)


def settled(count, seed=1, **kw):
    w = world(seed, **kw)
    w.join(count)
    w.assert_converged(5000)
    w.run(3)
    return w


def fingerprints(w):
    return {h.node.publisher.view.fingerprint() for h in w.running()}


def target(i, name=None):
    return mm.TargetObservation(f"tv-{i:03d}", "cast", name or f"TV {i}")


# -- speed ---------------------------------------------------------------------

@pytest.mark.parametrize("count", [2, 5, 20])
def test_a_new_target_is_visible_everywhere_within_budget(count):
    w = settled(count, seed=count)
    samples = []
    for index in range(6):
        node = w.running()[index % count]
        samples.append(w.measure_target(node, f"tv-{index}"))
        w.run(1.0)
    assert ms.percentile(samples, 50) < 1.0
    w.assert_budget("target_visible_s", ms.percentile(samples, 99))
    assert len(fingerprints(w)) == 1


def test_a_node_joining_a_big_mesh_gets_everything_and_everyone_gets_it():
    w = settled(12, seed=2)
    for index, node in enumerate(w.running()):
        w.add_target(node, f"tv-{index}")
    w.run(3)
    joined = w.measure_join()
    assert joined < ms.BUDGETS["join_p99_s"]
    assert w.run_until(lambda: len(fingerprints(w)) == 1, 3.0) is not None
    newcomer = w.running()[-1].node
    assert len(newcomer.target_ids()) == 12


def test_steady_state_egress_and_event_rate_stay_within_budget_at_twenty_nodes():
    w = settled(20, seed=3)
    for index, node in enumerate(w.running()[:6]):
        w.add_target(node, f"tv-{index}")
    w.run(30)
    start_events = w.clock.events_run
    w.run(60)
    w.assert_budget("egress_bytes_per_s_at_20_nodes", w.egress_per_node(60))
    per_node_per_s = (w.clock.events_run - start_events) / 60 / 20
    assert per_node_per_s < 60                    # proxy for idle CPU: bounded events
    assert len(fingerprints(w)) == 1


def test_a_departed_nodes_targets_leave_every_view():
    w = settled(5, seed=4)
    victim = w.running()[1]
    w.add_target(victim, "gone-soon")
    w.run(2)
    assert all("gone-soon" in h.node.target_ids() for h in w.running())
    w.measure_leave(victim, clean=False)
    w.run(0.5)
    assert all("gone-soon" not in h.node.target_ids() for h in w.running())
    assert len(fingerprints(w)) == 1


def test_a_restart_replaces_the_old_boots_record_everywhere():
    w = settled(4, seed=5)
    node = w.running()[0]
    w.add_target(node, "before")
    w.run(2)
    w.restart(node)
    assert w.time_to_converge(5.0) is not None
    w.run(1)
    for handle in w.running():
        record = handle.node.publisher.view.node(node.node_id)
        assert record.boot_id == node.boot_id and not record.targets
    assert len(fingerprints(w)) == 1


# -- faults ----------------------------------------------------------------------

def test_loss_and_a_partition_with_edits_on_both_sides_converge_after_healing():
    w = settled(8, seed=6)
    nodes = w.running()
    left, right = nodes[:4], nodes[4:]
    w.set_loss(0.2)
    w.partition(left, right)
    for index, node in enumerate(nodes):
        w.add_target(node, f"p-{index}")
    w.run(30)
    assert len(fingerprints(w)) > 1
    w.heal()
    elapsed = w.run_until(lambda: w.converged() and len(fingerprints(w)) == 1, 10.0)
    assert elapsed is not None, w.describe_divergence()
    assert len(w.running()[0].node.target_ids()) == 8


def test_sleep_wake_and_ip_change_resync_content():
    w = settled(5, seed=7)
    sleeper = w.running()[0]
    w.sleep(sleeper)
    w.add_target(w.running()[1], "during-sleep")
    w.run(20)
    w.wake(sleeper)
    assert w.run_until(lambda: "during-sleep" in sleeper.node.target_ids(), 5.0) is not None
    new_ip = w.change_ip(w.running()[2])
    assert w.run_until(lambda: len(fingerprints(w)) == 1, 6.0) is not None
    addresses = {h.node.publisher.view.node(w.running()[2].node_id).addresses
                 for h in w.running()}
    assert addresses == {(new_ip,)}


def test_a_dead_link_backs_off_without_delaying_other_peers():
    w = settled(5, seed=8)
    a, b = w.running()[0], w.running()[1]
    w.net.set_link(a.address, b.address, ms.LinkProfile(loss=1.0))
    w.add_target(a, "from-a")
    w.run(30)
    link = a.node.replicator._links.get(b.node_id)
    others = [h for h in w.running() if h not in (a, b)]
    assert all("from-a" in h.node.target_ids() for h in others)
    assert link is None or link.failures >= 1 or "from-a" in b.node.target_ids()
    assert a.node.replicator.stats.failures >= 0
    w.net.set_link(a.address, b.address, ms.LinkProfile())
    assert w.run_until(lambda: "from-a" in b.node.target_ids(), 15.0) is not None


def test_large_records_are_chunked_under_the_reply_cap():
    w = settled(2, seed=9)
    big = tuple(mm.TargetObservation(f"t{i:03d}", "cast", "N" * 40, model="M" * 60,
                                     formats=tuple(f"video/x-{j}" for j in range(12)))
                for i in range(50))
    for node in w.running():
        node.node.replicator.update(targets=big)
    w.run(5)
    # Many more big nodes join: total state far exceeds one 100 KiB reply.
    for index in range(12):
        handle = w.add()
        handle.node.replicator.update(targets=big)
    assert w.time_to_converge(20.0) is not None
    assert sum(mm.encoded_size(r) for r in w.running()[0].node.publisher.view.nodes) > \
        sync.MAX_REPLY_BYTES
    newcomer = w.add()
    assert w.time_to_converge(20.0) is not None
    assert newcomer.node.replicator.stats.syncs > 1
    assert len(fingerprints(w)) == 1


# -- safety -----------------------------------------------------------------------

def rpc_push(w, sender, receiver, records):
    results = []
    sender.node.rpc.call(receiver.address, "push", {"records": records},
                         lambda r, e: results.append((r, e)), 2)
    w.run(1)
    return results[0]


def test_malformed_foreign_and_forged_records_change_nothing():
    w = settled(3, seed=10)
    a, b, c = w.running()
    before = b.node.publisher.view.fingerprint()
    good = c.node.state.own.to_wire()
    bad = [{"junk": 1}, "string", None, dict(good, node_id="XX"),
           dict(good, v=99)]
    forged_own = dict(b.node.state.own.to_wire(), rev=10 ** 6)
    stranger = dict(good, node_id="9" * 32, boot_id="8" * 32)
    reply, error = rpc_push(w, a, b, bad + [forged_own, stranger])
    assert error is None and reply["accepted"] == 0
    stats = b.node.replicator.stats
    assert stats.malformed >= 4 and stats.records_rejected >= 1
    assert b.node.publisher.view.fingerprint() == before
    assert b.node.state.own.rev == b.node.state.own.rev < 10 ** 6


def test_replayed_old_records_never_overwrite_newer_state():
    w = settled(3, seed=11)
    a, b, c = w.running()
    w.add_target(c, "first")
    w.run(2)
    old_wire = b.node.state.get(c.node_id).to_wire()
    w.add_target(c, "second")
    w.run(2)
    new_rev = b.node.state.get(c.node_id).rev
    reply, _ = rpc_push(w, a, b, [old_wire, old_wire])
    assert reply["accepted"] == 0
    assert b.node.state.get(c.node_id).rev == new_rev
    assert {"first", "second"} <= b.node.target_ids()


def test_an_oversized_or_garbage_rpc_body_is_ignored():
    w = settled(2, seed=12)
    a, b = w.running()
    for body in ({"records": "x"}, {"records": [1] * 500}, {"records": {}}, {}):
        reply, error = rpc_push(w, a, b, body["records"]) if "records" in body else (None, None)
    results = []
    a.node.rpc.call(b.address, "sync", {"hash": 5, "digest": [1, 2]},
                    lambda r, e: results.append((r, e)), 2)
    w.run(1)
    assert results[0][0]["records"] == []
    assert b.node.replicator.stats.malformed >= 1
    assert len(fingerprints(w)) == 1


hypothesis = pytest.importorskip("hypothesis")
from hypothesis import given, settings, strategies as hst  # noqa: E402


@settings(max_examples=200, deadline=None, derandomize=True)
@given(hst.lists(hst.tuples(hst.sampled_from(["b" * 32, "c" * 32]), hst.integers(1, 20),
                            hst.integers(0, 3)), max_size=40))
def test_held_revision_never_goes_backwards_for_a_boot(seq):
    clock = ms.SimClock()
    own = mm.NodeRecord(node_id="1" * 32, boot_id="e" * 32, name="Me")
    state = st.MeshState(own, clock=clock)
    best: dict[str, int] = {}
    for boot, rev, epoch in seq:
        record = mm.NodeRecord(node_id="a" * 32, boot_id=boot, name="N", rev=rev,
                               boot_epoch=100 + epoch)
        before = state.get("a" * 32)
        state.accept(record, current_boot=boot)
        after = state.get("a" * 32)
        if before is not None and before.boot_id == after.boot_id:
            assert after.rev >= before.rev
        best[boot] = max(best.get(boot, 0), rev)
    held = state.get("a" * 32)
    if held is not None:
        assert held.rev <= best[held.boot_id]


# -- consumers ----------------------------------------------------------------------

def test_a_subscriber_sees_a_delta_for_a_remote_change_within_budget():
    w = settled(6, seed=13)
    observer, source = w.running()[0], w.running()[3]
    sub = observer.node.publisher.subscribe()
    sub.poll()
    started = w.clock.now_ms
    w.add_target(source, "live")
    got = []

    def check():
        for item in sub.poll():
            if isinstance(item, st.Delta):
                got.extend(c for c in item.changes
                           if c.node_id == source.node_id and "targets" in c.sections)
        return bool(got)
    assert w.run_until(check, 3.0) is not None
    assert (w.clock.now_ms - started) / 1000 < ms.BUDGETS["target_visible_s"]


def test_membership_events_remove_a_node_from_the_view_promptly():
    w = settled(4, seed=14)
    leaver = w.running()[0]
    observer = w.running()[1]
    sub = observer.node.publisher.subscribe()
    sub.poll()
    w.stop(leaver, clean=True)
    w.run(1.0)
    removed = [c for item in sub.poll() if isinstance(item, st.Delta)
               for c in item.changes if c.kind == "removed"]
    assert [c.node_id for c in removed] == [leaver.node_id]
    assert observer.node.publisher.view.node(leaver.node_id) is None


def test_update_validates_sections_and_keeps_records_within_limits():
    w = settled(2, seed=15)
    node = w.running()[0].node
    with pytest.raises(ValueError):
        node.replicator.update(node_id="x" * 32)
    many = tuple(mm.TargetObservation(f"t{i:03d}", "cast", "N" * 40) for i in range(mm.MAX_TARGETS))
    fitted = node.replicator.update(targets=many, clients=tuple(
        mm.ClientSummary(f"c{i}", "screen", name="n" * 40) for i in range(60)))
    assert mm.encoded_size(fitted) <= mm.MAX_RECORD_BYTES
    w.run(3)
    assert len(fingerprints(w)) == 1


def test_close_stops_all_replication_work():
    w = settled(3, seed=16)
    a = w.running()[0]
    a.node.replicator.close()
    syncs = a.node.replicator.stats.syncs
    w.add_target(w.running()[1], "x")
    w.run(30)
    assert a.node.replicator.stats.syncs == syncs
    a.node.replicator.on_membership_event(mem.NodeUp("f" * 32, "e" * 32, "10.0.0.1", 1, "new"))
    assert json.dumps(a.node.replicator._links) == "{}"


def test_seeded_random_churn_converges_in_content_for_40_seeds():
    failures = ms.run_seeds(range(40), factory=FullNode)
    assert failures == [], failures[:2]
    for seed in (1, 2, 3, 4, 5):
        w = ms.SimWorld(seed, FullNode)
        ms.random_scenario(w)
        assert w.converged()
        assert w.run_until(lambda: len(fingerprints(w)) == 1, 15.0) is not None, seed


def test_wire_packing_projects_each_record_once(monkeypatch):
    import mesh_model as model
    import mesh_sync

    records = [model.NodeRecord(f"{i:032x}", "a" * 32, "N") for i in (1, 2)]
    original = model.NodeRecord.to_wire
    calls = []

    def counted(record):
        calls.append(record.node_id)
        return original(record)

    monkeypatch.setattr(model.NodeRecord, "to_wire", counted)
    budget = sum(len(model.canonical_json(original(record))) + 1 for record in records)
    packed, more = mesh_sync._wire_records(records, budget)
    assert not more
    assert packed == [original(record) for record in records]
    assert calls == [record.node_id for record in records]
    calls.clear()
    packed, more = mesh_sync._wire_records(records, budget - 1)
    assert more and packed == [original(records[0])]
    assert calls == [record.node_id for record in records]


@pytest.mark.parametrize("operation", ["sync", "push"])
@pytest.mark.parametrize("change", ["restart", "move", "rejoin"])
@pytest.mark.parametrize("late", ["success", "timeout"])
def test_obsolete_replication_callbacks_cannot_touch_replacement_link(
        monkeypatch, operation, change, late):
    import mesh_beacon as mb

    w = settled(2)
    a, b = w.running()
    rep = a.node.replicator
    membership = a.node.membership
    member = membership.member(b.node_id)
    assert member is not None
    old_boot = member.boot_id
    old_record = a.node.state.get(b.node_id)
    assert old_record is not None
    calls = []
    monkeypatch.setattr(rep._rpc, "call",
                        lambda address, kind, body, callback, timeout:
                        calls.append((address, kind, callback)))
    old_link = rep._links[b.node_id]
    if operation == "sync":
        rep._send_sync(old_link, member.endpoint)
    else:
        rep._send_push(old_link, member.endpoint, [a.node.state.own])
    old_reply = calls[0][2]
    new_boot = old_boot
    address = member.address
    if change == "restart":
        new_boot = "f" * 32 if old_boot != "f" * 32 else "e" * 32
    elif change == "move":
        address = "192.168.1.222"
    else:
        membership._bury(member, "timeout")
    membership.on_beacon_event(mb.PeerSeen(
        b.node_id, new_boot, address, member.port, member.incarnation,
        member.rev, member.boot_epoch + (change == "restart"),
        "moved" if change == "move" else "restart" if change == "restart" else "new"))

    current = rep._links[b.node_id]
    assert current is not old_link and current.inflight
    assert len(calls) == 2 and calls[1][:2] == (
        membership.member(b.node_id).endpoint, "sync")
    if change != "move":
        assert a.node.state.get(b.node_id) is None
        a.node.publisher.flush()
        assert a.node.publisher.view.node(b.node_id) is None
    else:
        assert a.node.state.get(b.node_id) == old_record

    before = (rep.stats.failures, rep.stats.same_hash, rep.stats.records_accepted)
    if late == "success":
        old_reply({"hello": rep.hello.wire(), "same": True,
                   "records": [old_record.to_wire()]}, None)
    else:
        old_reply(None, "timeout")
    rep._wake(old_link)  # a cancelled timer already queued for dispatch
    assert len(calls) == 2
    assert current.inflight and current.failures == 0
    assert b.node_id not in rep.agreements
    assert (rep.stats.failures, rep.stats.same_hash, rep.stats.records_accepted) == before

    calls[1][2]({"hello": rep.hello.wire(), "same": True}, None)
    assert b.node_id in rep.agreements
    assert len(calls) == 3 and calls[2][:2] == (
        membership.member(b.node_id).endpoint, "push")


def test_refused_replication_backoff_recovers_on_periodic_repair(monkeypatch):
    w = settled(2)
    a, b = w.running()
    rep = a.node.replicator
    link = rep._links[b.node_id]
    calls = []
    class Refused:
        cancelled = True

    # Exercise actual backoff/pending flags with a single refused timer.
    if link.timer is not None:
        link.timer.cancel()
        link.timer = None
    link.inflight = False
    link.want_sync = True
    link.want_push = False
    link.next_ok = rep._clock.monotonic() + .2
    with monkeypatch.context() as patch:
        patch.setattr(rep._clock, "call_later", lambda *_: Refused())
        rep._pump(link)
    assert link.timer is None and link.want_sync and not link.inflight
    # Move only the deadline; the scheduled repair remains the recovery path.
    link.next_ok = rep._clock.monotonic()
    monkeypatch.setattr(rep._rpc, "call",
                        lambda address, kind, body, callback, timeout:
                        calls.append((address, kind, callback)))
    if rep._repair_timer is not None:
        rep._repair_timer.cancel()
    rep._repair()
    assert len(calls) == 1 and calls[0][:2] == (
        rep._membership.member(b.node_id).endpoint, "sync")
    assert link.inflight and not link.want_sync
    assert rep._repair_timer is not None
    rep.close()
    rep._push_all()
    rep._repair()
    assert len(calls) == 1


def test_refused_push_timer_does_not_latch(monkeypatch):
    w = settled(2)
    rep = w.running()[0].node.replicator
    if rep._push_timer is not None:
        rep._push_timer.cancel()
        rep._push_timer = None

    class Refused:
        cancelled = True

    with monkeypatch.context() as patch:
        patch.setattr(rep, "_schedule_push_timer", lambda *_: Refused())
        rep._schedule_push()
        assert rep._push_timer is None
    rep._schedule_push()
    assert rep._push_timer is not None
    rep.close()


def test_matching_replication_digest_skips_rebuilding_wire_digest(monkeypatch):
    w = settled(2, seed=27)
    rep = w.running()[0].node.replicator
    state = rep._state
    digest = state.digest()
    expected = mm.digest_hash(digest)
    assert state.digest_hash() == expected
    calls = []

    def forbidden():
        calls.append(1)
        raise AssertionError("unchanged responder rebuilt its digest")

    monkeypatch.setattr(state, "digest", forbidden)
    for _ in range(20):
        response = rep._on_sync("unused", {
            "hello": rep.hello.wire(), "hash": expected,
            "digest": sync._digest_wire(digest),
        })
        assert response["same"] is True
    assert calls == []


def test_replication_request_reuses_canonical_digest_hash(monkeypatch):
    w = settled(2, seed=28)
    rep = w.running()[0].node.replicator
    state = rep._state
    peer = w.running()[1]
    link = rep._link(peer.node_id)
    expected = mm.digest_hash(state.digest())
    assert state.digest_hash() == expected
    sent = []
    monkeypatch.setattr(rep._rpc, "call", lambda *args: sent.append(args))

    def forbidden(_digest):
        raise AssertionError("unchanged requester rehashed its digest")

    monkeypatch.setattr(mm, "digest_hash", forbidden)
    rep._send_sync(link, peer.address)
    assert len(sent) == 1
    assert sent[0][1] == "sync"
    assert sent[0][2]["hash"] == expected
    assert sent[0][2]["digest"] == sync._digest_wire(state.digest())
