"""#10604: a book, its audiobook and its TV series are linked only on catalogue evidence."""
from __future__ import annotations

from pathlib import Path
import sys
import time
from urllib.parse import parse_qs, urlencode, urlsplit

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import catalogue_https
import external_identify
import find_classify
import find_editions
import find_lookup
import link_acquisition as la


def book(title="Case Notes", author="Kate Example", ident=1, year=2004, about="A novel.", **more):
    return {"kind": "book", "provider": "Apple", "provider_id": ident, "title": title, "author": author,
            "year": year, "about": about, "query_match": True, **more}


def spoken(title="Case Notes", author="Kate Example", ident=50, year=2010):
    return {"kind": "audiobook", "provider": "Apple", "provider_id": ident, "title": title, "author": author,
            "year": year, "query_match": True,
            "catalogue_url": f"https://books.apple.com/gb/audiobook/case-notes/id{ident}"}


def series(title="Case Notes", ident=7, summary="Case Notes is based on the novels by Kate Example.", year=2011):
    return {"kind": "series", "provider": "TVmaze", "provider_id": ident, "title": title, "year": year,
            "description": summary}


@pytest.mark.parametrize("edition, attached", [
    (spoken(), True), (spoken("Case Notes (Unabridged)"), True), (spoken("Case Notes [Abridged Edition]"), True),
    (spoken("Case Notes: Brodie Series, Book 1 (Unabridged)"), True), (spoken("Case Notes: Special Edition"), True),
    (spoken("Case Notes: Brodie Series, Book 1", author="Somebody Else"), False),
    (spoken(author="Somebody Else"), False), (spoken("Case Notes: Summary"), False),
    (spoken("Case Notes (Dramatised)"), False),
])
def test_an_audiobook_joins_its_book_only_with_the_same_title_and_author(edition, attached):
    rows = find_editions.with_audiobooks([book()], [edition])
    [first, *rest] = find_classify.matching_works("Case Notes", rows)
    if attached:
        assert rest == [] and first["audiobook"] == {
            "identity_id": "apple:audiobook:50", "title": edition["title"], "year": 2010,
            "catalogue_url": "https://books.apple.com/gb/audiobook/case-notes/id50"}
    else:
        alone = next(work for work in (first, *rest) if work.get("format") == "audiobook")
        assert len(rest) == 1 and alone["identity_id"] == "apple:audiobook:50" and "audiobook" not in alone
        assert not any("audiobook" in work for work in (first, *rest))


def test_a_repeated_store_entry_keeps_one_audiobook_and_the_shelf_stays_bounded():
    copies = [book(ident=1), book(ident=2), book(ident=3, year=2017)]
    rows = find_editions.with_audiobooks(copies, [spoken(ident=50), spoken(ident=51)])
    assert [row.get("audiobook", {}).get("provider_id") for row in rows] == [50, 50, None]
    assert all("audiobook" not in row for row in copies), "a shared lookup answer must not be changed"
    many = [book(f"Case Notes {n}", ident=n + 1) for n in range(20)]
    lone = [spoken(f"Case Notes aloud {n}", ident=n + 50) for n in range(20)]
    shelf = find_editions.with_audiobooks(many, [*lone, spoken("Case Notes 19", ident=90)])
    assert [row["kind"] for row in shelf] == ["book"] * 15 + ["audiobook"] * 5
    assert shelf[0]["title"] == "Case Notes 19", "the book with an audiobook must survive the cut"


@pytest.mark.parametrize("novel, show, linked", [
    (book(), series(), True),
    (book(), series(summary="Drama from the Kate Example novel."), True),          # the same title is named already
    (book(), series(summary="A detective works in Edinburgh."), False),            # no author: a namesake
    (book(author="Ann Lee"), series(summary="Case Notes, in which Joann Leeds sleeps."), False),   # not whole words
    (book(title="Other Work"), series(), False),                                   # the same author, another book
    (book(title="Other Work", about="From the author of Case Notes."), series(), False),
    (book(query_match=False), series(), False),
])
def test_a_book_and_a_series_are_linked_only_when_the_series_names_the_author(novel, show, linked):
    find_editions.link_series([novel], [show])
    assert novel.get("adapted_as") == (["tvmaze:show:7"] if linked else None)


