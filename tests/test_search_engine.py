"""#409: query parsing and the local FTS5 search engine."""
from __future__ import annotations

from pathlib import Path
import random
import string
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
                     size=1, mtime_ns=1, ino=str(i), sort_title=spec["title"].casefold())
        entry.update(spec)
        entry["sort_title"] = entry["title"].casefold()
        idx._upsert(entry, None)
    return idx


def titles(result):
    out = []
    for g in result["groups"]:
        for item in g["items"]:
            out.append(item.get("title") or item.get("name"))
    return out


def test_diacritics_prefix_and_typo(tmp_path):
    idx = library(tmp_path, [{"title": "Amélie"}, {"title": "Paddington 2"}, {"title": "Paddington"}])
    assert "Amélie" in titles(idx.search("amelie"))
    assert "Amélie" in titles(idx.search("AMÉL"))               # prefix, accents
    assert "Paddington" in titles(idx.search("padingtn"))       # trigram typo tolerance
    assert titles(idx.search("zzzzqq")) == []


def test_exact_title_ranks_first_and_ties_are_deterministic(tmp_path):
    idx = library(tmp_path, [{"title": "Paddington 2"}, {"title": "Paddington"},
                             {"title": "Paddington Station"}])
    first = titles(idx.search("paddington"))
    assert first[0] == "Paddington"
    assert first == titles(idx.search("paddington"))


def test_filters_kind_year_artist(tmp_path):
    idx = library(tmp_path, [
        {"title": "Dancing Queen", "kind": "music", "artist": "ABBA", "album": "Arrival", "year": 1976},
        {"title": "Thriller", "kind": "music", "artist": "Michael Jackson", "year": 1982},
        {"title": "Alien", "year": 1979},
        {"title": "Dr Who", "show": "Doctor Who", "season": 1, "episode": 1}])
    assert titles(idx.search("kind:music")) == ["ABBA", "Arrival", "Dancing Queen", "Thriller"] \
        or "Dancing Queen" in titles(idx.search("kind:music"))
    assert "Thriller" in titles(idx.search("year:1980s kind:music"))
    assert "Dancing Queen" not in titles(idx.search("year:1980s kind:music"))
    assert "Dancing Queen" in titles(idx.search("artist:abba"))
    assert titles(idx.search("kind:film")) == ["Alien"]
    groups = {g["type"] for g in idx.search("kind:show")["groups"]}
    assert groups == {"shows", "episodes"}      # one show matched, so its episodes are listed too (#9328)


def test_hostile_fts_syntax_never_raises(tmp_path):
    idx = library(tmp_path, [{"title": "Hello World"}])
    rng = random.Random(7)
    alphabet = string.printable + "éü‮\x00"
    for _ in range(500):
        text = "".join(rng.choice(alphabet) for _ in range(rng.randint(0, 40)))
        result = idx.search(text)
        assert isinstance(result["groups"], list)
    for text in ['"', "*", "NEAR(", "a OR", "title:", "-x", "(((", "\\"]:
        idx.search(text)


def test_deadline_returns_partial_instead_of_hanging(tmp_path, monkeypatch):
    idx = library(tmp_path, [{"title": f"Item {i}"} for i in range(50)])
    monkeypatch.setattr(search_engine, "PROGRESS_OPS", 1)
    result = search_engine.search(idx._conn, "item", deadline=-1)
    assert result["partial"] is True and result["groups"] == []


def test_pagination_and_cursor(tmp_path):
    idx = library(tmp_path, [{"title": f"Song {i:02d}", "kind": "music"} for i in range(7)])
    page1 = idx.search("song", limit=3)
    assert page1["next"] and len(titles(page1)) >= 3
    seen = []
    cursor = None
    while True:
        page = idx.search("song", limit=3, cursor=cursor)
        seen += [i["id"] for g in page["groups"] if g["type"] == "songs" for i in g["items"]]
        cursor = page["next"]
        if not cursor:
            break
    assert len(seen) == len(set(seen)) == 7


def test_index_changes_reach_fts(tmp_path):
    idx = library(tmp_path, [{"title": "Old Name"}])
    assert titles(idx.search("old"))
    idx._conn.execute("DELETE FROM entries")
    idx._conn.commit()
    assert titles(idx.search("old")) == []


def test_query_parser():
    q = search_query.parse('Amélie kind:music year:1990s artist:"The Beatles"')
    assert q.terms == ["amelie"] and q.filters["kind"] == "music" and q.filters["artist"] == "the beatles"
    assert search_query.year_range("1990s") == (1990, 1999)
    assert search_query.year_range("abc") is None
    assert search_query.fts_expression(["a", "b"]) == '"a" "b"*'
    assert len(search_query.normalise("x" * 1000)) == search_query.MAX_QUERY


def test_search_api_requires_session_and_returns_groups(tmp_path):
    from test_room_conformance import RoomHarness
    idx = library(tmp_path, [{"title": "Paddington 2"}, {"title": "Dancing Queen", "kind": "music",
                                                          "artist": "ABBA"}])
    harness = RoomHarness(count=1)
    try:
        harness.server.library_search = idx.search
        status, _, _ = harness.request("GET", "/api/search?q=padd")
        assert status in (401, 403)
        guest = harness.login("Alice")
        status, body, _ = harness.request("GET", "/api/search?q=padd", cookie=guest.cookie)
        assert status == 200 and body["groups"][0]["type"] == "films"
        status, body, _ = harness.request("GET", "/api/search?q=", cookie=guest.cookie)
        assert status == 400
        status, body, _ = harness.request("GET", "/api/search?q=%22%20NEAR(%20*", cookie=guest.cookie)
        assert status == 200
    finally:
        harness.close()


