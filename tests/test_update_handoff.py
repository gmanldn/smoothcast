"""PREPARE/READY handoff bound to media delivery (#8233)."""
from __future__ import annotations

from dataclasses import replace
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "setup"))
import update_handoff as uh

EV = uh.Evidence(10, "lease-a", "cand-1", "w1", 3, "rx-1", "http://h:1/m", 30.0, 100.0)


def prepared():
    return uh.prepare(uh.Handoff(), EV, 1.0, 20.0)


def test_happy_path_and_idempotent_commit():
    h = uh.ready(prepared(), EV, 2.0)
    assert h.state == uh.READY
    assert uh.ready(h, EV, 2.0) is h
    c = uh.commit(h, EV, 3.0)
    assert c.state == uh.COMMITTED and not c.rollback_required
    assert uh.commit(c, EV, 4.0) is c
    assert uh.interrupt(c, "seek") is c  # committed is never rolled back here


@pytest.mark.parametrize("field,value", [
    ("process_id", 11), ("source_lease", "x"), ("candidate", "c2"), ("worker", "w2"),
    ("epoch", 4), ("receiver_owner", "rx-2"), ("endpoint", "http://other/m")])
def test_identity_change_at_each_boundary_aborts(field, value):
    bad = replace(EV, **{field: value})
    h = uh.ready(prepared(), bad, 2.0)
    assert h.state == uh.ABORTED and h.reason == f"{field}_changed" and h.rollback_required
    ready = uh.ready(prepared(), EV, 2.0)
    c = uh.commit(ready, bad, 3.0)
    assert c.state == uh.ABORTED and c.rollback_required


def test_short_nan_and_expired_evidence_abort():
    assert uh.ready(prepared(), replace(EV, contiguous_buffer_s=5.0), 2.0).reason == "buffer_short"
    assert uh.ready(prepared(), replace(EV, contiguous_buffer_s=float("nan")), 2.0).reason == "buffer_uncertain"
    assert uh.ready(prepared(), EV, 100.0).reason == "evidence_expired"  # stale receipt
    assert uh.ready(prepared(), replace(EV, expires_at=1.5), 2.0).reason == "evidence_expired"


def test_commit_requires_ready_and_reproves_buffer():
    assert uh.commit(prepared(), EV, 2.0).reason == "not_ready"
    h = uh.ready(prepared(), EV, 2.0)
    assert uh.commit(h, replace(EV, contiguous_buffer_s=1.0), 3.0).reason == "buffer_short"


@pytest.mark.parametrize("event", ["seek", "load", "source_change", "weird"])
def test_interrupts_abort_and_rollback_is_idempotent(event):
    h = uh.interrupt(uh.ready(prepared(), EV, 2.0), event)
    assert h.state == uh.ABORTED and h.rollback_required
    assert uh.interrupt(h, "seek") is h
    done = uh.rollback(h)
    assert done.state == uh.ABORTED and not done.rollback_required
    assert uh.rollback(done) is done


def test_invalid_prepare_and_idle_abort_needs_no_rollback():
    assert uh.prepare(uh.Handoff(), EV, 1.0, 0.0).state == uh.ABORTED
    assert uh.prepare(uh.Handoff(), EV, 100.0, 5.0).reason == "invalid_prepare"
    h = uh.interrupt(uh.Handoff(), "seek")
    assert h.state == uh.ABORTED and not h.rollback_required


def test_consecutive_updates_start_clean_and_epoch_is_bound_per_update():
    first = uh.commit(uh.ready(prepared(), EV, 2.0), EV, 3.0)
    assert first.state == uh.COMMITTED
    ev2 = replace(EV, epoch=4, candidate="cand-2")
    second = uh.commit(uh.ready(uh.prepare(uh.Handoff(), ev2, 5.0, 20.0), ev2, 6.0), ev2, 7.0)
    assert second.state == uh.COMMITTED and second.bound.epoch == 4
    # stale first-update evidence cannot satisfy the second handoff
    stale = uh.ready(uh.prepare(uh.Handoff(), ev2, 5.0, 20.0), EV, 6.0)
    assert stale.state == uh.ABORTED


