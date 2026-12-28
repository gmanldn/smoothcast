from __future__ import annotations

import importlib.util
import pathlib

_spec = importlib.util.spec_from_file_location(
    "bisect_test_pollution", pathlib.Path(__file__).resolve().parents[1] / "scripts" / "bisect_test_pollution.py")
bisect_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(bisect_mod)


def test_finds_the_single_polluter_in_few_probes():
    tests = [f"t{i}" for i in range(16)]
    probes = []

    def fails_with(subset):
        probes.append(len(subset))
        return "t11" in subset

    assert bisect_mod.narrow_polluter(tests, fails_with) == "t11"
    assert len(probes) <= 2 + 2 * 4


def test_returns_none_when_victim_fails_regardless_of_order():
    assert bisect_mod.narrow_polluter(["a", "b"], lambda subset: False) is None


def test_returns_none_when_two_tests_are_needed_together():
    assert bisect_mod.narrow_polluter(
        ["a", "b", "c", "d"], lambda subset: "a" in subset and "d" in subset) is None


def test_empty_candidates_is_not_order_dependent():
    assert bisect_mod.narrow_polluter([], lambda subset: True) is None
