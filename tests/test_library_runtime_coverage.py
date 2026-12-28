"""Exact-match, ambiguity and delegation rules of library_runtime (#3116)."""
from __future__ import annotations

from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import library_runtime as lr

FILM = ("film", "alien", 1979, 0)
EPISODE = ("episode", "the show", 1, 2)


def vid(**kw):
    return {"kind": "video", "title": "Alien", "year": 1979, "duration": 7000, **kw}


@pytest.mark.parametrize("value,text", [("Alien: Director's Cut!", "alien director s cut"), (None, ""),
                                        ("  A__B-C  ", "a b c"), (5, "5"), ("É", "é")])
def test_norm(value, text):
    assert lr._norm(value) == text


@pytest.mark.parametrize("query,rows", [
    (None, []), (["film", "a", 1, 0], []), (("film", "a", 1), []), (FILM, ()), (FILM, None)])
def test_malformed_query_or_rows(query, rows):
    assert lr.library_duration_from_rows(query, rows) is None


def test_film_match_is_exact_on_normalised_title_and_year():
    assert lr.library_duration_from_rows(FILM, [vid()]) == 7000.0
    assert lr.library_duration_from_rows(FILM, [vid(title="ALIEN!")]) == 7000.0
    assert lr.library_duration_from_rows(FILM, [vid(year=1980)]) is None
    assert lr.library_duration_from_rows(FILM, [vid(title="Aliens")]) is None


def test_episode_match_uses_show_season_episode():
    row = {"kind": "video", "show": "The  Show", "season": 1, "episode": 2, "duration": 2400.5}
    assert lr.library_duration_from_rows(EPISODE, [row]) == 2400.5
    assert lr.library_duration_from_rows(EPISODE, [{**row, "episode": 3}]) is None
    assert lr.library_duration_from_rows(EPISODE, [{**row, "season": 2}]) is None
    assert lr.library_duration_from_rows(EPISODE, [{**row, "show": "Other"}]) is None
    assert lr.library_duration_from_rows(EPISODE, [{**row, "kind": "music"}]) is None


def test_agreeing_duplicates_are_fine_but_conflicting_runtimes_are_ambiguous():
    assert lr.library_duration_from_rows(FILM, [vid(), vid(), vid(duration=7000.0)]) == 7000.0
    assert lr.library_duration_from_rows(FILM, [vid(), vid(duration=6000)]) is None


@pytest.mark.parametrize("duration", [0, -5, 24 * 3600 + 1, float("nan"), float("inf"), "7000", None, True])
def test_implausible_durations_rejected(duration):
    assert lr.library_duration_from_rows(FILM, [vid(duration=duration)]) is None   # bool excluded too


def test_boundary_durations_and_junk_rows_skipped():
    assert lr.library_duration_from_rows(FILM, [vid(duration=24 * 3600)]) == 86400.0
    assert lr.library_duration_from_rows(FILM, ["junk", None, 3, vid(kind="audio"), vid()]) == 7000.0


def test_only_first_200_rows_considered():
    rows = [{"kind": "music"}] * 200 + [vid()]
    assert lr.library_duration_from_rows(FILM, rows) is None


class Base:
    def youtube_duration(self, *a):
        return 1.0

    def title_duration(self, *a):
        return 2.0


def test_provider_delegates_only_the_two_known_stages():
    provider = lr.LibraryDurationProvider(Base(), lambda: None)
    assert provider.youtube_duration("x", None) == 1.0 and provider.title_duration("q", None) == 2.0
    with pytest.raises(AttributeError):
        provider.anything_else
    assert not hasattr(lr.LibraryDurationProvider(None, lambda: None), "youtube_duration")
    assert not hasattr(provider, "anything_else")


@pytest.mark.parametrize("base", [None, object()])
def test_provider_without_acquisition_has_independent_title_catalogue(base, monkeypatch):
    import link_acquisition

    calls = []
    def catalogue(query, cancelled):
        assert not cancelled()
        calls.append(query)
        return 7123.0

    monkeypatch.setattr(link_acquisition, "catalogue_title_duration", catalogue)
    provider = lr.LibraryDurationProvider(base, lambda: None)
    assert not hasattr(provider, "youtube_duration")
    assert provider.title_duration(FILM, lambda: False) == 7123.0
    assert calls == [FILM]


class Indexer:
    def __init__(self, rows=None, fail=False):
        self.rows, self.fail, self.calls = rows or [vid()], fail, []

    def search_rows(self, name, limit):
        self.calls.append((name, limit))
        if self.fail:
            raise RuntimeError("closed")
        return self.rows


def test_library_duration_queries_index_by_name():
    indexer = Indexer()
    provider = lr.LibraryDurationProvider(None, lambda: indexer)
    assert provider.library_duration(FILM, lambda: False) == 7000.0
    assert indexer.calls == [("alien", 50)]


@pytest.mark.parametrize("query", [None, ["film", "alien", 1979, 0], ("film", "alien"), ("film", "", 1979, 0),
                                   ("film", 5, 1979, 0)])
def test_library_duration_rejects_bad_queries_without_touching_index(query):
    indexer = Indexer()
    assert lr.LibraryDurationProvider(None, lambda: indexer).library_duration(query, lambda: False) is None
    assert indexer.calls == []


@pytest.mark.parametrize("getter", [lambda: None, lambda: object(), lambda: SimpleNamespaceNoCall()])
def test_library_duration_without_usable_indexer(getter):
    assert lr.LibraryDurationProvider(None, getter).library_duration(FILM, lambda: False) is None


class SimpleNamespaceNoCall:
    search_rows = "not callable"


def test_library_duration_honours_cancellation_before_and_after_the_query():
    indexer = Indexer()
    provider = lr.LibraryDurationProvider(None, lambda: indexer)
    assert provider.library_duration(FILM, lambda: True) is None and indexer.calls == []
    flips = iter([False, True])
    assert provider.library_duration(FILM, lambda: next(flips)) is None and len(indexer.calls) == 1


def test_library_duration_swallows_index_errors():
    provider = lr.LibraryDurationProvider(None, lambda: Indexer(fail=True))
    assert provider.library_duration(FILM, lambda: False) is None
