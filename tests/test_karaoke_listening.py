"""Placing known words on the voice and following its melody, with a listener that hears what it is told."""
from __future__ import annotations

import shutil
import subprocess
import types

import pytest

import karaoke_align
import karaoke_audio
import karaoke_melody

np = pytest.importorskip("numpy")  # comes with the optional speech engine, not with SmoothCast
LETTERS = {letter: index for index, letter in enumerate(" abcdefghijklmnopqrstuvwxyz", start=1)}


class _Voice:
    """A listener that hears exactly the letters it is told, at 50 frames a second."""

    def __init__(self, said: dict[int, str]) -> None:
        self.said = said

    def get_inputs(self):
        return [type("Input", (), {"name": "x"})]

    def run(self, _names, feed):
        seconds = feed["x"].shape[1] / karaoke_align.RATE
        raw = np.zeros((1, round(seconds * 50), len(LETTERS) + 1), np.float32)
        raw[0, :, 0] = 12.0
        for frame, letter in self.said.items():
            raw[0, frame, 0] = 0.0
            raw[0, frame, LETTERS[letter]] = 12.0
        return [raw]


def _say(at: int, text: str) -> dict[int, str]:
    return {at + 4 * i: letter for i, letter in enumerate(text)}


def _sound(seconds):
    return np.random.default_rng(1).normal(size=int(seconds * karaoke_align.RATE)).astype(np.float32)


def test_known_words_get_the_time_at_which_they_are_heard():
    voice = _Voice({**_say(100, "ho ho"), **_say(300, "sing on")})
    lines = karaoke_align.align(voice, _sound(10), ["Ho, ho!", "Sing on"], LETTERS)
    assert [(line["t"], line["text"]) for line in lines] == [(2.0, "Ho, ho!"), (6.0, "Sing on")]
    assert [word["text"] for word in lines[0]["words"]] == ["Ho, ", "ho!"]
    assert lines[0]["words"][1]["t"] == 2.24
    assert min(line["sure"] for line in lines) > -0.5


def test_singing_that_is_not_in_the_words_does_not_pull_them_away():
    voice = _Voice({**_say(50, "la la la"), **_say(200, "ho ho"), **_say(260, "oh yeah"), **_say(400, "sing on")})
    lines = karaoke_align.align(voice, _sound(10), ["ho ho", "sing on"], LETTERS)
    assert [line["t"] for line in lines] == [4.0, 8.0]


def test_a_line_is_not_torn_apart_by_a_stray_sound_long_before_it():
    # Its first word is heard far too early and mumbled where the line really is.
    voice = _Voice({**_say(100, "oh yes"), **_say(160, "so "), **_say(700, "far away")})
    lines = karaoke_align.align(voice, _sound(18), ["oh yes", "so far away"], LETTERS)
    assert lines[1]["t"] > 13.5


def test_words_the_listener_cannot_spell_stay_in_their_line():
    voice = _Voice({**_say(100, "ho"), **_say(150, "ho")})
    (line,) = karaoke_align.align(voice, _sound(6), ["99 ho \u2013 ho"], LETTERS)
    assert "".join(word["text"] for word in line["words"]) == "99 ho \u2013 ho"
    assert karaoke_align.align(voice, _sound(6), ["99"], LETTERS) == []


def test_scripts_without_spaces_are_timed_letter_by_letter():
    assert karaoke_align.split_words("君の声、 go on") == ["君", "の", "声、 ", "go ", "on"]


def test_plain_arithmetic_follows_the_note_and_rests_when_nobody_sings():
    at = np.arange(3 * 16000) / 16000
    note = np.where(at < 1, 220.0, 330.0)
    sung = np.where((at < 1) | (at >= 2), 0.3, 0.0) * np.sin(2 * np.pi * np.cumsum(note) / 16000)
    hz = karaoke_melody.plain((sung + 1e-3 * _sound(3)).astype(np.float32))
    assert abs(np.median(hz[5:45]) - 220) < 2 and abs(np.median(hz[105:140]) - 330) < 3
    assert (hz[55:95] == 0).all()
    assert len(karaoke_melody.plain(np.zeros(16000, np.float32))) == 0