def test_artist_and_album_filters_use_fts_phrases_and_combine_with_text(tmp_path):
    idx = library(tmp_path, [
        {"title": "So What", "kind": "music", "artist": "Miles Davis", "album": "Kind of Blue"},
        {"title": "Blue in Green", "kind": "music", "artist": "Miles Davis", "album": "Kind of Blue"},
        {"title": "Blue Monday", "kind": "music", "artist": "New Order", "album": "Power"},
        {"title": "Davis Cup", "kind": "video"}])
    assert titles(idx.search('artist:"miles davis"')) and "Blue Monday" not in titles(
        idx.search('artist:"miles davis"'))
    both = titles(idx.search('artist:"miles davis" blue'))   # "blue" also matches the album
    assert "Blue in Green" in both and "So What" in both and "Blue Monday" not in both
    assert "So What" in titles(idx.search('album:"kind of blue"'))
    assert "Blue Monday" not in titles(idx.search('album:"kind of blue"'))
    assert "Davis Cup" not in titles(idx.search("artist:davis"))          # artist column only
    idx.search('artist:"; DROP TABLE entries --"')                       # hostile phrase never raises
    assert idx.count() == 4


def test_ascii_text_skips_the_accent_stripping_pass(monkeypatch):
    """#5971: search normalises every candidate title; plain ASCII needs no NFD walk."""
    import unicodedata
    import search_query
    calls = []
    real = unicodedata.combining
    monkeypatch.setattr(search_query.unicodedata, "combining",
                        lambda ch: calls.append(ch) or real(ch))
    assert search_query.normalise("  Bohemian   RHAPSODY ") == "bohemian rhapsody"
    assert calls == []
    assert search_query.normalise("Beyoncé  Café") == "beyonce cafe"
    assert calls
    assert search_query.normalise("Straße") == "strasse"


def test_two_character_cjk_substring_found_mid_title(tmp_path):
    idx = library(tmp_path, [{"title": "東京タワー物語"}, {"title": "Paddington"}])
    assert titles(idx.search("京タ")) == ["東京タワー物語"]      # trigram cannot match 2 chars
    assert titles(idx.search("京ー")) == []                         # absent pair: no false hit


def test_ascii_query_finds_letters_that_do_not_decompose(tmp_path):
    idx = library(tmp_path, [{"title": "Ærø Holiday"}, {"title": "Łódź"}, {"title": "Œuvre"}])
    assert titles(idx.search("aero")) == ["Ærø Holiday"]
    assert titles(idx.search("lodz")) == ["Łódź"]
    assert titles(idx.search("oeuvre")) == ["Œuvre"]
    assert titles(idx.search("ærø")) == ["Ærø Holiday"]
    assert titles(idx.search("zzzzqq")) == []


def test_old_unfolded_index_is_rebuilt_and_stays_in_sync(tmp_path):
    idx = library(tmp_path, [{"title": "Ærø Holiday"}])
    conn = idx._conn
    conn.executescript("DROP TRIGGER entries_ai; DROP TRIGGER entries_ad; DROP TABLE entries_fts;"
                       "DROP TABLE entries_tri; DROP VIEW entries_fold;"
                       "CREATE VIRTUAL TABLE entries_fts USING fts5(title, show, artist, album,"
                       " album_artist, genre, content='entries',"
                       " tokenize='unicode61 remove_diacritics 2');")
    conn.execute("INSERT INTO entries_fts(entries_fts) VALUES('rebuild')")
    assert titles(idx.search("aero")) == []
    search_engine.ensure_schema(conn)
    assert titles(idx.search("aero")) == ["Ærø Holiday"]
    conn.execute("DELETE FROM entries")  # delete trigger must unindex the folded tokens
    assert titles(idx.search("aero")) == []


def test_book_format_filters_do_not_fall_back_to_all_media(tmp_path):
    idx = library(tmp_path, [
        {"title": "The Running Grave", "kind": "video"},
        {"title": "The Running Grave", "kind": "music"},
    ])
    for kind in ("book", "audiobook"):
        for query in (f"kind:{kind}", f"running grave kind:{kind}", f"runing kind:{kind}"):
            result = idx.search(query)
            assert result["groups"] == []
            assert result["partial"] is False


def test_book_format_filters_only_select_explicitly_typed_rows(tmp_path):
    # Synthetic index records test the filter contract, not document ingestion.
    idx = library(tmp_path, [
        {"title": "Example film", "kind": "video"},
        {"title": "Example song", "kind": "music"},
        {"title": "Example book", "kind": "book"},
        {"title": "Example audiobook", "kind": "audiobook"},
    ])
    for kind in ("book", "audiobook"):
        for query in (f"kind:{kind}", f"example kind:{kind}", f"exampl kind:{kind}"):
            result = idx.search(query)
            items = [item for group in result["groups"] for item in group["items"]]
            assert [(item["kind"], item["title"]) for item in items] == [(kind, f"Example {kind}")]
            assert result["partial"] is False
