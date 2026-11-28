"""Keyboard-only journey coverage (#449).

Every step of open file -> choose receiver -> cast -> pause -> seek -> stop must
be doable without a mouse: either a documented accelerator or a named control
that the isolated Tab walk (scripts/gui_a11y_walk.py) reaches.
"""
import pytest

pytest.importorskip("gi")
import cast_lifecycle_actions  # noqa: E402

# step -> accelerator in the shortcuts cheatsheet, or None when Tab-only.
JOURNEY = {
    "open a file": "<Control>o",
    "pause or resume": "K",
    "seek back": "J",
    "seek forward": "L",
    "stop": "S",
}
# Steps with no accelerator must still be named, Tab-reachable controls.
TAB_ONLY = {
    "choose receiver": ("Selected target", "ui_tokens.py"),
    "cast": ("Cast to TV", "cast_ui.py"),
}


def _accels():
    return {accel for accel, _title in cast_lifecycle_actions.desktop_shortcuts()}


@pytest.mark.parametrize("step,accel", JOURNEY.items())
def test_journey_step_has_an_accelerator(step, accel):
    assert accel in _accels(), f"no keyboard shortcut for: {step}"


def test_accelerators_are_not_duplicated():
    keys = [accel for accel, _t in cast_lifecycle_actions.desktop_shortcuts()]
    assert len(keys) == len(set(keys)), "a shortcut is listed twice"


@pytest.mark.parametrize("step,found", TAB_ONLY.items())
def test_tab_only_steps_are_named_in_the_ui_source(step, found):
    import pathlib
    name, module = found
    source = pathlib.Path(cast_lifecycle_actions.__file__).with_name(module).read_text(encoding="utf-8")
    assert name in source, f"{step}: control {name!r} not found in {module}"
