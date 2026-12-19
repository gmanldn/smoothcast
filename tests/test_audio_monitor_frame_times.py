"""Window times read from ametadata must match what ffmpeg printed, in any number format."""
import pathlib

import pytest

import audio_monitor


def _read(tmp_path: pathlib.Path, text: str):
    path = tmp_path / "meta.txt"
    path.write_text(text)
    reader = audio_monitor._Reader(path)
    reader.poll()
    reader.finish()
    return reader.records


def _frame(pts_time: str) -> str:
    pts = "-1024" if pts_time.startswith("-") else "0"  # a negative time has a negative pts
    return f"frame:0    pts:{pts}       pts_time:{pts_time}\nlavfi.astats.Overall.RMS_level=-20.0\n"


@pytest.mark.parametrize("printed,expected", [
    ("0.0213333", 0.0213333),
    ("2.08333e-05", 2.08333e-05),
    ("1e-05", 1e-05),
    ("1.5e+06", 1.5e6),
    ("-0.023220", -0.02322),
    ("12", 12.0),
])
def test_window_time_is_what_ffmpeg_printed(tmp_path, printed, expected):
    records = _read(tmp_path, _frame(printed))
    assert len(records) == 1
    assert records[0]["pts"] == pytest.approx(expected)
    assert records[0]["rms"] == -20.0


def test_an_unparseable_time_does_not_break_following_windows(tmp_path):
    records = _read(tmp_path, _frame("1.2.3") + _frame("0.5"))
    assert records[-1]["pts"] == 0.5
