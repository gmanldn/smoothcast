from __future__ import annotations

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import prefetch_scheduler as ps
import torrent_bandwidth as tb

GIB = 1024 ** 3
HEALTHY = {"buffer_s": 60.0}


def run(sched, **kw):
    args = dict(next_item="b", playback=lambda: HEALTHY, free_disk=lambda: 100 * GIB,
                inflight=0, now=1000.0, consent=True)
    args.update(kw)
    return sched.tick(**args)


def test_consent_off():
    d = run(ps.PrefetchScheduler(), consent=False)
    assert (d.start, d.reason) == (False, "no-consent")


def test_no_playback():
    assert run(ps.PrefetchScheduler(), playback=lambda: None).reason == "no-playback"


def test_buffer_low():
    d = run(ps.PrefetchScheduler(), playback=lambda: {"buffer_s": 5.0})
    assert (d.start, d.reason) == (False, "buffer-low")


def test_cooldown_then_ok_after_clock_advance():
    s = ps.PrefetchScheduler()
    assert run(s, next_item="b").start
    d = run(s, next_item="c", now=1010.0)
    assert (d.start, d.reason) == (False, "cooldown")
    assert run(s, next_item="c", now=1000.0 + tb.PREFETCH_COOLDOWN_S + 1).start


def test_inflight_cap():
    assert run(ps.PrefetchScheduler(), inflight=1).reason == "inflight-cap"


def test_disk_low():
    d = run(ps.PrefetchScheduler(), free_disk=lambda: 1 * GIB)
    assert (d.start, d.reason) == (False, "disk-low")


def test_already_tried_item_not_retried():
    s = ps.PrefetchScheduler()
    assert run(s).start
    d = run(s, now=5000.0)
    assert (d.start, d.reason) == (False, "already-tried")


def test_no_next_item():
    assert run(ps.PrefetchScheduler(), next_item=None).reason == "no-next-item"


def test_ok_path_budget_and_item():
    d = run(ps.PrefetchScheduler())
    assert d.start and d.reason == "ok" and d.item_id == "b"
    assert 0 < d.budget_bytes <= tb.PREFETCH_MAX_BYTES


def test_probe_failure_is_a_skip():
    def boom():
        raise OSError("disk")
    d = run(ps.PrefetchScheduler(), free_disk=boom)
    assert (d.start, d.reason) == (False, "probe-failed")


def test_trace_is_bounded():
    s = ps.PrefetchScheduler(trace_max=3)
    for i in range(10):
        run(s, consent=False, now=float(i))
    assert len(s.trace) == 3
