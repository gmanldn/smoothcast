"""Automatic sidecar choice: full before forced, flags are not languages, Subs folders."""
from __future__ import annotations

import os
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import streamer
import sidecar_subtitles
import subtitle_search

CUE = b"1\n00:00:00,000 --> 00:00:01,000\nHi\n"


def _put(folder: Path, *names: str) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    for name in names:
        (folder / name).write_bytes(CUE)


def _film(folder: Path, name: str = "Film.mkv") -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    film = folder / name
    film.write_bytes(b"")
    return film


def _pick(film: Path, preferred=()) -> str | None:
    found = streamer.find_subtitles(film, preferred)
    return None if found is None else str(found.relative_to(film.parent.resolve())).replace(os.sep, "/")


# ---------------------------------------------------------------- forced vs full
@pytest.mark.parametrize("preferred", [(), ("en",), ("eng",)])
def test_full_subtitles_win_over_a_forced_track_of_the_same_language(tmp_path, preferred):
    # Reproducer: "Film.en.forced.srt" sorted before "Film.en.srt" and was chosen.
    film = _film(tmp_path)
    _put(tmp_path, "Film.en.forced.srt", "Film.en.srt")
    assert _pick(film, preferred) == "Film.en.srt"


def test_forced_track_is_still_used_when_it_is_the_only_match(tmp_path):
    film = _film(tmp_path)
    _put(tmp_path, "Film.en.forced.srt", "Film.fr.srt")
    assert _pick(film, ["en"]) == "Film.en.forced.srt"
    assert _pick(film, ["fr"]) == "Film.fr.srt"
    assert _pick(film) == "Film.fr.srt"  # no preference: a full track of any language first


def test_full_track_in_another_format_beats_forced_srt(tmp_path):
    film = _film(tmp_path)
    _put(tmp_path, "Film.forced.srt", "Film.en.ass", "Film.foreign.en.srt")
    assert _pick(film) == "Film.en.ass"


def test_configured_folder_search_applies_the_same_rule(tmp_path):
    film = _film(tmp_path / "films")
    _put(tmp_path / "subs-library", "Film.en.forced.srt", "Film.en.srt")
    found = subtitle_search.find_subtitle(film, [tmp_path / "subs-library"], ["en"])
    assert found is not None and found.name == "Film.en.srt"


# ---------------------------------------------------------------- flags and languages
@pytest.mark.parametrize("name,language", [
    ("Film.sdh.en.srt", "en"), ("Film.cc.en.srt", "en"), ("Film.forced.en.srt", "en"),
    ("Film.en.sdh.srt", "en"), ("Film.default.fr.srt", "fr"), ("Film.full.de.srt", "de"),
    ("Film.sdh.srt", ""), ("Film.cc.srt", ""), ("Film.forced.srt", ""), ("Film.srt", ""),
    ("Film.dts.en.srt", "en"),   # a release word that merely looks like a code
    ("Film.xx.srt", "xx"),       # an unlisted code is still the tag
    ("Film.pt-br.srt", "pt-br"), ("Film.english.srt", "english"),
])
def test_track_flags_are_never_reported_as_the_language(name, language):
    assert subtitle_search.language_of(name, "Film") == language


def test_hi_is_hindi_alone_and_hearing_impaired_beside_a_language():
    assert subtitle_search.language_of("Film.hi.srt", "Film") == "hi"
    assert subtitle_search.language_of("Film.en.hi.srt", "Film") == "en"
    assert subtitle_search.language_of("Film.hi.en.srt", "Film") == "en"
    assert subtitle_search.language_rank("Film.hi.srt", "film", ["hin"]) == 0
    assert subtitle_search.language_rank("Film.en.hi.srt", "film", ["hin"]) == 1


def test_another_films_sidecar_still_reports_no_language():
    assert subtitle_search.language_of("Other.en.srt", "Film") == ""
    assert subtitle_search.language_of("2_English.srt", "Film") == ""
    assert subtitle_search.language_of("2_English.srt", "Film", loose=True) == "english"


def test_preferred_language_is_found_behind_a_flag(tmp_path):
    film = _film(tmp_path)
    _put(tmp_path, "Film.fr.srt", "Film.sdh.en.srt")
    assert _pick(film, ["en"]) == "Film.sdh.en.srt"


def test_plain_subtitles_win_over_hearing_impaired_ones(tmp_path):
    film = _film(tmp_path)
    _put(tmp_path, "Film.en.hi.srt", "Film.en.sdh.srt", "Film.en.srt", "Film.en.cc.srt")
    assert _pick(film) == "Film.en.srt"
    assert _pick(film, ["en"]) == "Film.en.srt"


def test_established_order_is_unchanged_for_ordinary_sidecars(tmp_path):
    film = _film(tmp_path)
    _put(tmp_path, "Film.en.ass", "Film.fr.srt", "Film.srt", "Film2.srt", "Film.vtt")
    assert _pick(film) == "Film.srt"            # exact name, SRT first
    assert _pick(film, ["fr"]) == "Film.fr.srt"
    assert _pick(film, ["en", "fr"]) == "Film.en.ass"
    (tmp_path / "Film.srt").unlink()
    assert _pick(film) == "Film.vtt"            # exact name before tagged


# ---------------------------------------------------------------- Subs folders
@pytest.mark.parametrize("folder", ["Subs", "subs", "Sub", "Subtitles", "SUBTITLE"])
def test_sidecar_named_after_the_film_is_found_in_a_subs_folder(tmp_path, folder):
    film = _film(tmp_path)
    _film(tmp_path, "Other.mkv")
    _put(tmp_path / folder, "Film.en.srt", "Other.en.srt", "Film2.en.srt")
    assert _pick(film) == f"{folder}/Film.en.srt"


