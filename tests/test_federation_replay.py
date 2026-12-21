from federation_replay import (ACCEPTED, DUPLICATE, INVALID, MAX_COMMANDS,
                               STALE, ReplayGuard)


def test_duplicate_replays_without_apply():
    g = ReplayGuard()
    assert g.admit("s1", "n", "c1", "t", 1).apply
    v = g.admit("s1", "n", "c1", "t", 1)
    assert (v.status, v.apply) == (DUPLICATE, False)


def test_same_hostname_different_sites_do_not_collide():
    g = ReplayGuard()
    assert g.admit("s1", "pi", "c1", "t", 5).status == ACCEPTED
    assert g.admit("s2", "pi", "c1", "t", 1).status == ACCEPTED


def test_stale_generation_rejected_out_of_order():
    g = ReplayGuard()
    g.admit("s1", "n", "c2", "t", 3)
    assert g.admit("s1", "n", "c1", "t", 2).status == STALE


def test_invalid_inputs():
    g = ReplayGuard()
    for args in [("", "n", "c", "t", 1), ("s", "n", "c", "t", True),
                 ("s", "n", "c", "t", -1), ("s", "n", None, "t", 1)]:
        assert g.admit(*args).status == INVALID


def test_revoke_then_rejoin_starts_clean():
    g = ReplayGuard()
    g.admit("s1", "n", "c1", "t", 9)
    g.revoke_site("s1")
    assert g.admit("s1", "n", "c1", "t", 1).status == ACCEPTED


def test_replay_memory_bounded():
    g = ReplayGuard()
    for i in range(MAX_COMMANDS + 5):
        g.admit("s", "n", f"c{i}", "t", 1)
    assert len(g._seen) == MAX_COMMANDS
