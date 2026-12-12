"""Discovery rows and saved manual targets are untrusted text: junk never reaches the picker (#5291)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import cast_targets  # noqa: E402

JUNK = [None, 5, 1.5, True, ["x"], {"a": 1}, b"tv", "", "   ", "\t\n"]


def test_junk_discovery_rows_are_dropped_not_fatal():
    names = cast_targets.ordered_names(["Kitchen", *JUNK, "Den"], [], [], {})
    assert names == ["Kitchen", "Den"]


def test_junk_manual_rows_are_dropped_like_discovery_rows():
    names = cast_targets.ordered_names(["Kitchen"], [*JUNK, "Den"], [], {})
    assert names == ["Kitchen", "Den"]


def test_surrounding_whitespace_does_not_create_a_duplicate_receiver():
    names = cast_targets.ordered_names(["Kitchen", "Kitchen "], [" Kitchen"], [], {})
    assert names == ["Kitchen"]


def test_pinned_and_recent_ordering_survive_the_cleaning():
    names = cast_targets.ordered_names(["A", "B", "C"], [], ["C"], {"B": 10.0, "A": 1.0})
    assert names == ["C", "B", "A"]


def test_is_manual_tolerates_junk_probes():
    for junk in (None, ["x"], {"a": 1}, 5):
        assert cast_targets.is_manual(junk, ["Den", *JUNK]) is False
    assert cast_targets.is_manual("Den", ["Den"]) is True
