"""Boundary guards for the privacy-safe media identity keys."""
from __future__ import annotations

import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import media_identity as mi  # noqa: E402


def test_a_youtube_id_wins_and_must_be_exactly_eleven_safe_characters():
    assert mi.identity_key("abcDEF123_-") == "youtube:abcDEF123_-"
    assert mi.identity_key("abcDEF123_-", ("film", "x", 2000, 0)) == "youtube:abcDEF123_-"
    for bad in ("abcDEF123_", "abcDEF123_-x", "abcDEF123_!", "abcDEF123 -", "abcDEF123_-\n", "", None, 5, b"abcDEF123_-"):
        assert mi.identity_key(bad) is None


def test_a_bad_youtube_id_falls_back_to_a_valid_query():
    assert mi.identity_key("short", ("film", "Heat", 1995, 0)) is not None


def test_the_film_key_is_canonical_json_with_casefolded_collapsed_whitespace():
    want = json.dumps(("film", "the big lebowski", 1998, 0), ensure_ascii=True)
    assert mi.identity_key(query=("film", "The  Big   Lebowski ", 1998, 0)) == want
    assert mi.identity_key(query=("film", "THE BIG LEBOWSKI", 1998, 0)) == want
    assert mi.identity_key(query=("episode", "Lost", 4, 12)) == json.dumps(("episode", "lost", 4, 12))
    assert mi.identity_key(query=("film", "Amélie", 2001, 0)) == json.dumps(("film", "amélie", 2001, 0))
    assert "\\u00e9" in mi.identity_key(query=("film", "Amélie", 2001, 0))


@pytest.mark.parametrize(("year", "ok"), [(1919, False), (1920, True), (2049, True), (2050, False)])
def test_film_year_bounds_are_inclusive(year, ok):
    assert (mi.identity_key(query=("film", "x", year, 0)) is not None) is ok


def test_a_film_must_have_second_field_zero():
    assert mi.identity_key(query=("film", "x", 2000, 1)) is None


@pytest.mark.parametrize(("season", "episode", "ok"), [
    (0, 1, True), (99, 999, True), (-1, 1, False), (100, 1, False), (1, 0, False), (1, 1000, False)])
def test_episode_season_and_number_bounds_are_inclusive(season, episode, ok):
    assert (mi.identity_key(query=("episode", "x", season, episode)) is not None) is ok


@pytest.mark.parametrize("name", ["", "x" * 201, "a/b", "a\\b", "a:b", "a@b", "a\x00b", "a\nb"])
def test_names_with_path_or_control_characters_or_bad_length_are_refused(name):
    assert mi.identity_key(query=("film", name, 2000, 0)) is None


def test_name_length_bounds_are_inclusive():
    assert mi.identity_key(query=("film", "x", 2000, 0)) is not None
    assert mi.identity_key(query=("film", "x" * 200, 2000, 0)) is not None


@pytest.mark.parametrize("query", [
    None, [], ["film", "x", 2000, 0], ("film", "x", 2000), ("film", "x", 2000, 0, 1), ("show", "x", 2000, 0),
    ("film", 5, 2000, 0), ("film", "x", True, 0), ("film", "x", 2000, False), ("film", "x", 2000.0, 0),
    ("episode", "x", "1", 1), ("programme", "x", 0, 0)])
def test_malformed_queries_have_no_identity(query):
    assert mi.identity_key(query=query) is None


def test_programme_keys_are_canonical_and_validated():
    want = json.dumps(("programme", "evening news", 0, 0), ensure_ascii=True)
    assert mi.programme_key(("programme", "Evening   NEWS", 0, 0)) == want
    assert mi.programme_key(("programme", "x" * 200, 0, 0)) is not None
    for bad in (("programme", "", 0, 0), ("programme", "x" * 201, 0, 0), ("programme", "a/b", 0, 0),
                ("programme", "a\\b", 0, 0), ("programme", "a:b", 0, 0), ("programme", "a@b", 0, 0),
                ("programme", "a\nb", 0, 0), ("programme", "x", 1, 0), ("programme", "x", 0, 1),
                ("programme", "x", 0), ("film", "x", 0, 0), ("programme", 5, 0, 0), ["programme", "x", 0, 0], None):
        assert mi.programme_key(bad) is None


def test_programme_and_film_keys_never_collide():
    assert mi.programme_key(("programme", "x", 0, 0)) != mi.identity_key(query=("film", "x", 2000, 0))


def test_programme_single_character_names_and_non_ascii_are_escaped():
    assert mi.programme_key(("programme", "x", 0, 0)) == json.dumps(("programme", "x", 0, 0))
    assert mi.programme_key(("programme", "Ünï", 0, 0)) == '["programme", "\\u00fcn\\u00ef", 0, 0]'
