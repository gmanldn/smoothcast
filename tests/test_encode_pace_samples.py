"""Encoder rate decisions require continuous, valid samples (Refs #10597)."""
import pytest

import encode_pace


def slow_window():
    pace = encode_pace.Pace()
    for tick in range(16):
        pace.observe(float(tick), 0.5 * tick)
    assert pace.slow()
    return pace


@pytest.mark.parametrize("bad", [None, True, "3", float("nan"), float("inf"), -1, 10**400],
                         ids=["missing", "boolean", "text", "nan", "inf", "negative", "overflow"])
def test_invalid_progress_invalidates_old_slow_verdict(bad):
    pace = slow_window()
    pace.observe(16.0, bad)
    assert pace.rate() is None and not pace.slow()
    for tick in range(17, 32):
        pace.observe(float(tick), 8 + (tick - 17))
        assert pace.rate() is None
    pace.observe(32.0, 23.0)
    assert pace.rate() == pytest.approx(1.0) and not pace.slow()


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), -1, True, 10**400],
                         ids=["nan", "inf", "negative", "boolean", "overflow"])
def test_invalid_clock_cannot_preserve_slow_verdict(bad):
    pace = slow_window()
    pace.observe(bad, 8.0)
    assert pace.rate() is None and not pace.slow()


def test_unobserved_full_window_is_not_measured_encoder_starvation():
    pace = slow_window()
    pace.observe(60.0, 8.0)
    assert pace.rate() is None and not pace.slow()
    for tick in range(61, 76):
        pace.observe(float(tick), 8 + (tick - 60) * 0.7)
    assert pace.slow() and pace.rate() == pytest.approx(0.7)


def test_same_timestamp_samples_are_coalesced_without_losing_window():
    pace = slow_window()
    for _ in range(10000):
        pace.observe(15.0, 7.5)
    assert len(pace._samples) == 16
    assert pace.rate() == pytest.approx(0.5)
    pace.observe(16.0, 8.0)
    assert pace.rate() == pytest.approx(0.5)


def test_short_gap_and_finished_encoder_preserve_existing_contract():
    pace = encode_pace.Pace()
    for tick in range(16):
        if tick != 8:
            pace.observe(float(tick), float(tick))
    assert pace.rate() == pytest.approx(1.0) and not pace.slow()
    pace.observe(16.0, None, done=True)
    pace.observe(17.0, None)
    for tick in range(18, 40):
        pace.observe(float(tick), 16.0)
    assert pace.rate() is None and not pace.slow()
