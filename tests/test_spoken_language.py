"""The language of a film: fixed when it is sure, looked at again when nothing comes of it, never to and fro (#8530)."""
from __future__ import annotations

import json
import math
import queue
import shutil
import subprocess
from types import SimpleNamespace

import pytest

import portal_transcript_view
import spoken_language
import subtitle_asr
import subtitle_transcribe
import transcript_track

SPEECH = 15.0  # seconds of it in each piece of 20


class Film:
    """Read by the real loop. ``spoken(at)``: the true language; ``taken(at)``: what one piece is taken for and how
    surely, or the chances of several. ``nonsense``: characters that come of a piece read in a wrong language, also for each language, ``unsure``: how sure of them."""

    def __init__(self, monkeypatch, capsys, spoken, taken, *, pieces=12, nonsense=0, unsure=0.8, chosen=None, short=20.0, music=0.0):
        self.read = []  # (where, the language told to the model)
        at, asked = [0.0], [0.0]

        def extract(_ffmpeg, _source, start, _target, seconds):
            at[0], asked[0] = start, seconds
            return start < 20.0 * pieces

        def transcribe(_samples, language, **_how):
            self.read.append((round(at[0]), language))
            chances = {language: 1.0} if language else dict([found] if isinstance((found := taken(at[0])), tuple) else found)
            found = max(chances, key=chances.get)
            text = ("word " * 40).strip() if found == spoken(at[0]) else "x" * (nonsense.get(found, 0) if isinstance(nonsense, dict) else nonsense)
            line = SimpleNamespace(start=0.5, end=6.0, text=text, avg_logprob=math.log(0.8 if "word" in text else unsure), no_speech_prob=0.0, words=None)
            return iter([line] if text else []), SimpleNamespace(
                language=found, language_probability=chances[found], duration_after_vad=0.0 if at[0] < music else SPEECH,
                all_language_probs=None if language else list(chances.items()))

        monkeypatch.setattr(subtitle_transcribe, "extract", extract)
        monkeypatch.setattr(subtitle_transcribe, "load", lambda _path: bytes(int(asked[0]) * 16000))
        monkeypatch.setattr(subtitle_transcribe, "silence_cut", lambda samples, _window: len(samples))
        monkeypatch.setattr(subtitle_transcribe, "SHORT_CHUNK", short)
        positions = queue.Queue()
        positions.put(math.inf)
        subtitle_transcribe.run(SimpleNamespace(transcribe=transcribe), "film", 0.0, "ffmpeg", positions, language=chosen)
        rows = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
        self.lines = [(round(row["cue"]["start"]) // 20 * 20, row["cue"]["language"]) for row in rows
                      if "cue" in row and row["cue"]["confidence"] >= subtitle_asr.MIN_CONFIDENCE]
        self.heard = sum(row.get("heard", 0.0) for row in rows)
        assert rows[-1].get("finished") is True
        # An undecided piece is read a second time, in the language that leads so far; that fixes nothing.
        told = [now[1] for before, now in zip([None, *self.read], self.read) if now[1] and before != (now[0], None)]
        self.fixed = [language for n, language in enumerate(told) if n == 0 or language != told[n - 1]]


def test_one_unsure_piece_does_not_decide_for_the_film(monkeypatch, capsys):
    film = Film(monkeypatch, capsys, lambda _at: "en", lambda at: ("tl", 0.7) if at < 20 else ("en", 0.8))
    assert film.fixed == ["en"] and [language for _at, language in film.read[:4]] == [None, None, None, "en"]
    assert all(language == "en" for at, language in film.lines if at >= 20)


def test_a_reader_taken_now_for_one_and_now_for_another_language_is_read_as_the_likeliest_so_far(monkeypatch, capsys):
    """What the small model makes of a real English reader. The first piece alone would have fixed Tagalog."""
    heard = [{"tl": 0.55, "en": 0.43}, {"en": 0.55, "tl": 0.44}, {"en": 0.76, "tl": 0.22}, {"tl": 0.68, "en": 0.31}]
    film = Film(monkeypatch, capsys, lambda _at: "en", lambda at: heard[int(at // 20)], pieces=4)
    assert sorted(set(film.lines)) == [(at, "en") for at in (0, 20, 40, 60)]  # the first two at the end
    assert film.read[:5] == [(0, None), (20, None), (20, "tl"), (40, None), (60, None)] and film.read[5] == (60, "en")


def test_music_before_the_first_word_does_not_decide(monkeypatch, capsys):
    film = Film(monkeypatch, capsys, lambda _at: "de", lambda at: ("en", 0.95) if at < 100 else ("de", 0.95), music=100.0)
    assert film.fixed == ["de"] and len(film.read) == 12  # nor is it read twice
    film = Film(monkeypatch, capsys, lambda _at: "en", lambda at: ("cy", 0.95) if at < 20 else ("en", 0.8), chosen="?cy", music=80.0)
    assert film.fixed == ["cy", "en"]


def test_a_sure_piece_decides_at_once(monkeypatch, capsys):
    film = Film(monkeypatch, capsys, lambda _at: "fr", lambda _at: ("fr", 0.97))
    assert [language for _at, language in film.read[:2]] == [None, "fr"] and film.fixed == ["fr"]


def test_the_short_piece_read_first_does_not_decide(monkeypatch, capsys):
    film = Film(monkeypatch, capsys, lambda _at: "en", lambda at: ("tl", 0.97) if at < 10 else ("en", 0.97), short=10.0)
    assert film.read[:3] == [(0, None), (10, None), (0, "en")] and film.fixed == ["en"]


@pytest.mark.parametrize("nonsense", [0, 200])  # nothing at all, or lines too unsure to be shown
def test_a_wrong_choice_is_found_out_and_what_it_lost_is_read_again(monkeypatch, capsys, nonsense):
    """A real English meeting was taken for Welsh from one early piece and lost to its end."""
    film = Film(monkeypatch, capsys, lambda _at: "en", lambda at: ("cy", 0.95) if at < 20 else ("en", 0.8),
                nonsense=nonsense, unsure=0.2)
    assert film.fixed == ["cy", "en"]
    assert sorted(set(film.lines)) == [(at, "en") for at in range(0, 240, 20)]  # every piece
    assert len(film.read) == 12 + 2  # only the two that gave nothing are read twice
    assert film.heard == 12 * SPEECH  # speech is counted once


def test_two_pieces_of_speech_without_a_word_are_enough_to_look_again(monkeypatch, capsys):
    """English read as Welsh still gives half of its text, and nothing at all in between."""
    def clear(at):
        return "cy" if at % 80 in (0, 60) else "en"
    film = Film(monkeypatch, capsys, clear, lambda at: ("cy", 0.95) if at < 20 else ("en", 0.9))
    assert film.fixed == ["cy", "en"] and {(20, "en"), (40, "en")} <= set(film.lines)


OTHERS = {f"l{n}": 0.0005 for n in range(97)}  # the model always names a hundred languages


@pytest.mark.parametrize("begins", range(180, 340, 20))
def test_a_scene_in_another_language_is_read_and_the_rest_of_the_film_is_not_lost(monkeypatch, capsys, begins):
    def spoken(at):
        return "fr" if begins <= at < begins + 100 else "en"
    film = Film(monkeypatch, capsys, spoken, lambda at: {spoken(at): 0.95, **OTHERS}, pieces=40)
    assert film.fixed == ["en", "fr", "en"]
    assert sorted(set(film.lines)) == [(at, spoken(at)) for at in range(0, 800, 20)]
    assert film.heard == 40 * SPEECH


def test_a_film_of_two_languages_changes_ever_more_rarely(monkeypatch, capsys):
    def turns(at):
        return "en" if at // 80 % 2 == 0 else "de"
    film = Film(monkeypatch, capsys, turns, lambda at: {turns(at): 0.95, **OTHERS}, pieces=360)  # two hours
    assert set(film.fixed) == {"en", "de"} and len(film.fixed) <= 8 and film.heard == 360 * SPEECH
    film = Film(monkeypatch, capsys, turns, lambda at: {turns(at): 0.95, **OTHERS}, pieces=360, nonsense=200)
    assert len(film.fixed) <= 8 and len(film.read) <= 360 * 1.05


def test_nonsense_as_long_as_sense_is_found_out_too(monkeypatch, capsys):
    """A real meeting was read as Dutch to its end, in lines enough; and German after a scene in English."""
    film = Film(monkeypatch, capsys, lambda _at: "en", lambda at: ("nl", 0.95) if at < 20 else ("en", 0.95), nonsense=200)
    assert film.fixed == ["nl", "en"] and [at for at, language in film.lines if language == "nl"][-1] <= 20

    def spoken(at):
        return "en" if 3000 <= at < 3100 else "de"
    film = Film(monkeypatch, capsys, spoken, lambda at: {spoken(at): 0.95, **OTHERS}, pieces=240,
                nonsense={"en": 200})  # as measured with small: English gives nothing in German, German a lot in English
    assert film.fixed == ["de", "en", "de"] and {(at, "de") for at in range(3260, 4800, 20)} <= set(film.lines)


def test_an_ordinary_film_is_looked_at_a_few_times_and_never_read_twice(monkeypatch, capsys):
    film = Film(monkeypatch, capsys, lambda _at: "en", lambda _at: {"en": 0.95, **OTHERS}, pieces=360)
    assert film.fixed == ["en"] and len(film.read) == 360 and sum(language is None for _at, language in film.read) <= 9


def test_a_piece_that_gave_nothing_while_undecided_is_read_again_once_it_is_decided(monkeypatch, capsys):
    """A real reader: 16 seconds were lost in the language that led at that moment."""
    heard = [{"tl": 0.55, "en": 0.43}, {"tl": 0.50, "en": 0.49}, {"en": 0.97}, {"en": 0.97}]
    film = Film(monkeypatch, capsys, lambda _at: "en", lambda at: heard[int(at // 20)], pieces=4)
    assert film.fixed == ["en"] and sorted(set(film.lines)) == [(at, "en") for at in (0, 20, 40, 60)]
    assert film.heard == 4 * SPEECH


def test_a_short_film_that_ends_undecided_is_read_in_what_led(monkeypatch, capsys):
    heard = [{"tl": 0.55, "en": 0.43}, {"en": 0.55, "tl": 0.24}, {"en": 0.55, "tl": 0.24}]
    film = Film(monkeypatch, capsys, lambda _at: "en", lambda at: heard[int(at // 20)], pieces=3)
    assert sorted(set(film.lines)) == [(at, "en") for at in (0, 20, 40)] and len(film.read) == 3 + 1


@pytest.mark.parametrize("words, chosen, after", [
    (["cy"], True, "cy"), (["cy", "chosen"], True, "cy"), (["cy", "joined"], False, "en"), (["", "joined"], False, "en"), ([""], False, "en")])
def test_after_a_restart_only_a_chosen_language_is_beyond_doubt(monkeypatch, capsys, words, chosen, after):
    told = spoken_language.told(words)
    film = Film(monkeypatch, capsys, lambda _at: "en", lambda _at: ("en", 0.95), chosen=told)
    assert film.read[0][1] == (words[0] or None) and film.fixed[-1] == after
    assert spoken_language.told([]) is None and (len(film.read) == 12 and not film.lines) is chosen


def test_a_film_of_which_little_is_clear_is_looked_at_again_ever_more_rarely(monkeypatch, capsys):
    film = Film(monkeypatch, capsys, lambda _at: "xx", lambda at: ("en", 0.95) if at < 20 else (f"l{at:.0f}", 0.4), pieces=180)
    assert film.fixed == ["en"]  # and nothing better was found
    looked = [at for at, language in film.read if language is None]
    assert len({at for at, _language in film.read}) == 180 and 6 <= len(looked) <= 20
    assert len(film.read) - 180 <= 2 * len(looked)  # one in the language that led, one in the old one again


def test_what_somebody_chose_stays(monkeypatch, capsys):
    film = Film(monkeypatch, capsys, lambda _at: "en", lambda _at: ("en", 0.95), chosen="cy")
    assert {language for _at, language in film.read} == {"cy"} and len(film.read) == 12


@pytest.mark.parametrize("asked", ["", "cy"])
def test_little_that_is_clear_is_said_for_a_recognised_language_too(asked):
    def doubt(text):
        cue = SimpleNamespace(text=text, language="cy")
        made = transcript_track.Text("film", 0, SimpleNamespace(cues=[cue], fixes=[]), 1, asked=asked)
        made.heard, made.finished = 100.0, True
        return made.doubt
    assert doubt("a" * 290) is True and doubt("a" * 310) is False


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
def test_the_page_names_the_language_it_doubts_and_offers_to_recognise_only_a_chosen_one():
    from test_transcript_people import _PEOPLE
    steps = r"""
  const see=()=>[get("transcriptViewStatus").textContent,!get("transcriptRecognise").hidden],out={};
  Object.assign(about,{doubt:true,asked:"",language:"cy"});await scTranscript("film-1","A film");out.recognised=see();
  Object.assign(about,{asked:"de"});await scTranscript("film-1","A film");out.chosen=see();
  console.log(JSON.stringify(out));
})();
"""
    first, _rest = _PEOPLE.split("  const out={", 1)
    done = subprocess.run(["node", "-e", f"const SCRIPT={json.dumps(portal_transcript_view._SCRIPT)};\n{first}{steps}"],
                          capture_output=True, text=True, timeout=30, check=False)
    assert done.returncode == 0, done.stderr[-2000:]
    said = "People speak here, but hardly anything is clear in {}. Perhaps it is another language."
    assert json.loads(done.stdout) == {"recognised": [said.format("Welsh"), False], "chosen": [said.format("German"), True]}
