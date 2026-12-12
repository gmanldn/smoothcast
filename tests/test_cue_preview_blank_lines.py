"""A subtitle sidecar made of blank lines must not stall the preview worker (#5134).

``cue_preview`` scans the first 64 KiB of a sidecar for a cue. A pattern that
let ``\\s*`` run across newlines at every line start is quadratic: a 64 KiB
file of blank lines held a worker for minutes. The same bytes must be read in
linear time and simply yield no preview.
"""
import time

import subtitle_encoding


def _preview_seconds(tmp_path, name, blob):
    path = tmp_path / name
    path.write_bytes(blob)
    started = time.perf_counter()
    text = subtitle_encoding.cue_preview(path)
    return text, time.perf_counter() - started


def test_blank_line_flood_is_read_in_linear_time(tmp_path):
    text, took = _preview_seconds(tmp_path, "a.vtt", b"WEBVTT\n" + b"\n" * 20_000 + b"x")
    assert text == ""
    assert took < 2.0  # quadratic scan needs ~12 s here; linear needs milliseconds


def test_whitespace_line_flood_is_read_in_linear_time(tmp_path):
    text, took = _preview_seconds(tmp_path, "b.vtt", b"WEBVTT\n" + b" \n" * 10_000 + b"x")
    assert text == ""
    assert took < 2.0


def test_cue_after_leading_blank_lines_is_still_previewed(tmp_path):
    blob = b"WEBVTT\n\n\n   \n  00:01.000 --> 00:02.000\nHello there\n"
    text, _took = _preview_seconds(tmp_path, "c.vtt", blob)
    assert text == "Hello there"
