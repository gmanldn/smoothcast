"""Guards for the shared keyboard-shortcut table (src/shortcut_map.py)."""
from __future__ import annotations

import json

import shortcut_map

ACTIONS = ["play_pause", "seek_back", "seek_forward", "volume_up", "volume_down",
           "mute", "next", "previous", "help"]


def test_table_has_the_nine_actions_in_order_and_is_immutable():
    assert [s.action for s in shortcut_map.SHARED] == ACTIONS
    assert isinstance(shortcut_map.SHARED, tuple)
    try:
        shortcut_map.SHARED[0].action = "x"
    except AttributeError as exc:  # FrozenInstanceError subclasses AttributeError
        assert type(exc).__name__ == "FrozenInstanceError"
    else:
        raise AssertionError("Shortcut must be frozen")


def test_bindings_are_unique_per_frontend():
    assert len({s.desktop for s in shortcut_map.SHARED}) == len(ACTIONS)
    assert len({s.browser for s in shortcut_map.SHARED}) == len(ACTIONS)
    assert len({s.label for s in shortcut_map.SHARED}) == len(ACTIONS)


def test_key_bindings_match_the_documented_guide():
    by = {s.action: (s.desktop, s.browser) for s in shortcut_map.SHARED}
    assert by["play_pause"] == ("space", " ")
    assert by["seek_back"] == ("Left", "ArrowLeft")
    assert by["seek_forward"] == ("Right", "ArrowRight")
    assert by["volume_up"] == ("Up", "ArrowUp")
    assert by["volume_down"] == ("Down", "ArrowDown")
    assert by["mute"] == ("m", "m")
    assert by["next"] == ("n", "n")
    assert by["previous"] == ("p", "p")
    assert by["help"] == ("question", "?")


def test_desktop_labels_pair_key_with_description_in_table_order():
    labels = shortcut_map.desktop_labels()
    assert labels[0] == ("space", "Play or pause")
    assert labels[-1] == ("question", "Keyboard shortcuts")
    assert labels == [(s.desktop, s.label) for s in shortcut_map.SHARED]
    assert len(labels) == len(ACTIONS)


def test_browser_json_maps_fields_compactly_and_ascii_only():
    text = shortcut_map.browser_json()
    assert ", " not in text and ": " not in text
    assert text.isascii()
    rows = json.loads(text)
    assert [r["action"] for r in rows] == ACTIONS
    assert rows[0] == {"key": " ", "label": "space", "description": "Play or pause",
                       "action": "play_pause"}
    assert rows[1] == {"key": "ArrowLeft", "label": "Left",
                       "description": "Skip back 10 seconds", "action": "seek_back"}
    assert all(set(r) == {"key", "label", "description", "action"} for r in rows)


def test_browser_json_escapes_non_ascii_so_it_is_a_safe_script_literal(monkeypatch):
    item = shortcut_map.Shortcut("x", "é", "café", "a")
    monkeypatch.setattr(shortcut_map, "SHARED", (item,))
    text = shortcut_map.browser_json()
    assert text.isascii()
    assert "\\u00e9" in text
    assert json.loads(text)[0]["key"] == "é"


def test_labels_state_the_exact_effect_of_each_action():
    assert [s.label for s in shortcut_map.SHARED] == [
        "Play or pause", "Skip back 10 seconds", "Skip forward 10 seconds",
        "Volume up 5%", "Volume down 5%", "Toggle mute", "Next in queue",
        "Previous in queue", "Keyboard shortcuts"]
