"""Persistence, scope and replay-window coverage for node_trust (#358)."""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import node_trust as nt

ME, PEER = "fp-me", "fp-peer"


def paired(path=None, scopes=("media_read",)):
    t = nt.Trust(ME, path)
    t.begin(PEER, "Peer", "10.0.0.2:80")
    assert t.approve(PEER, nt.sas(ME, PEER), list(scopes)) == (True, "")
    return t


def test_sas_is_symmetric_six_digits():
    assert nt.sas("a", "b") == nt.sas("b", "a") and len(nt.sas("a", "b")) == 6 and nt.sas("a", "b").isdigit()
    assert nt.sas("a", "b") != nt.sas("a", "c")


@pytest.mark.parametrize("fp", ["", ME])
def test_begin_refuses_empty_and_self(fp):
    assert nt.Trust(ME).begin(fp, "x", "e") is None


def test_begin_truncates_name_and_reports_sas():
    r = nt.Trust(ME).begin(PEER, "n" * 100, "e")
    assert r == {"peer": PEER, "sas": nt.sas(ME, PEER), "name": "n" * 40}


def test_approve_wrong_code_unknown_peer_and_scope_filtering():
    t = nt.Trust(ME)
    assert t.approve(PEER, "000000", [])[1].startswith("No pairing")
    t.begin(PEER, "P", "e")
    ok, why = t.approve(PEER, "bad", ["media_read"])
    assert not ok and "don't match" in why and PEER not in t.peers
    assert t.approve(PEER, nt.sas(ME, PEER), ["media_read", "root", "receiver_control"]) == (True, "")
    assert t.peers[PEER]["scopes"] == ["media_read", "receiver_control"]
    assert t.approve(PEER, nt.sas(ME, PEER), [])[0] is False      # pending entry is consumed


def test_authorise_each_failure_then_success_and_replay():
    t = paired()
    assert t.authorise("nobody", "media_read", "10.0.0.2:80", "n1") == (False, "Unknown or revoked device.")
    assert "isn't allowed" in t.authorise(PEER, "receiver_control", "10.0.0.2:80", "n1")[1]
    assert "moved" in t.authorise(PEER, "media_read", "10.9.9.9:80", "n1")[1]
    assert t.authorise(PEER, "media_read", "10.0.0.2:80", "")[1] == "Repeated request."
    assert t.authorise(PEER, "media_read", "10.0.0.2:80", "n1") == (True, "")
    assert t.authorise(PEER, "media_read", "10.0.0.2:80", "n1") == (False, "Repeated request.")


def test_nonce_window_is_bounded_so_old_nonces_age_out(monkeypatch):
    monkeypatch.setattr(nt, "MAX_NONCES", 3)
    t = paired()
    for n in ("a", "b", "c", "d"):
        assert t.authorise(PEER, "media_read", "10.0.0.2:80", n)[0]
    assert len(t._nonces) == 3
    assert t.authorise(PEER, "media_read", "10.0.0.2:80", "a")[0] is True       # evicted, accepted again
    assert t.authorise(PEER, "media_read", "10.0.0.2:80", "d")[0] is False


def test_set_scope_grant_idempotent_revoke_and_invalid(tmp_path):
    path = tmp_path / "t.json"
    t = paired(path)
    assert t.set_scope("nobody", "media_read", True) is False and t.set_scope(PEER, "root", True) is False
    assert t.set_scope(PEER, "incoming_copy", True) and t.set_scope(PEER, "incoming_copy", True)
    assert t.peers[PEER]["scopes"] == ["media_read", "incoming_copy"]
    assert t.set_scope(PEER, "media_read", False) and t.set_scope(PEER, "media_read", False)
    assert nt.Trust(ME, path).peers[PEER]["scopes"] == ["incoming_copy"]


def test_revoke_removes_peer_and_pending_and_persists(tmp_path):
    path = tmp_path / "t.json"
    t = paired(path)
    t.begin("fp-other", "O", "e")
    assert t.revoke(PEER) is True and t.revoke(PEER) is False
    assert t.revoke("fp-other") is False and "fp-other" not in t._pending
    assert nt.Trust(ME, path).peers == {}


def test_load_tolerates_malformed_rows_and_truncates(tmp_path):
    path = tmp_path / "t.json"
    path.write_text(json.dumps({"peers": {"good": {"name": "n" * 99, "endpoint": 5, "scopes": ["media_read", "bogus"]},
                                          "bad": "not a dict", "empty": {}}}))
    t = nt.Trust(ME, path)
    assert set(t.peers) == {"good", "empty"}
    assert t.peers["good"] == {"name": "n" * 40, "endpoint": "5", "scopes": ["media_read"]}
    assert t.peers["empty"] == {"name": "", "endpoint": "", "scopes": []}
    path.write_text(json.dumps({"peers": ["x"]}))
    assert nt.Trust(ME, path).peers == {}


def test_save_failure_is_not_silent(tmp_path):
    t = paired()
    t.path = tmp_path / "missing-dir" / "sub" / "t.json"
    t.path.parent.parent.write_text("a file, so the directory cannot be created")
    with pytest.raises(OSError, match="could not save"):
        t.set_scope(PEER, "incoming_copy", True)
