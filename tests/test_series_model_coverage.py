"""Extra branch coverage for episodic parsing, grouping and autoplay (#368)."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import series_model as sm


@pytest.mark.parametrize("name,show,season,episode,end,title", [
    ("Show.Name.S01E02.mkv", "Show Name", 1, 2, None, ""),
    ("show name s1e2.mp4", "show name", 1, 2, None, ""),
    ("Show S02E05E06 Title.mkv", "Show", 2, 5, 6, "Title"),
    ("Show S02E05-E07.mkv", "Show", 2, 5, 7, ""),
    ("Show S02E05-06.mkv", "Show", 2, 5, 6, ""),
    ("Show S02E05E05.mkv", "Show", 2, 5, None, ""),               # end not greater than start
    ("Show S02E05E03.mkv", "Show", 2, 5, None, ""),
    ("/media/tv/Show S03E10 The.Title.1080p.x265.mkv", "Show", 3, 10, None, "The Title"),
    ("[Group] Show S01E01 [1080p].mkv", "Show", 1, 1, None, ""),
    ("Show Season 3 Episode 4 Name.avi", "Show", 3, 4, None, "Name"),
    ("show.season.12.episode.100.m4v", "show", 12, 100, None, ""),
    ("Some Show - 3x07 - Name.mov", "Some Show", 3, 7, None, "Name"),
    ("Some.Show.3x07.mkv", "Some Show", 3, 7, None, ""),
    ("Anime Title - 012.mkv", "Anime Title", 1, 12, None, ""),
    ("Anime Title - 012v2 Subbed.mkv", "Anime Title", 1, 12, None, "Subbed"),
    ("Show S00E01.mkv", "Show", 0, 1, None, ""),
    ("Show S01E02 WEB-DL AAC.webm", "Show", 1, 2, None, ""),
    ("Show S01E02 Title (2020).ts", "Show", 1, 2, None, "Title"),
])
def test_parse_filename_patterns(name, show, season, episode, end, title):
    assert sm.parse(name) == {"show": show, "season": season, "episode": episode,
                              "episode_end": end, "title": title}


@pytest.mark.parametrize("name", [
    "Some Film (2019).mkv", "Movie.2019.1080p.mkv", "", "S01E02.mkv", ".S01E02.mkv",
    "Blade Runner 2049 - 2019.mkv", "Show - 1.mkv", "12 - 345.mkv", "Show Season Episode.mkv",
    "random.txt", "1080p.mkv",
])
def test_parse_returns_none_for_non_episodes(name):
    assert sm.parse(name) is None


def test_absolute_numbering_rejects_a_year_in_the_show_name():
    assert sm.parse("Movie 2019 - 12.mkv") is None
    assert sm.parse("Movie 1850 - 12.mkv") is not None


def test_tags_win_over_filename():
    tags = {"show": "  Real Show ", "season": "2", "episode": 3, "title": "T"}
    assert sm.parse("Other.S09E09.mkv", tags) == {"show": "Real Show", "season": 2, "episode": 3,
                                                  "episode_end": None, "title": "T"}
    assert sm.parse("x.mkv", {"show": "S", "season": 0, "episode": 0})["title"] == ""


@pytest.mark.parametrize("tags", [{"show": "S", "season": 1}, {"show": "S", "episode": 1},
                                  {"season": 1, "episode": 1}, {"show": "", "season": 1, "episode": 1},
                                  {"show": "S", "season": "x", "episode": 1},
                                  {"show": "S", "season": [], "episode": 1}, {}, None])
def test_incomplete_or_bad_tags_fall_back_to_filename(tags):
    assert sm.parse("Name S01E02.mkv", tags)["show"] == "Name"
    assert sm.parse("film.mkv", tags) is None


def test_group_builds_sorted_show_season_tree_and_films():
    items = [
        {"key": "b", "name": "Show S01E02.mkv"}, {"key": "a", "name": "show S01E01.mkv"},
        {"key": "s", "name": "Show S00E01.mkv"}, {"key": "c", "name": "Show S02E01.mkv"},
        {"key": "f", "name": "A Film (2001).mkv"}, {"key": "g"},
        {"key": "t", "name": "x.mkv", "tags": {"show": "Other", "season": 1, "episode": 1}},
    ]
    shows, films = sm.group(items)
    assert sorted(shows) == ["other", "show"]
    assert [e["key"] for e in shows["show"][1]] == ["a", "b"]
    assert [e["key"] for e in films] == ["f", "g"]
    assert [e["key"] for e in sm.flat(shows["show"])] == ["a", "b", "c", "s"]    # specials last


def test_group_empty():
    assert sm.group([]) == ({}, [])
    assert sm.flat({}) == []


def _seasons():
    return sm.group([{"key": f"k{i}", "name": f"Show S01E0{i}.mkv"} for i in (1, 2, 3)])[0]["show"]


def test_next_episode_walks_and_stops():
    s = _seasons()
    assert sm.next_episode(s, "k1")["key"] == "k2"
    assert sm.next_episode(s, "k3") is None
    assert sm.next_episode(s, "missing") is None
    assert sm.next_episode({}, "k1") is None


def test_next_episode_never_skips_over_a_blocked_item():
    s = _seasons()
    assert sm.next_episode(s, "k1", allowed=lambda e: e["key"] != "k2") is None
    assert sm.next_episode(s, "k1", allowed=lambda e: True)["key"] == "k2"


def test_autoplay_offer_countdown_and_label():
    a = sm.Autoplay()
    nxt = {"season": 1, "episode": 5, "title": "Name", "key": "k"}
    assert a.offer(nxt) == {"kind": "countdown", "seconds": 10, "message": "Next: S01E05 'Name' in 10…", "key": "k"}
    assert a.offer({"season": 12, "episode": 3, "key": "z"})["message"] == "Next: S12E03 in 10…"
    assert a.offer(None) is None


def test_autoplay_still_watching_after_three_chained_and_interaction_resets():
    a = sm.Autoplay()
    nxt = {"season": 1, "episode": 1, "key": "k"}
    for _ in range(sm.Autoplay.STILL_WATCHING_AFTER - 1):
        a.started_automatically()
    assert a.offer(nxt)["kind"] == "countdown"
    a.started_automatically()
    assert a.offer(nxt) == {"kind": "still_watching", "message": "Are you still watching?"}
    a.interaction()
    assert a.chained == 0 and a.offer(nxt)["kind"] == "countdown"


def test_autoplay_can_disable_the_still_watching_prompt():
    a = sm.Autoplay(ask_still_watching=False)
    for _ in range(10):
        a.started_automatically()
    assert a.offer({"season": 1, "episode": 1, "key": "k"})["kind"] == "countdown"


def test_autoplay_cancel_is_sticky():
    a = sm.Autoplay()
    a.cancel()
    assert a.offer({"season": 1, "episode": 1, "key": "k"}) is None
    a.interaction()
    assert a.offer({"season": 1, "episode": 1, "key": "k"}) is None
