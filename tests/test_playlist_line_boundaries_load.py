"""A saved playlist reads back whole when a file name holds an unusual separator (#5031)."""
import pytest

import playlist_control

ODD = (" ", " ", "\x85", "\x0b", "\x0c", "\x1c")


@pytest.mark.parametrize("char", ODD)
def test_saved_playlist_round_trips_a_file_name_with_an_unusual_separator(tmp_path, char):
    first = tmp_path / f"a{char}b.mp3"
    second = tmp_path / "c.mp3"
    for media in (first, second):
        media.write_bytes(b"x")
    playlist = tmp_path / "queue.m3u"
    playlist_control.save_playlist(playlist, [str(first), str(second)])
    items, skipped = playlist_control.load_playlist(playlist)
    assert items == [str(first.resolve()), str(second.resolve())]
    assert skipped == 0


def test_hand_written_crlf_cr_comments_and_padding_still_load(tmp_path):
    for name in ("a.mp3", "b.mp3", "c.mp3"):
        (tmp_path / name).write_bytes(b"x")
    playlist = tmp_path / "x.m3u"
    playlist.write_bytes(b"\xef\xbb\xbf#EXTM3U\r\n#EXTINF:1,a\r\na.mp3\rb.mp3\n\n  c.mp3  \n")
    items, skipped = playlist_control.load_playlist(playlist)
    assert [p.rsplit("/", 1)[-1] for p in items] == ["a.mp3", "b.mp3", "c.mp3"]
    assert skipped == 0


@pytest.mark.parametrize("char", ODD)
def test_file_name_starting_or_ending_with_an_unusual_separator_is_kept(tmp_path, char):
    media = tmp_path / f"{char}t{char}.mp3"
    media.write_bytes(b"x")
    playlist = tmp_path / "q.m3u"
    playlist_control.save_playlist(playlist, [str(media)])
    assert playlist_control.load_playlist(playlist) == ([str(media.resolve())], 0)


def test_lone_surrogate_path_is_a_playlist_error_and_writes_nothing(tmp_path):
    playlist = tmp_path / "q.m3u"
    good = tmp_path / "ok.mp3"
    good.write_bytes(b"x")
    with pytest.raises(playlist_control.PlaylistError):
        playlist_control.save_playlist(playlist, [str(good), str(tmp_path / "bad\udcffname.mp3")])
    assert not playlist.exists()
