import pytest

import recovery_view
from stream_watchdog import StreamWatchdog

S = object()


def _tick(w, now, enc, rcv, state="PLAYING"):
    return w.observe(session=S, epoch=1, now=now, receiver_state=state, owned=True, busy=False,
                     encoder_seconds=enc, receiver_seconds=rcv)


def test_healthy_hides_banner():
    w = StreamWatchdog()
    for t in range(0, 10):
        _tick(w, t, t, t)
    assert w.status()["stage"] == "ok" and not recovery_view.view(w.status())["show"]


def test_slow_is_visible_long_before_restart():
    w = StreamWatchdog()
    _tick(w, 0, 0, 0)
    _tick(w, 1, 1, 1)
    assert _tick(w, 8, 1, 1) is None  # 7 s without progress: no restart yet...
    st = w.status()
    assert st["stage"] == "suspect" and st["stalled_for"] >= 6   # ...but the UI already says so
    v = recovery_view.view(st)
    assert v["show"] and v["level"] == "warn" and "restart automatically" in v["detail"]


def test_restart_then_recovering_then_exhausted():
    w = StreamWatchdog(max_restarts=1)
    _tick(w, 0, 0, 0)
    _tick(w, 1, 1, 1)
    assert _tick(w, 30, 1, 1) == "encoder_stalled"
    st = w.status()
    assert st["stage"] == "recovering" and "attempt 1 of 1" in recovery_view.view(st)["detail"]
    _tick(w, 31, 0, 0)
    _tick(w, 70, 0, 0)  # stalls again, budget used
    assert w.status()["stage"] in {"exhausted", "suspect"}
    assert _tick(w, 100, 0, 0) in (None, "recovery_exhausted")
    assert recovery_view.view(w.status())["show"]


def test_paused_or_idle_never_alarms():
    w = StreamWatchdog()
    assert w.status()["stage"] == "idle"
    _tick(w, 0, 0, 0, "PAUSED")
    _tick(w, 60, 0, 0, "PAUSED")
    assert w.status()["stage"] == "ok"


def test_phase_only_and_garbage():
    assert recovery_view.view(None, "recovering")["show"]
    assert not recovery_view.view({"stage": "weird"})["show"]
    assert not recovery_view.view({})["show"]


@pytest.mark.parametrize("secs", [float("nan"), float("inf"), -5, True, "3"], ids=["nan", "inf", "negative", "bool", "str"])
def test_banner_survives_hostile_seconds(secs):
    """A stepped-back clock or odd snapshot must never crash or print a negative duration."""
    got = recovery_view.view({"stage": "suspect", "side": "encoder", "stalled_for": secs, "restarts": 0, "max_restarts": 1})
    assert got["show"] and "for " not in got["detail"] and "-" not in got["detail"], (secs, got)


@pytest.mark.parametrize("used,cap", [("1", 2), (None, None), (1, None), (float("nan"), 2)],
                         ids=["str-counter", "none-counters", "none-cap", "nan-counter"])
def test_banner_survives_hostile_counters(used, cap):
    for stage in ("suspect", "recovering"):
        got = recovery_view.view({"stage": stage, "restarts": used, "max_restarts": cap})
        assert got["show"] and "None" not in got["detail"] and "nan" not in got["detail"], (stage, used, cap, got)


def test_banner_survives_hostile_status_values():
    """A stepped-back clock or odd snapshot must never crash or print a negative duration."""
    import math

    for secs in (float("nan"), float("inf"), -5, True, "3"):
        got = recovery_view.view({"stage": "suspect", "side": "encoder", "stalled_for": secs, "restarts": 0, "max_restarts": 1})
        assert got["show"] and "for " not in got["detail"] and "-" not in got["detail"], (secs, got)
    for used, cap in (("1", 2), (None, None), (1, None), (math.nan, 2)):
        got = recovery_view.view({"stage": "recovering", "restarts": used, "max_restarts": cap})
        assert got["show"] and "attempt" in got["detail"], (used, cap, got)
