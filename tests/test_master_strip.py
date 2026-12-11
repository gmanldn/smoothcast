"""Live master strip contract (#5043): bounded Top/Mid/Bass/Trim values, autogain
default with a first-manual-change switch to manual, and per-room persistence.

The three band gains stay the ``tone_knobs`` authority (#346); this oracle pins the
master strip that wraps them: the fourth Trim control, the mode, and durable state.
"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import master_mixer as mm


def test_defaults_are_neutral_autogain_and_emit_no_filter():
    assert mm.normalize(None) == {"bass": 0.0, "mid": 0.0, "treble": 0.0, "trim": 0.0}
    assert mm.mode_of(None) == mm.DEFAULT_MODE == "autogain"
    assert mm.filter_args(None) == [] and mm.is_neutral(None)


def test_controls_expose_top_mid_bass_trim_labels_and_top_alias():
    assert mm.CONTROLS == ("bass", "mid", "treble", "trim")
    assert mm.LABELS == {"bass": "Bass", "mid": "Mid", "treble": "Top", "trim": "Trim"}
    assert mm.canonical("top") == "treble" and mm.canonical("air") is None
    assert mm.normalize({"top": 3})["treble"] == 3.0


@pytest.mark.parametrize("raw,out", [(99, 12.0), (-99, -12.0), ("3.26", 3.3), ("x", 0.0),
                                     (None, 0.0), (float("nan"), 0.0), (float("inf"), 12.0),
                                     ([1], 0.0), ({}, 0.0)])
def test_every_control_bounds_a_bad_value_without_raising(raw, out):
    assert mm.normalize({"trim": raw})["trim"] == out
    assert mm.normalize({"bass": raw})["bass"] == out


def test_trim_is_a_bounded_master_stage_with_headroom():
    boost = mm.filter_args({"trim": 4})
    assert boost == ["-af", "volume=4.0dB,alimiter=limit=0.89:level=disabled"]
    assert mm.filter_args({"trim": -3}) == ["-af", "volume=-3.0dB"]


def test_chain_orders_bands_before_trim_before_limiter():
    chain = mm.filter_args({"bass": 6, "mid": -1, "trim": 2})[1].split(",")
    assert chain == ["bass=g=6.0:f=100:w=0.7", "equalizer=f=1000:t=q:w=0.8:g=-1.0",
                     "volume=2.0dB", "alimiter=limit=0.89:level=disabled"]


def test_compose_keeps_tenband_precedence_and_neutral_is_silent():
    assert mm.compose({}, False) == ([], "")
    assert mm.compose({"trim": 2}, True) == ([], "Tone knobs are off while the 10-band equaliser is on.")
    assert mm.compose({"bass": 1}, False)[0][0] == "-af"


def test_first_manual_change_switches_to_manual_then_mode_can_be_restored():
    room = mm.Room()
    assert room.mode == "autogain"
    assert room.set("trim", 3, 0, 0) == (True, "")
    assert room.mode == "manual" and room.revision == 1
    assert room.set_mode("autogain", 1) == (True, "")
    assert room.mode == "autogain" and room.revision == 2
    band = mm.Room()
    band.set("bass", 2, 0, 0)
    assert band.mode == "manual"


def test_stale_revision_rate_limit_and_same_value_never_flip_mode():
    room = mm.Room()
    assert room.set("bass", 4, 0, 0) == (True, "")
    assert room.set("bass", 5, 0, 1)[1].startswith("Someone else")
    assert room.set("bass", 5, 1, 0.1) == (False, "Too fast.")
    neutral = mm.Room()
    assert neutral.set("trim", 0, 0, 5) == (True, "")
    assert neutral.mode == "autogain" and neutral.revision == 0


def test_unknown_control_and_mode_are_refused():
    room = mm.Room()
    assert room.set("air", 1, 0, 0) == (False, "Unknown control.")
    assert mm.Room().set_mode("loud", 0) == (False, "Unknown mode.")


def test_snapshot_round_trips_mode_values_and_revision_without_aliasing():
    room = mm.Room()
    room.set("treble", -4, 0, 0)
    room.set("trim", 2, 1, 1)
    snap = room.snapshot()
    assert snap == {"mode": "manual", "revision": 2, "trim": 2.0,
                    "gains": {"bass": 0.0, "mid": 0.0, "treble": -4.0}}
    restored = mm.Room.restore(snap)
    assert (restored.mode, restored.revision, restored.trim) == ("manual", 2, 2.0)
    assert restored.gains["treble"] == -4.0
    restored.set("bass", 1, 2, 2)
    assert room.gains["bass"] == 0.0  # snapshot restore is an independent copy


@pytest.mark.parametrize("junk", [None, [], "manual", 7, {"gains": {"bass": "x"}, "trim": "junk",
                                                         "mode": "loud", "revision": -5},
                                  {"gains": None, "trim": None, "revision": True}])
def test_restore_tolerates_junk_without_raising_and_returns_defaults(junk):
    restored = mm.Room.restore(junk)
    assert restored.mode == "autogain" and restored.is_neutral()
    assert restored.revision == 0 and restored.trim == 0.0


def test_reset_returns_to_flat_autogain_state():
    room = mm.Room()
    room.set("bass", 5, 0, 0)
    room.reset()
    assert room.mode == "autogain" and room.is_neutral() and room.trim == 0.0
    assert room.revision == 2
