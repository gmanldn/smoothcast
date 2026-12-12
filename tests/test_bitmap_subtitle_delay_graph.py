"""#5134: the bitmap-subtitle delay shifts the cues, not the picture or audio timeline."""
from __future__ import annotations

import pytest

import streamer


def _graph(delay_ms, speed=1.0):
    args = streamer.Session()._filter_args(
        True, None, True, speed, embedded_subtitle_index=2, embedded_bitmap=True,
        subtitle_delay_ms=delay_ms)
    assert args[0] == "-filter_complex"
    return args[1]


@pytest.mark.parametrize("delay_ms, shift", [(1500, "+1.5"), (-250, "-0.25"), (100, "+0.1")])
def test_positive_delay_shows_bitmap_cues_later_and_negative_earlier(delay_ms, shift):
    graph = _graph(delay_ms)
    # Only the subtitle stream is re-timed; the picture keeps its own timestamps (A/V sync).
    assert f"[0:s:2]setpts=PTS{shift}/TB[bitmap]" in graph
    assert "[0:0][bitmap]overlay=" in graph


def test_no_delay_leaves_cue_timing_unchanged_and_speed_scales_the_composite():
    graph = _graph(0, speed=2.0)
    assert "[0:s:2]setpts=PTS+0/TB[bitmap]" in graph
    # Speed applies after the overlay so the cue delay stays in source time.
    assert graph.index("overlay=") < graph.index("setpts=PTS/2")
