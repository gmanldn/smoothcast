import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from stream_health import StreamHealth


def test_nothing_measured_reports_unknown_not_ok():
    s = StreamHealth().snapshot()
    assert s["throughput_kbps"] is None and s["latency_ms"] is None
    assert s["decoder"] == "unknown" and s["failure_rate"] is None


def test_series_events_and_counts():
    h = StreamHealth(clock=lambda: 7.0)
    for v in (100, 200, 300, float("nan"), True, -1, "x"):
        h.throughput(v)
    h.latency(40)
    h.segment(True)
    h.segment(False, "seg7.ts")
    h.recovered("retry")
    h.decoder_state("playing")
    s = h.snapshot()
    assert s["throughput_kbps"]["samples"] == 3 and s["throughput_kbps"]["median"] == 200
    assert s["latency_ms"]["last"] == 40 and s["failure_rate"] == 0.5 and s["recoveries"] == 1
    assert [e["kind"] for e in s["recent_events"]] == ["segment_failed", "recovered"]
    assert s["decoder"] == "playing"


def test_unknown_decoder_state_is_not_trusted_and_series_are_bounded():
    h = StreamHealth()
    h.decoder_state("great")
    assert h.decoder == "unknown"
    for i in range(500):
        h.throughput(i)
        h.segment(False)
    assert h.snapshot()["throughput_kbps"]["samples"] == 60 and len(h.snapshot()["recent_events"]) == 10


def test_snapshot_reader_never_reads_on_caller_and_coalesces(tmp_path):
    import stream_health as health

    now = [100.0]
    reader = health.SnapshotReader(clock=lambda: now[0])
    jobs = []
    paths = []

    def directory():
        paths.append(True)
        return tmp_path

    def submit(work, **kwargs):
        jobs.append((work, kwargs))
        return True

    health.write_snapshot(tmp_path, {"segments_ok": 4})
    for _ in range(100):
        assert reader.get(directory, submit) is None
    assert len(jobs) == 1 and not paths
    work, callbacks = jobs.pop()
    callbacks["done"](work())
    assert paths == [True]
    assert reader.get(directory, submit) == {"segments_ok": 4}
    assert not jobs
    now[0] += 1.0
    assert reader.get(directory, submit) == {"segments_ok": 4}
    assert len(jobs) == 1
    # A slow/blocked next read cannot make an expired sample look fresh.
    now[0] += health.SNAPSHOT_MAX_AGE
    assert reader.get(directory, submit) is None
    assert len(jobs) == 1
    jobs[0][1]["failed"]("disk unavailable")
    assert reader.get(directory, submit) is None


def test_snapshot_reader_rejects_late_sample_and_oversized_file(tmp_path):
    import stream_health as health

    now = [100.0]
    reader = health.SnapshotReader(clock=lambda: now[0])
    jobs = []
    def submit(work, **kwargs):
        jobs.append((work, kwargs))
        return True

    health.write_snapshot(tmp_path, {"segments_ok": 4})
    assert reader.get(lambda: tmp_path, submit) is None
    work, callbacks = jobs.pop()
    sample = work()
    now[0] += health.SNAPSHOT_MAX_AGE + 1
    callbacks["done"](sample)
    assert reader.get(lambda: tmp_path, submit) is None
    (tmp_path / health.SNAPSHOT_NAME).write_text(" " * 65_537)
    assert health.read_snapshot(tmp_path) is None


def test_counter_generation_survives_updates_but_not_replacement(tmp_path):
    import re
    import stream_health as health

    first = StreamHealth()
    generation = first.snapshot()["counter_generation"]
    assert re.fullmatch(r"[0-9a-f]{32}", generation)
    first.segment(True)
    first.recovered()
    assert first.snapshot()["counter_generation"] == generation

    # A replacement can overtake old counters before the next observation.
    replacement = StreamHealth()
    for _ in range(3):
        replacement.segment(True)
    snapshot = replacement.snapshot()
    assert snapshot["segments_ok"] > first.snapshot()["segments_ok"]
    assert snapshot["counter_generation"] != generation
    health.write_snapshot(tmp_path, snapshot, now=100.0)
    assert health.read_snapshot(tmp_path, now=101.0)["counter_generation"] == snapshot["counter_generation"]
