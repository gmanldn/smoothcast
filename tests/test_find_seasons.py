"""Season/episode parsing and grouping for Find results (#8070)."""
import pytest

from src.find_seasons import OTHER, Release, group_results, parse_release


@pytest.mark.parametrize("name,expected", [
    ("Show.Name.S01E02.1080p.WEB-DL", Release(1, 2)),
    ("Show Name s03e11 720p", Release(3, 11)),
    ("Show.Name.1x02.HDTV", Release(1, 2)),
    ("Show Name (2019) S02E05 2160p", Release(2, 5)),
    ("Show Name S01E01-E03 720p", Release(1, 1)),
    ("Show Name Season 1 Complete 1080p", Release(1, None, True)),
    ("Show.Name.S02.1080p.BluRay", Release(2, None, True)),
    ("Show Name Series 4 720p", Release(4, None, True)),
    ("Show Name Complete Series 1080p", Release(None, None, True)),
    ("Show Name The Complete Collection", Release(None, None, True)),
    ("Show Name (2019) 1080p WEB-DL x264", Release()),
    ("Movie 2160p HDR 1999", Release()),
])
def test_parse_release(name, expected):
    assert parse_release(name) == expected


def test_group_results_orders_merges_and_buckets():
    rows = [
        {"name": "Show S01E02 720p", "seeds": 5},
        {"name": "Show S01E01 720p", "seeds": 2},
        {"name": "Show.1x02.1080p", "seeds": 50},
        {"name": "Show Season 1 Complete", "seeds": 3},
        {"name": "Show S01 1080p", "seeds": 9},
        {"name": "Show S02E01", "seeds": 1},
        {"name": "Show Complete Series", "seeds": 4},
        {"name": "Show 2019 1080p", "seeds": 7},
    ]
    groups = group_results(rows)
    assert [g.label for g in groups] == ["Complete series", "Season 1", "Season 2", OTHER]
    s1 = groups[1]
    assert s1.pack["seeds"] == 9
    assert [(n, r["seeds"]) for n, r in s1.episodes] == [(1, 2), (2, 50)]
    assert groups[3].others == [{"name": "Show 2019 1080p", "seeds": 7}]


def test_group_results_empty_and_bad_seeds():
    assert group_results([]) == []
    g = group_results([{"name": "Show S01E01", "seeds": "x"}, {"name": "Show S01E01", "seeds": 1}])
    assert g[0].episodes[0][1]["seeds"] == 1
