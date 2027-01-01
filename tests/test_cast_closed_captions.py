"""Closed captions in the picture of a film that is cast: offered, taken out when asked for, drawn from a file."""
import time
from types import SimpleNamespace

import pytest

import cast_closed_captions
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
        self.ready, self.played = [], 0.0
        self.on_subtitles_ready = lambda media, index: self.ready.append((media, index))

    def position(self):
        self.played += 5.0
        return self.played

    def preview_media(self, media):
        return object()


@pytest.fixture
def cast(broadcast, monkeypatch):  # noqa: F811
    monkeypatch.setattr(cast_closed_captions, "_EVERY", 0.01)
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


def test_the_live_card_waits_for_the_look_and_says_on_only_when_they_are_drawn(cast):
    told = lambda: cast.subtitle_summary(cast.film)     # noqa: E731
    assert until(lambda: told() is not None)
    assert (told()["state"], told()["count"], told()["showing"]) == ("available", 1, "")     # never "none" before
    cast.choose_subtitle(cast.film, index=WANTED)
    assert told()["state"] == "available"       # still on their way
    assert until(lambda: cast.ready)
    cast.choose_subtitle(cast.film, index=WANTED)
    cast.load()
    assert (told()["state"], told()["showing"]) == ("on", "Closed captions")


def test_nobody_says_none_while_the_look_goes_on(cast, monkeypatch):
    assert until(lambda: cast.subtitle_summary(cast.film) is not None)
    cast.close_subtitles()
    go = []
    monkeypatch.setattr(closed_captions, "found", lambda *_args, **_kw: until(lambda: go) and [])
    cast.load()
    assert cast.subtitle_summary(cast.film) is None
    go.append(True)
    assert until(lambda: cast.subtitle_summary(cast.film) is not None)
    assert cast.subtitle_summary(cast.film) == {"state": "none", "count": 0, "unsupported": 0}


def test_captions_nothing_here_can_read_are_not_a_choice(cast, monkeypatch):
    cast.close_subtitles()
    monkeypatch.setattr(closed_captions, "found", lambda *_args, **_kw: [closed_captions.UNREAD])
    cast.load()
    assert until(lambda: cast.subtitle_summary(cast.film) is not None)
    assert cast.subtitle_summary(cast.film) == {"state": "none", "count": 0, "unsupported": 1}


def test_another_choice_meanwhile_is_not_undone_and_a_failure_is_told(cast, monkeypatch):
    assert until(lambda: cast.subtitle_view(cast.film) is not None)
    go, asked, size = [], [], cast._hidden.film.stat().st_size
    monkeypatch.setattr(cast_closed_captions, "_speed", lambda _film: size / 60)     # a slow share: a minute for the whole film

    def slow(*_args, **pace):
        asked.append(pace)
        assert until(lambda: go)
        raise subtitle_pictures.CannotDraw("no")

    monkeypatch.setattr(closed_captions, "write", slow)
    cast.choose_subtitle(cast.film, index=WANTED)
    assert until(lambda: asked) and cast.subtitle_view(cast.film)["selected"] == WANTED
    assert "about 2 minutes" in cast.subtitle_view(cast.film)["note"]              # half of the share is left to the film
    assert asked[0]["pace"] == pytest.approx(10 / 120) and asked[0]["limit"] >= 240
    assert cast.choose_subtitle(cast.film, index=subs.OFF) == subs.KEPT
    assert cast.subtitle_view(cast.film)["selected"] == subs.OFF
    cast.choose_subtitle(cast.film, index=WANTED)
    go.append(True)
    assert until(lambda: cast.subtitle_view(cast.film).get("note") == subs.NOT_TAKEN_OUT)
    assert cast.ready == [] and cast.subtitle_view(cast.film)["selected"] == subs.OFF


def test_choosing_off_and_captions_again_does_not_read_the_film_twice_at_once(cast, monkeypatch):
    assert until(lambda: cast.subtitle_view(cast.film) is not None)
    go, begun = [], []

    def slow(_run, _film, _codec, folder, **_pace):
        begun.append(folder)
        assert until(lambda: go)
        (folder / "1.ass").write_text("words", encoding="utf-8")

    monkeypatch.setattr(closed_captions, "write", slow)
    for index in (WANTED, subs.OFF, WANTED):
        cast.choose_subtitle(cast.film, index=index)
        assert until(lambda: begun)
    assert not until(lambda: len(begun) > 1, timeout=0.5)
    go.append(True)
    assert until(lambda: cast.ready == [(cast.film, WANTED)])


def test_a_share_too_slow_to_halve_is_read_as_fast_as_it_goes_and_the_wait_is_told(cast, monkeypatch):
    assert until(lambda: cast.subtitle_view(cast.film) is not None)
    size, asked, go = cast._hidden.film.stat().st_size, [], []
    monkeypatch.setattr(cast_closed_captions, "_speed", lambda _film: size / 600)        # ten minutes for the whole film

    def slow(*_args, **pace):
        asked.append(pace)
        assert until(lambda: go)

    monkeypatch.setattr(closed_captions, "write", slow)
    cast.choose_subtitle(cast.film, index=WANTED)
    assert until(lambda: asked) and asked[0]["pace"] == 0 and asked[0]["limit"] >= 1200
    assert "about 10 minutes" in cast.subtitle_view(cast.film)["note"]
    go.append(True)
    assert until(lambda: cast.subtitle_view(cast.film).get("note") == subs.NOT_TAKEN_OUT)


def test_a_film_is_not_read_before_it_has_played_for_a_while(broadcast, monkeypatch):  # noqa: F811
    monkeypatch.setattr(cast_closed_captions, "_EVERY", 0.01)
    looked, place = [], [None]
    monkeypatch.setattr(closed_captions, "found", lambda *_args, **_kw: looked.append(place[0]) or [])
    asked = []
    hidden = cast_closed_captions.HiddenCaptions(broadcast / "Air.ts", "mpeg2video", 10.0, lambda: asked.append(1) or place[0])
    try:
        for now in (None, 600.0, 610.0):                     # nothing plays yet; taken up at ten minutes; ten seconds on
            place[0] = now
            asked.clear()
            assert until(lambda: len(asked) > 5) and looked == []
        place[0] = 616.0
        assert until(lambda: looked == [616.0])
    finally:
        hidden.close()
