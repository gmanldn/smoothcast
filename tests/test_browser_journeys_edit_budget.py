"""``edit_is_quick``: a slow edit on a big list is judged against the host's own speed."""
from __future__ import annotations

from browser_journeys import edit_is_quick


def test_one_sample_just_over_the_cap_on_a_busy_host_is_not_a_regression():
    # The tiny queue was slow too (host load), so the 1,000-item edit is not list-size cost.
    assert edit_is_quick(3100.0, baseline_ms=1500.0)


def test_a_size_dependent_slowdown_on_a_calm_host_still_fails():
    assert not edit_is_quick(3100.0, baseline_ms=120.0)
    assert not edit_is_quick(6000.0, baseline_ms=1500.0)


def test_inside_the_cap_is_always_quick_and_the_ceiling_is_absolute():
    assert edit_is_quick(2999.0, baseline_ms=1.0)
    assert not edit_is_quick(10000.0, baseline_ms=5000.0)
