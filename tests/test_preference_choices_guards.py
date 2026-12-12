"""Guards for the shared preference choice tables (src/preference_choices.py)."""
from __future__ import annotations

import pytest

import preference_choices as pc


def test_static_tables_keep_their_documented_order_and_values():
    assert [v for _l, v in pc.OPTIONS["update_channel"]] == ["develop", "main"]
    assert [v for _l, v in pc.OPTIONS["quality"]] == ["high", "balanced", "saver"]
    assert [v for _l, v in pc.OPTIONS["audio"]] == ["original", "dialogue", "night"]
    assert [v for _l, v in pc.OPTIONS["rotation"]] == [0, 90, 180, 270]
    assert [v for _l, v in pc.OPTIONS["aspect_override"]] == [
        "original", "16:9", "4:3", "fit", "fill", "crop"]
    assert [v for _l, v in pc.OPTIONS["subs"]] == ["off", "auto", "pick", "embedded"]
    assert [v for _l, v in pc.OPTIONS["color_scheme"]] == [
        "default", "force-light", "prefer-dark"]


def test_labels_are_the_user_visible_strings_in_order():
    assert pc.labels("quality") == ["High", "Balanced", "Data saver"]
    assert pc.labels("rotation") == ["No rotation", "90°", "180°", "270°"]
    assert pc.labels("color_scheme") == ["Follow system", "Light", "Dark"]


def test_every_table_is_non_empty_with_unique_values_and_labels():
    for key, choices in pc.OPTIONS.items():
        assert choices, key
        assert len({v for _l, v in choices}) == len(choices), key
        assert len({label for label, _v in choices}) == len(choices), key


def test_dynamic_tables_mirror_their_source_presets():
    import accent
    import density
    import loudness
    import subtitle_style
    assert pc.OPTIONS["accent"] == tuple((lab, pid) for pid, lab, _h in accent.PRESETS)
    assert pc.OPTIONS["density"] == tuple((lab, pid) for pid, lab, _s in density.PRESETS)
    assert pc.OPTIONS["audio_loudness"] == tuple(loudness.choices())
    assert pc.OPTIONS["subtitle_style"] == tuple(
        (lab, p) for p, (lab, _o) in subtitle_style.PRESETS.items())


def test_config_switches_are_the_ten_saved_toggles():
    assert pc.CONFIG_SWITCHES == frozenset({
        "auto_crop", "auto_deinterlace", "notifications", "portal_screens",
        "house_pin_enabled", "show_cover_art", "check_release_updates",
        "release_check_verify", "quality_auto", "idle_join_slate"})


def test_selected_index_finds_the_matching_value():
    assert pc.selected_index("quality", "balanced") == 1
    assert pc.selected_index("quality", "saver") == 2
    assert pc.selected_index("rotation", 270) == 3


def test_selected_index_is_type_strict_so_bool_and_float_do_not_alias_ints():
    assert pc.selected_index("rotation", 0) == 0
    assert pc.selected_index("rotation", 90) == 1
    assert pc.selected_index("rotation", True) == 0
    assert pc.selected_index("rotation", 90.0) == 0
    assert pc.selected_index("rotation", "90") == 0


def test_selected_index_falls_back_to_the_first_choice_for_unknown_values():
    assert pc.selected_index("quality", "nope") == 0
    assert pc.selected_index("quality", None) == 0
    assert pc.selected_index("audio", "NIGHT") == 0


def test_selected_value_round_trips_every_index():
    for key, choices in pc.OPTIONS.items():
        for index, (_label, value) in enumerate(choices):
            assert pc.selected_value(key, index) == value
            assert pc.selected_index(key, value) == index


def test_selected_value_accepts_the_bounds_exactly():
    last = len(pc.OPTIONS["quality"]) - 1
    assert pc.selected_value("quality", 0) == "high"
    assert pc.selected_value("quality", last) == "saver"


@pytest.mark.parametrize("index", [-1, 3, 99, 1.0, "1", None, True, False])
def test_selected_value_rejects_out_of_range_and_non_int_indexes(index):
    with pytest.raises(ValueError, match="Invalid quality preference choice"):
        pc.selected_value("quality", index)


def test_selected_value_message_names_the_key_and_index():
    with pytest.raises(ValueError, match=r"Invalid audio preference choice: 7"):
        pc.selected_value("audio", 7)


def test_unknown_key_raises_keyerror():
    with pytest.raises(KeyError):
        pc.labels("nope")
    with pytest.raises(KeyError):
        pc.selected_index("nope", 1)
