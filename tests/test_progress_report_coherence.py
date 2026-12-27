"""Coherent FFmpeg reports when the reader races the writer (#9791)."""
import pytest

from progress_model import Progress, parse_progress


FIRST = "out_time_us=4000000\nspeed=1.5x\nframe=120\nprogress=continue\n"
SECOND = "out_time_us=9000000\nspeed=0.75x\nframe=270\nprogress=end\n"


def test_every_partial_next_report_preserves_the_last_complete_sample():
    expected = Progress(out_time=4.0, speed=1.5, frame=120, progress="continue")
    for end in range(len(SECOND)):
        assert parse_progress(FIRST + SECOND[:end]) == expected, end
    assert parse_progress(FIRST + SECOND) == Progress(
        out_time=9.0, speed=0.75, frame=270, progress="end")


def test_completed_sparse_report_does_not_inherit_previous_metadata():
    assert parse_progress(FIRST + "out_time_ms=6000000\nprogress=continue\n") == Progress(
        out_time=6.0, progress="continue")


@pytest.mark.parametrize(("text", "expected"), [
    ("out_time_us=900000", Progress()),
    ("out_time_us=900000\nprogress=end", Progress(out_time=0.9)),
    ("out_time_us=900000\nprogress=en\n", Progress()),
    ("out_time_ms=2500000\n", Progress(out_time=2.5)),
    ("speed=1x\nspeed=2x\nfra", Progress(speed=2)),
    ("out_time_us=500000\r\nprogress=end\r\n", Progress(out_time=0.5, progress="end")),
    ("progress=end\n", Progress(progress="end")),
    ("", Progress()),
])
def test_startup_and_marker_boundaries(text, expected):
    assert parse_progress(text) == expected


def test_invalid_report_boundary_does_not_leak_into_next_report():
    assert parse_progress(FIRST + "speed=9x\nprogress=bogus\n"
                          "out_time_us=6000000\nprogress=continue\n") == Progress(
        out_time=6.0, progress="continue")