class _Notes:
    """A pitch model that names the bin each sample stands for: 0 is nobody singing."""

    def run(self, _names, feed):
        bins = feed["audio"][0, ::160]
        bins = np.append(bins, bins[-1:])[:feed["audio"].shape[1] // 160 + 1]
        heard = np.zeros((1, len(bins), 360), np.float32)
        heard[0, np.arange(len(bins)), bins.astype(int)] = np.where(bins > 0, 0.9, 0.2)
        return [heard]


def test_a_long_song_is_heard_in_parts_without_a_seam():
    seconds = np.arange(95 * 16000) // 16000  # every second its own note
    hz, sure = karaoke_melody.notes(_Notes(), (100 + seconds).astype(np.float32))
    at = np.arange(95 * 50) * 0.02
    assert len(hz) == len(at) + 1
    assert np.allclose(hz[:-1], 31.7 * 2 ** ((100 + np.floor(at + 1e-6)) / 60), rtol=1e-4)
    assert (sure > 0.5).all()
    assert len(karaoke_melody.notes(_Notes(), np.zeros(4000, np.float32))[0]) == 13


def test_the_melody_says_where_both_ways_of_listening_agree():
    at = np.arange(3 * 16000) / 16000
    low = 31.7 * 2 ** (150 / 60)
    sung = np.where(at < 1, low / 2, 1.3 * low)  # first an octave below what the model says, then another note

    class Model(_Notes):
        def run(self, names, feed):
            return super().run(names, {"audio": np.where(np.arange(feed["audio"].shape[1]) < 32000, 150, 0)[None]})

    voice = 0.3 * np.sin(2 * np.pi * np.cumsum(sung) / 16000) + 1e-3 * _sound(3)
    melody = karaoke_melody.melody(Model(), voice.astype(np.float32))
    hz, same = np.array(melody["hz"]), np.array(melody["same"])
    assert (melody["by"], melody["hop"]) == ("rmvpe", 0.02)
    assert np.allclose(hz[5:95], low, atol=0.1) and (hz[105:] == 0).all()
    assert same[5:45].all() and not same[55:].any()


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg unavailable")
def test_voice_and_music_keep_the_songs_own_clock_and_length(tmp_path, monkeypatch):
    # Stands in for the models: low notes are the voice, high notes the music.
    def session(path):
        def run(_names, feed):
            low = np.arange(karaoke_audio.BINS) < 50  # about 540 Hz
            return [feed["x"] * (low if path.name == "vocals.onnx" else ~low)]
        return types.SimpleNamespace(run=run, get_inputs=lambda: [types.SimpleNamespace(name="x")])

    monkeypatch.setattr(karaoke_audio, "session", session)
    monkeypatch.setattr(karaoke_audio, "BLOCK", 64)
    song, voice, music = tmp_path / "song.wav", tmp_path / "voice.wav", tmp_path / "music.m4a"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                    "aevalsrc='0.3*sin(2*PI*220*t)*gt(t,5)|0.3*sin(2*PI*3000*t)*gt(t,9):s=44100:d=13.7'",
                    str(song)], check=True, timeout=60)
    said = []
    assert karaoke_audio.separate("ffmpeg", str(song), tmp_path, voice, music, said.append) == pytest.approx(13.7)
    assert said[-1] == pytest.approx(13.7)
    heard = karaoke_audio.load(voice)
    assert len(heard) / 16000 == pytest.approx(13.7, abs=0.01)
    begins = np.flatnonzero(np.abs(heard) > 0.05)[0] / 16000
    assert begins == pytest.approx(5.0, abs=0.03)
    hz = karaoke_melody.plain(heard)
    assert abs(hz[int(8 / 0.02)] - 220) < 2 and hz[int(3 / 0.02)] == 0
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(music), "-f", "f32le", "-"],
                         capture_output=True, check=True, timeout=60).stdout
    played = np.frombuffer(raw, "<f4").reshape(-1, 2)
    assert len(played) / 44100 == pytest.approx(13.7, abs=0.03)
    assert np.abs(played[6 * 44100:8 * 44100]).max() < 0.05  # the voice is gone from it
    assert np.flatnonzero(np.abs(played[:, 1]) > 0.1)[0] / 44100 == pytest.approx(9.0, abs=0.03)