def test_a_series_named_in_the_description_is_linked_by_its_alias():
    novel = book(title="The First Case", about="Brodie is back. Brodie finds a body.")
    brodie = series("Brodie", summary="Brodie is based on the novels by Kate Example.")
    other = series("Brodie", 8, "Brodie is a cartoon dog.")
    find_editions.link_series([novel], [brodie, other], "Brodie")
    works = find_classify.matching_works("The First Case", [novel])
    assert works[0]["adapted_as"] == ["tvmaze:show:7"]


@pytest.mark.parametrize("query, hit", [
    ("kate example brodie", True), ("brodie kate example", True), ("example brodie", False),
    ("kate example", False), ("kate example hamish", False), ("kate example is", False),
])
def test_an_author_plus_a_series_finds_that_authors_books_about_it(query, hit):
    assert find_editions.by_author(query, "The First Case", "Kate Example", "Brodie is back.") is hit


def test_a_word_the_person_typed_leads_the_series_hints():
    about = "Harry Brodie. Harry again. Harry once more. Brodie returns."
    assert find_editions.subject_terms(about, maximum=1) == ["Harry"]
    assert find_editions.subject_terms(about, maximum=1, asked="kate example brodie") == ["Brodie"]


def test_a_typed_series_name_is_asked_for_before_the_best_matches_own():
    books = [book(about="Hamish walks. Hamish runs."), book(about="Brodie walks. Brodie runs.")]
    assert find_editions.series_hint("kate example brodie", books) == ["Brodie"]
    assert find_editions.series_hint("case notes", books) == ["Hamish"]
    assert find_editions.series_hint("case notes", [spoken(), book(query_match=False, about="Ann. Anna Anna")]) == []


def _store(answers):
    """A catalogue that answers by family; every address passes the production route check."""
    def fetch(url):
        host, _ = catalogue_https.endpoint(url)
        family = "tv" if host == "api.tvmaze.com" else parse_qs(urlsplit(url).query).get("media", ["film"])[0]
        answer = answers.get(family, [])
        if isinstance(answer, Exception):
            raise answer
        return answer if family == "tv" else {"results": answer, "search": []}
    return fetch


EBOOK = {"kind": "ebook", "trackName": "Case Notes", "artistName": "Kate Example", "trackId": 1,
         "releaseDate": "2004-01-01", "description": "A novel."}
AUDIO = {"wrapperType": "audiobook", "collectionName": "Case Notes (Unabridged)", "artistName": "Kate Example",
         "collectionId": 50, "releaseDate": "2010-01-01",
         "collectionViewUrl": "https://books.apple.com/gb/audiobook/case-notes/id50?uo=4"}


def _look(name, answers):
    return find_lookup.live_candidates(name, _store(answers), lambda: False, time.monotonic() + 8)


@pytest.mark.parametrize("audio, coverage, known", [
    ([AUDIO], "searched", True), ([{**AUDIO, "wrapperType": "track"}], "searched", False),
    ([{**AUDIO, "collectionId": True}], "searched", False), (OSError("down"), "partial", False),
], ids=["found", "not-an-audiobook", "no-identity", "provider-down"])
def test_the_live_lookup_asks_for_audiobooks_and_their_failure_keeps_the_books(audio, coverage, known):
    rows = _look("case notes", {"ebook": [EBOOK], "audiobook": audio})
    [work] = find_classify.matching_works("case notes", rows)
    assert work["identity_id"] == "apple:ebook:1" and rows.coverage["book"] == coverage
    assert ("audiobook" in work) is known
    if known:
        assert work["audiobook"]["catalogue_url"] == "https://books.apple.com/gb/audiobook/case-notes/id50"


