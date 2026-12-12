"""Durable gatekeeper store and CI_BLOCKED publishers with a fake GitHub."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "ci"))
import promotion_github as pg  # noqa: E402
import promotion_state as ps  # noqa: E402

A, B = "a" * 40, "b" * 40
REPO = "o/r"


class FakeGitHub:
    """Minimal issues API: list/get/create/patch."""

    def __init__(self):
        self.issues = {}
        self.calls = []
        self.fail_next = None

    def __call__(self, path, method="GET", payload=None, ok_missing=False):
        self.calls.append((method, path))
        if self.fail_next:
            err, self.fail_next = self.fail_next, None
            raise err
        base = f"repos/{REPO}/issues"
        if method == "GET" and path.startswith(base + "?"):
            labels = path.split("labels=")[1].split("&")[0]
            return [dict(i, number=n) for n, i in self.issues.items()
                    if labels in i["labels"]
                    and ("state=all" in path or i["state"] == "open")]
        if method == "GET":
            n = int(path.rsplit("/", 1)[1])
            return dict(self.issues[n], number=n)
        if method == "POST":
            n = len(self.issues) + 100
            self.issues[n] = {"title": payload["title"], "body": payload["body"],
                              "labels": list(payload.get("labels", [])), "state": "open"}
            return {"number": n}
        if method == "PATCH":
            n = int(path.rsplit("/", 1)[1])
            self.issues[n].update(payload)
            return {"number": n}
        raise AssertionError((method, path))


@pytest.fixture
def gh():
    return FakeGitHub()


def gatekeeper(gh):
    return pg.Gatekeeper(gh, REPO)


def machine(gh, clock=lambda: 1.0):
    g = gatekeeper(gh)
    return ps.PromotionState(g.store, clock=clock, publish=g.publish,
                             ticket=pg.blocker_publisher(gh, REPO))


def test_gatekeeper_issue_created_once_and_found_again(gh):
    gatekeeper(gh).store.read()
    gatekeeper(gh).store.read()
    assert len([i for i in gh.issues.values() if pg.GATEKEEPER_LABEL in i["labels"]]) == 1


def test_state_survives_new_runner(gh):
    machine(gh).request(A, "2.7.759", run_url="https://x/runs/1")
    fresh = machine(gh)
    st = fresh.status()
    assert st["state"] == ps.RESERVED and st["sha"] == A


def test_status_message_visible_in_issue_before_return(gh):
    machine(gh).request(A, "2.7.759", run_url="https://x/runs/1")
    body = next(i["body"] for i in gh.issues.values() if pg.GATEKEEPER_LABEL in i["labels"])
    assert ps.MESSAGE in body and A in body and "2.7.759" in body and "https://x/runs/1" in body


def test_publish_does_not_clobber_state_and_vice_versa(gh):
    m = machine(gh)
    m.request(A, "2.7.759")
    m.enqueue("optional:x", kind="optional")
    assert machine(gh).status()["queue"][0]["key"] == "optional:x"
    assert machine(gh).status()["state"] == ps.RESERVED


def test_one_blocker_ticket_created_then_updated(gh):
    m = machine(gh)
    m.request(A, "2.7.759", run_url="https://x/runs/1")
    m.record_failure(A, "test_failure", lane="linux", test_ids=["t::a"],
                     run_url="https://x/runs/1", evidence=["https://x/art"], owner="alice")
    m.begin_recovery(B, "2.7.760", authorised_by="o", mode="fix")
    m.record_failure(B, "timeout", lane="mac", run_url="https://x/runs/2")
    tickets = [i for i in gh.issues.values() if i["title"] == "CI_BLOCKED"]
    assert len(tickets) == 1
    t = tickets[0]
    assert "P0" in t["labels"] and B in t["body"] and "mac" in t["body"]
    assert machine(gh).status()["blocker"]["ticket"] is not None


def test_lost_ticket_reference_reuses_open_ticket_instead_of_duplicating(gh):
    pub = pg.blocker_publisher(gh, REPO)
    spec = {"title": "CI_BLOCKED", "priority": "P0", "sha": A, "version": "2.7.759",
            "run_url": None, "lane": "l", "kind": "timeout", "test_ids": [],
            "evidence": [], "diagnostics": [], "attempts": 1, "owner": None}
    n1 = pub(spec, None)
    n2 = pub(spec, None)
    assert n1 == n2
    assert len([i for i in gh.issues.values() if i["title"] == "CI_BLOCKED"]) == 1


def test_ticket_body_is_sanitised_to_allowed_fields(gh):
    pub = pg.blocker_publisher(gh, REPO)
    spec = {"title": "CI_BLOCKED", "priority": "P0", "sha": A, "version": "2.7.759",
            "run_url": "https://x/runs/1", "lane": "l", "kind": "timeout",
            "test_ids": ["t::a"], "evidence": ["https://x/e", "/home/private/log"],
            "diagnostics": [], "attempts": 1, "owner": "alice", "secret": "TOKEN123"}
    n = pub(spec, None)
    body = gh.issues[n]["body"]
    assert "TOKEN123" not in body and "/home/private" not in body
    assert "https://x/e" in body


def test_resolve_closes_ticket(gh):
    pub = pg.blocker_publisher(gh, REPO)
    spec = {"title": "CI_BLOCKED", "priority": "P0", "sha": A, "version": "2.7.759",
            "run_url": None, "lane": "l", "kind": "timeout", "test_ids": [],
            "evidence": [], "diagnostics": [], "attempts": 1, "owner": None}
    n = pub(spec, None)
    pg.resolve_blocker(gh, REPO, n, sha=B)
    assert gh.issues[n]["state"] == "closed"
    pg.resolve_blocker(gh, REPO, n, sha=B)  # idempotent


def test_store_read_failure_propagates_not_idle(gh):
    m = machine(gh)
    m.request(A, "2.7.759")
    gh.fail_next = OSError("api down")
    with pytest.raises(OSError):
        machine(gh).status()


def test_corrupt_block_fails_closed(gh):
    machine(gh).request(A, "2.7.759")
    n = next(k for k, i in gh.issues.items() if pg.GATEKEEPER_LABEL in i["labels"])
    gh.issues[n]["body"] = gh.issues[n]["body"].replace('"schema": 1', '"schema": ')
    with pytest.raises(ps.StateError):
        machine(gh).status()


def test_latched_state_persists_across_runners_and_ticks(gh):
    m = machine(gh)
    m.request(A, "2.7.759")
    m.record_failure(A, "missing_evidence", lane="l")
    m2 = machine(gh)
    m2.tick()
    assert m2.request(B, "2.7.760").admitted is False
    assert m2.status()["state"] == ps.LATCHED


def test_fresh_gatekeeper_has_explicit_canonical_idle_state(gh):
    import json

    gate = gatekeeper(gh)
    assert json.loads(gate.store.read()) == ps._empty()
    assert machine(gh).status()["state"] == ps.IDLE


@pytest.mark.parametrize("damage", ["empty_body", "start", "end", "duplicate", "empty_block", "trailing"])
def test_damaged_gatekeeper_never_becomes_idle(gh, damage):
    m = machine(gh)
    m.request(A, "2.7.759")
    m.record_failure(A, "timeout", lane="linux")
    n = next(k for k, i in gh.issues.items() if pg.GATEKEEPER_LABEL in i["labels"])
    body = gh.issues[n]["body"]
    damaged = {
        "empty_body": "",
        "start": body.replace(pg._BEGIN, ""),
        "end": body.replace(pg._END, ""),
        "duplicate": body + pg._BEGIN + "{}" + pg._END,
        "empty_block": pg._BEGIN + pg._END,
        "trailing": body + "unexpected text",
    }
    gh.issues[n]["body"] = damaged[damage]
    writes = len([c for c in gh.calls if c[0] != "GET"])
    with pytest.raises(ps.StateError):
        machine(gh).request(B, "2.7.760")
    assert gh.issues[n]["body"] == damaged[damage]
    assert len([c for c in gh.calls if c[0] != "GET"]) == writes


@pytest.mark.parametrize("damage", ["closed", "duplicate", "wrong_title", "saturated"])
def test_gatekeeper_discovery_refuses_ambiguous_or_closed_state(gh, damage):
    machine(gh).request(A, "2.7.759")
    n = next(k for k, i in gh.issues.items() if pg.GATEKEEPER_LABEL in i["labels"])
    if damage == "closed":
        gh.issues[n]["state"] = "closed"
    elif damage == "wrong_title":
        gh.issues[n]["title"] = "Other issue"
    else:
        for i in range(1 if damage == "duplicate" else 9):
            gh.issues[200 + i] = dict(gh.issues[n])
    before = dict(gh.issues)
    with pytest.raises(ps.StateError):
        machine(gh).request(B, "2.7.760")
    assert gh.issues == before


def test_cached_gatekeeper_refuses_closure_between_operations(gh):
    g = gatekeeper(gh)
    g.store.read()
    gh.issues[g._number]["state"] = "closed"
    with pytest.raises(ps.StateError):
        g.store.read()