def test_peer_source_loss_and_inflight_uploads_abort_before_ready_and_commit():
    lost = replace(EV, sources_live=1, sources_required=2)
    h = uh.ready(prepared(), lost, 2.0)
    assert h.state == uh.ABORTED and h.reason == "source_quorum_lost" and h.rollback_required
    busy = replace(EV, uploads_in_progress=1)
    assert uh.ready(prepared(), busy, 2.0).reason == "upload_in_progress"
    c = uh.commit(uh.ready(prepared(), EV, 2.0), lost, 3.0)
    assert c.state == uh.ABORTED and c.reason == "source_quorum_lost"
    redundant = replace(EV, sources_live=2, sources_required=2)
    assert uh.ready(uh.prepare(uh.Handoff(), redundant, 1.0, 20.0),
                    redundant, 2.0).state == uh.READY
    assert uh.ready(prepared(), redundant, 2.0).reason == "source_quorum_changed"


def test_contiguous_buffer_from_ranges_fails_closed():
    f = uh.contiguous_buffer_s
    assert f([(0, 10), (10, 25)], 5) == 20
    assert f([(0, 10), (12, 25)], 5) == 5      # gap stops the chain
    assert f([(0, 10), (8, 25)], 9) == 16      # overlap joins
    assert f([(0, 10)], 10) == 0.0             # at end of range
    assert f([(5, 10)], 2) == 0.0              # position not buffered
    assert f([(0, float("nan"))], 1) == 0.0
    assert f([(3, 1)], 2) == 0.0
    assert f("x", 1) == 0.0 and f([(0, 9)], float("inf")) == 0.0


def test_stale_or_future_receipts_rejected():
    assert uh.receipt_fresh(10.0, 12.0)
    assert not uh.receipt_fresh(10.0, 20.0)
    assert not uh.receipt_fresh(12.0, 10.0)
    assert not uh.receipt_fresh(float("nan"), 10.0)


def test_collect_evidence_fails_closed_and_commits_only_with_real_buffer():
    kw = dict(process_id=10, source_lease="lease-a", candidate="cand-1", worker="w1", epoch=3,
              endpoint="http://h:1/m", expires_at=100.0, max_playback_rate=1.0)
    rx = {"owner": "rx-1", "position": 10.0, "ranges": [(0, 25), (25, 45)], "received_at": 9.0}
    ev = uh.collect_evidence(rx, 10.0, **kw)
    assert ev is not None and ev.contiguous_buffer_s == 35.0
    h = uh.commit(uh.ready(uh.prepare(uh.Handoff(), ev, 10.0, 20.0), ev, 10.5), ev, 11.0)
    assert h.state == uh.COMMITTED
    assert uh.collect_evidence(dict(rx, received_at=1.0), 10.0, **kw) is None  # stale
    assert uh.collect_evidence(dict(rx, received_at=50.0), 10.0, **kw) is None  # future
    assert uh.collect_evidence(None, 10.0, **kw) is None
    gap = uh.collect_evidence(dict(rx, ranges=[(0, 12), (30, 60)]), 10.0, **kw)
    assert gap.contiguous_buffer_s == 2.0
    assert uh.prepare(uh.Handoff(), gap, 10.0, 20.0).state == uh.PREPARING
    assert uh.ready(uh.prepare(uh.Handoff(), gap, 10.0, 20.0), gap, 10.5).reason == "buffer_short"
    bad = uh.collect_evidence(dict(rx, owner=None), 10.0, **kw)
    assert uh.prepare(uh.Handoff(), bad, 10.0, 20.0).reason == "invalid_prepare"


def _receipt_evidence(received_at, now, *, max_age_s=5.0, expires_at=100.0, max_playback_rate=1.0):
    receipt = {"owner": "rx-1", "position": 10.0, "ranges": [(0, 45)],
               "received_at": received_at}
    return uh.collect_evidence(receipt, now, process_id=10, source_lease="lease-a",
                               candidate="cand-1", worker="w1", epoch=3,
                               endpoint="http://h:1/m", expires_at=expires_at,
                               max_age_s=max_age_s, max_playback_rate=max_playback_rate)


