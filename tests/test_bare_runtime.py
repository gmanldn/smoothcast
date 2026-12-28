import pytest
import library_runtime as lr

BARE = ("programme", "the iron giant", 0, 0)
FILM = ("film", "the iron giant", 1999, 0)


def film(**changes):
    return {"kind": "video", "title": "The Iron Giant", "year": 1999,
            "duration": 5160, **changes}


@pytest.mark.parametrize("query,rows,expected", [
    (BARE, [film()], 5160),
    (BARE, [film(title="THE IRON GIANT!")], 5160),
    (BARE, [film(), film()], 5160),
    (BARE, [film(), film(title="The Iron Giant 2", duration=6000)], 5160),
    (BARE, [film(year=2020), film()], None),
    (BARE, [film(year=2020, duration=None), film()], None),
    (BARE, [film(year=None), film()], None),
    (BARE, [film(duration=5200), film()], None),
    (BARE, [film(show="The Iron Giant", season=1, episode=1)], None),
    (BARE, [film(kind="music")], None),
    (BARE, [film(duration=10**1000)], None),
    (BARE, [film()] * 200, None),
    (FILM, [film(year=2020), film()], 5160),
    (FILM, [film(year=2020)], None),
    (("episode", "example", 1, 2), [film(show="Example", season=1, episode=2)], 5160),
])
def test_local_title_runtime(query, rows, expected):
    assert lr.library_duration_from_rows(query, rows) == expected


def test_bare_provider_is_offline_and_bounded():
    class Index:
        rows = [film()]

        def search_rows(self, name, limit):
            assert name == BARE[1] and limit == 50
            return self.rows

    index = Index()
    provider = lr.LibraryDurationProvider(None, lambda: index)
    assert provider.library_duration(BARE, lambda: False) == 5160
    index.rows = [film()] * 50
    assert provider.library_duration(BARE, lambda: False) is None
    assert provider.library_duration(BARE, lambda: True) is None
