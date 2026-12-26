"""One bounded cascade evaluation per emitted EQ graph (#9853)."""
import pytest

import parametric_eq as eq


@pytest.mark.parametrize("limiter", [True, False])
@pytest.mark.parametrize("bypass", [True, False])
@pytest.mark.parametrize("name", ["flat", "speech", "warm_vocal", "custom"])
def test_filter_graph_uses_one_peak_calculation(monkeypatch, limiter, bypass, name):
    bands = [eq.band("peak", 1000, 9, 2)] * 3 + [eq.band()] * 3
    original = eq._peak_boost_db
    calls = []

    def counted(*args, **kwargs):
        calls.append(1)
        return original(*args, **kwargs)

    monkeypatch.setattr(eq, "_peak_boost_db", counted)
    result = eq.filter_args(name, bands, bypass, limiter=limiter)
    assert len(calls) == (0 if bypass else 1)
    if bypass or name == "flat":
        assert result == []
    elif name == "custom":
        assert result == [eq.HEADROOM_FORMAT, "volume=-15.0dB",
                          *["equalizer=f=1000.0:t=q:w=2.000:g=9.0"] * 3,
                          *([eq.LIMITER] if limiter else [])]


@pytest.mark.parametrize(("peak", "drive"), [(0, 12), (0.05, 12), (0.051, 12),
    (0.052, 12), (12, 12), (12.049, 12), (12.051, 12), (30, 12), (9, 0)])
def test_preamp_and_limiter_rounding_match_previous_policy(monkeypatch, peak, drive):
    monkeypatch.setattr(eq, "DRIVE_DB", drive)
    monkeypatch.setattr(eq, "_peak_boost_db", lambda *args, **kwargs: peak)
    bands = [eq.band("peak", 1000, 1)] + [eq.band()] * 5
    excess = peak - drive
    preamp = -round(excess, 1) if excess >= 0.05 else 0.0
    expected = [eq.HEADROOM_FORMAT]
    if preamp:
        expected.append(f"volume={preamp:.1f}dB")
    expected.append("equalizer=f=1000.0:t=q:w=1.000:g=1.0")
    if peak + preamp > 0.051:
        expected.append(eq.LIMITER)
    assert eq.headroom_db("custom", bands) == preamp
    assert eq.filter_args("custom", bands) == expected
