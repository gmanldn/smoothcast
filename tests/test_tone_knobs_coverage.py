"""Edge coverage for tone_knobs (#346): clamping, filter chain, revision and rate limits."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import tone_knobs as tk


@pytest.mark.parametrize("raw,out", [(5, 5.0), ("3.26", 3.3), (99, 12.0), (-99, -12.0), (float("nan"), 0.0), ("x", 0.0), (None, 0.0),
                                     (float("inf"), 12.0), (float("-inf"), -12.0), ([1], 0.0), (True, 1.0)])
def test_clamp(raw, out):
    assert tk.clamp(raw) == out


def test_normalize_fills_missing_and_ignores_unknown_bands():
    assert tk.normalize({"bass": 4, "air": 9}) == {"bass": 4.0, "mid": 0.0, "treble": 0.0}
    assert tk.normalize(None) == tk.normalize({}) == {"bass": 0.0, "mid": 0.0, "treble": 0.0}
    assert tk.is_neutral(None) and tk.is_neutral({"bass": "junk"}) and not tk.is_neutral({"mid": 0.1})


def test_filter_args_cut_only_has_no_limiter_and_boost_has():
    assert tk.filter_args({}) == []
    cut = tk.filter_args({"bass": -3})
    assert cut == ["-af", "bass=g=-3.0:f=100:w=0.7"]
    both = tk.filter_args({"bass": -3, "mid": 2.5, "treble": 12})[1].split(",")
    assert both[:4] == [tk.HEADROOM_FORMAT, "bass=g=-3.0:f=100:w=0.7", "equalizer=f=1000:t=q:w=0.8:g=2.5", "treble=g=12.0:f=10000:w=0.7"]
    assert both[4] == "alimiter=limit=0.89:level=disabled" and len(both) == 5


def test_compose_precedence():
    assert tk.compose({}, True) == ([], "")
    assert tk.compose({"bass": 1}, True) == ([], "Tone knobs are off while the 10-band equaliser is on.")
    args, note = tk.compose({"bass": 1}, False)
    assert args[0] == "-af" and note == ""


def test_room_set_rules_and_revisions():
    r = tk.Room()
    assert r.set("air", 1, 0, 0) == (False, "Unknown control.")
    assert r.set("bass", 1, 5, 0)[1].startswith("Someone else")
    assert r.set("bass", 100, 0, 0) == (True, "") and r.gains["bass"] == 12.0 and r.revision == 1
    assert r.set("bass", 1, 1, 0.49) == (False, "Too fast.")
    assert r.set("bass", 1, 1, 0.5) == (True, "") and r.revision == 2         # interval is inclusive
    assert r.set("mid", 3, 2, 0.5) == (True, "")                               # per-band, not global, limiting


def test_room_same_value_bumps_no_revision_but_still_rate_limits():
    r = tk.Room()
    assert r.set("treble", 0, 0, 10) == (True, "") and r.revision == 0
    assert r.set("treble", 4, 0, 10.1) == (False, "Too fast.")
    assert r.set("treble", "junk", 0, 11) == (True, "") and r.revision == 0   # garbage clamps to neutral = unchanged


def test_room_reset_bumps_revision_even_when_neutral():
    r = tk.Room()
    r.set("mid", 5, 0, 0)
    r.reset()
    assert r.gains == tk.normalize(None) and r.revision == 2
    r.reset()
    assert r.revision == 3
