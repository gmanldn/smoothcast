"""Promotion reservation and failure latch state machine (scripts/ci/promotion_state.py)."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "ci"))
import promotion_state as ps

A, B, C = "a" * 40, "b" * 40, "c" * 40


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        self.t += 1
        return self.t


@pytest.fixture
def path(tmp_path):
    return tmp_path / "state.json"


def machine(path, published=None, tickets=None):
    return ps.PromotionState(
        ps.FileStore(path), clock=Clock(),
        publish=(published.append if published is not None else None),
        ticket=tickets)


def test_fresh_state_is_idle(path):
    m = machine(path)
    assert m.status()["state"] == ps.IDLE
    assert not path.exists()


def test_admission_reserves_pins_and_publishes_before_returning(path):
    published = []
    m = machine(path, published)
    r = m.request(A, "2.7.759", run_url="https://x/run/1")
    assert r.admitted and r.state == ps.RESERVED
    st = published[-1]
    assert st["state"] == ps.RESERVED
    assert (st["sha"], st["version"], st["run_url"]) == (A, "2.7.759", "https://x/run/1")
    assert st["message"] == (
        "Promotion testing in progress. Wait for promotion CI. "
        "Fast checks and merges to develop remain open.")


def test_publish_failure_does_not_admit(path):
    def boom(_status):
        raise OSError("down")
    m = ps.PromotionState(ps.FileStore(path), clock=Clock(), publish=boom)
    with pytest.raises(OSError):
        m.request(A, "2.7.759")
    assert machine(path).status()["state"] == ps.IDLE


def test_replay_is_idempotent_and_other_requests_queue(path):
    m = machine(path)
    m.request(A, "2.7.759")
    again = m.request(A, "2.7.759")
    assert again.admitted and not again.queued
    other = m.request(B, "2.7.760")
    assert not other.admitted and other.queued
    m.enqueue("optional:browser", kind="optional")
    m.enqueue("optional:browser", kind="optional")
    st = m.status()
    assert st["sha"] == A and st["version"] == "2.7.759"
    assert [q["key"] for q in st["queue"]] == [B, "optional:browser"]


def test_develop_merges_cannot_change_admitted_snapshot(path):
    m = machine(path)
    m.request(A, "2.7.759")
    m.observe_develop(B, "2.7.760")
    st = m.status()
    assert (st["sha"], st["version"]) == (A, "2.7.759")
    assert st["latest_develop"] == {"sha": B, "version": "2.7.760"}


def test_conflicting_version_for_same_sha_is_refused(path):
    m = machine(path)
    m.request(A, "2.7.759")
    with pytest.raises(ps.StateError):
        m.request(A, "2.7.800")


def test_state_survives_restart(path):
    machine(path).request(A, "2.7.759")
    m2 = machine(path)
    assert m2.status()["state"] == ps.RESERVED and m2.status()["sha"] == A
    m2.record_failure(A, "test_failure", lane="linux-py312", test_ids=["t::x"],
                      run_url="https://x/run/1", evidence=["https://x/art/1"])
    m3 = machine(path)
    assert m3.status()["state"] == ps.LATCHED


@pytest.mark.parametrize("kind", ["test_failure", "build_failure", "timeout",
                                  "cancelled", "missing_evidence"])
def test_every_blocking_kind_latches(path, kind):
    m = machine(path)
    m.request(A, "2.7.759")
    m.record_failure(A, kind, lane="l")
    assert m.status()["state"] == ps.LATCHED
    assert m.status()["blocker"]["failure"]["kind"] == kind


def test_unknown_kind_or_wrong_sha_rejected(path):
    m = machine(path)
    m.request(A, "2.7.759")
    with pytest.raises(ps.StateError):
        m.record_failure(A, "flaky", lane="l")
    with pytest.raises(ps.StateError):
        m.record_failure(B, "timeout", lane="l")
    assert m.status()["state"] == ps.RESERVED


def test_failure_without_admission_is_refused(path):
    with pytest.raises(ps.StateError):
        machine(path).record_failure(A, "timeout", lane="l")


def test_failure_replay_idempotent_later_lanes_are_diagnostics(path):
    m = machine(path)
    m.request(A, "2.7.759")
    m.record_failure(A, "test_failure", lane="l1", test_ids=["t1"], run_url="r")
    m.record_failure(A, "test_failure", lane="l1", test_ids=["t1"], run_url="r")
    m.record_failure(A, "timeout", lane="l2", run_url="r")
    b = m.status()["blocker"]
    assert b["failure"]["lane"] == "l1"
    assert [d["lane"] for d in b["diagnostics"]] == ["l2"]


def test_latched_blocks_new_cycles_and_develop_change_does_not_unlatch(path):
    m = machine(path)
    m.request(A, "2.7.759")
    m.record_failure(A, "timeout", lane="l")
    m.observe_develop(B, "2.7.760")
    r = m.request(B, "2.7.760")
    assert not r.admitted and r.queued and r.state == ps.LATCHED
    m2 = machine(path)  # restart, tick
    m2.tick()
    assert m2.status()["state"] == ps.LATCHED
    assert not m2.request(C, "2.7.761").admitted


def test_no_time_based_expiry(path):
    m = machine(path)
    m.request(A, "2.7.759")
    m.record_failure(A, "timeout", lane="l")
    m._clock = lambda: 1e12  # far future
    m.tick()
    assert m.status()["state"] == ps.LATCHED
    assert not m.request(B, "2.7.760").admitted


def test_one_ticket_created_then_reused(path):
    calls = []

    def ticket(spec, existing):
        calls.append((spec, existing))
        return 77

    published = []
    m = machine(path, published, ticket)
    m.request(A, "2.7.759", run_url="r1")
    m.record_failure(A, "test_failure", lane="l", test_ids=["t::a"],
                     run_url="r1", evidence=["e1"], owner="agent-x")
    spec, existing = calls[-1]
    assert existing is None and spec["title"] == "CI_BLOCKED" and spec["priority"] == "P0"
    assert spec["sha"] == A and spec["version"] == "2.7.759"
    assert spec["lane"] == "l" and spec["test_ids"] == ["t::a"]
    assert spec["evidence"] == ["e1"] and spec["owner"] == "agent-x" and spec["run_url"] == "r1"
    assert published[-1]["blocker"]["ticket"] == 77
    m.sync_blocker()
    assert calls[-1][1] == 77
    assert machine(path, tickets=ticket).status()["blocker"]["ticket"] == 77


def test_ticket_io_failure_keeps_latch_and_retries_idempotently(path):
    state = {"fail": True}
    seen = []

    def ticket(spec, existing):
        seen.append(existing)
        if state["fail"]:
            raise OSError("api down")
        return 5

    m = machine(path, tickets=ticket)
    m.request(A, "2.7.759")
    m.record_failure(A, "timeout", lane="l")
    assert m.status()["state"] == ps.LATCHED
    assert m.status()["blocker"]["ticket"] is None
    state["fail"] = False
    m2 = machine(path, tickets=ticket)
    m2.tick()  # a scheduled tick completes the publication, never unlatches
    assert m2.status()["blocker"]["ticket"] == 5
    assert m2.status()["state"] == ps.LATCHED


def test_recovery_attempt_reuses_ticket_and_failure_returns_to_hold(path):
    m = machine(path, tickets=lambda spec, existing: 9)
    m.request(A, "2.7.759")
    m.record_failure(A, "test_failure", lane="l")
    with pytest.raises(ps.StateError):
        m.begin_recovery(B, "2.7.760", authorised_by="", mode="fix")
    r = m.begin_recovery(B, "2.7.760", authorised_by="owner", mode="fix",
                         run_url="r2")
    assert r.admitted and m.status()["state"] == ps.LATCHED
    assert m.status()["recovery"]["sha"] == B
    # replay is idempotent; a second different attempt is refused
    assert m.begin_recovery(B, "2.7.760", authorised_by="owner", mode="fix").admitted
    with pytest.raises(ps.StateError):
        m.begin_recovery(C, "2.7.761", authorised_by="owner", mode="fix")
    m.record_failure(B, "test_failure", lane="l2")
    st = m.status()
    assert st["state"] == ps.LATCHED and st["recovery"] is None
    assert st["blocker"]["ticket"] == 9 and st["blocker"]["attempts"] == 2


def test_recovery_mode_validated(path):
    m = machine(path)
    m.request(A, "2.7.759")
    m.record_failure(A, "timeout", lane="l")
    with pytest.raises(ps.StateError):
        m.begin_recovery(B, "2.7.760", authorised_by="o", mode="whatever")


def test_release_after_reserved_success_returns_idle_with_queue_kept(path):
    m = machine(path)
    m.request(A, "2.7.759")
    m.request(B, "2.7.760")
    res = m.release(A)
    assert res.state == ps.IDLE
    assert m.status()["queue"][0]["key"] == B
    assert m.release(A).state == ps.IDLE  # idempotent replay


def test_release_from_recovery_reports_blocker_to_resolve(path):
    m = machine(path, tickets=lambda s, e: 9)
    m.request(A, "2.7.759")
    m.record_failure(A, "timeout", lane="l")
    m.begin_recovery(B, "2.7.760", authorised_by="o", mode="fix")
    res = m.release(B)
    assert res.state == ps.IDLE and res.resolved_ticket == 9
    assert m.status()["blocker"] is None
    assert m.release(B).state == ps.IDLE


def test_release_refuses_while_latched_without_recovery_or_wrong_sha(path):
    m = machine(path)
    m.request(A, "2.7.759")
    with pytest.raises(ps.StateError):
        m.release(B)
    m.record_failure(A, "timeout", lane="l")
    with pytest.raises(ps.StateError):
        m.release(A)


def test_corrupt_state_fails_closed(path):
    path.write_text("{not json")
    with pytest.raises(ps.StateError):
        machine(path).status()
    path.write_text(json.dumps({"schema": 1, "state": "BOGUS"}))
    with pytest.raises(ps.StateError):
        machine(path).status()


def test_atomic_write_leaves_no_temp_files(path):
    m = machine(path)
    m.request(A, "2.7.759")
    assert [p.name for p in path.parent.iterdir()] == ["state.json"]


def test_sha_and_version_validated(path):
    m = machine(path)
    with pytest.raises(ps.StateError):
        m.request("abc", "2.7.759")
    with pytest.raises(ps.StateError):
        m.request(A, "not-a-version")


def test_cli_roundtrip(path, capsys):
    base = ["--state", str(path)]
    assert ps.main(base + ["admit", "--sha", A, "--version", "2.7.759"]) == 0
    assert json.loads(capsys.readouterr().out)["state"] == ps.RESERVED
    assert ps.main(base + ["fail", "--sha", A, "--kind", "timeout", "--lane", "l"]) == 0
    capsys.readouterr()
    assert ps.main(base + ["admit", "--sha", B, "--version", "2.7.760"]) == 3  # held

def test_held_promotion_burst_coalesces_and_preserves_optional_work(path):
    m = machine(path)
    m.request(A, "2.7.759")
    m.record_failure(A, "test_failure", "browser")
    m.enqueue("optional:browser", kind="optional")
    for version in range(760, 1060):
        assert not m.request(f"{version:040x}", f"2.7.{version}").admitted
    newer = f"{1059:040x}"
    fresh = machine(path)
    fresh.request(B, "2.7.760")  # delayed tick after restart
    status = fresh.status()
    assert status["state"] == ps.LATCHED
    assert status["blocker"]["sha"] == A and status["recovery"] is None
    assert [(q["key"], q["kind"]) for q in status["queue"]] == [
        (newer, "promotion"), ("optional:browser", "optional")]
    assert status["latest_develop"] == {"sha": newer, "version": "2.7.1059"}


def test_legacy_queue_compacted_and_recovery_prunes_only_superseded(path):
    m = machine(path)
    m.request(A, "2.7.759")
    m.record_failure(A, "test_failure", "browser")
    m.enqueue("optional:one", kind="optional")
    for version in range(760, 765):
        m.enqueue(f"{version:040x}")
    m.request(B, "2.7.765")
    m.begin_recovery(B, "2.7.765", "owner", "fix")
    m.request(C, "2.7.766")
    assert m.release(B).state == ps.IDLE
    assert [q["key"] for q in m.status()["queue"]] == [C, "optional:one"]
    m.request(C, "2.7.766")
    m.release(C)
    assert [q["key"] for q in m.status()["queue"]] == ["optional:one"]


def test_same_version_different_sha_does_not_corrupt_pending_snapshot(path):
    m = machine(path)
    m.request(A, "2.7.759")
    m.request(B, "2.7.760")
    before = m.status()
    with pytest.raises(ps.StateError):
        m.request(C, "2.7.760")
    assert m.status() == before


@pytest.mark.parametrize("other", [None, "", "https://x/run/2"])
def test_same_sha_different_workflow_cannot_inherit_reservation(path, other):
    machine(path).request(A, "2.7.759", run_url="https://x/run/1")
    before = path.read_bytes()
    fresh = machine(path)
    with pytest.raises(ps.StateError, match="another workflow run"):
        fresh.request(A, "2.7.759", run_url=other)
    assert path.read_bytes() == before
    assert fresh.request(A, "2.7.759", run_url="https://x/run/1").admitted


@pytest.mark.parametrize("mode", ["fix", "infra_retry"])
@pytest.mark.parametrize("other", [None, "https://x/run/3"])
def test_recovery_run_identity_cannot_be_inherited(path, mode, other):
    m = machine(path)
    m.request(A, "2.7.759", run_url="https://x/run/1")
    m.record_failure(A, "timeout", "verify", run_url="https://x/run/1")
    sha, version = (B, "2.7.760") if mode == "fix" else (A, "2.7.759")
    m.begin_recovery(sha, version, "owner", mode, run_url="https://x/run/2")
    before = path.read_bytes()
    fresh = machine(path)
    with pytest.raises(ps.StateError, match="another workflow run"):
        fresh.request(sha, version, run_url=other)
    with pytest.raises(ps.StateError, match="another version"):
        fresh.request(sha, "2.7.999", run_url="https://x/run/2")
    assert path.read_bytes() == before
    assert fresh.request(sha, version, run_url="https://x/run/2").admitted


def test_anonymous_reservation_cannot_be_claimed_by_a_dispatch(path):
    m = machine(path)
    m.request(A, "2.7.759")
    before = path.read_bytes()
    with pytest.raises(ps.StateError, match="another workflow run"):
        m.request(A, "2.7.759", run_url="https://x/run/1")
    assert path.read_bytes() == before
    # The trusted set_run transition may attach an identity once.
    m.set_run("https://x/run/1")
    assert machine(path).request(A, "2.7.759", run_url="https://x/run/1").admitted


def test_set_run_cannot_replace_or_remove_a_pinned_identity(path):
    m = machine(path)
    m.request(A, "2.7.759", run_url="https://x/run/1")
    before = path.read_bytes()
    m.set_run("https://x/run/1")
    for other in ("https://x/run/2", "", None):
        with pytest.raises(ps.StateError):
            m.set_run(other)
    assert path.read_bytes() == before
