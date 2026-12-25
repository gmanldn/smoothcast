"""Table-driven Find query classifier (#8070). Offline: lookups are fakes."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import link_acquisition as la
from find_classify import classify


def fake(*entries):
    return lambda name: [dict(kind=k, title=t) for k, t in entries]


@pytest.mark.parametrize("query,lookup,override,kind", [
    ("Black Books", fake(("series", "Black Books")), None, "show"),
    ("Black Books S01E02", None, None, "show"),
    ("black books season 2", None, None, "show"),
    ("Black Books complete series", None, None, "show"),
    ("Blade Runner 2049 (2017)", None, None, "film"),
    ("Heat", fake(("film", "Heat")), None, "film"),
    ("Abbey Road album", None, None, "music"),
    ("Dune epub", None, None, "book"),
    ("Dune", fake(("film", "Dune"), ("series", "Dune")), None, "unknown"),
    ("Dune", fake(("film", "Dune Part Two")), None, "unknown"),
    ("Dune", None, None, "unknown"),
    ("Dune", lambda n: (_ for _ in ()).throw(OSError("down")), None, "unknown"),
    ("", None, None, "unknown"),
    (None, None, None, "unknown"),
    ("Black Books", fake(("series", "Black Books")), "book", "book"),
    ("Black Books S01E02", None, "film", "film"),
    ("Black Books", None, "bogus", "unknown"),
])
def test_classify_kind(query, lookup, override, kind):
    assert classify(query, lookup, override)["kind"] == kind


def test_result_shape_and_override_confidence():
    r = classify("Black Books", fake(("series", "Black Books")))
    assert set(r) == {"kind", "confidence", "reason"} and 0 < r["confidence"] <= 1
    assert classify("x", None, "music") == {"kind": "music", "confidence": 1.0, "reason": "user override"}


def test_payload_is_additive():
    rows = [{"id": "a" * 40, "title": "Plain", "kind": "show"}]
    assert la.magnet_search_response(rows) == {"results": rows}
    p = la.magnet_search_response(rows, "Black Books", None, fake(("series", "Black Books")))
    assert p["classification"]["kind"] == "show" and p["results"] == rows
    assert la.magnet_search_response(rows, "Black Books", "film")["classification"]["kind"] == "film"


def test_identified_work_is_independent_of_magnet_hits_and_one_lookup():
    calls = []

    def lookup(name):
        calls.append(name)
        return [{"kind": "film", "title": "Example Film", "year": 2020, "runtime": 5400}]

    payload = la.magnet_search_response([], "Example Film", lookup=lookup)
    assert calls == ["Example Film"]
    assert payload["results"] == []
    assert payload["work"] == {"title": "Example Film", "kind": "film",
                               "year": 2020, "runtime": 5400}
    row = {"id": "a" * 40, "title": "Example Film trailer", "kind": "film"}
    payload = la.magnet_search_response([row], "Example Film", lookup=lookup)
    assert payload["title_matches"][row["id"]] == 0
    assert payload["work"]["title"] == "Example Film"


def test_identified_work_does_not_invent_an_edition_or_resolve_kind_ambiguity():
    def editions(name):
        return [{"kind": "film", "title": name, "year": year, "runtime": 5400}
                for year in (1950, 2020)]

    payload = la.magnet_search_response([], "Example Film", lookup=editions)
    assert payload["work"] == {"title": "Example Film", "kind": "film"}
    assert "work" not in la.magnet_search_response([], "Example Film",
        lookup=fake(("film", "Example Film"), ("series", "Example Film")))
    assert "work" not in la.magnet_search_response([], "Example Film",
        lookup=fake(("film", "Example Film trailer")))


@pytest.mark.parametrize("status", [429, 502, 503, 504])
def test_catalogue_outage_returns_independent_work_not_false_no_match(status, monkeypatch):
    monkeypatch.setattr(la.magnet_catalogue, "cached_results", lambda *_: [])
    def search():
        raise la.LinkError(status, "fixture failure")

    result = la.magnet_discovery_response(search, "Example Film", None,
        fake(("film", "Example Film")), lambda: False)
    assert result["results"] == []
    assert result["work"]["title"] == "Example Film"
    assert result["discovery_error"]


@pytest.mark.parametrize("status", [400, 403, 429, 503])
def test_catalogue_outage_does_not_mask_admission_or_unknown_identity(status, monkeypatch):
    monkeypatch.setattr(la.magnet_catalogue, "cached_results", lambda *_: [])
    def search():
        raise la.LinkError(status, "fixture failure")

    lookup = fake(("film", "Other Film")) if status in (429, 503) else fake(("film", "Example Film"))
    with pytest.raises(la.LinkError) as exc:
        la.magnet_discovery_response(search, "Example Film", None, lookup, lambda: False)
    assert exc.value.status == status


@pytest.mark.parametrize("status", [429, 503])
def test_revocation_during_metadata_lookup_prevents_partial_response(status):
    revoked = False

    def lookup(name):
        nonlocal revoked
        revoked = True
        return [{"kind": "film", "title": name}]

    def search():
        raise la.LinkError(status, "fixture failure")

    with pytest.raises(la.LinkError) as exc:
        la.magnet_discovery_response(search, "Example Film", None, lookup, lambda: revoked)
    assert exc.value.status == 403


def test_broad_find_preserves_independent_title_categories_and_editions():
    calls = []
    candidates = [
        {"kind": "film", "title": "Example", "year": 2012},
        {"kind": "film", "title": "Example: Finale", "year": 2019},
        {"kind": "series", "title": "Example", "year": 1961},
        {"kind": "music", "title": "Example Theme", "artist": "Artist A"},
        {"kind": "music", "title": "Example Theme", "artist": "Artist B"},
        {"kind": "book", "title": "The Example Companion"},
        {"kind": "film", "title": "Different", "year": 2020},
        {"kind": "film", "title": "Example", "year": 2012},
        {"kind": [], "title": "Example"},
    ]

    def lookup(name):
        calls.append(name)
        return candidates

    payload = la.magnet_search_response([], "Example", lookup=lookup)
    assert calls == ["Example"]
    assert payload["classification"]["kind"] == "unknown"
    assert "work" not in payload
    assert [(w["kind"], w["title"]) for w in payload["works"]] == [
        ("film", "Example"), ("film", "Example: Finale"), ("show", "Example"),
        ("music", "Example Theme"), ("music", "Example Theme"),
        ("book", "The Example Companion")]
    assert [w["artist"] for w in payload["works"] if w["kind"] == "music"] == ["Artist A", "Artist B"]
    assert all(set(w) <= {"kind", "title", "year", "artist", "match_rank"} for w in payload["works"])
    assert payload["results"] == []


def test_broad_works_survive_acquisition_outage_and_kind_override():
    def search():
        raise la.LinkError(503, "fixture outage")

    lookup = fake(("film", "Example: Finale"), ("series", "Example"), ("music", "Example Theme"))
    payload = la.magnet_discovery_response(search, "Example", "film", lookup, lambda: False)
    assert payload["classification"]["kind"] == "film"
    assert {w["kind"] for w in payload["works"]} == {"film", "show", "music"}
    assert payload["results"] == [] and payload["discovery_error"]


def test_work_projection_rejects_unrelated_and_bounds_each_category():
    from find_classify import matching_works, MAX_WORKS_PER_KIND

    candidates = [{"kind": "film", "title": f"Example {n}"} for n in range(50)]
    candidates += [{"kind": "music", "title": "Example", "artist": "Artist"},
                   {"kind": "series", "title": "Notexample"},
                   {"kind": "series", "title": "Example\nInjected"},
                   {"kind": "film", "title": "Unrelated", "year": 2020}]
    rows = matching_works("Example", candidates)
    assert len([w for w in rows if w["kind"] == "film"]) == MAX_WORKS_PER_KIND
    assert [w["kind"] for w in rows[-1:]] == ["music"]
    assert not any(w["kind"] == "show" for w in rows)


def test_recognised_work_browser_helpers_keep_categories_independent():
    """Exercise the production UI helper without provider or download traffic."""
    import shutil
    import subprocess

    from portal_page_js import JS

    if not shutil.which("node"):
        pytest.skip("node is not installed")
    start = JS.index("  function showWorks(works,coverage=null){")
    end = JS.index("  function catalogueId(result){", start)
    harness = r"""
