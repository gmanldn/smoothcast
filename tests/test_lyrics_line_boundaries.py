"""A lyric line is ended only by CR or LF, never by U+2028 and friends (#4411)."""
import pytest

import lyrics_sync

ODD = (" ", " ", "\x85", "\x0b", "\x0c", "\x1c")


@pytest.mark.parametrize("char", ODD)
def test_timestamped_line_keeps_text_after_an_unusual_separator(char):
    parsed = lyrics_sync.parse(f"[00:10.00]first{char}second\n[00:20.00]next")
    assert [line["t"] for line in parsed["lines"]] == [10.0, 20.0]
    assert parsed["lines"][0]["text"].replace(char, " ") == "first second"


@pytest.mark.parametrize("char", ODD)
def test_unusual_separator_does_not_create_a_phantom_plain_line(char):
    parsed = lyrics_sync.parse(f"first{char}second\nthird")
    assert [line["text"].replace(char, " ") for line in parsed["lines"]] == ["first second", "third"]


def test_crlf_cr_and_lf_still_end_lines():
    parsed = lyrics_sync.parse("[00:01.00]a\r\n[00:02.00]b\r[00:03.00]c\n[00:04.00]d")
    assert [line["text"] for line in parsed["lines"]] == ["a", "b", "c", "d"]
