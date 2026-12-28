from __future__ import annotations

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import torrent_bandwidth as tb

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


def test_telemetry_exposes_rate_buffer_priority_reason():
    jobs = [tb.Job("b", "background"), tb.Job("p", "playing")]
    snap = tb.telemetry(tb.arbitrate(jobs, throughput_bps=1_000_000, buffer_s=5.04,
                                     playback_bps=100_000),
                        throughput_bps=1_000_000, buffer_s=5.04)
    assert snap["throughput_bps"] == 1_000_000 and snap["buffer_s"] == 5.0
    assert [(j["job_id"], j["priority"], j["reason"]) for j in snap["jobs"]] == [
        ("p", 0, "playback"), ("b", 2, "buffer-low")]


def test_download_limit_arg_default_unchanged_without_playback():
    assert tb.download_limit_arg(None) == "8M"
    assert tb.download_limit_arg({"buffer_s": 1}) == "8M"  # malformed state falls back


def test_download_limit_arg_throttles_on_low_buffer_only():
    low = {"throughput_bps": 4_000_000, "buffer_s": 5, "playback_bps": 1_000_000}
    assert tb.download_limit_arg(low) == str(tb.WARM_FLOOR_BPS)
    assert tb.download_limit_arg({**low, "buffer_s": 60}) == "8M"


GIB = 1024 ** 3
HEALTHY = {"buffer_s": 60.0, "was_throttled": False}


def _allow(**kw):
    args = dict(consent=True, free_disk_bytes=100 * GIB, inflight=0, playback=HEALTHY)
    args.update(kw)
    return tb.prefetch_allowance(**args)


def test_prefetch_allowance_ok_is_capped_and_disk_scaled():
    assert _allow() == (tb.PREFETCH_MAX_BYTES, "ok")
    budget, why = _allow(free_disk_bytes=15 * GIB)
    assert why == "ok" and budget == int(10 * GIB * tb.PREFETCH_DISK_FRACTION)


def test_prefetch_allowance_refusals():
    assert _allow(consent=False) == (0, "no-consent")
    assert _allow(playback=None) == (0, "no-playback")
    assert _allow(playback={"buffer_s": "x"}) == (0, "no-playback")
    assert _allow(playback={"buffer_s": 5.0}) == (0, "buffer-low")
    assert _allow(playback={"buffer_s": 30.0, "was_throttled": True}) == (0, "buffer-low")
    assert _allow(inflight=1) == (0, "inflight-cap")
    assert _allow(free_disk_bytes=tb.PREFETCH_DISK_RESERVE) == (0, "disk-low")


def test_prefetch_allowance_cooldown_fake_clock():
    assert _allow(now=100.0, last_start=90.0) == (0, "cooldown")
    assert _allow(now=121.0, last_start=90.0)[1] == "ok"
