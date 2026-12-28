import pytest

import stream_health
import stream_health_view as v


def test_no_snapshot_is_not_measured():
    assert v.rows(None) == [("Stream health", "not measured")]


def test_unmeasured_series_say_so_and_never_invent_numbers():
    rows = dict(v.rows(stream_health.StreamHealth().snapshot()))
    assert rows["Throughput"] == "not measured" and rows["HLS latency"] == "not measured"


def test_measured_values_render_with_units_and_failure_rate():
    h = stream_health.StreamHealth()
    for k in (4000, 6000):
        h.throughput(k)
    h.latency(850)
    h.segment(True)
    h.segment(False, "seg7")
    h.recovered("encoder restart")
    rows = dict(v.rows(h.snapshot()))
    assert rows["Throughput"].startswith("6.0 Mbit/s")
    assert "850 ms" in rows["HLS latency"]
    assert "1 ok, 1 failed (50.0% failing)" == rows["Segments"]
    assert rows["Recoveries"] == "1"
    assert any("encoder restart" in e for e in v.recent_events(h.snapshot()))


def test_rows_combine_server_measurements_with_receiver_state():
    server = stream_health.StreamHealth()
    server.throughput(6000)
    server.latency(850)
    server.segment(True, "seg-1")
    server.segment(False, "seg-2")
    receiver = stream_health.StreamHealth()
    receiver.decoder_state("playing")
    receiver.recovered("encoder restart")

    rows = dict(v.rows(server.snapshot(), receiver.snapshot()))
    assert rows["Throughput"].startswith("6.0 Mbit/s")
    assert "850 ms" in rows["HLS latency"]
    assert rows["Decoder"] == "playing"
    assert rows["Segments"] == "1 ok, 1 failed (50.0% failing)"
    assert rows["Recoveries"] == "1"


def test_rows_leave_server_metrics_unmeasured_when_only_receiver_state_exists():
    rows = dict(v.rows(None, {"decoder": "unknown", "recoveries": 0}))
    assert rows["Throughput"] == "not measured"
    assert rows["HLS latency"] == "not measured"
    assert rows["Segments"] == "not measured"


# Hostile or partial snapshots (a stale file, a newer/older writer, a clock glitch) must degrade to
# "not measured" or be skipped; they must never raise or print nan/inf/negative figures.
_NAN, _INF = float("nan"), float("inf")


@pytest.mark.parametrize("last", [_NAN, _INF, -1.0, None, "x", 10**400], ids=["nan", "inf", "negative", "none", "str", "huge"])
def test_rows_never_print_unusable_stat_values(last):
    out = dict(v.rows({"throughput_kbps": {"last": last, "median": 1, "p95": 1, "samples": 1}}))
    assert out["Throughput"] == "not measured", out


def test_rows_tolerate_a_partial_stat():
    assert dict(v.rows({"latency_ms": {"last": 5}}))["HLS latency"] == "not measured"


@pytest.mark.parametrize("rate", [_NAN, _INF, "x", 10**400, 7.5], ids=["nan", "inf", "str", "huge", "over-one"])
def test_rows_ignore_an_unusable_failure_rate(rate):
    seg = dict(v.rows({"segments_ok": 1, "segments_failed": 1, "failure_rate": rate}))["Segments"]
    assert seg == "1 ok, 1 failed", seg


@pytest.mark.parametrize("events", [5, "abc", {"kind": "a"}, [None], [5, {"kind": "ok"}]],
                         ids=["int", "str", "dict", "none-item", "mixed"])
def test_recent_events_skips_malformed_entries(events):
    got = v.recent_events({"recent_events": events})
    assert all(isinstance(line, str) for line in got)
    if events == [5, {"kind": "ok"}]:
        assert got == ["ok"]
