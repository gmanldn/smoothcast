"""JSON can carry integers of any size and floats like 1e999 (inf): float()/int() on them raises
OverflowError, which these readers did not catch. audio and other clamps must degrade like any unusable value."""
import pytest

import browser_single_open
import equalizer
import library_replication
import live_levels
import noise_reduction
import parametric_eq

HUGE, INF = 10**400, float("inf")

CASES = {
    "browser_single_open._live": lambda v: browser_single_open._live({"at": v, "token": "x"}, 1.0, 10.0),
    "equalizer.clamp": lambda v: equalizer.clamp([v] * 10),
    "library_replication._clamp": library_replication._clamp,
    "live_levels._clamp": lambda v: live_levels._clamp(v, -60.0),
    "noise_reduction._num": lambda v: noise_reduction._num(v, 0.0, 1.0, 0.5),
    "parametric_eq._num": lambda v: parametric_eq._num(v, 0.0, 1.0, 0.5),
}


@pytest.mark.parametrize("name", sorted(CASES))
@pytest.mark.parametrize("hostile", [HUGE, -HUGE, INF], ids=["huge", "-huge", "inf"])
def test_huge_or_infinite_numbers_degrade_like_any_unusable_value(name, hostile):
    fn = CASES[name]
    try:
        fn(hostile)
    except OverflowError as exc:
        pytest.fail(f"{name} raised {exc!r}")