const assert=require("node:assert/strict");
class Element {
  constructor(tag){
    this.tag=tag;this.children=[];this.dataset={};this.open=false;
    this.hidden=false;this.textContent="";
  }
  setAttribute(){}
  append(...items){this.children.push(...items)}
  replaceChildren(...items){this.children=items}
  querySelectorAll(selector){
    const key=selector.includes("data-work-id")?"workId":"kind",found=[];
    const hit=selector==="img"?e=>e.tag==="img":e=>e.tag==="details"&&e.dataset[key];
    function walk(node){for(const e of node.children||[]){if(hit(e))found.push(e);walk(e)}}
    walk(this);return found;
  }
}
const document={createElement:tag=>new Element(tag)},out={before(){}},panel={after(){}};
let workBox=null,kindFilter="";
"""
    scenario = r"""
const entries=[
  {kind:"film",title:"Example",year:2012,match_rank:2,identity_id:"apple:movie:123",catalogue_url:"https://itunes.apple.com/gb/movie/example/id123"},
  {kind:"show",title:"Example",year:1961},
  {kind:"music",title:"Example theme",artist:"Artist"},
  {kind:"book",title:"Example companion"},
  {kind:"film",title:""},{kind:"invalid",title:"Example"}
];
showWorks(entries);
// #9117: the cards carry their own heading above the four category groups.
assert.equal(workBox.children[0].textContent,"Titles found online");
const groups=()=>workBox.children.filter(x=>x.dataset.kind);
assert.equal(groups().length,4);
assert.deepEqual(groups().map(x=>x.dataset.kind),["film","show","music","book"]);
assert.equal(groups()[0].children[1].children.length,1);
const film=groups()[0].children[1].children[0].children[0];
assert.equal(film.children[0].children[0].className,"find-work-noposter");
assert.equal(film.children[0].children[2].textContent,"Example (2012)");
assert.equal(groups()[1].children[1].children[0].children[0].children[0].children[0].tag,"strong");
assert.equal(film.children[2].href,"https://itunes.apple.com/gb/movie/example/id123");
assert.equal(film.children[2].rel,"noopener noreferrer");
assert.ok(groups()[2].children[1].children[0].children[0].children[0].children[0].textContent.includes("Artist"));
film.open=true;
groups()[0].open=false;
const sameGroup=groups()[0];
showWorks(entries);
assert.equal(groups()[0],sameGroup,"identical metadata must not rebuild the group");
assert.equal(groups()[0].children[1].children[0].children[0],film,"identical metadata preserves the actual focused card");
assert.equal(groups()[0].open,false);
assert.equal(groups()[0].children[1].children[0].children[0].open,true);
assert.equal(workCataloguePage({identity_id:"apple:movie:123",catalogue_url:"https://itunes.apple.com/gb/movie/example/id124"}),"");
assert.equal(workCataloguePage({identity_id:"apple:song:123",catalogue_url:"https://music.apple.com/gb/album/example/id4?i=123"}),"https://music.apple.com/gb/album/example/id4?i=123");
assert.equal(workCataloguePage({identity_id:"apple:song:123",catalogue_url:"https://music.apple.com/gb/album/example/id4?i=123&next=https://example.invalid"}),"");
assert.equal(workCataloguePage({identity_id:"apple:movie:123",catalogue_url:"https://itunes.apple.com.evil/gb/movie/example/id123"}),"");
kindFilter="music";applyWorkKind();
assert.deepEqual(groups().filter(x=>!x.hidden).map(x=>x.dataset.kind),["music"]);
kindFilter="";
showWorks([{kind:"show",title:"Example"}],{film:"unavailable",show:"searched",music:"partial",book:"not_searched"});
assert.equal(groups().length,4);
assert.equal(groups()[0].children[0].textContent,"Movies · recognised works (0) · live lookup unavailable");
assert.equal(groups()[0].children[1].children[0].textContent,"No recognised works returned; metadata coverage is incomplete.");
assert.equal(groups()[2].children[0].textContent,"Music · recognised works (0) · partial coverage");
assert.equal(groups()[3].children[0].textContent,"Books · recognised works (0) · live lookup not checked");
showWorks([],{film:"searched",show:"searched",music:"searched",book:"searched"});
assert.equal(groups().length,4);
assert.equal(groups()[0].children[0].textContent,"Movies · recognised works (0) · no matches");
assert.equal(groups()[0].children[1].children[0].textContent,"No matching works from the checked metadata sources.");
kindFilter="film";applyWorkKind();
assert.deepEqual(groups().filter(x=>!x.hidden).map(x=>x.dataset.kind),["film"]);
kindFilter="";showWorks([]);
showWorks([{kind:"film",title:"Example Film",year:1999}],{film:"searched",show:"searched",music:"searched",book:"partial"});
assert.equal(groups().length,4);
assert.equal(groups()[0].children[0].textContent,"Movies · recognised works (1)");
assert.equal(groups()[0].open,true);
assert.equal(groups()[1].open,false);
assert.equal(groups()[3].children[0].textContent,"Books · recognised works (0) · partial coverage");
showWorks([]);
showWorks([],{film:"unavailable",show:"searched",music:"searched",book:"searched"});
assert.equal(groups()[0].open,false);
const cast=[{kind:"film",title:"Elf",year:2003,match_rank:0,matched_person:"Will Ferrell"}];
showWorks(cast,{film:"searched",show:"searched",music:"searched",book:"searched"});
assert.equal(groups()[0].open,true,"newly populated filmography opens");
const castDetails=groups()[0].children[1].children[0].children[0];
assert.equal(castDetails.children[0].children[2].textContent,"Elf (2003) · Featuring Will Ferrell");
assert.ok(castDetails.children[1].textContent.includes("Cast match"));
assert.ok(castDetails.children[1].textContent.includes("file availability not established"));
groups()[0].open=false;
showWorks(cast);
assert.equal(groups()[0].open,false,"do not reopen a deliberately collapsed result group");
showWorks([{kind:"film",title:"Other film",match_rank:0}]);
assert.ok(groups()[0].children[1].children[0].children[0].children[1].textContent.includes("Catalogue match"));
showWorks([]);
assert.ok(workBox.hidden&&groups().length===0);
const coverage={film:"searched",show:"searched",music:"searched",book:"partial"};
showWorks(entries,coverage);
const untouchedFilm=groups()[0],changedBooks=groups()[3];
showWorks(entries,{...coverage,book:"searched"});
assert.equal(groups()[0],untouchedFilm,"a later books response must not detach the film group");
assert.ok(groups()[3]!==changedBooks);

