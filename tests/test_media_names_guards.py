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


# ---- #9270: a year-like number inside the title is part of the title ----------
@pytest.mark.parametrize("name,title", [
    ("Blade Runner 2049 (2017).mkv", "Blade Runner 2049"),
    ("Blade.Runner.2049.2017.1080p.BluRay.x264.mkv", "Blade Runner 2049"),
    ("2001.A.Space.Odyssey.1968.mkv", "2001 A Space Odyssey"),
    ("Wonder Woman 1984 (2020).mkv", "Wonder Woman 1984"),
    ("Death Race 2000 (1975).mkv", "Death Race 2000"),
    ("Movie 1999 Remake 2005.mkv", "Movie 1999 Remake"),
    ("1917 (2019).mkv", "1917"),
    ("1917.2019.1080p.mkv", "1917"),
    ("2012 (2009).mkv", "2012"),
])
def test_only_the_release_year_is_removed_from_a_title(name, title):
    assert clean_title(name) == title


@pytest.mark.parametrize("name,title", [
    ("1984.mkv", "1984"), ("2012.mkv", "2012"), ("2012 720p.mkv", "2012"), ("2020.mkv", "2020"),
])
def test_a_name_that_is_only_a_year_like_number_is_the_title(name, title):
    assert clean_title(name) == title


@pytest.mark.parametrize("name,title", [
    ("The.Matrix.1999.REMASTERED.1080p.mkv", "The Matrix"),
    ("Movie.2020.MULTi.TRUEFRENCH.1080p.mkv", "Movie"),
    ("Movie.Title.2020.HDR.DV.Atmos.mkv", "Movie Title"),
    ("Movie.Title.2020.PROPER.REPACK.WEB.H264-GROUP.mkv", "Movie Title"),
    ("Movie (2020) [1080p] [YTS].mkv", "Movie"),
    ("Film - 2019 - 1080p.mkv", "Film"),
    ("Movie.Title.UHD.HDR.mkv", "Movie Title"),       # no year: cut at the first tag
    ("Movie.Title.10bit.XviD.mkv", "Movie Title"),
])
def test_release_tags_after_the_year_do_not_leak_into_the_title(name, title):
    assert clean_title(name) == title


def test_a_leading_year_before_the_title_is_still_dropped():
    assert clean_title("2020 - The Film.mkv") == "The Film"
    assert clean_title("2020.The.Film.mkv") == "The Film"


def test_episode_names_keep_their_words_and_lose_only_years_and_tags():
    assert clean_title("Show.Name.2019.S01E02.Pilot.720p.mkv") == "Show Name S01E02 Pilot"
    assert clean_title("Show_Name_2019_1x05_Title.mkv") == "Show Name 1x05 Title"


def test_two_films_no_longer_collapse_into_one_title():
    assert clean_title("Blade Runner (1982).mkv") != clean_title("Blade Runner 2049 (2017).mkv")


@pytest.mark.parametrize("name,expected", [
    ("Show_Name_S01E02_720p.mkv", ("Show Name", 1, 2)),
    ("Show_Name_1x05.mkv", ("Show Name", 1, 5)),
    ("Show.Name.Season.1.Episode.2.mkv", ("Show Name", 1, 2)),
    ("Show Name Season 2 Episode 10 Title.mkv", ("Show Name", 2, 10)),
])
def test_underscore_and_spelled_out_episode_markers(name, expected):
    assert parse_episode(name) == expected


@pytest.mark.parametrize("name", ["Movie 1920x1080.mkv", "Season of the Witch.mkv",
                                  "My_Sx_Tape.mkv", "Seasons 1 Episodes.mkv"])
def test_look_alike_names_are_still_not_episodes(name):
    assert parse_episode(name) is None
