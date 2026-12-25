"""#8932: Find completion and film fallback when providers fail, lie or are cancelled. Offline."""
from __future__ import annotations

import threading
import time
from urllib.parse import parse_qsl, urlencode, urlsplit

import pytest

import catalogue_https
import find_film_wikidata
import find_lookup
import find_suggest
import link_acquisition
import portal_external_art
import wikimedia_duration
from test_portal import PIN, PortalRig, decode

FILM_REPLY = {"search": [{"label": "Alien", "description": "1979 film by Ridley Scott"}]}


@pytest.fixture
def rig():
    rig = PortalRig()
    rig.server.title_lookup_enabled = lambda: True
    rig.server.find_lookup = lambda query: [{"kind": "film", "title": "Alien", "year": 1979}]
    yield rig
    rig.close()


def _ask(rig, body, session):
    token, secret, _ = session
    status, raw, _ = rig.request("POST", "/api/find/suggest", body, cookie=f"sc_portal_session={token}",
                                 csrf=secret, origin=f"http://{rig.host}")
    return status, decode(raw)


def _online(data):
    return [row for row in data["suggestions"] if row["source"] == "wikidata"]


@pytest.mark.parametrize("fault", [
    TimeoutError("catalogue deadline expired"), OSError("catalogue HTTP failure"),
    link_acquisition.LinkError(503, "too busy"), link_acquisition.LinkError(429, "slow down"),
    ValueError("catalogue response too large"), RecursionError()])
def test_a_provider_fault_keeps_local_rows_and_is_not_cached(rig, fault):
    replies = [fault, FILM_REPLY]

    def fetch(url):
        if "gsrsort=" in url:  # one film in the mixed reply also asks the film-only search (#8927)
            return {"batchcomplete": ""}
        reply = replies.pop(0)
        if isinstance(reply, BaseException):
            raise reply
        return reply

    rig.server.find_suggest_fetch = fetch
    session = rig.server.login("127.0.0.1", PIN, "Host")
    status, data = _ask(rig, {"q": "alie", "online": True}, session)
    assert status == 200 and [r["source"] for r in data["suggestions"]] == ["catalogue"]
    status, data = _ask(rig, {"q": "alie", "online": True}, session)
    assert [r["title"] for r in _online(data)] == ["Alien"] and not replies


@pytest.mark.parametrize("reply", [
    None, [], "busy", 7, {}, {"error": {"code": "maxlag"}}, {"search": None}, {"search": "x"},
    {"search": [None, 1, "x", {}, {"label": 3, "description": "1979 film"},
                {"label": "A", "description": None}, {"label": "A\x00B", "description": "1979 film"}]}])
def test_a_malformed_suggestion_reply_adds_nothing(rig, reply):
    rig.server.find_suggest_fetch = lambda url: reply
    status, data = _ask(rig, {"q": "alie", "online": True}, rig.server.login("127.0.0.1", PIN, "Host"))
    assert status == 200 and data["ok"] and _online(data) == []
    assert [r["title"] for r in data["suggestions"]] == ["Alien"]


@pytest.mark.parametrize("described", [
    "1975 pornographic film", "1996 porn film", "2001 Erotic film", "2010 television series episode",
    "fictional character in a 1979 film", "season of an American television series"])
def test_adult_episode_and_character_entries_are_never_suggested(described):
    assert find_suggest.wikidata_rows({"search": [{"label": "Alien", "description": described}]}) == []


def test_a_signed_out_session_sends_nothing(rig):
    sent = []
    rig.server.find_suggest_fetch = lambda url: sent.append(url)
    session = rig.server.login("127.0.0.1", PIN, "Host")
    rig.server.revoke_all()
    status, _ = _ask(rig, {"q": "alie", "online": True}, session)
    assert status in (401, 403) and sent == []


def test_revoking_the_session_cancels_its_outbound_lookup(rig, monkeypatch):
    seen = []

    def fetcher(provider, cancelled, deadline):
        def fetch(url):
            seen.append(cancelled())
            rig.server.revoke_all()
            seen.append(cancelled())
            raise TimeoutError("catalogue request cancelled")
        return fetch

    monkeypatch.setattr(portal_external_art, "_fetcher", fetcher)
    _ask(rig, {"q": "alie", "online": True}, rig.server.login("127.0.0.1", PIN, "Host"))
    assert seen == [False, True]


def test_a_saturated_room_gets_no_rows_and_no_third_request():
    lookups, release, started, sent = find_suggest.Lookups(), threading.Event(), [], []

    def hold(_cancelled):
        def fetch(url):
            started.append(url)
            release.wait(10)
            return FILM_REPLY
        return fetch

    threads = [threading.Thread(target=lookups.search,
                                args=(f"s{n}", find_suggest.wikidata_url(f"alien {n}"), hold))
               for n in range(2)]
    try:
        for thread in threads:
            thread.start()
        deadline = time.monotonic() + 5
        while len(started) < 2 and time.monotonic() < deadline:
            time.sleep(0.01)
        assert len(started) == 2
        assert lookups.search("s3", find_suggest.wikidata_url("alien 3"),
                              lambda _: sent.append) == []
        assert sent == []
    finally:
        release.set()
        for thread in threads:
            thread.join(5)


