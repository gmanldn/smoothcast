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


@pytest.mark.parametrize("query,title,expected", [
    ("Show Name", "Show.Name.S01E02.1080p", True),
    ("Show Name", "Show Name (2019) S02E05", True),
    ("Show Name (2019)", "Show Name (2020) S02E05", False),
    ("Show Name S01E02", "Show Name S01E03", False),
    ("Show Name S01E02", "Show Name S01E02 720p", True),
    ("Show Name", "Other Show S01E02", False),
    ("Show Name", "Show Name Trailer", False),
    ("Show Name", "Show Name Complete Series", True),
    ("Show Name", "Show Name Trailer S01E02", False),
])
def test_possible_series_release_is_advisory_and_title_scoped(query, title, expected):
    from src.find_seasons import possible_series_release

    assert possible_series_release(query, title) is expected


def test_every_release_stays_in_its_season_and_episode():
    rows = [
        {"name": "Show S01E01 720p", "seeds": None, "id": "unknown"},
        {"name": "Show S01E01 1080p", "seeds": 4, "id": "four"},
        {"name": "Show S01E01 2160p", "seeds": 12, "id": "twelve"},
        {"name": "Show S01E01 DVD", "seeds": 0, "id": "zero"},
        {"name": "Show S01 Complete", "seeds": 3, "id": "pack-one"},
        {"name": "Show S01 Complete HD", "seeds": 9, "id": "pack-two"},
        {"name": "Show S01E02", "seeds": 7, "id": "next"},
    ]
    g = group_results(rows)[0]
    assert [r["id"] for r in g.pack_variants] == ["pack-two", "pack-one"]
    assert [r["id"] for r in g.episode_variants[1]] == ["twelve", "four", "zero", "unknown"]
    assert [r["id"] for r in g.episode_variants[2]] == ["next"]
    assert g.pack["id"] == "pack-two"
    assert g.episodes[0][1]["id"] == "twelve"


def test_season_payload_keeps_distinct_hashes_and_ranks_only_fresh_measured_seeds(monkeypatch):
    import link_acquisition as la

    monkeypatch.setattr(la.time, "time", lambda: 10000.0)

    def row(i, seeds, observed, provenance="observed"):
        return {"id": f"{i:040x}", "title": "Show S01E01", "kind": "show",
                "seeders": seeds, "seeders_observed_at": observed, "seed_provenance": provenance}

    rows = [row(1, 99, 1), row(2, 100, 9999, "provider"), row(3, 0, 9999),
            row(4, 5, 9999), row(5, 90, 10001), row(4, 5, 9999)]
    payload = la.magnet_search_response(rows, "Show")
    episode = payload["seasons"][0]["episodes"][0]
    assert episode["id"] == f"{4:040x}"
    assert episode["variants"] == [f"{i:040x}" for i in (4, 3, 1, 2, 5)]
    assert payload["title_matches"][f"{4:040x}"] == 1
    assert payload["results"] is rows


def test_season_variant_browser_order_and_legacy_fallback():
    import shutil
    import subprocess
    from portal_page_js import JS

    if not shutil.which("node"):
        pytest.skip("node is not installed")
    start = JS.index("  function seasonRows(showRows,seasons){")
    end = JS.index("  function coverageNote(", start)
    harness = r"""
const assert=require("node:assert/strict");
class Element {
  constructor(){this.children=[];this.parent=null;this.open=false;this.textContent="";this.dataset={}}
  setAttribute(){} addEventListener(){}
  remove(){if(this.parent){this.parent.children=this.parent.children.filter(e=>e!==this);this.parent=null}}
  append(...items){for(const e of items){e.remove();this.children.push(e);e.parent=this}}
}
const document={createElement:()=>new Element()},seasonItems=new Map(),seasonOpen={};
const ids=["p1","p2","e1","e2","e3","other"],rows=new Map(ids.map(id=>[id,{row:new Element()}]));
"""
    scenario = r"""
const group={label:"Season 1",pack:"p1",pack_variants:["p1","p2"],episodes:[
  {episode:1,id:"e1",variants:["e1","e2","e2"]},{episode:2,id:"e3",variants:["e3"]}]};
const input=ids.map(id=>rows.get(id).row);
const out=seasonRows(input,[group,{label:"Other",other:["other"]}]);
assert.equal(out.length,2);
assert.deepEqual(seasonItems.get("Season 1").ul.children,input.slice(0,5));
assert.equal(seasonItems.get("Other").ul.children.length,1);
assert.equal(seasonItems.get("Other").head.textContent,"Other (1)");
const legacy=seasonRows(input,[{label:"Season 1",pack:"p1",episodes:[{episode:1,id:"e1"}]},
  {label:"Other",other:["other"]}]);
assert.equal(legacy.length,2);
assert.equal(seasonItems.get("Season 1").ul.children.length,2);
assert.equal(seasonItems.get("Other").ul.children.length,4);
"""
    subprocess.run(["node", "-"], input=harness + JS[start:end] + scenario,
                   check=True, text=True, timeout=10)
