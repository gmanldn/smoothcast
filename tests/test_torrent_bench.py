import pytest

import torrent_bench
from torrent_bench import Scenario, gate, report, run


def test_deterministic():
    s = Scenario(seed=7)
    first, second = run(s, "demand"), run(s, "demand")
    assert first == second
    assert run(s, "demand") != run(Scenario(seed=8), "demand")


def test_demand_policy_recovers_seeks_faster_than_sequential():
    r = report(Scenario(seed=3, loss=0.1, corrupt=0.05))
    assert r["candidate"]["seek_recovery_p95_s"] < r["baseline"]["seek_recovery_p95_s"]
    assert not any(f.startswith(("first_byte_s", "seek_recovery")) for f in r["failures"])


def test_gate_flags_regression_and_missing_metric():
    base = run(Scenario(), "demand")
    worse = dict(base, first_byte_s=base["first_byte_s"] * 2 + 1, rebuffers=base["rebuffers"] + 1)
    failures = gate(base, worse)
    assert any(f.startswith("first_byte_s") for f in failures)
    assert any(f.startswith("rebuffers") for f in failures)
    assert gate(base, base) == []
    assert gate(base, {}) and all("missing" in f for f in gate(base, {}))


@pytest.mark.parametrize("bad", [dict(pieces=0), dict(loss=1.0), dict(seeks=(1.0,)), dict(peers=0)])
def test_invalid_scenario_rejected(bad):
    with pytest.raises(ValueError):
        run(Scenario(**bad), "demand")


def test_unknown_policy_rejected():
    with pytest.raises(ValueError):
        run(Scenario(), "nope")


def test_matrix_covers_every_profile_deterministically_and_surfaces_known_gap():
    first, second = torrent_bench.matrix(), torrent_bench.matrix()
    assert first == second
    assert set(first["profiles"]) == set(torrent_bench.SCENARIOS)
    # Honest baseline: demand rebuffers 25 vs 24 under slow peers. Pinned so the
    # known gap stays visible; any new regressing profile fails here.
    assert list(first["failures"]) == ["slow_peers"]
    assert first["failures"]["slow_peers"][0].startswith("rebuffers:")


def test_single_peer_profile_has_no_regression_and_demand_still_wins_seeks():
    r = torrent_bench.matrix()["profiles"]["single_peer"]
    assert r["failures"] == []
    assert r["candidate"]["seek_recovery_p95_s"] < r["baseline"]["seek_recovery_p95_s"]


def test_peer_stall_profile_has_no_gate_regression():
    r = torrent_bench.matrix()["profiles"]["peer_stall"]
    assert r["failures"] == []
    assert r["candidate"]["rebuffers"] > 0


def test_concurrent_jobs_profile_has_no_gate_regression_and_fewer_rebuffers():
    r = torrent_bench.matrix()["profiles"]["concurrent_jobs"]
    assert r["failures"] == []
    assert r["candidate"]["rebuffers"] < r["baseline"]["rebuffers"]


def test_multi_file_profile_reads_only_playing_file_range_without_regression():
    r = torrent_bench.matrix()["profiles"]["multi_file"]
    assert r["failures"] == []
    assert r["scenario"]["pieces"] == 80
    assert r["candidate"]["seek_recovery_p95_s"] <= r["baseline"]["seek_recovery_p95_s"]


def test_seek_burst_profile_has_no_regression_and_recovers_seeks_faster():
    r = torrent_bench.matrix()["profiles"]["seek_burst"]
    assert r["failures"] == []
    assert len(r["scenario"]["seeks"]) == 4
    assert r["candidate"]["seek_recovery_p95_s"] < r["baseline"]["seek_recovery_p95_s"]
    assert r["candidate"]["rebuffers"] < r["baseline"]["rebuffers"]


def test_tail_moov_profile_has_no_regression_and_recovers_tail_seek_faster():
    r = torrent_bench.matrix()["profiles"]["tail_moov"]
    assert r["failures"] == []
    assert r["scenario"]["seeks"] == (0.98, 0.01)
    assert r["candidate"]["seek_recovery_p95_s"] < r["baseline"]["seek_recovery_p95_s"]
