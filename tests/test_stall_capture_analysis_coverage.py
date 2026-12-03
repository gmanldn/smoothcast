"""Boundary coverage for buffering-episode classification (#2276)."""
from __future__ import annotations

import pytest

import stall_capture_analysis as sca


def enc(*pairs):
    return [{"t": t, "enc_out": o} for t, o in pairs]


@pytest.mark.parametrize("text, expected", [
    (None, None), ("", None), ("frame=1\nout_time_us=N/A", None),
    ("out_time_us=1000000\nout_time_us=2500000\n", 2.5),
])
def test_parse_progress_tail(text, expected):
    assert sca.parse_progress_tail(text) == expected


SS = """State Recv-Q Send-Q Local:Port Peer:Port
ESTAB 0 900 192.168.1.2:8080 192.168.1.9:5555
\t cubic rtt:12.5/3 retrans:0/4
ESTAB 0 50000 127.0.0.1:8080 127.0.0.1:4444
\t rtt:99.0/1 retrans:0/100
ESTAB 0 10 192.168.1.2:8080 192.168.1.10:6000
\t rtt:30.25/2 retrans:1/3
"""


def test_parse_ss_ignores_loopback_and_sums_remote():
    out = sca.parse_ss(SS)
    assert out == {"send_q": 900, "retrans": 7, "rtt_ms": 30.25, "peers": 2}


def test_parse_ss_includes_loopback_when_asked_and_handles_empty():
    out = sca.parse_ss(SS, ignore_local=False)
    assert out["send_q"] == 50000 and out["peers"] == 3 and out["retrans"] == 107
    assert sca.parse_ss(None) == {"send_q": 0, "retrans": 0, "rtt_ms": 0.0, "peers": 0}
    assert sca.parse_ss("garbage line\n")["peers"] == 0


def test_parse_ss_ipv6_loopback_ignored():
    text = "ESTAB 0 777 [::1]:80 [::1]:5000\n\t retrans:0/9\n"
    assert sca.parse_ss(text)["peers"] == 0 and sca.parse_ss(text)["retrans"] == 0


def test_encoder_dips_edge_cases():
    assert sca.encoder_dips([]) == (1.0, 0.0)
    assert sca.encoder_dips(enc((0, 0))) == (1.0, 0.0)
    # non-increasing time is skipped; only the invalid delta remains
    assert sca.encoder_dips(enc((5, 0), (5, 1))) == (0.0, 0.0)
    # samples lacking t or non-numeric values are ignored
    mixed = [{"t": 0, "enc_out": 0}, {"enc_out": 5}, {"t": 1, "enc_out": "x"}, {"t": 2, "enc_out": 2}]
    assert sca.encoder_dips(mixed) == (1.0, 0.0)


def test_encoder_dip_run_resets_on_recovery():
    # slow for 2s, recover, slow for 1s: longest is 2
    pts = enc((0, 0), (1, .1), (2, .2), (3, 3.2), (4, 3.3))
    speed, longest = sca.encoder_dips(pts)
    assert longest == 2.0 and speed == pytest.approx(0.1)


def test_encoder_dip_boundary_exactly_threshold():
    slow = enc(*[(t, t * 0.5) for t in range(0, 4)])  # 3s at 0.5x
    assert sca.classify_window(slow)["verdict"] == "encoder"
    short = enc(*[(t, t * 0.5) for t in range(0, 3)])  # 2s only
    assert sca.classify_window(short)["verdict"] == "receiver-side"
    at_speed = enc(*[(t, t * sca.ENCODER_SLOW) for t in range(0, 6)])  # not < SLOW
    assert sca.classify_window(at_speed)["verdict"] == "receiver-side"


def test_production_stale_boundary():
    ok = [{"t": 0, "seg_age": sca.SEGMENT_STALE_SECONDS}]
    assert sca.classify_window(ok)["verdict"] == "receiver-side"
    stale = [{"t": 0, "seg_age": sca.SEGMENT_STALE_SECONDS + 0.1}]
    assert sca.classify_window(stale)["verdict"] == "production"


def test_delivery_backlog_needs_two_samples_else_retrans_burst():
    one = [{"t": 0, "send_q": sca.SEND_Q_BACKLOG}, {"t": 1, "send_q": 0}]
    assert sca.classify_window(one)["verdict"] == "receiver-side"
    two = [{"t": 0, "send_q": sca.SEND_Q_BACKLOG}, {"t": 1, "send_q": sca.SEND_Q_BACKLOG + 1}]
    got = sca.classify_window(two)
    assert got["verdict"] == "delivery" and "2 samples" in got["causes"][0]["evidence"]
    burst = [{"t": 0, "retrans": 10}, {"t": 1, "retrans": 10 + sca.RETRANS_BURST}]
    assert "retransmits" in sca.classify_window(burst)["causes"][0]["evidence"]
    small = [{"t": 0, "retrans": 10}, {"t": 1, "retrans": 14}]
    assert sca.classify_window(small)["verdict"] == "receiver-side"


def test_host_pressure_labels_and_multiple_causes_order():
    samples = [{"t": 0, "psi_mem": 5.0, "psi_cpu": 39.9, "psi_io": 10.0, "seg_age": 9.0}]
    got = sca.classify_window(samples)
    assert [c["kind"] for c in got["causes"]] == ["production", "host-pressure"]
    ev = got["causes"][1]["evidence"]
    assert "memory" in ev and "IO" in ev and "CPU" not in ev
    assert got["verdict"] == "production" and got["samples"] == 1


def test_empty_window_is_receiver_side():
    got = sca.classify_window([])
    assert got["verdict"] == "receiver-side" and got["samples"] == 0


def test_window_before_bounds_inclusive_and_skips_untimed():
    s = [{"t": 0}, {"t": 8}, {"t": 20}, {"t": 21}, {"t": 30}, {"x": 1}, {"t": "9"}]
    assert [x["t"] for x in sca.window_before(s, 20)] == [8, 20]
    assert [x["t"] for x in sca.window_before(s, 20, seconds=0)] == [20]
    assert sca.window_before([], 5) == []
