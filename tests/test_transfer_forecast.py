"""Transfer readiness forecast: ranges, unknowns and bottleneck evidence (#5158)."""
import transfer_forecast as tf


def f(**kw):
    base = dict(total_bytes=1000, verified_bytes=0, startup_bytes=100, rate_bps=10, sample_age_s=1)
    base.update(kw)
    return tf.forecast(**base)


def test_start_and_completion_are_ranges_not_false_precision():
    r = f()
    assert r["state"] == "estimate"
    lo, hi = r["start_s"]
    assert lo < 10 < hi            # 100 bytes at 10 B/s centre is 10 s
    clo, chi = r["complete_s"]
    assert clo < 100 < chi and clo > lo


def test_already_verified_startup_range_is_ready_now_with_completion_still_estimated():
    r = f(verified_bytes=100)
    assert r["state"] == "ready" and r["start_s"] == (0, 0) and r["complete_s"][0] > 0


def test_fully_verified_transfer_is_complete():
    r = f(verified_bytes=1000)
    assert r["complete_s"] == (0, 0) and r["state"] == "ready"


def test_zero_progress_stale_and_stalled_samples_are_unknown():
    for kw in ({"rate_bps": 0}, {"sample_age_s": 999}, {"stalled": True}, {"rate_bps": None}):
        r = f(**kw)
        assert r["state"] == "unknown" and r["start_s"] is None and r["complete_s"] is None


def test_unknown_total_still_forecasts_start_but_not_completion():
    r = f(total_bytes=None)
    assert r["state"] == "estimate" and r["start_s"] and r["complete_s"] is None


def test_startup_unknown_gives_no_start_estimate_but_verified_state_wins():
    assert f(startup_bytes=None)["start_s"] is None
    assert f(startup_bytes=None, rate_bps=0)["state"] == "unknown"


def test_invalid_and_inconsistent_numbers_never_raise_or_invent():
    for kw in ({"verified_bytes": -1}, {"verified_bytes": 2000}, {"total_bytes": True},
               {"rate_bps": 1.5}, {"startup_bytes": 5000}):
        assert f(**kw)["state"] == "unknown"


def test_progress_reset_below_previous_is_just_a_new_forecast():
    assert f(verified_bytes=0)["start_s"] and f(verified_bytes=50)["start_s"][1] < f(verified_bytes=0)["start_s"][1]


def test_bottleneck_is_slowest_measured_leg_and_never_inferred():
    assert f(leg_bps={"source": 50, "link": 5, "storage": 20})["bottleneck"] == "link"
    assert f(leg_bps={"source": None, "link": 0})["bottleneck"] is None
    assert f(leg_bps={"gpu": 1, "source": 9})["bottleneck"] == "source"
    assert f()["bottleneck"] is None


def test_calibration_on_deterministic_synthetic_transfer():
    # A steady 10 B/s transfer: the true remaining time must sit inside every forecast range.
    total, startup, rate = 1000, 100, 10
    for t in range(0, 100, 7):
        r = tf.forecast(total_bytes=total, verified_bytes=t * rate, startup_bytes=startup,
                        rate_bps=rate, sample_age_s=0)
        lo, hi = r["complete_s"]
        assert lo <= (total - t * rate) / rate <= hi