def test_the_typed_text_is_bounded_and_stripped_of_controls():
    url = find_suggest.wikidata_url("al\x00ien\n\t" + "x" * 500)
    sent = dict(parse_qsl(urlsplit(url).query))["search"]
    assert sent.startswith("al ien x") and len(sent) <= find_suggest.MAX_QUERY
    assert all(c.isprintable() for c in sent)


def _variants(url, changes):
    base, params = url.split("?")[0], dict(parse_qsl(urlsplit(url).query))
    for change in changes:
        yield base + "?" + urlencode(params | change)
    yield url + "&search=other&gsrsearch=other"
    yield url + "#fragment"
    yield url.replace("https:", "http:")
    yield url.replace("www.wikidata.org", "www.wikidata.org.evil.example")
    yield url.replace("www.wikidata.org", "user@www.wikidata.org")
    yield url.replace("www.wikidata.org", "www.wikidata.org:8443")
    yield url.replace("/w/api.php", "/w/index.php")


@pytest.mark.parametrize("url,changes", [
    (find_suggest.wikidata_url("alien"),
     [{"limit": "50"}, {"language": "de"}, {"type": "property"}, {"format": "xml"},
      {"search": "a/b"}, {"search": "x" * 201}, {"action": "edit"}, {"uselang": "en"}]),
    (find_film_wikidata.url("alien"),
     [{"gsrlimit": "500"}, {"generator": "allpages"}, {"prop": "revisions"}, {"wbetlanguage": "de"},
      {"gsrsearch": "alien haswbstatement:P31=Q5"}, {"gsrsearch": " haswbstatement:P31=Q11424"},
      {"wbetterms": "alias"}, {"srnamespace": "1"}, {"ppprop": "wikibase_item"},
      {"prop": "entityterms"}]),
])
def test_the_allowlist_refuses_every_variation_of_the_two_find_routes(url, changes):
    catalogue_https.endpoint(url)
    for variant in _variants(url, changes):
        with pytest.raises(ValueError):
            catalogue_https.endpoint(variant)


def _pages(*films):
    return {"query": {"pages": {str(i): {"index": i, "entityterms": {
        "label": [title], "description": [described]}} for i, (title, described) in enumerate(films, 1)}}}


@pytest.mark.parametrize("fault", [None, [], {}, {"query": None}, {"query": {"pages": []}},
                                   {"query": {"pages": {"1": None}}}, OSError("busy"), TimeoutError()])
def test_a_failing_film_search_finds_nothing_without_raising(fault):
    def fetch(url):
        if isinstance(fault, BaseException):
            raise fault
        return fault

    def guarded(url):  # external_identify hands find_films a fetch that answers None on fault
        try:
            return fetch(url)
        except OSError:
            return None

    assert find_film_wikidata.find_films("jurassic park", guarded, lambda: False) == []


def test_cancelling_after_the_first_round_starts_no_fallback_round():
    sent = []
    assert find_film_wikidata.find_films(
        "jurasic park", lambda url: sent.append(url) or {}, lambda: bool(sent)) == []
    films = [dict(parse_qsl(urlsplit(url).query))["gsrsearch"] for url in sent if "Q11424" in url]
    # Only the words as typed: no near spelling and no shortened title.
    assert sent and len(films) <= 2 and all(text.startswith("jurasic park ") for text in films)


def test_adult_titles_are_filtered_from_near_spellings_too():
    def fetch(url):
        if "%7E" not in url:
            return {}
        return _pages(("Jurassic Park", "1993 pornographic film"), ("Jurassic Park", "1993 erotic film"))

    assert find_film_wikidata.find_films("jurasic park", fetch, lambda: False) == []


def test_a_garbled_wikidata_reply_only_marks_films_unavailable():
    # #9062: only the both-down case pins #9039; its Ring1 guard is in test_ring1_core_functionality.py.
    def search(apple_up):
        def fetch(url):
            catalogue_https.endpoint(url)
            if url.startswith("https://www.wikidata.org/"):
                return {"query": {"pages": {"1": {"entityterms": ["not", "an", "object"]}}}}
            if url.startswith("https://api.tvmaze.com/"):
                return [{"show": {"id": 1, "name": "Jaws", "premiered": "2001-01-01"}}]
            if not apple_up:
                raise OSError("down")
            return {"results": []}

        return find_lookup.live_candidates("jaws", fetch, lambda: False, time.monotonic() + 8)

    # One film catalogue answering is "partial"; with neither, films are unavailable.
    for apple_up, film in ((True, "partial"), (False, "unavailable")):
        found = search(apple_up)
        assert found.coverage["film"] == film and found.coverage["show"] == "searched"
        assert [row["title"] for row in found if row["kind"] == "series"] == ["Jaws"]