def test_an_audiobook_without_an_ebook_is_still_listed_with_its_own_identity():
    rows = _look("case notes", {"audiobook": [AUDIO]})
    [work] = find_classify.matching_works("case notes", rows)
    assert (work["kind"], work["format"], work["identity_id"]) == ("book", "audiobook", "apple:audiobook:50")
    other = {**EBOOK, "artistName": "Somebody Else", "releaseDate": "2001-01-01T00:00:00Z"}
    works = find_classify.matching_works("case notes", _look("case notes", {"ebook": [other], "audiobook": [AUDIO]}))
    assert [(w["author"], w.get("format")) for w in works] == [("Somebody Else", None), ("Kate Example", "audiobook")]


def test_a_misspelled_book_and_series_are_found_only_when_nothing_matches_as_typed():
    show = {"show": {"id": 7, "name": "Case Notes", "premiered": "2011-01-01", "summary": "By Kate Example."}}
    answers = {"ebook": [EBOOK, {**EBOOK, "trackId": 2, "trackName": "Cake Recipes"}], "tv": [show]}
    works = find_classify.matching_works("case nites", _look("case nites", answers))
    assert [(w["kind"], w["title"], w["match_rank"]) for w in works] == [
        ("show", "Case Notes", 0), ("book", "Case Notes", 0)]
    exact = {"ebook": [EBOOK, {**EBOOK, "trackId": 2, "trackName": "Case Nites"}]}
    assert [w["title"] for w in find_classify.matching_works("case nites", _look("case nites", exact))] == ["Case Nites"]


@pytest.mark.parametrize("url, kept", [
    ("https://books.apple.com/gb/audiobook/x/id50?uo=4", "https://books.apple.com/gb/audiobook/x/id50"),
    ("https://books.apple.com/gb/audiobook/x/id51", None), ("https://books.apple.com/gb/book/x/id50", None),
    ("https://books.apple.com.evil.example/gb/audiobook/x/id50", None),
])
def test_an_audiobook_page_is_checked_against_its_identity(url, kept):
    assert external_identify.catalogue_page("apple:audiobook:50", url) == kept


def test_the_audiobook_address_is_as_narrow_as_the_others():
    params = {"term": "Example", "media": "audiobook", "entity": "audiobook", "limit": 50, "country": "GB"}
    base = "https://itunes.apple.com/search?"
    assert catalogue_https.endpoint(base + urlencode(params))[0] == "itunes.apple.com"
    for patch in ({"entity": "ebook"}, {"media": "ebook"}, {"limit": 51}, {"term": "https://private"}):
        with pytest.raises(ValueError):
            catalogue_https.endpoint(base + urlencode({**params, **patch}))


@pytest.mark.parametrize("query, row, assumed", [
    ("case notes", {"addon": True, "kind": "show"}, True),
    ("case notes S02E03", {"addon": True, "kind": "show"}, False),
    ("case notes", {"addon": True, "kind": "film"}, False),
    ("case notes", {"addon": False, "kind": "show"}, False),     # an indexer searched the words, not an episode
])
def test_the_reply_says_when_addons_were_asked_for_the_first_episode_only(query, row, assumed):
    row = {"id": "a" * 40, "title": "Case.Notes.S01E01.720p", **row}
    assert la.magnet_search_response([row], query).get("episode_assumed", False) is assumed


def test_a_show_whose_first_episode_has_no_torrents_says_so_too(monkeypatch):
    guide = {"title": "Case Notes", "seasons": [{"season": 1, "episodes": [[1, "One"]]}], "season": 1, "episode": 1}
    monkeypatch.setattr(la.stremio_addons, "guide_for", lambda text: guide)
    found = la.stremio_addons.AddonRows()
    found.coverage = {"addons": "no_torrents"}
    assert la.magnet_search_response(found, "case notes")["episode_assumed"] is True
    assert "episode_assumed" not in la.magnet_search_response(found, "case notes S01E01")
    for state in ("no_torrent_lookup", "off", "incomplete"):   # the list is known, but nothing was asked for
        found.coverage = {"addons": state}
        assert "episode_assumed" not in la.magnet_search_response(found, "case notes")
