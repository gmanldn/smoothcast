"""Guards for filename parsing of episodes, years and titles (src/media_names.py)."""
from __future__ import annotations

import pytest

from media_names import clean_title, parse_episode, parse_year


@pytest.mark.parametrize("name,expected", [
    ("Show.Name.S01E02.mkv", ("Show Name", 1, 2)),
    ("show name s1e2.mp4", ("show name", 1, 2)),
    ("Show S12E345.mkv", ("Show", 12, 345)),
    ("Show.S01E02E03.mkv", ("Show", 1, 2)),
    ("Show S01.E02.mkv", ("Show", 1, 2)),
    ("Show - 3x07.avi", ("Show", 3, 7)),
    ("Show 10x100.avi", ("Show", 10, 100)),
])
def test_season_episode_markers_yield_show_season_episode(name, expected):
    assert parse_episode(name) == expected


def test_show_falls_back_to_the_parent_folder_and_none_when_both_empty():
    assert parse_episode("S01E02.mkv", "My_Show") == ("My Show", 1, 2)
    assert parse_episode("S01E02.mkv") is None
    assert parse_episode("S01E02.mkv", "  ") is None


def test_show_is_cut_at_dash_separator_and_tidied():
    assert parse_episode("The_Show - Pilot S01E01.mkv") == ("The Show", 1, 1)


@pytest.mark.parametrize("parent", ["Season 2", "season.02", "S2", "Series-2"])
def test_season_folder_with_bare_episode_names(parent):
    assert parse_episode("Episode 5.mkv", parent) == ("", 2, 5)
    assert parse_episode("07.mkv", parent) == ("", 2, 7)
    assert parse_episode("e12 title.mkv", parent) == ("", 2, 12)
    assert parse_episode("ep3.mkv", parent) == ("", 2, 3)


def test_bare_episode_needs_a_season_folder_and_a_number():
    assert parse_episode("Episode 5.mkv", "Extras") is None
    assert parse_episode("07.mkv") is None
    assert parse_episode("title.mkv", "Season 1") is None


def test_season_folder_with_surrounding_whitespace_is_accepted():
    assert parse_episode("3.mkv", " Season 1 ") == ("", 1, 3)


def test_non_matching_name_is_none():
    assert parse_episode("holiday video.mp4") is None


@pytest.mark.parametrize("name,year", [
    ("Movie (1999).mkv", 1999), ("Movie.2020.1080p.mkv", 2020), ("Old 1920.mkv", 1920),
    ("Edge 2049.mkv", 2049), ("Movie 1999 Remake 2005.mkv", 2005),
])
def test_year_is_taken_from_the_last_plausible_four_digit_number(name, year):
    assert parse_year(name) == year


@pytest.mark.parametrize("name", ["Movie 1919.mkv", "Movie 2050.mkv", "Movie 12345.mkv",
                                  "a19990.mkv", "no year.mkv"])
def test_out_of_range_or_embedded_numbers_are_not_years(name):
    assert parse_year(name) is None


def test_year_ignores_the_extension():
    assert parse_year("movie.2001") is None


def test_clean_title_strips_extension_year_and_quality_junk():
    assert clean_title("The.Movie.2020.1080p.BluRay.x264.mkv") == "The Movie"
    assert clean_title("Great_Film_(1999).mp4") == "Great Film"
    assert clean_title("Film [2010] WEB-DL AAC.mkv") == "Film"
    assert clean_title("Show 4K HEVC.mkv") == "Show"


def test_clean_title_keeps_ordinary_words_that_merely_contain_junk_tokens():
    assert clean_title("Aacen Story.mkv") == "Aacen Story"


def test_clean_title_falls_back_to_the_original_name_when_nothing_is_left():
    assert clean_title("1080p.mkv") == "1080p.mkv"
    assert clean_title("(2001).mkv") == "(2001).mkv"


def test_only_the_final_extension_is_dropped_from_dotted_names():
    assert parse_year("Movie.Name.2020.mkv") == 2020
    assert clean_title("Movie.Name.Here.mkv") == "Movie Name Here"