@pytest.mark.parametrize("stage", ["classify", "enrich"])
def test_a_failure_in_the_early_publication_thread_never_breaks_the_search(stage):
    published = []

    def classify(once, coverage):
        if stage == "classify":
            raise ValueError("boom")
        return [{"title": "Alien"}]

    def enrich(works):
        raise RuntimeError("boom")

    once, finish = find_lookup.publish_early(lambda name: [name], classify, published.append, enrich)
    finish()
    assert once("alien") == ["alien"]
    assert [p["works"] for p in published] == ([] if stage == "classify" else [[{"title": "Alien"}]])


def test_nothing_is_published_after_the_final_reply_was_allowed_to_go(monkeypatch):
    monkeypatch.setattr(find_lookup, "LIVE_SECONDS", -0.8)  # finish() waits 0.2 s
    published, release, done = [], threading.Event(), threading.Event()

    def enrich(works):
        release.wait(10)
        done.set()
        return [{**works[0], "description": "late"}]

    _, finish = find_lookup.publish_early(
        lambda name: [], lambda once, coverage: [{"title": "Alien"}], published.append, enrich)
    finish()
    early = [t for t in threading.enumerate() if t.name == "find-early-works"]
    release.set()
    assert done.wait(5) and early
    for thread in early:
        thread.join(5)  # a late publication would have happened by now
        assert not thread.is_alive()
    assert [p["works"] for p in published] == [[{"title": "Alien"}]]


def _claim(value):
    return {"rank": "normal", "mainsnak": {"snaktype": "value", "datavalue": {"value": value}}}


def _wikidata(title, *, search=None, listed=None):
    """One 1996 film called ``title``; ``search``/``listed`` override those two replies."""
    entity = {"labels": {"en": {"value": title}}, "claims": {
        "P31": [_claim({"id": "Q11424"})], "P345": [_claim("tt0117060")],
        "P577": [_claim({"time": "+1996-05-22T00:00:00Z", "precision": 11})],
        "P2047": [_claim({"amount": "+110", "unit": "http://www.wikidata.org/entity/Q7727"})]}}
    sent = []

    def fetch(url):
        catalogue_https.endpoint(url)  # the production transport refuses anything else
        sent.append(url)
        if "wbsearchentities" in url:
            return {"search": [{"id": "Q1", "label": title}]} if search is None else search
        if "wbgetentities" in url:
            return {"entities": {"Q1": entity}}
        return listed

    return fetch, sent


@pytest.mark.parametrize("title", ["Mission: Impossible", "Face/Off", "Live @ Pompeii", "Alien: Covenant"])
def test_a_punctuated_title_still_gets_its_runtime_and_imdb_id(title):
    fetch, _ = _wikidata(title)
    assert wikimedia_duration.film_duration(title, 1996, fetch, lambda: False) == 6600
    assert wikimedia_duration.film_imdb_id(title, 1996, fetch, lambda: False) == "tt0117060"


def _listing(*ids, described="1996 film"):
    return {"query": {"pages": {qid: {"title": qid, "entityterms": {
        "label": ["Heat"], "description": [described]}} for qid in ids}}}


@pytest.mark.parametrize("listed", [
    None, {}, {"query": {"pages": {"1": None, "2": {"title": "Q1"}}}},
    _listing(*[f"Q{n}" for n in range(1, 8)]), _listing("Q1", described="1995 film"),
    _listing("not-an-id")])
def test_a_common_title_with_no_usable_film_listing_stays_unknown(listed):
    fetch, sent = _wikidata("Heat", search={"search": [], "search-continue": 20}, listed=listed)
    assert wikimedia_duration.film_duration("Heat", 1996, fetch, lambda: False) is None
    assert not any("wbgetentities" in url for url in sent)


def test_a_common_title_is_resolved_from_the_film_listing():
    fetch, _ = _wikidata("Heat", search={"search": [], "search-continue": 20}, listed=_listing("Q1"))
    assert wikimedia_duration.film_duration("Heat", 1996, fetch, lambda: False) == 6600
    assert wikimedia_duration.film_duration("Heat", None, fetch, lambda: False) is None


def test_cancelling_during_the_film_listing_reads_no_entities():
    fetch, sent = _wikidata("Heat", search={"search": [], "search-continue": 20}, listed=_listing("Q1"))
    assert wikimedia_duration.film_duration("Heat", 1996, fetch, lambda: len(sent) > 1) is None
    assert not any("wbgetentities" in url for url in sent)
