"""Closed captions in the picture of a film that is cast: offered, taken out when asked for, drawn from a file."""
import time
from types import SimpleNamespace

import pytest

import cast_receiver_subtitles as subs
import closed_captions
import subtitle_pictures
from test_closed_captions import broadcast  # noqa: F401 - the fixture

WANTED = subs.HIDDEN + 1


def until(condition, timeout=40.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.02)
    return bool(condition())


class Port(subs.CastReceiverSubtitlesMixin):
    def __init__(self):
        self.ready = []
        self.on_subtitles_ready = lambda media, index: self.ready.append((media, index))

    def preview_media(self, media):
        return object()


@pytest.fixture
def cast(broadcast):  # noqa: F811
    port, film = Port(), broadcast / "Air.ts"
    info = SimpleNamespace(path=film, subtitle_tracks=[], is_audio_only=False, browser_source=None, vcodec="mpeg2video", duration=10.0)
    port.film, port.load = str(film), lambda: port._subtitle_args(str(film), info, {"subs": "auto"})
    assert port.load()["burn_subs"] is False
    yield port
    port.close_subtitles()


def test_they_are_offered_and_drawn_once_taken_out(cast):
    assert until(lambda: cast.subtitle_view(cast.film) is not None)
    view = cast.subtitle_view(cast.film)
    assert [row["label"] for row in view["rows"]] == ["Subtitles off", "Closed captions"] and view["selected"] == subs.OFF
    assert cast.choose_subtitle(cast.film, index=WANTED) == subs.KEPT               # the film goes on meanwhile
    assert until(lambda: cast.ready == [(cast.film, WANTED)])
    assert cast.choose_subtitle(cast.film, index=WANTED) is True
    args = cast.load()
    assert args["burn_subs"] and "FIRST WORDS" in args["subs_file"].read_text(encoding="utf-8")
    assert cast.load()["subs_file"] == args["subs_file"]                            # a seek starts it again
    folder = args["subs_file"].parent
    cast.close_subtitles()
    assert not folder.exists()


def test_another_choice_meanwhile_is_not_undone_and_a_failure_is_told(cast, monkeypatch):
    assert until(lambda: cast.subtitle_view(cast.film) is not None)
    go = []

    def slow(*_args):
        assert until(lambda: go)
        raise subtitle_pictures.CannotDraw("no")

    monkeypatch.setattr(closed_captions, "write", slow)
    cast.choose_subtitle(cast.film, index=WANTED)
    assert cast.subtitle_view(cast.film)["selected"] == WANTED and cast.subtitle_view(cast.film)["note"] == subs.TAKING_OUT
    assert cast.choose_subtitle(cast.film, index=subs.OFF) == subs.KEPT
    assert cast.subtitle_view(cast.film)["selected"] == subs.OFF
    cast.choose_subtitle(cast.film, index=WANTED)
    go.append(True)
    assert until(lambda: cast.subtitle_view(cast.film).get("note") == subs.NOT_TAKEN_OUT)
    assert cast.ready == [] and cast.subtitle_view(cast.film)["selected"] == subs.OFF
