"""Picture subtitles of a film that another computer holds, from its first frame (#10756)."""
from pathlib import Path

import pytest

import cast_receiver_subtitles as subs
import streamer
from cast_subtitle_view import OFF
from test_initial_burst import _Elsewhere, _encoder_command, _film_from

PICTURE = streamer.SubtitleTrack(0, "hdmv_pgs_subtitle", "eng")
TEXT = streamer.SubtitleTrack(1, "subrip", "eng", default=True)
PLAIN = {"subs_file": None, "burn_subs": False}


def film(path="/house/film.mkv", tracks=(PICTURE, TEXT), source=None):
    made = _film_from(source or _Elsewhere(), subtitle_tracks=list(tracks))
    made.path = Path(path)
    return made


class Port(subs.CastReceiverSubtitlesMixin):
    def preview_media(self, media):
        return None                     # it is not a file of this computer

    def args(self, info, cfg):
        self._loaded_media = info
        return self._subtitle_args(str(info.path), info, cfg)


def test_the_encoder_draws_them_from_the_stream_it_reads_anyway(monkeypatch, tmp_path):
    command = _encoder_command(monkeypatch, tmp_path, film(), 60, burn_subs=True, embedded_subtitle_index=0)
    assert command.count("-i") == 1 and command[command.index("-i") + 1] == "http://127.0.0.1:12345/token"
    graph = command[command.index("-filter_complex") + 1]
    assert "[0:s:0]" in graph and "overlay=" in graph and "subtitles=" not in graph


@pytest.mark.parametrize("choice", [
    {"burn_subs": True, "embedded_subtitle_index": 1},              # text: FFmpeg would read all of the film first
    {"burn_subs": True, "embedded_subtitle_index": 7},
    {"burn_subs": True, "subs_file": Path("words.srt")},
    {"burn_subs": True, "subs_file": Path("words.srt"), "embedded_subtitle_index": 0},
    {"burn_subs": True},
])
def test_everything_else_is_still_refused_before_anything_starts(choice):
    session = streamer.Session.__new__(streamer.Session)
    with pytest.raises(streamer.StreamPreparationError, match="completed upload"):
        session.start_transcode(film(), 0, device="TV", quality="balanced", audio_profile="original",
                                title="Film", **{**PLAIN, **choice})


def test_a_film_read_from_a_browser_still_takes_none():
    from browser_range_transport import RangeRegistry
    registry = RangeRegistry()
    session = streamer.Session.__new__(streamer.Session)
    try:
        with pytest.raises(streamer.StreamPreparationError, match="completed upload"):
            session.start_transcode(film(source=registry.create("a" * 64, 8)), 0, device="TV", quality="balanced",
                                    audio_profile="original", title="Film", subs_file=None, burn_subs=True,
                                    embedded_subtitle_index=0)
    finally:
        registry.close()


def test_the_saved_setting_or_the_last_choice_asks_for_them():
    only, both = film(tracks=[PICTURE]), film()
    assert Port().args(only, {"subs": "auto"}) == PLAIN
    asked = Port().args(only, {"subs": "embedded"})
    assert asked["burn_subs"] is True and asked["embedded_subtitle_index"] == 0 and asked["subs_file"] is None
    remembered = {"subs": "auto", "subtitle_track_by_file": {str(both.path): 0}}
    assert Port().args(both, remembered)["embedded_subtitle_index"] == 0
    # The setting picks the text track of this one, which has to wait for the copy.
    assert Port().args(both, {"subs": "embedded"}) == PLAIN


def test_the_room_can_choose_them_at_once_and_text_when_the_copy_is_here(tmp_path):
    info, port = film(tmp_path / "film.mkv"), Port()
    media = str(info.path)
    assert port.args(info, {"subs": "auto"}) == PLAIN
    rows = {row["index"]: row.get("reason", "") for row in port.subtitle_view(media)["rows"]}
    assert rows[0] == "" and "whole film" in rows[1] and rows[OFF] == ""
    assert port.subtitle_summary(media) == {"state": "available", "count": 1, "unsupported": 0, "showing": "", "failed": False}
    assert not port.choose_subtitle(media, index=1)
    assert not port.offer_generated(media, None)
    assert port.choose_subtitle(media, index=0)
    assert port.args(info, {"subs": "auto"})["embedded_subtitle_index"] == 0
    assert port.subtitle_view(media)["selected"] == 0
    assert port.choose_subtitle(media, delay_ms=300)
    assert port.args(info, {"subs": "auto"})["subtitle_delay_ms"] == 300
    info.path.write_bytes(b"whole film")
    assert port.choose_subtitle(media, index=1)
    port._loaded_media = None           # stopped
    assert port.subtitle_view(media) is None


def test_pictures_that_cannot_be_drawn_are_turned_off_for_the_next_try():
    info, port = film(tracks=[PICTURE]), Port()
    assert port.args(info, {"subs": "embedded"})["burn_subs"] is True
    assert port._drop_failed_subtitles(str(info.path), None)
    assert port.args(info, {"subs": "embedded"}) == PLAIN


def test_a_film_on_the_homes_media_server_keeps_its_subtitles_there():
    import server_film_play
    feed = server_film_play.Feed(1024, lambda first, count, _s: (b"x" * count, 1024))
    source = server_film_play.CastSource(feed, "Film", 0.0, lambda: None)
    info, port = film(tracks=[PICTURE], source=source), Port()
    assert port.args(info, {"subs": "embedded"}) == PLAIN
    assert port.subtitle_view(str(info.path)) is None and port.subtitle_summary(str(info.path)) is None


def test_a_film_on_another_computer_is_known_by_its_real_source():
    from mesh_playback_source import MeshPlaybackSource
    source = MeshPlaybackSource(None, "qh:" + "a" * 32, "peer", "http://127.0.0.1:666/", 1024, "generation")
    try:
        assert Port().args(film(tracks=[PICTURE], source=source), {"subs": "embedded"})["embedded_subtitle_index"] == 0
    finally:
        source.close()
