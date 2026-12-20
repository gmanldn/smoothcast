"""Non-finite volume values must not raise or become a loud 100% (castctl)."""
import pytest

import castctl


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), float("-inf")])
def test_volume_rejects_non_finite_without_sending(bad, monkeypatch):
    sent = []
    monkeypatch.setattr(castctl, "command", lambda *a: sent.append(a) or (True, ""))
    ok, message = castctl.volume("TV", bad)
    assert ok is False and message
    assert sent == []


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), float("-inf")])
def test_volume_percent_ignores_non_finite_level(bad):
    assert castctl.volume_percent({"volume_level": bad}) is None


def test_volume_percent_still_scales_and_clamps():
    assert castctl.volume_percent({"volume_level": 0.5}) == 50
    assert castctl.volume_percent({"volume_level": 250}) == 100
