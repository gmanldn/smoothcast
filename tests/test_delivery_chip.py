"""Product-facing delivery chip (#5153). Pure; planned is never actual."""
import delivery_chip as dc


def test_planned_mode_is_not_reported_as_actual():
    chip = dc.describe({"planned_mode": "transcode"})
    assert chip["label"] == "Preparing"
    chip = dc.describe({})
    assert chip["label"] == "Unknown"


def test_actual_direct_remux_transcode_labels_and_reasons():
    for mode, label in (("direct", "Direct"), ("remux", "Remux"), ("transcode", "Transcode")):
        chip = dc.describe({"actual_mode": mode, "reason": "TV cannot play HEVC"})
        assert chip["label"] == label
        assert chip["tone"] in {"ok", "info"}
    assert dc.describe({"actual_mode": "direct", "reason": "x"})["reason"] == ""
    assert dc.describe({"actual_mode": "transcode", "reason": "TV cannot play HEVC"})["reason"] \
        == "TV cannot play HEVC"


def test_missing_fields_are_explicitly_unknown_not_blank():
    rows = dict(dc.describe({"actual_mode": "remux"})["details"])
    assert rows["Delivered video"] == "Unknown"
    assert rows["Buffer"] == "Unknown"
    assert rows["Throughput"] == "Unknown"
    assert rows["Dynamic range"] == "Unknown"


def test_known_fields_render_plainly():
    chip = dc.describe({"actual_mode": "transcode",
                        "source": {"video_codec": "hevc", "height": 2160, "fps": 23.976, "hdr": True},
                        "delivered": {"video_codec": "h264", "height": 1080, "fps": 24.0, "hdr": False},
                        "buffer_s": 12.4, "throughput_mbps": 8.26, "node": "Living room PC"})
    rows = dict(chip["details"])
    assert rows["Source"] == "HEVC 2160p 24 fps HDR"
    assert rows["Delivered video"] == "H264 1080p 24 fps SDR"
    assert rows["Buffer"] == "12 s"
    assert rows["Throughput"] == "8.3 Mbit/s"
    assert rows["Served by"] == "Living room PC"
    assert "Transcode" in chip["aria"] and "H264" in chip["aria"]


def test_bad_values_and_private_info_are_dropped():
    chip = dc.describe({"actual_mode": "remux", "buffer_s": float("nan"),
                        "throughput_mbps": -1, "node": "x" * 500,
                        "delivered": {"video_codec": "<b>h264</b>", "height": "tall"},
                        "ffmpeg_args": ["-i", "/home/u/secret.mkv"]})
    assert chip["label"] == "Remux"
    assert dc.describe({"actual_mode": "bogus"})["label"] == "Unknown"
    text = repr(chip)
    assert "secret" not in text and "<b>" not in text and "nan" not in text
    rows = dict(chip["details"])
    assert rows["Buffer"] == "Unknown" and rows["Throughput"] == "Unknown"
    assert len(rows["Served by"]) <= 41


def test_generation_fence_rejects_stale_observations():
    state = {"actual_mode": "direct", "generation": 3}
    assert dc.describe(state, current_generation=4)["label"] == "Unknown"
    assert dc.describe(state, current_generation=3)["label"] == "Direct"
    assert dc.describe(state)["label"] == "Direct"


def test_describe_is_deterministic_and_does_not_mutate_input():
    state = {"actual_mode": "remux", "buffer_s": 3}
    before = repr(state)
    assert dc.describe(state) == dc.describe(state)
    assert repr(state) == before
