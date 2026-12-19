"""Durable gatekeeper store and CI_BLOCKED publishers with a fake GitHub."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "ci"))
import promotion_github as pg
import promotion_state as ps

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


# ------------------------------------------------------------- workflow CLI

def run(gh, *argv):
    return pg.main(["--repo", REPO, *argv], api=gh)


def lanes(**kw):
    base = {"regressions": "success", "verify": "success",
            "browser": "success", "strict-release": "success"}
    base.update(kw)
    return [x for k, v in base.items() for x in ("--lane", f"{k}={v}")]


def test_cli_admit_publishes_then_queues_second(gh, capsys):
    assert run(gh, "admit", "--sha", A, "--version", "2.7.759", "--run-url", "https://x/r/1") == 0
    assert capsys.readouterr().out.strip().endswith("admitted=true")
    assert run(gh, "admit", "--sha", B, "--version", "2.7.760") == 0
    assert capsys.readouterr().out.strip().endswith("admitted=false")


def test_cli_conclude_success_releases_and_resolves_blocker(gh):
    m = machine(gh)
    m.request(A, "2.7.759")
    m.record_failure(A, "timeout", lane="l")
    m.begin_recovery(B, "2.7.760", authorised_by="o", mode="fix")
    assert run(gh, "conclude", "--sha", B, "--promote", "success", *lanes()) == 0
    assert machine(gh).status()["state"] == ps.IDLE
    assert all(i["state"] == "closed" for i in gh.issues.values() if i["title"] == "CI_BLOCKED")


@pytest.mark.parametrize("bad,kind", [("failure", "test_failure"),
                                      ("cancelled", "cancelled"),
                                      ("skipped", "missing_evidence")])
def test_cli_conclude_latches_on_any_non_success_lane(gh, bad, kind):
    machine(gh).request(A, "2.7.759")
    assert run(gh, "conclude", "--sha", A, "--promote", "skipped", *lanes(verify=bad)) == 0
    st = machine(gh).status()
    assert st["state"] == ps.LATCHED
    assert st["blocker"]["failure"]["kind"] == kind and st["blocker"]["failure"]["lane"] == "verify"
    assert len([i for i in gh.issues.values() if i["title"] == "CI_BLOCKED"]) == 1


def test_cli_conclude_can_keep_status_without_creating_legacy_blocker_ticket(gh):
    assert run(gh, "admit", "--sha", A, "--version", "2.7.759") == 0
    assert run(gh, "conclude", "--sha", A, "--promote", "failure",
               "--no-blocker-ticket", *lanes()) == 0

    status = machine(gh).status()
    assert status["state"] == ps.LATCHED
    assert status["blocker"]["ticket"] is None
    assert not [i for i in gh.issues.values() if i["title"] == "CI_BLOCKED"]
    gate_status = next(i for i in gh.issues.values()
                       if pg.GATEKEEPER_LABEL in i["labels"])
    assert "LATCHED" in gate_status["body"] and A in gate_status["body"]


def test_cli_conclude_latches_when_promoter_recorded_red_or_failed(gh):
    machine(gh).request(A, "2.7.759")
    assert run(gh, "conclude", "--sha", A, "--promote", "success", "--red-recorded", "true", *lanes()) == 0
    assert machine(gh).status()["state"] == ps.LATCHED


def test_cli_conclude_promote_failure_latches_and_replay_is_idempotent(gh):
    machine(gh).request(A, "2.7.759")
    for _ in range(2):
        assert run(gh, "conclude", "--sha", A, "--promote", "failure", *lanes()) == 0
    assert machine(gh).status()["blocker"]["diagnostics"] == []
    assert len([i for i in gh.issues.values() if i["title"] == "CI_BLOCKED"]) == 1


def test_cli_conclude_success_replay_after_release_is_noop(gh):
    machine(gh).request(A, "2.7.759")
    assert run(gh, "conclude", "--sha", A, "--promote", "success", *lanes()) == 0
    assert run(gh, "conclude", "--sha", A, "--promote", "success", *lanes()) == 0
    assert machine(gh).status()["state"] == ps.IDLE


def test_cli_admit_while_latched_is_held_and_requires_no_timer(gh, capsys):
    m = machine(gh)
    m.request(A, "2.7.759")
    m.record_failure(A, "timeout", lane="l")
    run(gh, "admit", "--sha", B, "--version", "2.7.760")
    assert capsys.readouterr().out.strip().endswith("admitted=false")


def test_pull_push_bridge_files_and_keep_state_and_decisions_independent(gh, tmp_path):
    machine(gh).request(A, "2.7.759")
    d = tmp_path / "s"
    assert run(gh, "pull", "--dir", str(d)) == 0
    state = json.loads((d / "promotion-state.json").read_text())
    assert state["state"] == ps.RESERVED and not (d / "decisions.json").exists()
    (d / "decisions.json").write_text(json.dumps({"x": 1}))
    state["state"] = ps.IDLE  # what the promoter does on release
    state["snapshot"] = None
    (d / "promotion-state.json").write_text(json.dumps(state))
    assert run(gh, "push", "--dir", str(d)) == 0
    assert machine(gh).status()["state"] == ps.IDLE
    again = tmp_path / "t"
    run(gh, "pull", "--dir", str(again))
    assert json.loads((again / "decisions.json").read_text()) == {"x": 1}
    machine(gh).request(B, "2.7.760")  # state write must not drop decisions
    run(gh, "pull", "--dir", str(again))
    assert json.loads((again / "decisions.json").read_text()) == {"x": 1}


def test_push_refuses_garbage(gh, tmp_path):
    machine(gh).request(A, "2.7.759")
    (tmp_path / "promotion-state.json").write_text("{nope")
    with pytest.raises(ValueError):
        run(gh, "push", "--dir", str(tmp_path))
    assert machine(gh).status()["state"] == ps.RESERVED


@pytest.mark.parametrize("tail", [
    "<!-- promotion-decisions:begin\n{}",
    "<!-- promotion-decisions:begin\n\npromotion-decisions:end -->",
    "<!-- promotion-decisions:begin\n{}\npromotion-decisions:end -->\nextra",
])
def test_corrupt_decisions_block_cannot_hide_a_latched_state(gh, tail):
    m = machine(gh)
    m.request(A, "2.7.759")
    m.record_failure(A, "timeout", lane="linux")
    n = next(k for k, i in gh.issues.items() if pg.GATEKEEPER_LABEL in i["labels"])
    gh.issues[n]["body"] += "\n" + tail
    before = gh.issues[n]["body"]
    with pytest.raises(ps.StateError):
        machine(gh).request(B, "2.7.760")
    assert gh.issues[n]["body"] == before


def _junit(directory: Path, name: str, failing: tuple = (), passing: tuple = ("ok",)):
    directory.mkdir(parents=True)
    cases = "".join(f'<testcase classname="t.mod" name="{n}"/>' for n in passing)
    cases += "".join(f'<testcase classname="t.mod" name="{n}"><failure/></testcase>' for n in failing)
    (directory / name).write_text(f"<testsuite>{cases}</testsuite>")


def test_failing_ids_are_collected_per_lane_and_ignore_bad_reports(tmp_path):
    _junit(tmp_path / f"browser-piece-{A}.1.8", "j.xml", failing=("test_row[320]",))
    _junit(tmp_path / f"regressions-{A}-ubuntu", "j.xml", failing=("test_a", "test_a"))
    _junit(tmp_path / f"verify-{A}-py3.10", "j.xml")
    _junit(tmp_path / f"visual-gallery-{A}.1.1", "j.xml", failing=("ignored",))
    (tmp_path / f"verify-{A}-py3.10" / "broken.xml").write_text("<testsuite>")
    assert pg.failing_ids(str(tmp_path)) == {"browser": ["t.mod::test_row[320]"],
                                             "regressions": ["t.mod::test_a"]}
    assert pg.failing_ids(str(tmp_path / "missing")) == {}


def test_conclude_records_failing_ids_only_for_test_failures(gh):
    machine(gh).request(A, "2.7.759")
    m = machine(gh)
    result = pg.conclude(m, A, {"browser": "failure", "verify": "cancelled"}, "skipped",
                         test_ids={"browser": ["t.mod::x"], "verify": ["t.mod::y"]})
    assert result == "latched"
    diags = {d["lane"]: d["test_ids"] for d in machine(gh).status()["blocker"]["diagnostics"]}
    failure = machine(gh).status()["blocker"]["failure"]
    assert failure["lane"] == "browser" and failure["test_ids"] == ["t.mod::x"]
    assert diags.get("verify", []) == []


def _job(name, *steps, conclusion="failure"):
    return {"name": name, "conclusion": conclusion,
            "steps": [{"name": n, "conclusion": c} for n, c in steps]}


INSTALL = "Install headless Chromium and its system packages"


def test_install_only_browser_failures_are_infrastructure_but_mixed_ones_are_not():
    outage = _job("Browser shard (7)", (INSTALL, "failure"))
    real = _job("Browser shard (8)", ("Run one complete partition of browser journeys", "failure"))
    ok = _job("Browser shard (1)", conclusion="success")
    assert pg.infra_lanes([outage, ok]) == {"browser"}
    assert pg.infra_lanes([outage, real]) == set()          # a real test failure keeps the lane red
    assert pg.infra_lanes([_job("Browser shard (7)")]) == set()   # no step detail: no claim
    assert pg.infra_lanes([_job("Verify / x", (INSTALL, "failure"))]) == set()


def test_conclude_marks_install_outage_as_missing_evidence_not_test_failure(gh):
    machine(gh).request(A, "2.7.759")
    pg.conclude(machine(gh), A, {"browser": "failure"}, "skipped", infra={"browser"},
                test_ids={"browser": ["t::x"]})
    failure = machine(gh).status()["blocker"]["failure"]
    assert failure["kind"] == "missing_evidence" and failure["test_ids"] == []


def test_read_jobs_tolerates_paginated_and_broken_files(tmp_path):
    good = tmp_path / "j.json"
    good.write_text(json.dumps([{"jobs": [{"name": "a"}]}, {"jobs": [{"name": "b"}]}]))
    assert [j["name"] for j in pg._read_jobs(str(good))] == ["a", "b"]
    assert pg._read_jobs(str(tmp_path / "none")) == []


def test_failure_id_overflow_never_becomes_a_partial_recovery_receipt(tmp_path):
    _junit(tmp_path / f"verify-{A}-linux", "j.xml",
           failing=tuple(f"test_{i}" for i in range(pg._MAX_IDS + 1)))
    assert pg.failing_ids(str(tmp_path)) == {"verify": []}


def test_exact_failure_id_budget_retains_complete_inventory(tmp_path):
    ids = tuple(f"test_{i}" for i in range(pg._MAX_IDS))
    _junit(tmp_path / f"verify-{A}-linux", "j.xml", failing=ids)
    assert pg.failing_ids(str(tmp_path)) == {"verify": [f"t.mod::{i}" for i in ids]}


@pytest.mark.parametrize("broken", ["<testsuite>", "<not-junit/>",
                                  '<!DOCTYPE testsuite [<!ENTITY x "data">]><testsuite/>'])
def test_malformed_same_lane_report_invalidates_known_failure_subset(tmp_path, broken):
    directory = tmp_path / f"verify-{A}-linux"
    _junit(directory, "j.xml", failing=("test_x",))
    (directory / "z.xml").write_text(broken)
    assert pg.failing_ids(str(tmp_path)) == {"verify": []}