"""
    subprocess.run(["node", "-"], input=harness + JS[start:end] + scenario,
                   check=True, text=True, timeout=10)


def test_catalogue_work_identity_keeps_same_title_and_year_distinct():
    from find_classify import matching_works

    film = {"kind": "film", "title": "Example", "year": 2012, "provider": "Apple"}
    rows = matching_works("Example", [
        {**film, "provider_id": 2}, {**film, "provider_id": 1},
        {**film, "provider_id": 1}, {"kind": "film", "title": "Example", "year": 2012},
        {"kind": "series", "title": "Example", "year": 2012, "provider": "TVmaze",
         "provider_id": 1},
        {"kind": "music", "title": "Example", "artist": "Artist", "provider": "Apple",
         "provider_id": 1},
        {"kind": "book", "title": "Example", "author": "Author", "provider": "Apple",
         "provider_id": 1},
    ])
    assert [r["identity_id"] for r in rows] == [
        "apple:movie:1", "apple:movie:2", "tvmaze:show:1", "apple:song:1", "apple:ebook:1"]


@pytest.mark.parametrize("patch", [
    {"provider_id": True}, {"provider_id": 0}, {"provider_id": "2"},
    {"provider": "unreviewed"}, {"ambiguous": True},
    {"provider_id": None, "identity_id": "apple:movie:123"},
])
def test_unverified_catalogue_identity_is_not_exposed(patch):
    from find_classify import matching_works

    row = {"kind": "film", "title": "Example", "provider": "Apple", "provider_id": 2}
    works = matching_works("Example", [{**row, **patch}])
    assert len(works) == 1
    assert "identity_id" not in works[0]


def test_episode_identity_requires_coordinates_and_does_not_use_series_imdb():
    from find_classify import matching_works

    series = {"kind": "series", "title": "Example", "provider": "TVmaze", "provider_id": 2}
    episode = {**series, "kind": "episode", "title": "Example S01E01",
               "season": 1, "episode": 1, "imdb_id": "tt1234567"}
    rows = matching_works("Example", [series, episode,
        {**episode, "title": "Example S01E02", "episode": 2},
        {**episode, "title": "Example S01E03", "episode": None}])
    assert {r["identity_id"] for r in rows if "identity_id" in r} == {
        "tvmaze:show:2", "tvmaze:episode:2:s01e001", "tvmaze:episode:2:s01e002"}
    assert not next(r for r in rows if r["title"] == "Example S01E03").get("identity_id")
    assert next(r for r in rows if r.get("episode") == 2)["season"] == 1


def test_live_movie_candidates_preserve_same_year_catalogue_ids():
    import external_identify

    def fetch(url):
        return {"results": [
            {"kind": "feature-movie", "trackName": "Example", "releaseDate": "2012-01-01",
             "trackId": 1},
            {"kind": "feature-movie", "trackName": "Example", "releaseDate": "2012-01-01",
             "trackId": 2},
        ]}

    rows = external_identify.find_title_candidates("Example", "film", fetch)
    assert {r["provider_id"] for r in rows} == {1, 2}
    assert all(not r.get("ambiguous") for r in rows)
    legacy = external_identify._films("Example", None, fetch, lambda: False)
    assert len(legacy) == 1 and legacy[0][1]["ambiguous"]


@pytest.mark.parametrize("identity,url,expected", [
    ("apple:movie:123", "https://itunes.apple.com/gb/movie/example/id123?uo=4&at=affiliate",
     "https://itunes.apple.com/gb/movie/example/id123"),
    ("apple:song:123", "https://music.apple.com/gb/album/example/id44?i=123&at=affiliate",
     "https://music.apple.com/gb/album/example/id44?i=123"),
    ("apple:ebook:123", "https://books.apple.com/gb/book/example/id123#details",
     "https://books.apple.com/gb/book/example/id123"),
    ("tvmaze:show:123", "https://www.tvmaze.com/shows/123/example",
     "https://www.tvmaze.com/shows/123/example"),
    ("apple:movie:123", "https://itunes.apple.com/gb/movie/example/id124", None),
    ("apple:movie:123", "https://itunes.apple.com.evil/gb/movie/example/id123", None),
    ("apple:movie:123", "https://itunes.apple.com@evil/gb/movie/example/id123", None),
    ("apple:movie:123", "http://itunes.apple.com/gb/movie/example/id123", None),
    ("apple:song:123", "https://music.apple.com/gb/album/example/id44?i=123&i=124", None),
    ("apple:song:123", "https://music.apple.com/gb/album/example/id44?i=124", None),
    ("apple:movie:123", "https://itunes.apple.com/gb/movie/../id123", None),
    ("apple:movie:9007199254740992", "https://itunes.apple.com/gb/movie/id9007199254740992", None),
    ("tvmaze:episode:123:s01e001", "https://www.tvmaze.com/shows/123/example", None),
])
def test_catalogue_page_requires_matching_reviewed_identity(identity, url, expected):
    from external_identify import catalogue_page

    assert catalogue_page(identity, url) == expected


def test_catalogue_link_survives_live_film_projection_without_changing_legacy():
    from external_identify import find_title_candidates, _films
    from find_classify import matching_works

    def fetch(url):
        return {"results": [
            {"kind": "feature-movie", "trackName": "Example", "releaseDate": "2012-01-01",
             "trackId": 123, "trackViewUrl": "https://itunes.apple.com/gb/movie/example/id123?uo=4"},
            {"kind": "feature-movie", "trackName": "Example", "releaseDate": "2012-01-01",
             "trackId": 456, "trackViewUrl": "https://itunes.apple.com/gb/movie/example/id123"},
        ]}

    candidates = find_title_candidates("Example", "film", fetch)
    works = matching_works("Example", candidates)
    assert works[0]["catalogue_url"] == "https://itunes.apple.com/gb/movie/example/id123"
    assert "catalogue_url" not in works[1]
    assert "catalogue_url" not in _films("Example", None, fetch, lambda: False)[0][1]


def test_duplicate_identity_only_adds_matching_catalogue_link():
    from find_classify import matching_works

    film = {"kind": "film", "title": "Example", "provider": "Apple", "provider_id": 123}
    works = matching_works("Example", [film,
        {**film, "catalogue_url": "https://itunes.apple.com/gb/movie/example/id124"},
        {**film, "catalogue_url": "https://itunes.apple.com/gb/movie/example/id123"}])
    assert len(works) == 1
    assert works[0]["catalogue_url"].endswith("/id123")


def test_reviewed_publisher_match_settles_kind_only_without_other_signal():
    import link_acquisition as la
    title, _, digest = la._WEBTORRENT_FILMS[2]
    rows = [{"id": digest, "title": title, "kind": "film"}]

    def classified(query, kind=None, lookup=None, results=rows):
        return la.magnet_search_response(results, query, kind, lookup or (lambda name: []))

    payload = classified(title.upper())
    assert payload["classification"] == {
        "kind": "film", "confidence": 0.85, "reason": "exact title match in reviewed catalogue"}
    assert "work" not in payload and "works" not in payload
    # Unreviewed uploads and partial titles are not identity evidence.
    assert classified(title, results=[{**rows[0], "id": "a" * 40}])["classification"]["kind"] == "unknown"
    assert classified(title + " trailer")["classification"]["kind"] == "unknown"
    # Overrides, ambiguity and metadata identity keep priority.
    assert classified(title, "music")["classification"]["kind"] == "music"
    ambiguous = classified(title, lookup=lambda name: [
        {"kind": "series", "title": title}, {"kind": "music", "title": title}])
    assert ambiguous["classification"]["kind"] == "unknown"
    series = classified(title, lookup=lambda name: [{"kind": "series", "title": title}])
    assert series["classification"]["kind"] == "show"

@pytest.mark.parametrize("patch,expected", [
    ({}, "Will Ferrell"),
    ({"matched_person": "  Will Ferrell  "}, "Will Ferrell"),
    ({"matched_person": "x" * 161}, None),
    ({"matched_person": "Will\nFerrell"}, None),
    ({"matched_person": True}, None),
    ({"matched_person": ""}, None),
    ({"provider": "Apple"}, None),
    ({"provider": "unknown"}, None),
    ({"query_match": False, "title": "Will Ferel"}, None),
    ({"kind": "series"}, None),
])
def test_cast_attribution_requires_reviewed_film_match(patch, expected):
    from find_classify import matching_works

    row = {"kind": "film", "title": "Elf", "year": 2003, "provider": "Wikidata",
           "query_match": True, "matched_person": "Will Ferrell"}
    works = matching_works("Will Ferel", [{**row, **patch}])
    assert len(works) == 1
    assert works[0].get("matched_person") == expected
    assert "identity_id" not in works[0]
    assert "catalogue_url" not in works[0]
    assert "magnet" not in works[0]


def test_find_keeps_compound_title_variants_in_film_and_tv_catalogues(monkeypatch):
    from types import SimpleNamespace
    import external_identify
    from find_classify import matching_works

    monkeypatch.setattr(external_identify.find_film_wikidata, "CastLookup",
                        lambda *args: SimpleNamespace(ready=lambda: False, close=lambda: None))
    films = ["Kingsman: The Secret Service", "Kingsman: The Golden Circle",
             "The King's Man", "Man of Kings", "Kingsmanlike"]
    shows = ["Kingsman Stories", "The King's Man Chronicles", "Kings of the Mountain"]

    def fetch(url):
        if "itunes.apple.com" in url:
            return {"results": [
                {"kind": "feature-movie", "trackName": title, "trackId": i,
                 "releaseDate": "2021-01-01"} for i, title in enumerate(films, 1)
            ]}
        if "api.tvmaze.com" in url:
            return [{"show": {"id": i, "name": title}} for i, title in enumerate(shows, 1)]
        raise AssertionError(url)

    movies = external_identify.find_title_candidates("kings man", "film", fetch)
    television = external_identify.find_title_candidates("kings man", "show", fetch)
    assert {row["title"] for row in movies} == set(films[:3])
    assert {row["title"] for row in television} == set(shows[:2])
    works = matching_works("kings man", movies + television)
    assert {row["title"] for row in works} == set(films[:3] + shows[:2])
    assert all(row["match_rank"] == 1 and "magnet" not in row for row in works)
