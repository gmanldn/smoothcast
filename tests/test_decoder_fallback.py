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


def test_every_rung_has_a_distinct_user_visible_reason():
    from decoder_fallback import LADDER, REASONS
    seen = set()
    for i, rung in enumerate(LADDER):
        s = next_step(LADDER[:i])
        assert s.rung == rung and s.reason == REASONS[rung] and s.reason
        seen.add(s.reason)
    seen.add(next_step(LADDER).reason)
    assert len(seen) == len(LADDER) + 1


def test_never_transcodes_while_a_lossless_or_partial_rung_remains():
    for failed in ([], ["direct"], ["direct", "remux"], ["remux"]):
        assert next_step(failed).rung != "transcode"
    s = next_step([], unavailable={"direct": "x", "remux": "y"})
    assert s.rung == "selective"


def test_plan_selective_copies_supported_and_converts_only_the_rest():
    from decoder_fallback import plan_selective
    plan = plan_selective(
        [{"kind": "video", "codec": "H264"}, {"kind": "audio", "codec": "dts"},
         {"kind": "subtitle", "codec": "subrip"}, {"kind": "audio"}],
        {"video": ["h264"], "audio": ["aac"], "subtitle": ["subrip"]})
    assert [p[3] for p in plan] == ["copy", "convert", "copy", "convert"]
    assert plan_selective([], {}) == ()


def test_selective_unavailable_only_for_degenerate_plans():
    from decoder_fallback import plan_selective, selective_unavailable
    sup = {"video": ["h264"], "audio": ["aac"]}
    mixed = plan_selective([{"kind": "video", "codec": "h264"}, {"kind": "audio", "codec": "dts"}], sup)
    assert selective_unavailable(mixed) is None
    assert "remux" in selective_unavailable(plan_selective([{"kind": "video", "codec": "h264"}], sup))
    assert "transcode" in selective_unavailable(plan_selective([{"kind": "audio", "codec": "dts"}], sup))
    assert selective_unavailable(()) == "no streams to plan"
    s = next_step(["direct", "remux"], unavailable={"selective": selective_unavailable(())})
    assert s.rung == "transcode" and s.skipped[0][0] == "selective"


def test_plan_step_selective_rung_copies_supported_converts_rest():
    from decoder_fallback import plan_step
    sup = {"video": ["h264"], "audio": ["aac"]}
    mix = [{"kind": "video", "codec": "h264"}, {"kind": "audio", "codec": "dts"}]
    step, plan = plan_step(mix, sup, failed=["direct", "remux"])
    assert step.rung == "selective"
    assert [p[3] for p in plan] == ["copy", "convert"]
    # all-convert mix: selective is degenerate, ladder goes to transcode
    step, _ = plan_step([{"kind": "audio", "codec": "dts"}], sup, failed=["direct", "remux"])
    assert step.rung == "transcode" and step.skipped[0][0] == "selective"
