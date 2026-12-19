from __future__ import annotations

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import torrent_bandwidth as tb  # noqa: E402

JOBS = [tb.Job("bg", "background"), tb.Job("nx", "next"), tb.Job("pl", "playing")]


def by_id(decisions):
    return {d.job_id: d for d in decisions}


def run(buffer_s, **kw):
    kw.setdefault("throughput_bps", 4_000_000)
    kw.setdefault("playback_bps", 1_000_000)
    return by_id(tb.arbitrate(JOBS, buffer_s=buffer_s, **kw))


def test_playing_never_limited_and_ordered_first():
    out = tb.arbitrate(JOBS, throughput_bps=1, buffer_s=0, playback_bps=1_000_000)
    assert [d.job_id for d in out] == ["pl", "nx", "bg"]
    assert out[0].limit_bps == 0 and out[0].reason == "playback"


def test_low_buffer_throttles_background_but_keeps_warm():
    d = run(5)
    assert d["bg"].limit_bps == tb.WARM_FLOOR_BPS and d["bg"].reason == "buffer-low"


def test_healthy_buffer_unthrottles_background():
    d = run(60)
    assert d["bg"].limit_bps == 0 and d["bg"].reason == "buffer-healthy"


def test_hysteresis_holds_state_between_thresholds():
    assert tb.next_throttled(30, True) is True
    assert tb.next_throttled(30, False) is False
    assert tb.next_throttled(tb.HIGH_BUFFER_S, True) is False
    assert tb.next_throttled(tb.LOW_BUFFER_S - 0.1, False) is True
    assert run(30, was_throttled=True)["bg"].reason == "buffer-low"


def test_prefetch_requires_consent_and_budget():
    assert run(60)["nx"].reason == "prefetch-no-consent"
    d = run(60, prefetch_consent=True, prefetch_budget_bytes=10)
    assert d["nx"].reason == "prefetch"
    assert d["nx"].limit_bps == int((4_000_000 - 1_250_000) * tb.PREFETCH_SHARE)
    spent = tb.arbitrate([tb.Job("nx", "next", prefetched_bytes=10)], throughput_bps=4_000_000,
                         buffer_s=60, playback_bps=0, prefetch_consent=True,
                         prefetch_budget_bytes=10)
    assert spent[0].reason == "prefetch-budget-spent"


def test_prefetch_throttled_on_low_buffer_and_paused_wins():
    d = run(5, prefetch_consent=True, prefetch_budget_bytes=10)
    assert d["nx"].reason == "buffer-low"
    paused = tb.arbitrate([tb.Job("bg", "background", paused=True)], throughput_bps=1,
                          buffer_s=60, playback_bps=0)
    assert paused[0].limit_bps == 0 and paused[0].reason == "paused"


def test_slow_connection_prefetch_keeps_warm_floor():
    d = run(60, throughput_bps=500_000, prefetch_consent=True, prefetch_budget_bytes=10)
    assert d["nx"].limit_bps == tb.WARM_FLOOR_BPS
