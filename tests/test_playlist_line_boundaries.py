"""Only real line breaks separate playlist entries and CSV rows (#2094)."""
import pytest

import exporters
import importers

ODD_BREAKS = (" ", " ", "\x85", "\x0b", "\x0c", "\x1c", "\x1d", "\x1e")


@pytest.mark.parametrize("char", ODD_BREAKS)
def test_m3u8_round_trip_keeps_a_path_with_an_unusual_separator(tmp_path, char):
    path = f"/music/a{char}b.mp3"
    playlist = tmp_path / "queue.m3u8"
    playlist.write_text(exporters.m3u8_text([path, "/music/c.mp3"]), encoding="utf-8")
    assert exporters.read_m3u8(playlist) == [path, "/music/c.mp3"]


def test_m3u8_still_reads_crlf_cr_and_comment_lines(tmp_path):
    playlist = tmp_path / "x.m3u8"
    playlist.write_bytes(b"\xef\xbb\xbf#EXTM3U\r\n#EXTINF:1,a\r\n/m/a.mp3\r/m/b.mp3\n\n  /m/c.mp3  \n")
    assert exporters.read_m3u8(playlist) == ["/m/a.mp3", "/m/b.mp3", "/m/c.mp3"]


@pytest.mark.parametrize("char", ("\n", " ", "\x85"))
def test_plex_csv_keeps_a_quoted_title_containing_a_line_break(tmp_path, char):
    export = tmp_path / "plex.csv"
    export.write_text(f'Title,Year\n"Two{char}Part",2001\nPlain,2002\n', encoding="utf-8", newline="")
    records = importers.parse_plex(export)
    assert [(r.title, r.year) for r in records] == [(f"Two{char}Part", 2001), ("Plain", 2002)]
