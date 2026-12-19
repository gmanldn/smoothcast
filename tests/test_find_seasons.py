"""Season/episode parsing and grouping for Find results (#8070)."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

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


def test_season_groups_payload_is_additive_and_ids_only():
    import link_acquisition as la

    def row(i, title, seeds=5, kind="show"):
        return {"id": f"{i:040x}", "title": title, "kind": kind, "seeders": seeds, "seeders_observed_at": 1}

    rows = [row(1, "Show S01E02"), row(2, "Show S01E01"), row(3, "Show Season 1"),
            row(4, "Show random"), row(5, "A Film 2020", kind="film"),
            row(6, "Show S01E01", seeds=1)]
    payload = la.magnet_search_response(rows)
    assert payload["results"] is rows
    labels = [g["label"] for g in payload["seasons"]]
    assert labels == ["Season 1", "Other"]
    s1 = payload["seasons"][0]
    assert s1["pack"] == f"{3:040x}"
    assert [e["episode"] for e in s1["episodes"]] == [1, 2]
    assert payload["seasons"][1]["other"] == [f"{4:040x}"]
    assert f"{5:040x}" not in str(payload["seasons"])


def test_season_groups_absent_without_parsed_shows():
    import link_acquisition as la
    assert "seasons" not in la.magnet_search_response([])
    assert "seasons" not in la.magnet_search_response([{"id": "a" * 40, "title": "Plain", "kind": "show"}])
    assert "seasons" not in la.magnet_search_response([{"id": "a" * 40, "title": "Show S01E01", "kind": "film"}])


def test_portal_find_pane_renders_season_sections():
    import portal
    html = portal._page().decode("utf-8")
    assert "function seasonRows(showRows,seasons)" in html
    assert "groups.show=seasonRows(groups.show,response.seasons)" in html
    assert 'item.className="find-season"' in html
    assert ".find-season-head" in html
    seg = html.partition("function seasonRows")[2].partition("function coverageNote")[0]
    assert "innerHTML" not in seg and 'section("Other"' in seg