@pytest.mark.parametrize("phase", ["ready", "commit"])
def test_collected_receipt_cannot_outlive_freshness_at_transition(phase):
    ev = _receipt_evidence(9.0, 10.0)
    prepared = uh.prepare(uh.Handoff(), ev, 10.0, 20.0)
    assert prepared.state == uh.PREPARING
    if phase == "ready":
        result = uh.ready(prepared, ev, 14.0)
    else:
        ready = uh.ready(prepared, ev, 11.0)
        assert ready.state == uh.READY
        result = uh.commit(ready, ev, 14.0)
    assert result.state == uh.ABORTED
    assert result.reason == "receipt_stale_or_uncertain" and result.rollback_required


def test_fresh_receipt_renews_delivery_proof_not_authority():
    ev = _receipt_evidence(9.0, 10.0, expires_at=20.0)
    prepared = uh.prepare(uh.Handoff(), ev, 10.0, 20.0)
    fresh = _receipt_evidence(14.0, 15.0, expires_at=100.0)
    ready = uh.ready(prepared, fresh, 15.0)
    assert ready.state == uh.READY
    assert ready.bound.expires_at == 20.0
    assert uh.commit(ready, fresh, 16.0).state == uh.COMMITTED
    newer = _receipt_evidence(19.0, 20.0)
    assert uh.commit(ready, newer, 20.0).reason == "evidence_expired"


def test_receipt_downgrade_regression_and_deadline_extension_refused():
    ev = _receipt_evidence(9.0, 10.0)
    h = uh.ready(uh.prepare(uh.Handoff(), ev, 10.0, 20.0), ev, 11.0)
    assert h.state == uh.READY
    assert uh.commit(h, replace(ev, receipt_at=None, receipt_deadline=None, max_playback_rate=None), 11.0).reason == "receipt_missing"
    assert uh.commit(h, _receipt_evidence(8.0, 11.0), 11.0).reason == "receipt_regressed"
    assert uh.commit(h, _receipt_evidence(9.0, 11.0, max_age_s=30.0), 11.0).reason == "receipt_deadline_extended"


@pytest.mark.parametrize("received,now,age", [(0.0, 5.0, 5.0), (-1.0, 0.0, 5.0),
                                               (10.0, 10.0, 0.0), (10.0, 10.0, float("inf"))])
def test_collector_rejects_invalid_or_expired_receipt_deadline(received, now, age):
    assert _receipt_evidence(received, now, max_age_s=age) is None


def test_same_clock_ready_retry_records_newer_receipt():
    ev = _receipt_evidence(9.0, 10.0)
    h = uh.ready(uh.prepare(uh.Handoff(), ev, 10.0, 20.0), ev, 11.0)
    fresh = _receipt_evidence(10.0, 11.0)
    refreshed = uh.ready(h, fresh, 11.0)
    assert refreshed.bound.receipt_at == 10.0
    assert uh.ready(refreshed, fresh, 11.0) is refreshed
    assert uh.commit(refreshed, ev, 11.0).reason == "receipt_regressed"


@pytest.mark.parametrize("rate", [None, False, 0, 0.5, -1, float("nan"), float("inf"), "2"])
def test_receipt_requires_verified_playback_rate_bound(rate):
    assert _receipt_evidence(9.0, 10.0, max_playback_rate=rate) is None


@pytest.mark.parametrize("rate", [1.0, 2.0])
def test_ready_and_commit_deduct_receipt_age_from_wall_time_buffer(rate):
    ev = _receipt_evidence(10.0, 10.0, max_playback_rate=rate)
    budget = ev.contiguous_buffer_s / rate - 2.0
    p = uh.prepare(uh.Handoff(), ev, 10.0, budget)
    assert uh.ready(p, ev, 12.0).state == uh.READY  # exact boundary
    assert uh.ready(p, ev, 12.01).reason == "buffer_short"
    h = uh.ready(p, ev, 11.0)
    assert uh.commit(h, ev, 12.01).reason == "buffer_short"
    fresh = _receipt_evidence(12.0, 12.0, max_playback_rate=rate)
    assert uh.commit(h, fresh, 12.01).state == uh.COMMITTED


