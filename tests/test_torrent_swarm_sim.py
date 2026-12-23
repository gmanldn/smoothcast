import pytest

from torrent_swarm_sim import Swarm, report, run


def test_deterministic():
    first, second = run(Swarm(), "dup"), run(Swarm(), "dup")
    assert first == second


def test_duplicate_critical_requests_remove_slow_peer_stalls():
    r = report(Swarm())
    assert r["baseline"]["rebuffers"] > 0
    assert r["candidate"]["rebuffers"] == 0
    assert r["candidate"]["complete_s"] < r["baseline"]["complete_s"]
    assert r["failures"] == []


def test_seek_fences_demands_and_waste_is_bounded():
    c = report(Swarm())["candidate"]
    assert c["pending_after_seek"] == 0
    assert c["duplicate_ratio"] == 0.0


def test_ignored_cancels_count_as_bounded_waste():
    c = run(Swarm(cancel_ignored=("p2",)), "dup")
    assert 0 < c["duplicate_ratio"] <= 0.34


def test_gate_catches_regression_when_duplicates_disabled_wastefully():
    r = report(Swarm(cancel_ignored=("p0", "p1", "p2"), dup_after=0.01))
    assert any(f.startswith("duplicate_ratio") for f in r["failures"])


@pytest.mark.parametrize("bad", [dict(latencies=()), dict(blocks=0), dict(latencies=(0.0,))])
def test_invalid_swarm_rejected(bad):
    with pytest.raises(ValueError):
        run(Swarm(**bad), "dup")


def test_unknown_policy_rejected():
    with pytest.raises(ValueError):
        run(Swarm(), "x")


def test_effectively_dead_peer_is_routed_around_by_duplicates():
    sw = Swarm(latencies=(0.2, 0.25, 3600.0))
    base, cand = run(sw, "single"), run(sw, "dup")
    assert base["complete_s"] >= 3600.0
    assert cand["complete_s"] < 5.0
    assert cand["rebuffers"] == 0 or cand["rebuffers"] < base["rebuffers"]


def test_aria2_sequential_baseline_recorded_and_beaten():
    r = report(Swarm())
    a = r["aria2"]
    assert a["duplicate_bytes"] == 0
    assert a["first_byte_s"] == 0.2
    assert r["candidate"]["complete_s"] < a["complete_s"]
    assert a["candidate_duplicate_bytes"] == 0
    assert r["failures"] == []


def test_two_deadline_readers_neither_starves_and_duplicates_bounded():
    from torrent_swarm_sim import multi_reader
    m = multi_reader(Swarm(), (0, 1000))
    assert m == multi_reader(Swarm(), (0, 1000))
    assert m["starved"] == []
    assert all(r["complete_s"] < 5.0 for r in m["readers"])
    assert m["duplicate_ratio"] <= 0.34
    with pytest.raises(ValueError):
        multi_reader(Swarm(), (5, 5))


@pytest.mark.parametrize("lat", [(0.1, 0.3, 2.0), (0.2, 0.2, 0.2, 6.0), (0.05, 0.5, 1.5, 9.0)])
def test_variable_peer_rates_never_regress_vs_single_or_aria2(lat):
    r = report(Swarm(latencies=lat))
    assert r["candidate"]["complete_s"] <= r["baseline"]["complete_s"]
    assert r["candidate"]["complete_s"] < r["aria2"]["complete_s"]
    assert r["candidate"]["pending_after_seek"] == 0
