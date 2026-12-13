"""Pure source-signal diagnostics: measured values only, explicit unavailability (#6381)."""
from src import video_signal as vs

STREAM = {"codec_name": "hevc", "width": 3840, "height": 2160, "avg_frame_rate": "24000/1001",
          "r_frame_rate": "24000/1001", "color_range": "tv", "color_primaries": "bt2020",
          "color_transfer": "smpte2084", "pix_fmt": "yuv420p10le"}


def test_source_signal_reports_measured_fields_and_hdr():
    sig = vs.source_signal(STREAM)
    assert sig["codec"] == "hevc" and (sig["width"], sig["height"]) == (3840, 2160)
    assert abs(sig["frame_rate"] - 23.976) < 0.001
    assert sig["hdr"] == "pq" and sig["vfr"] is False
    assert sig["unavailable"] == []


def test_missing_or_hostile_metadata_is_unavailable_never_guessed():
    sig = vs.source_signal({"codec_name": "h264", "width": -5, "avg_frame_rate": "0/0",
                            "color_transfer": "unknown"})
    assert sig["width"] is None and sig["height"] is None and sig["frame_rate"] is None
    assert sig["hdr"] is None
    assert {"width", "height", "frame_rate", "hdr"} <= set(sig["unavailable"])
    assert vs.source_signal(None)["codec"] is None
    assert vs.source_signal({"avg_frame_rate": "1/0"})["frame_rate"] is None


def test_hlg_sdr_and_vfr_detection():
    assert vs.source_signal(dict(STREAM, color_transfer="arib-std-b67"))["hdr"] == "hlg"
    assert vs.source_signal(dict(STREAM, color_transfer="bt709"))["hdr"] == "sdr"
    assert vs.source_signal(dict(STREAM, r_frame_rate="60/1"))["vfr"] is True


def test_observations_stay_separate_per_scope_and_cache_by_source_identity():
    cache = vs.SignalCache(limit=2)
    calls = []

    def probe(identity):
        calls.append(identity)
        return STREAM

    a = cache.get(("/a.mkv", 10, 5), probe)
    assert cache.get(("/a.mkv", 10, 5), probe) is a
    cache.get(("/b.mkv", 1, 1), probe)
    cache.get(("/c.mkv", 1, 1), probe)               # evicts the oldest
    cache.get(("/a.mkv", 10, 5), probe)
    assert calls.count(("/a.mkv", 10, 5)) == 2
    cache.get(("/a.mkv", 11, 5), probe)               # changed source is a new identity
    assert calls[-1] == ("/a.mkv", 11, 5)

    obs = vs.observations(a, local={"dropped": 2}, cast=None, mesh={"peers": 1})
    assert obs["local"] == {"dropped": 2} and obs["cast"] is None and obs["mesh"] == {"peers": 1}
    assert obs["source"] is a
