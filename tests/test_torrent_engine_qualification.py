import pytest

import torrent_engine_qualification as q
from torrent_engine_qualification import Candidate, GATES, CAPABILITIES


def cand(name, policy="demand", gates=True, caps=CAPABILITIES, **kw):
    return Candidate(name, {g: gates for g in GATES}, tuple(caps),
                     q.simulated_metrics(policy), **kw)


def test_qualified_better_engine_wins_and_record_is_stable():
    rec = q.decide([cand("tp_rust"), cand("libtorrent", policy="sequential")])
    assert rec["selected"] == "tp_rust" and rec["default_switch_allowed"]
    assert [r["name"] for r in rec["ranking"]] == ["tp_rust", "libtorrent"]
    assert q.render(rec) == q.render(q.decide([cand("tp_rust"), cand("libtorrent", policy="sequential")]))


def test_missing_gate_evidence_rejects():
    c = Candidate("tp_rust", {g: True for g in GATES if g != "sbom"}, CAPABILITIES,
                  q.simulated_metrics("demand"))
    rec = q.decide([c])
    assert rec["selected"] is None and not rec["default_switch_allowed"]
    assert rec["rejected"]["tp_rust"]["failed_gates"] == ["sbom"]


def test_fallback_never_streaming_ready():
    rec = q.decide([cand("aria2", fallback_only=True)])
    assert rec["selected"] is None and rec["fallback"] == ["aria2"]
    assert rec["rejected"]["aria2"]["streaming_ready"] is False


def test_missing_metrics_and_streaming_capability_reject():
    nometrics = Candidate("x", {g: True for g in GATES}, CAPABILITIES, {})
    nostream = cand("y", caps=("resume",))
    rec = q.decide([nometrics, nostream])
    assert rec["selected"] is None
    assert "first_byte_s" in rec["rejected"]["x"]["missing_metrics"]


def test_gate_value_must_be_literally_true():
    c = Candidate("z", {g: "yes" for g in GATES}, CAPABILITIES, q.simulated_metrics("demand"))
    assert q.decide([c])["selected"] is None


def test_invalid_candidate_lists():
    with pytest.raises(ValueError):
        q.decide([])
    with pytest.raises(ValueError):
        q.decide([cand("a"), cand("a")])
