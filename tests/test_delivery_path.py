"""#5153: product-facing delivery path summary (pure; unknown stays unknown)."""
from __future__ import annotations

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from delivery_path import summarize_delivery  # noqa: E402


def d(summary):
    return dict(summary.details)


def test_direct_remux_transcode_chips():
    for mode, chip in (("direct", "Direct"), ("remux", "Remux"),
                       ("transcode", "Transcode"), ("preparing", "Preparing")):
        assert summarize_delivery({"mode": mode}).chip == chip


def test_missing_or_garbage_observation_is_unknown_not_planned():
    for obs in (None, {}, {"mode": "bogus"}, {"mode": 3}):
        s = summarize_delivery(obs, planned="direct")
        assert s.chip == "Unknown" and s.reason == ""


def test_planned_never_replaces_actual():
    assert summarize_delivery({"mode": "transcode"}, planned="direct").chip == "Transcode"


def test_missing_metrics_are_explicitly_unknown():
    s = summarize_delivery({"mode": "direct", "delivered_codec": "h264"})
    det = d(s)
    assert det["Delivered codec"] == "h264"
    for key in ("Source codec", "Resolution", "Frame rate", "Dynamic range",
                "Buffer", "Throughput"):
        assert det[key] == "Unknown"
    assert "Node" not in det


def test_full_details_format():
    s = summarize_delivery({
        "mode": "transcode", "reason": "hdr_to_sdr", "source_codec": "hevc",
        "delivered_codec": "h264", "width": 1920, "height": 1080, "fps": 23.976,
        "hdr": False, "buffer_s": 12.34, "throughput_mbps": 48.0,
        "node": "Living room NAS", "node_authorised": True})
    det = d(s)
    assert det["Resolution"] == "1920x1080" and det["Frame rate"] == "24 fps"
    assert det["Dynamic range"] == "SDR" and det["Buffer"] == "12.3 s"
    assert det["Throughput"] == "48.0 Mbit/s" and det["Node"] == "Living room NAS"
    assert "HDR" in s.reason


def test_invalid_numbers_are_unknown():
    s = summarize_delivery({"mode": "direct", "buffer_s": -1, "fps": float("nan"),
                            "throughput_mbps": True, "width": 0, "height": 1080})
    det = d(s)
    assert det["Buffer"] == det["Frame rate"] == det["Throughput"] == "Unknown"
    assert det["Resolution"] == "Unknown"


def test_unauthorised_node_hidden_and_unknown_reason_is_generic():
    s = summarize_delivery({"mode": "remux", "reason": "/home/u/secret.mkv",
                            "node": "peer", "node_authorised": False})
    assert "Node" not in d(s) and "secret" not in s.reason
    assert s.reason  # generic plain-language fallback for a converted path


def test_direct_has_no_conversion_reason():
    assert summarize_delivery({"mode": "direct", "reason": "hdr_to_sdr"}).reason == ""
