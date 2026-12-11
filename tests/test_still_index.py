"""Scrub still index: plan, lookup, eviction, resumable build (#2071, #423); fake decoder only."""
from __future__ import annotations

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import still_index  # noqa: E402
from still_index import StillStore  # noqa: E402

JPEG = b"\xff\xd8" + b"x" * 20 + b"\xff\xd9"


def test_density_short_medium_feature_and_unknown():
    assert still_index.plan(0) == (5.0, ())
    assert still_index.plan(None)[1] == () and still_index.plan(float("nan"))[1] == ()
    assert still_index.plan(-5)[1] == ()
    step, times = still_index.plan(95)                  # short: every 5 s
    assert step == 5.0 and times[:3] == (0, 5.0, 10.0) and len(times) == 19
    step, times = still_index.plan(1800)                # medium episode
    assert step == 5.0 and len(times) == 360
    step, times = still_index.plan(7200)                # two-hour feature
    assert step == 5.0 and len(times) == 1440 and times[-1] == 7195
    step, times = still_index.plan(10800)
    assert step == 5.0 and len(times) == 2160
    step, times = still_index.plan(100000)              # absurd length stays capped
    assert len(times) == 2160 and step == 100000 / 2160


def test_coarse_first_covers_timeline_and_is_a_permutation():
    seq = [float(i) for i in range(20)]
    order = still_index.coarse_first(seq)
    assert sorted(order) == seq and order[:3] == [0.0, 8.0, 16.0]


def test_put_lookup_nearest_tolerance_and_validation(tmp_path):
    store = StillStore(tmp_path)
    assert store.put("qh:a", 10, JPEG, step=5.0, duration=100)
    assert not store.put("qh:a", 15, b"notjpeg")
    assert not store.put("../x", 15, JPEG)
    assert store.lookup("qh:a", 12)[0] == 10.0
    assert store.lookup("qh:a", 14.9)[0] == 10.0
    assert store.lookup("qh:a", 16) is None          # beyond the planned step
    assert store.lookup("qh:a", 16, tolerance=10)[0] == 10.0
    assert store.lookup("qh:none", 1) is None and store.lookup("qh:a", -1) is None
    assert store.lookup("qh:a", float("nan")) is None


def test_progress(tmp_path):
    store = StillStore(tmp_path)
    for t in (0, 5, 10):
        store.put("k", t, JPEG)
    assert store.progress("k", 40) == (3, 8)


def test_eviction_is_lru_and_protects(tmp_path):
    store = StillStore(tmp_path, cap_bytes=2 * len(JPEG) + 1)
    for i, key in enumerate(("a", "b", "c")):
        store.put(key, 0, JPEG)
        store.put(key, 5, JPEG)
        os.utime(tmp_path / key, (100 + i, 100 + i))
    assert store.evict(protect=["a"]) == 2
    assert (tmp_path / "a").exists() and not (tmp_path / "b").exists()
    assert not (tmp_path / "c").exists()


def test_build_resumes_and_skips_existing(tmp_path):
    store = StillStore(tmp_path)
    calls = []

    def decoder(path, stream, t):
        calls.append(t)
        return JPEG

    stop = {"n": 0}

    def pause():
        stop["n"] += 1
        return stop["n"] > 5

    assert still_index.build(store, "k", "/m.mkv", 100, 0, decoder=decoder, pause=pause) == "paused"
    first = list(calls)
    assert len(first) == 5 and first[0] == 0.0
    assert still_index.build(store, "k", "/m.mkv", 100, 0, decoder=decoder) == "done"
    assert not set(first) & set(calls[5:])               # resumed, nothing redone
    assert store.progress("k", 100) == (20, 20)


def test_build_cancel_and_failure(tmp_path):
    store = StillStore(tmp_path)
    assert still_index.build(store, "k", "/m", 100, 0, decoder=lambda *a: JPEG,
                             cancelled=lambda: True) == "cancelled"

    def bad(*a):
        raise RuntimeError("no ffmpeg")

    assert still_index.build(store, "z", "/m", 100, 0, decoder=bad) == "failed"
    assert still_index.build(store, "z", "/m", 0, 0, decoder=bad) == "failed"


def test_scrub_preview_answers_from_index_without_decoding(tmp_path):
    from web_scrub_preview import ScrubPreview, Source

    store = StillStore(tmp_path)
    store.put("k", 10, JPEG, step=5.0, duration=100)
    started, decoded = [], []
    preview = ScrubPreview(started.append, decoder=lambda s, t: decoded.append(t) or JPEG,
                           still_lookup=store.lookup)
    preview.set_source(Source("sid", tmp_path / "m.mkv", 100.0, 0, key="k"))
    frame = preview.request("sid", 12.0)
    assert frame is not None and frame.position == 10.0 and frame.jpeg == JPEG
    assert started == [] and decoded == []                    # instant, no decode scheduled
    assert preview.request("other", 12.0) is None             # session fence still holds
    started.clear()
    exact = preview.request("sid", 12.0, exact=True)           # settled: index answer + exact decode
    assert exact.position == 10.0 and len(started) == 1


def test_scrub_preview_without_key_or_with_failing_lookup_is_unchanged(tmp_path):
    from web_scrub_preview import ScrubPreview, Source

    def boom(key, position):
        raise RuntimeError("disk gone")

    started = []
    preview = ScrubPreview(started.append, still_lookup=boom)
    preview.set_source(Source("sid", tmp_path / "m.mkv", 100.0, 0))
    assert preview.request("sid", 3.0) is None and len(started) == 1
    started.clear()
    preview = ScrubPreview(started.append, still_lookup=boom)
    preview.set_source(Source("sid2", tmp_path / "m.mkv", 100.0, 0, key="k"))
    assert preview.request("sid2", 3.0) is None and len(started) == 1


def test_preview_frame_nice_prefixes_command(monkeypatch):
    import screenshot

    seen = {}

    class Result:
        returncode, stdout, stderr = 0, JPEG, b""

    def run(command, **kw):
        seen["command"] = command
        return Result()

    monkeypatch.setattr(screenshot.subprocess, "run", run)
    monkeypatch.setattr(screenshot.shutil, "which", lambda name: "/usr/bin/nice")
    monkeypatch.setattr(screenshot.media_tools, "resolve_media_tool", lambda n: n)
    monkeypatch.setattr(screenshot.Path, "stat",
                        lambda self, **kw: type("S", (), {"st_mode": 0o100644})())
    assert screenshot.preview_frame(Path("/m.mkv"), 1.0, nice=15) == JPEG
    assert seen["command"][:3] == ["/usr/bin/nice", "-n", "15"]
    screenshot.preview_frame(Path("/m.mkv"), 1.0)
    assert seen["command"][0] == "ffmpeg"


def test_five_second_upgrade_reuses_legacy_frames_after_restart(tmp_path):
    old = StillStore(tmp_path)
    for t in range(0, 40, 10):
        assert old.put("k", t, JPEG, step=10.0, duration=40)
    calls = []
    new = StillStore(tmp_path)
    assert still_index.build(new, "k", "/m", 40, 0,
                             decoder=lambda p, v, t: calls.append(t) or JPEG) == "done"
    assert sorted(calls) == [5, 15, 25, 35]
    restarted = StillStore(tmp_path)
    assert restarted.meta("k") == {"step": 5.0, "duration": 40}
    assert restarted.progress("k", 40) == (8, 8)
    assert restarted.lookup("k", 36)[0] == 35
    assert still_index.build(restarted, "k", "/m", 40, 0,
                             decoder=lambda *a: calls.append("unexpected")) == "done"
    assert len(calls) == 4
