"""Lyrics a home already has: the file beside the song, the song's own tags, and kept corrections."""
from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess

import pytest

import karaoke_document
import karaoke_profiles
import lyric_tags
import lyrics_sync
import portal_screen_lyrics

# Written by mutagen 1.48.1, not by hand.
SYLT = {name: bytes.fromhex(data) for name, data in json.loads(
    (Path(__file__).parent / "data" / "lyric_tags_sylt.json").read_text(encoding="utf-8")).items()}
WORDS = "[00:00.10]<00:00.10>Ho <00:00.50>ho\n[00:00.80]Zoë sings"
RECORDING = "sha256:" + "a" * 64


@pytest.mark.parametrize("name", [n for n in SYLT if n.startswith("v2")])
def test_words_timed_in_an_id3_tag_become_lines_of_timed_words(name):
    lines = lyric_tags.timed_frame(SYLT[name])
    assert [(line["t"], line["text"]) for line in lines] == [(0.1, "Ho ho"), (0.8, "Zoë sings")]
    assert [word["t"] for line in lines for word in line["words"]] == [0.1, 0.5, 0.8, 0.9]
    document = karaoke_document.build(RECORDING, lines, "file-tags")
    assert document["kind"] == "word"
    assert karaoke_document.sound(document, RECORDING)


def test_whole_timed_lines_promise_line_timing_only_and_frame_counts_are_refused():
    lines = lyric_tags.timed_frame(SYLT["whole lines"])
    assert karaoke_document.build(RECORDING, lines, "file-tags")["kind"] == "line"
    assert lyric_tags.timed_frame(SYLT["counted in frames"]) == []


def test_a_damaged_tag_reads_as_no_lyrics_at_every_length_and_byte():
    whole = SYLT["v2.4 text encoding 3"]
    for end in range(len(whole)):
        lyric_tags.timed_frame(whole[:end])
    for at in range(10, len(whole)):
        for value in (0, 0x7F, 0xFF):
            for line in lyric_tags.timed_frame(whole[:at] + bytes([value]) + whole[at + 1:]):
                assert isinstance(line["text"], str)


def test_text_before_the_first_word_time_and_repeated_lines_keep_their_words():
    document = karaoke_document.from_lrc(
        RECORDING, "[00:01.00][00:10.00]Oh <00:01.50>ho <00:02.00>ho", "local-sidecar")
    first, again = document["lines"]
    assert [w["text"] for w in first["words"]] == ["Oh ", "ho ", "ho"]
    assert [w["t"] for w in first["words"]] == [1.0, 1.5, 2.0]
    assert [w["t"] for w in again["words"]] == [10.0, 10.5, 11.0]


def test_a_small_file_cannot_unfold_into_millions_of_words():
    text = "[00:01.00]" * 5000 + "<00:01.00>a" * 100
    lines = lyrics_sync.parse(text)["lines"]
    assert len(lines) == 5000
    assert sum(len(line["words"]) for line in lines) <= lyrics_sync.MAX_WORDS


@pytest.mark.skipif(not shutil.which("ffmpeg") or not shutil.which("ffprobe"), reason="ffmpeg unavailable")
@pytest.mark.parametrize("name,codec,key", [("song.flac", "flac", "LYRICS"), ("song.m4a", "aac", "lyrics"),
                                             ("song.ogg", "libvorbis", "LYRICS"), ("song.mp3", "libmp3lame", "lyrics")])
def test_lyrics_written_in_the_song_file_are_found(tmp_path, name, codec, key):
    song = tmp_path / name
    made = subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=440:duration=0.5", "-c:a", codec,
                           "-metadata", f"{key}={WORDS}", str(song)], capture_output=True, timeout=60)
    if made.returncode:
        pytest.skip(f"this ffmpeg cannot write {codec}")
    document, _words = portal_screen_lyrics.in_the_house(str(song), RECORDING)
    assert [line["text"] for line in document["lines"]] == ["Ho ho", "Zoë sings"]
    assert document["source"] == "file-tags"
    # Word times in the file win over line times beside it; without them the file beside it wins.
    song.with_suffix(".lrc").write_text("[00:00.20]Ho ho\n[00:00.90]Zoë sings", encoding="utf-8")
    document, _words = portal_screen_lyrics.in_the_house(str(song), RECORDING)
    assert document["kind"] == "line" and document["source"] == "local-sidecar"


def test_untimed_words_are_offered_as_words_and_never_get_times(tmp_path):
    song = tmp_path / "song.mp3"
    song.write_bytes(b"not really audio")
    song.with_suffix(".txt").write_text("Ho ho\n\nZoë sings\n", encoding="utf-8")
    songs = portal_screen_lyrics.Songs(karaoke_profiles.Profiles(lambda: tmp_path / "kept"))
    assert songs.lyrics(str(song)) == {"state": "untimed", "text": "Ho ho\nZoë sings"}


def test_a_correction_returns_after_a_restart_for_the_same_recording_and_lines_only(tmp_path):
    song = tmp_path / "song.mp3"
    song.write_bytes(b"one recording")
    lyric = song.with_suffix(".lrc")
    lyric.write_text("[00:01.00]One\n[00:02.00]Two", encoding="utf-8")

    def songs():
        return portal_screen_lyrics.Songs(karaoke_profiles.Profiles(lambda: tmp_path / "kept"))

    before = songs().lyrics(str(song))
    assert before["delay"] is None
    assert songs().move(str(song), before["revision"], -0.25)
    assert songs().lyrics(str(song))["delay"] == -0.25
    renamed = tmp_path / "another name.mp3"
    renamed.write_bytes(song.read_bytes())
    renamed.with_suffix(".lrc").write_bytes(lyric.read_bytes())
    assert songs().lyrics(str(renamed))["delay"] == -0.25
    renamed.write_bytes(b"another mix!!")
    assert songs().lyrics(str(renamed))["delay"] is None
    lyric.write_text("[00:01.10]One\n[00:02.00]Two", encoding="utf-8")
    assert songs().lyrics(str(song))["delay"] is None
    for bad in (None, float("nan"), 5.01, "1", True):
        assert not songs().move(str(song), before["revision"], bad)


def test_a_kept_profile_is_used_first_and_a_damaged_one_is_ignored(tmp_path):
    kept = karaoke_profiles.Profiles(lambda: tmp_path / "kept")
    song = tmp_path / "song.mp3"
    song.write_bytes(b"one recording")
    song.with_suffix(".lrc").write_text("[00:01.00]Beside", encoding="utf-8")
    songs = portal_screen_lyrics.Songs(kept)
    recording = songs.recording(str(song))
    made = karaoke_document.from_lrc(recording, "[00:01.00]Kept", "prepared")
    assert kept.save(recording, document=made)
    assert songs.lyrics(str(song))["document"]["lines"][0]["text"] == "Kept"
    assert kept.save(recording, document={**made, "lines": [{"t": "soon", "text": "Kept", "words": []}]})
    assert songs.lyrics(str(song))["document"]["lines"][0]["text"] == "Beside"