def test_loose_names_belong_to_the_only_film_in_the_folder(tmp_path):
    film = _film(tmp_path, "Film.2020.1080p.mkv")
    _put(tmp_path / "Subs", "2_English.srt", "3_French.srt", "4_English.forced.srt", "notes.txt")
    assert _pick(film) == "Subs/2_English.srt"
    assert _pick(film, ["fr"]) == "Subs/3_French.srt"
    assert _pick(film, ["fra", "eng"]) == "Subs/3_French.srt"
    assert _pick(film, ["de", "en"]) == "Subs/2_English.srt"  # full English before forced


def test_loose_names_are_not_guessed_at_in_a_folder_of_several_videos(tmp_path):
    first = _film(tmp_path, "Show.S01E01.mkv")
    second = _film(tmp_path, "Show.S01E02.mkv")
    _put(tmp_path / "Subs", "2_English.srt")
    assert _pick(first) is None and _pick(second) is None


def test_per_episode_subfolder_supplies_loose_names(tmp_path):
    first = _film(tmp_path, "Show.S01E01.mkv")
    second = _film(tmp_path, "Show.S01E02.mkv")
    _put(tmp_path / "Subs" / "Show.S01E01", "2_English.srt", "3_Spanish.srt")
    _put(tmp_path / "Subs" / "show.s01e02", "5_Spanish.srt")
    _put(tmp_path / "Subs" / "show.s01e02" / "show.s01e02", "1_Spanish.srt")  # one level only
    assert _pick(first, ["es"]) == "Subs/Show.S01E01/3_Spanish.srt"
    assert _pick(second) == "Subs/show.s01e02/5_Spanish.srt"


def test_file_beside_the_film_wins_a_tie_but_not_over_language_or_fullness(tmp_path):
    film = _film(tmp_path)
    _put(tmp_path, "Film.srt")
    _put(tmp_path / "Subs", "Film.srt", "Film.fr.srt")
    assert _pick(film) == "Film.srt"
    assert _pick(film, ["fr"]) == "Subs/Film.fr.srt"
    (tmp_path / "Film.srt").unlink()
    _put(tmp_path, "Film.en.forced.srt")
    _put(tmp_path / "Subs", "Film.en.srt")
    assert _pick(film, ["en"]) == "Subs/Film.en.srt"


def test_named_file_beats_a_loose_one_in_the_same_folder(tmp_path):
    film = _film(tmp_path)
    _put(tmp_path / "Subs", "2_English.srt", "Film.en.srt")
    assert _pick(film) == "Subs/Film.en.srt"


@pytest.mark.skipif(os.name == "nt", reason="symlink creation needs privileges on Windows")
def test_symlinked_folders_and_files_are_not_followed(tmp_path):
    film = _film(tmp_path / "film")
    _put(tmp_path / "elsewhere", "Film.en.srt", "2_English.srt")
    (tmp_path / "film" / "Subs").symlink_to(tmp_path / "elsewhere", target_is_directory=True)
    assert _pick(film) is None
    (tmp_path / "film" / "Subs").unlink()
    (tmp_path / "film" / "Subs").mkdir()
    (tmp_path / "film" / "Subs" / "Film.en.srt").symlink_to(tmp_path / "elsewhere" / "Film.en.srt")
    assert _pick(film) is None
    (film.parent / "Film.en.srt").symlink_to(tmp_path / "elsewhere" / "Film.en.srt")
    assert _pick(film) is None


def test_scan_is_bounded_and_missing_folders_never_raise(tmp_path, monkeypatch):
    film = _film(tmp_path)
    assert streamer.find_subtitles(tmp_path / "missing" / "Film.mkv") is None
    assert sidecar_subtitles.folder_sidecars(tmp_path / "missing", "film", True) == []
    monkeypatch.setattr(subtitle_search, "MAX_ENTRIES", 3)
    _put(tmp_path / "Subs", *(f"{n}_English.srt" for n in range(10)))
    assert len(sidecar_subtitles.folder_sidecars(tmp_path / "Subs", "film", True)) <= 3
    assert _pick(film) is not None


def test_incomplete_parent_scan_never_guesses_loose_sidecar_ownership(tmp_path, monkeypatch):
    import tv_apps_media

    film = _film(tmp_path)
    _film(tmp_path, "Other.mkv")
    _put(tmp_path / "Subs", "2_English.srt")
    original = os.scandir

    class Ordered:
        """Like the real os.scandir result: it can be read directly, used in ``with``, and closed."""

        def __init__(self, folder):
            self._scan = original(folder)
            self._entries = self._scan
            if not isinstance(folder, int) and Path(folder) == tmp_path:  # clean-up scans an open folder by number
                # See the Subs directory and first film, but not the second film.
                rank = {"Subs": 0, "Film.mkv": 1, "Other.mkv": 2}
                self._entries = iter(sorted(self._scan, key=lambda e: rank.get(e.name, 3)))

        def __iter__(self):
            return self

        def __next__(self):
            return next(self._entries)

        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            self.close()

        def close(self):
            self._scan.close()

    monkeypatch.setattr(os, "scandir", Ordered)
    monkeypatch.setattr(subtitle_search, "MAX_ENTRIES", 2)
    assert _pick(film, ["en"]) is None
    assert tv_apps_media.sidecars(film) == []
    _put(tmp_path / "Subs", "Film.fr.srt")
    assert _pick(film, ["en"]) == "Subs/Film.fr.srt"
    assert tv_apps_media.sidecars(film) == [tmp_path / "Subs" / "Film.fr.srt"]
