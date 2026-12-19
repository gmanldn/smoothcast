"""Route decisions reserve finite-media deficit only for original-byte paths."""
from dataclasses import replace

from stream_route import (Capabilities, Destination, Measurements, Policy,
                          Source, choose_stream_route)


SOURCE = Source(True, False, "mp4", "h264", "aac", 4_000_000_000,
                8_000_000, True, True, True)
DEST = Destination(True, True, False)
CAPS = Capabilities(frozenset({"h264"}), frozenset({"aac"}),
                    frozenset({"mp4"}), True, True, False, True)
MEASURED = Measurements(source_throughput_bps=4_000_000,
                        target_throughput_bps=100_000_000, warm=True)


def plan(source=SOURCE, caps=CAPS, measurements=MEASURED):
    return choose_stream_route(source, DEST, caps, measurements, Policy())


def test_long_media_reserves_deficit_not_just_startup_window():
    result = plan()
    assert result.route == "direct_browser_range"
    assert result.required_buffer_bytes == 2_000_000_000
    assert "sustained_rate_deficit" in result.reasons


def test_cold_or_partial_evidence_does_not_claim_finite_forecast():
    for m in (replace(MEASURED, warm=False),
              replace(MEASURED, target_throughput_bps=0)):
        result = plan(measurements=m)
        assert result.required_buffer_bytes < 2_000_000_000
        assert "sustained_rate_deficit" not in result.reasons


def test_unknown_length_carries_unproven_runway_reason():
    result = plan(source=replace(SOURCE, size_bytes=0))
    assert "finite_runway_unproven" in result.reasons


def test_insufficient_staging_budget_cannot_advertise_progressive():
    result = plan(source=replace(SOURCE, range_supported=False),
                  caps=replace(CAPS, range_supported=False),
                  measurements=replace(MEASURED, disk_budget_bytes=100_000_000))
    assert result.route == "refuse"
    assert not result.fallback


def test_transcoded_route_does_not_use_original_bitrate_forecast():
    result = plan(source=replace(SOURCE, video_codec="hevc"),
                  measurements=replace(MEASURED, transcode_throughput_bps=8_000_000))
    assert result.route == "transcode_at_source"
    assert result.required_buffer_bytes < 2_000_000_000
    assert "sustained_rate_deficit" not in result.reasons
