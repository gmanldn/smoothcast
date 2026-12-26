"""One show's episodes: the show filter, viewing order and the Episodes group (#9328)."""
from __future__ import annotations

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import library_index_v2 as li
import search_engine
import search_query


def library(tmp_path, rows):
    idx = li.LibraryIndexer(tmp_path / "db.sqlite3", probe=lambda p: {})
    for i, spec in enumerate(rows):
        entry = {c: None for c in li.ENTRY_COLUMNS}
        entry.update(content_key=f"qh:{i:032d}", folder_id="f_1", rel_path=f"{i}.x", kind="video",
                     size=1, mtime_ns=1, ino=str(i))
        entry.update(spec)
        entry["sort_title"] = entry["title"].casefold()
        idx._upsert(entry, None)
    return idx


def ep(show, season, episode, title=None):
    return {"title": title or f"{show} {season}x{episode:02d}", "show": show, "season": season, "episode": episode}


def group(result, kind):
    return next((g for g in result["groups"] if g["type"] == kind), None)


def numbers(result):
    return [(i["season"], i["episode"]) for i in group(result, "episodes")["items"]]


HOUSE = [
    ep("The Long Night", 2, 1), ep("The Long Night", 1, 10), ep("The Long Night", 1, 2),
    ep("The Long Night", 1, 1), ep("The Long Night", 0, 1, "The Long Night special"),
    ep("Long Division", 1, 1), ep("Long Division", 1, 2),
    {"title": "The Long Goodbye", "year": 1973},
]


def test_parser_keeps_a_show_name_exact_and_other_filters_folded():
    q = search_query.parse('show:"Amélie  et les Autres" kind:show ARTIST:"The Beatles" extra')
    assert q.filters == {"show": "Amélie et les Autres", "kind": "show", "artist": "the beatles"}
    assert q.terms == ["extra"]
    assert search_query.parse("show:Luther").filters == {"show": "Luther"}
    assert search_query.show_key('  The "Quoted"   Show ') == "The Quoted Show"
    assert search_query.show_key(None) == ""
    assert "show" in search_query.FILTER_KEYS


def test_show_filter_lists_exactly_that_show_in_viewing_order(tmp_path):
    idx = library(tmp_path, HOUSE)
    result = idx.search('show:"The Long Night"')
    assert [g["type"] for g in result["groups"]] == ["shows", "episodes"]
    assert group(result, "shows")["items"][0]["count"] == 5
    assert group(result, "episodes")["show"] == "The Long Night"
    assert numbers(result) == [(1, 1), (1, 2), (1, 10), (2, 1), (0, 1)]       # numeric order, specials last
    assert numbers(idx.search('show:"Long Division"')) == [(1, 1), (1, 2)]
    for item in group(result, "episodes")["items"]:
        assert item["show"] == "The Long Night" and item["id"].startswith("qh:") and item["copies"]


def test_show_filter_is_exact_not_a_prefix_or_word_match(tmp_path):
    idx = library(tmp_path, HOUSE)
    for query in ('show:"The Long"', 'show:"long night"', 'show:Long', 'show:"The Long Night 2"', 'show:""'):
        result = idx.search(query)
        assert group(result, "episodes") is None, query
    assert idx.search('show:"The Long Night" kind:film')["groups"] == []
    assert idx.search('show:"The Long Goodbye"')["groups"] == []               # a film is not a show


def test_names_with_quotes_accents_and_hostile_text_are_safe(tmp_path):
    idx = library(tmp_path, [ep('The "Quoted" Show', 1, 1), ep("Amélie et les Autres", 1, 1),
                             ep("Drop'); DELETE FROM entries;--", 1, 1), ep("100% _real_", 1, 1)])
    for name in ('The "Quoted" Show', "Amélie et les Autres", "Drop'); DELETE FROM entries;--", "100% _real_"):
        result = idx.search("show:" + '"' + search_query.show_key(name) + '"')
        assert [i["show"] for i in group(result, "episodes")["items"]] == [name], name
    assert group(idx.search('show:"Amelie et les Autres"'), "episodes") is None   # exact, accents included
    assert group(idx.search('show:"100% %real%"'), "episodes") is None            # no wildcard matching
    assert len(group(idx.search("kind:show"), "shows")["items"]) == 4             # nothing was deleted


def test_a_long_season_pages_in_order_without_repeats_or_gaps(tmp_path):
    idx = library(tmp_path, [ep("Marathon", 1 + n // 100, 1 + n % 100) for n in reversed(range(230))])
    seen, cursor = [], None
    for _page in range(6):
        result = idx.search('show:"Marathon"', limit=100, cursor=cursor)
        seen += numbers(result)
        cursor = result["next"]
        if not cursor:
            break
    assert seen == [(1 + n // 100, 1 + n % 100) for n in range(230)]
    assert cursor is None


def test_ordinary_searches_list_episodes_only_when_one_show_matches(tmp_path):
    idx = library(tmp_path, HOUSE)
    both = idx.search("long")
    assert {i["name"] for i in group(both, "shows")["items"]} == {"The Long Night", "Long Division"}
    assert group(both, "episodes") is None and group(both, "films")["items"][0]["title"] == "The Long Goodbye"
    one = idx.search("division")
    assert numbers(one) == [(1, 1), (1, 2)] and group(one, "shows")["items"][0]["count"] == 2


def test_episode_order_puts_specials_and_unnumbered_rows_last():
    items = [{"season": None, "episode": None, "title": "b"}, {"season": 0, "episode": 2, "title": "s"},
             {"season": 2, "episode": None, "title": "x"}, {"season": 2, "episode": 1, "title": "y"},
             {"season": 1, "episode": 3, "title": "z"}, {"season": None, "episode": None, "title": "a"}]
    ordered = sorted(items, key=search_engine.episode_order)
    assert [i["title"] for i in ordered] == ["z", "y", "x", "s", "a", "b"]


def test_peer_rows_without_show_fields_still_group(tmp_path):
    groups = search_engine.group([{"content_key": "k1", "kind": "video", "title": "T", "show": "S"},
                                  {"content_key": "k2", "kind": "video", "title": "U", "show": "S", "season": 1, "episode": 1}])
    episodes = next(g for g in groups if g["type"] == "episodes")
    assert [i["id"] for i in episodes["items"]] == ["k2", "k1"]
