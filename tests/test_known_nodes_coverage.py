"""Persistence, validation and conflict-cap coverage for known_nodes (#418)."""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import known_nodes as kn

FP_A, FP_B = "aa:" * 7 + "aa" + "0" * 8, "bb" * 10
ID = "node-one"


class Tick:
    t = 1000.0

    def __call__(self):
        self.t += 1
        return self.t


def disk(path, nodes, version=1):
    path.write_text(json.dumps({"version": version, "nodes": nodes}))
    return path


GOOD = {"fp": FP_A.upper(), "first_seen": 5, "name": "N" * 80}


def test_load_filters_every_malformed_entry(tmp_path):
    nodes = {ID: GOOD, "bad id!": GOOD, "ab": GOOD, "x1234": "not a dict",
             "nofp1": {**GOOD, "fp": None}, "badfp1": {**GOOD, "fp": "zz" * 10}, "shortfp": {**GOOD, "fp": "ab" * 4},
             "inf01": {**GOOD, "first_seen": float("inf")}, "bool1": {**GOOD, "first_seen": True},
             "noname": {**GOOD, "name": 5}, "strseen": {**GOOD, "first_seen": "1"}}
    k = kn.Known(disk(tmp_path / "k.json", nodes))
    assert list(k.nodes) == [ID]
    assert k.nodes[ID] == {"fp": FP_A.lower(), "first_seen": 5, "name": "N" * 60}


def test_load_wrong_version_garbage_and_missing_start_empty(tmp_path):
    assert kn.Known(disk(tmp_path / "v.json", {ID: GOOD}, version=2)).nodes == {}
    (tmp_path / "g.json").write_text("{not json")
    assert kn.Known(tmp_path / "g.json").nodes == {}
    (tmp_path / "l.json").write_text("[1]")           # list: .get raises AttributeError
    assert kn.Known(tmp_path / "l.json").nodes == {}
    (tmp_path / "n.json").write_text(json.dumps({"version": 1, "nodes": []}))
    assert kn.Known(tmp_path / "n.json").nodes == {}
    assert kn.Known(tmp_path / "missing.json").nodes == {}


def test_load_stops_at_max_nodes(tmp_path, monkeypatch):
    monkeypatch.setattr(kn, "MAX_NODES", 2)
    nodes = {f"node{i}": GOOD for i in range(5)}
    assert len(kn.Known(disk(tmp_path / "k.json", nodes)).nodes) == 2


@pytest.mark.parametrize("node_id,fp", [("", FP_A), ("ab", FP_A), (ID, "short"), (ID, "zz" * 10), (None, FP_A), (ID, None), (5, 5)])
def test_observe_rejects_malformed_ids_and_fingerprints(node_id, fp):
    r = kn.Known(clock=Tick()).observe(node_id, fp)
    assert r["action"] == "reject" and r["message"] == ""


def test_observe_flow_join_pending_incompatible_and_full(monkeypatch):
    k = kn.Known(clock=Tick())
    assert k.observe(ID, FP_A, auto_join=False)["action"] == "pending" and k.nodes == {}
    assert k.observe(ID, FP_A, compatible=False)["action"] == "reject" and k.nodes == {}
    assert k.observe(ID, FP_A, name=7)["action"] == "join"        # non-string name is ignored
    assert k.nodes[ID]["name"] == ID
    assert k.observe(ID, FP_A.upper())["action"] == "join"        # case-insensitive match, no rewrite
    monkeypatch.setattr(kn, "MAX_NODES", 1)
    assert k.observe("other-node", FP_B)["action"] == "reject"


def test_identity_change_is_checked_before_compatibility_and_auto_join():
    k = kn.Known(clock=Tick())
    k.observe(ID, FP_A, name="Den")
    for kwargs in ({"compatible": False}, {"auto_join": False}):
        r = k.observe(ID, FP_B, **kwargs)
        assert r["action"] == "identity_changed" and r["node_id"] == k.quarantine_id(ID, FP_B)
        assert r["message"] == kn.conflict_message("Den")
    assert k.nodes[ID]["fp"] == FP_A                               # pin never moves silently


def test_conflict_fingerprints_capped_but_known_one_still_renamed(monkeypatch):
    monkeypatch.setattr(kn, "MAX_CONFLICTS_PER_NODE", 2)
    k = kn.Known(clock=Tick())
    k.observe(ID, FP_A)
    fps = ["c1" * 10, "c2" * 10, "c3" * 10]
    for fp in fps:
        k.observe(ID, fp, name="x")
    assert set(k.conflicts[ID]["fps"]) == set(fps[:2])
    k.observe(ID, fps[0], name="renamed")
    assert k.conflicts[ID]["fps"][fps[0]] == "renamed"
    assert k.accept(ID, fps[2]) is False                           # the dropped fingerprint cannot be accepted


def test_accept_rules_and_persistence(tmp_path):
    path = tmp_path / "k.json"
    k = kn.Known(path, clock=Tick())
    k.observe(ID, FP_A, name="Den")
    k.observe(ID, FP_B, name="Den2")
    assert [k.accept(*a) for a in ((5, FP_B), (ID, 5), ("nope-node", FP_B), (ID, "cc" * 10))] == [False] * 4
    assert k.health_rows() == [{"node": ID, "status": "amber", "reasons": [kn.conflict_message("Den")], "identities": 2}]
    assert k.accept(ID, FP_B.upper()) is True and k.conflicts == {}
    assert k.observe(ID, FP_B)["action"] == "join"
    assert kn.Known(path).nodes[ID]["fp"] == FP_B and k.health_rows() == []


def test_health_row_for_unknown_node_falls_back_to_id():
    k = kn.Known(clock=Tick())
    k.conflicts["ghost-node"] = {"fps": {}, "since": 0}
    assert k.health_rows()[0]["reasons"] == [kn.conflict_message("ghost-node")]


def test_quarantine_id_deterministic_and_distinct():
    q1, q2 = kn.Known.quarantine_id(ID, FP_A), kn.Known.quarantine_id(ID, FP_B)
    assert q1 == kn.Known.quarantine_id(ID, FP_A) and q1 != q2 and q1.startswith(ID + "~") and len(q1) == len(ID) + 9


@pytest.mark.parametrize("junk", [b"", b"{\"version\": 1, \"nod", b"\xff\xfe garbage", b"[1, 2]", b"null"])
def test_unparseable_file_is_set_aside_not_silently_overwritten(tmp_path, junk):
    path = tmp_path / "known.json"
    path.write_bytes(junk)
    k = kn.Known(path, Tick())
    assert k.nodes == {}
    assert (tmp_path / "known.json.bad").read_bytes() == junk
    assert not path.exists()
    k.observe(ID, FP_A, "A")  # the next join writes a fresh file; the old bytes survive aside
    assert (tmp_path / "known.json.bad").read_bytes() == junk
    assert kn.Known(path, Tick()).nodes[ID]["fp"] == FP_A.lower()


def test_missing_or_valid_file_is_not_set_aside(tmp_path):
    path = tmp_path / "known.json"
    assert kn.Known(path, Tick()).nodes == {}
    disk(path, {ID: {"fp": FP_A, "first_seen": 1.0, "name": "A"}})
    assert ID in kn.Known(path, Tick()).nodes
    assert not (tmp_path / "known.json.bad").exists()
