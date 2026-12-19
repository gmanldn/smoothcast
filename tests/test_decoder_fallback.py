from decoder_fallback import UNRESOLVED, next_step


def test_starts_direct_and_climbs_one_rung_per_failure():
    assert next_step([]).rung == "direct"
    assert next_step(["direct"]).rung == "remux"
    assert next_step(["direct", "remux"]).rung == "selective"
    assert next_step(["direct", "remux", "selective"]).rung == "transcode"


def test_fidelity_is_reported_per_rung():
    assert next_step([]).fidelity == "lossless"
    assert next_step(["direct", "remux", "selective"]).fidelity == "full re-encode"


def test_exhaustion_is_an_explicit_unresolved_gap():
    s = next_step(["direct", "remux", "selective", "transcode"])
    assert s.rung == UNRESOLVED and s.fidelity == "none"


def test_unavailable_rung_is_skipped_with_reason():
    s = next_step(["direct"], unavailable={"remux": "container cannot be copied"})
    assert s.rung == "selective"
    assert s.skipped == (("remux", "container cannot be copied"),)


def test_limit_bounds_attempts_and_hostile_values_clamp():
    assert next_step(["direct"], limit=1).rung == UNRESOLVED
    assert next_step([], limit=99).rung == "direct"
    assert next_step([], limit=True).rung == "direct"
    assert next_step([], limit=-3).rung == UNRESOLVED


def test_unknown_failed_names_are_ignored():
    assert next_step(["bogus"]).rung == "direct"
