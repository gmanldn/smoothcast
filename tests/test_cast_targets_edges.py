"""Edge pins for the receiver-picker ordering helpers: stamp parsing, de-duplication by
trimmed name, the bounded last-used map, manual detection and the selection row."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import cast_targets as ct  # noqa: E402


def test_huge_or_odd_stamps_never_raise_and_never_count():
    assert ct._stamp(10 ** 400) is None            # float() overflows
    assert ct._stamp(True) is None and ct._stamp("5") is None and ct._stamp(None) is None
    assert ct._stamp(float("nan")) is None and ct._stamp(float("inf")) is None
    assert ct._stamp(0) == 0.0 and ct._stamp(5) == 5.0 and ct._stamp(-2.5) == -2.5


def test_names_that_differ_only_by_edge_whitespace_are_one_receiver():
    assert ct.ordered_names([" TV", "TV"], [], [], None) == [" TV"]
    assert ct.ordered_names(["TV"], [" TV "], [], None) == ["TV"]
    assert ct.ordered_names([" TV "], [], [], None) == [" TV "]      # the raw text is kept
    assert ct.ordered_names(["TV", "TV "], [], [], None) == ["TV"]
    assert ct.ordered_names(["", "  ", None, 5, "A"], [], [], None) == ["A"]


def test_discovery_order_is_kept_for_equal_keys_and_discovered_precede_manual():
    assert ct.ordered_names(["B", "A"], ["C"], [], None) == ["B", "A", "C"]


def test_pinned_first_then_most_recent_with_unusable_stamps_last():
    used = {"A": 5, "B": 9, "C": 1, "D": "x", "E": float("nan")}
    assert ct.ordered_names(["A", "B", "C", "D", "E"], [], [], used) == ["B", "A", "C", "D", "E"]
    assert ct.ordered_names(["A", "B", "C", "D", "E"], [], ["C", 7, [1]], used) == ["C", "B", "A", "D", "E"]
    assert ct.ordered_names(["A", "B"], [], ["A", "B"], {"A": 1, "B": 2}) == ["B", "A"]
    assert ct.ordered_names(["A", "B"], [], [], {"A": 0, "B": -1}) == ["A", "B"]


def test_record_use_keeps_valid_entries_and_drops_junk():
    got = ct.record_use({"A": 1, 5: 2, "B": "x", "C": 0, "D": True, "E": float("inf")}, "N", 10)
    assert got == {"A": 1.0, "C": 0.0, "N": 10.0}
    assert ct.record_use(None, 5, 10) == {"5": 10.0}
    assert ct.record_use({"A": 1}, "B", float("nan")) == {"A": 1.0}
    assert ct.record_use({"A": 1}, "B", True) == {"A": 1.0}


def test_record_use_is_bounded_dropping_the_oldest():
    full = {f"n{i}": float(i + 1) for i in range(32)}
    assert len(ct.record_use(full, "n0", 100)) == 32                  # re-using one keeps the size
    got = ct.record_use(full, "new", 100)
    assert len(got) == 32 and "n0" not in got and "n1" in got and got["new"] == 100.0
    assert len(ct.record_use({"a": 1, "b": 2}, "c", 3, limit=3)) == 3
    got = ct.record_use({"a": 1, "b": 2, "c": 3}, "d", 4, limit=3)
    assert set(got) == {"b", "c", "d"}
    got = ct.record_use({"a": 1, "b": 2, "c": 3, "d": 4}, "e", 10, limit=2)
    assert set(got) == {"d", "e"}
    original = {"a": 1}
    ct.record_use(original, "b", 2)
    assert original == {"a": 1}


def test_manual_detection_is_by_exact_string_and_tolerates_junk_rows():
    assert ct.is_manual("a", ["a", "b"]) and not ct.is_manual("c", ["a"])
    assert ct.is_manual("a", [[1], 5, None, "a"])
    assert not ct.is_manual(["a"], ["a"]) and not ct.is_manual(5, [5]) and not ct.is_manual(" a", ["a"])


def test_the_picker_selection_row():
    names = ["A", "B"]
    assert ct.select_index(names, "B") == 1 and names == ["A", "B"]
    names = ["A"]
    assert ct.select_index(names, "Saved") == 0 and names == ["Saved", "A"]
    names = ["A", "B"]
    assert ct.select_index(names, "") == 0 and names == [ct.CHOOSE_RECEIVER, "A", "B"]
    assert ct.CHOOSE_RECEIVER == "Choose a receiver…"
    names = []
    assert ct.select_index(names, "") == 0 and names == [ct.CHOOSE_RECEIVER]