def test_rate_bound_change_and_same_receipt_inflation_require_reprepare():
    ev = _receipt_evidence(10.0, 10.0, max_playback_rate=2.0)
    h = uh.ready(uh.prepare(uh.Handoff(), ev, 10.0, 10.0), ev, 11.0)
    assert h.state == uh.READY
    changed = _receipt_evidence(11.0, 11.0, max_playback_rate=1.0)
    assert uh.commit(h, changed, 11.0).reason == "playback_rate_bound_changed"
    assert uh.commit(h, replace(ev, contiguous_buffer_s=100.0), 11.0).reason == "receipt_buffer_increased"
    assert uh.interrupt(h, "rate_change").reason == "rate_change"


def test_commit_never_extends_original_authority_deadline():
    ev = _receipt_evidence(10.0, 10.0, expires_at=20.0)
    h = uh.ready(uh.prepare(uh.Handoff(), ev, 10.0, 10.0), ev, 11.0)
    fresh = _receipt_evidence(12.0, 12.0, expires_at=100.0)
    committed = uh.commit(h, fresh, 12.0)
    assert committed.state == uh.COMMITTED and committed.bound.expires_at == 20.0


@pytest.mark.parametrize("phase", ["prepare", "ready", "commit"])
@pytest.mark.parametrize("missing", [None, {}, False])
def test_missing_receiver_proof_is_controlled_abort(phase, missing):
    if phase == "prepare":
        h = uh.prepare(uh.Handoff(), missing, 2.0, 20.0)
        assert h.reason == "invalid_prepare" and not h.rollback_required
    else:
        prior = prepared() if phase == "ready" else uh.ready(prepared(), EV, 2.0)
        h = getattr(uh, phase)(prior, missing, 3.0)
        assert h.reason == "evidence_missing" and h.rollback_required
        assert getattr(uh, phase)(h, EV, 4.0) is h
        assert not uh.rollback(h).rollback_required
    assert h.state == uh.ABORTED


@pytest.mark.parametrize("phase", ["ready", "commit"])
@pytest.mark.parametrize("bound", [None, {}, replace(EV, sources_required=0)])
def test_corrupt_bound_proof_aborts_without_exception(phase, bound):
    prior = prepared() if phase == "ready" else uh.ready(prepared(), EV, 2.0)
    h = getattr(uh, phase)(replace(prior, bound=bound), EV, 3.0)
    assert h.state == uh.ABORTED and h.rollback_required
    assert h.reason == ("bound_evidence_uncertain" if isinstance(bound, uh.Evidence)
                        else "bound_evidence_missing")


@pytest.mark.parametrize("phase", ["ready", "commit"])
@pytest.mark.parametrize("observation", [float("nan"), float("inf"), None, -1.0])
def test_corrupt_observation_clock_aborts(phase, observation):
    prior = prepared() if phase == "ready" else uh.ready(prepared(), EV, 2.0)
    h = getattr(uh, phase)(replace(prior, observed_at=observation), EV, 3.0)
    assert h.state == uh.ABORTED and h.reason == "bound_evidence_uncertain"
    assert h.rollback_required


def test_actual_collector_loss_and_fresh_replacement_at_commit():
    first = _receipt_evidence(9.0, 10.0, expires_at=30.0)
    h = uh.ready(uh.prepare(uh.Handoff(), first, 10.0, 20.0), first, 11.0)
    assert h.state == uh.READY
    missing = _receipt_evidence(9.0, 15.0)
    assert missing is None
    failed = uh.commit(h, missing, 15.0)
    assert failed.reason == "evidence_missing" and failed.rollback_required
    fresh = _receipt_evidence(14.0, 15.0, expires_at=100.0)
    committed = uh.commit(h, fresh, 15.0)
    assert committed.state == uh.COMMITTED and committed.bound.expires_at == 30.0
    assert uh.commit(committed, None, 16.0) is committed
