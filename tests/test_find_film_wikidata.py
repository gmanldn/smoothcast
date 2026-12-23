"""#8802: films stay findable when Apple's movie search answers with nothing."""
import io
import json
import shutil
import subprocess
import time
from urllib.parse import parse_qsl, urlsplit

import pytest

import catalogue_https
import external_identify
import find_classify
import find_film_wikidata
import find_lookup
import link_acquisition
import portal
import portal_external_art

FILM = "Robin Hood: Prince of Thieves"
DIRECTED = "1991 film directed by Kevin Reynolds"


def _reply(*entries):
    pages = {}
    for index, (qid, label, description) in enumerate(entries, 1):
        terms = {key: [value] for key, value in (("label", label), ("description", description)) if value}
        pages[qid] = {"title": qid, "index": index, "entityterms": terms}
    return {"batchcomplete": "", "query": {"pages": pages}} if pages else {"batchcomplete": ""}


def _fetch(seen):
    """Apple lists nothing; the film's title is stored only as "mul"."""
    def fetch(url):
        catalogue_https.endpoint(url)  # every request must be an approved route
        if url.startswith("https://itunes.apple.com/"):
            return {"resultCount": 0, "results": []}
        params = dict(parse_qsl(urlsplit(url).query))
        seen.append((params["gsrsearch"].split(" haswbstatement")[0], params["wbetlanguage"]))
        if seen[-1][0] != "robin hood kevin":
            return _reply()
        return _reply(("Q486822", FILM if params["wbetlanguage"] == "mul" else None,
                       DIRECTED if params["wbetlanguage"] == "en" else None))
    return fetch


@pytest.mark.parametrize("query", ["robin hood kevin", "robin hood kevin costner"])
def test_film_is_found_by_title_plus_a_persons_name(query):
    seen = []
    rows = external_identify.find_title_candidates(query, "film", _fetch(seen))
    works = find_classify.matching_works(query, rows)
    assert [(w["title"], w["year"], w["match_rank"]) for w in works] == [(FILM, 1991, 0)]
    assert ("robin hood kevin", "mul") in seen


def test_apple_results_are_preferred_and_wikidata_is_not_asked():
    def fetch(url):
        assert url.startswith("https://itunes.apple.com/")
        return {"results": [{"kind": "feature-movie", "trackName": "Jaws",
                             "releaseDate": "1975-06-20", "trackId": 1}]}
    assert [r["provider"] for r in external_identify.find_title_candidates("jaws", "film", fetch)] == ["Apple"]


def test_filler_words_non_films_and_adult_titles_are_not_matches():
    def fetch(url):
        return _reply(("Q1", "Prince of Persia", "2010 film by Mike Newell"),
                      ("Q2", "Prince of Thieves", "1948 novel"),
                      ("Q3", "Prince of Thieves", "1996 porn film"),
                      ("Q4", "The Prince of Thieves", "1948 film by Howard Bretherton"))
    assert [r["title"] for r in find_film_wikidata.find_films(
        "prince of thieves", fetch, lambda: False)] == ["The Prince of Thieves"]


def test_untitled_match_without_query_match_flag_is_still_refused():
    assert find_classify.matching_works("robin hood kevin", [{"kind": "film", "title": FILM}]) == []


@pytest.mark.parametrize("change", [{"gsrsearch": "robin"}, {"gsrlimit": "500"},
                                    {"wbetlanguage": "fr"}, {"prop": "revisions"}])
def test_wikidata_search_route_stays_narrow(change):
    base = find_film_wikidata.url("robin hood")
    params = dict(parse_qsl(urlsplit(base).query)) | change
    from urllib.parse import urlencode
    with pytest.raises(ValueError):
        catalogue_https.endpoint(base.split("?")[0] + "?" + urlencode(params))


def test_reply_that_closes_its_socket_once_read_is_returned(monkeypatch):
    closed = []

    class Sock:
        def settimeout(self, _):
            if closed:
                raise OSError(9, "Bad file descriptor")

    class Response(io.BytesIO):
        status = 200

        def getheader(self, name, default=None):
            return default

        def read1(self, size=-1):
            block = super().read1(size)
            closed.append(True)  # http.client closes once Content-Length is consumed
            return block

        def isclosed(self):
            return bool(closed)

    class Connection:
        sock = Sock()
        connect = close = lambda self: None

        def request(self, *a, **k):
            pass

        def getresponse(self):
            return Response(json.dumps({"ok": 1}).encode())

    monkeypatch.setattr(catalogue_https, "_PinnedHTTPS", lambda *a: Connection())
    url = find_film_wikidata.url("jaws")
    assert catalogue_https.fetch_json(url, lambda: False, time.monotonic() + 5) == {"ok": 1}


def test_sandboxed_fetch_identifies_itself_to_wikidata(monkeypatch):
    calls = []
    monkeypatch.setattr(link_acquisition, "_archive_fetch",
                        lambda *a, **k: calls.append(k) or b"{}")
    provider = type("P", (), {"launcher": "l", "archive_curl": "c",
                              "_read_only_verified": lambda self, n, e: True})()
    fetch = portal_external_art._fetcher(provider, lambda: False, time.monotonic() + 9)
    fetch(find_film_wikidata.url("jaws"))
    assert calls == [{"user_agent": catalogue_https.USER_AGENT}]


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js required")
def test_search_rejoins_after_a_restart():
    html = portal._page_template()
    start = html.index("async function rejoinForSearch(session){")
    source = html[start:html.index("\n}\n", start) + 2]
    harness = r"""
const assert=require("node:assert/strict");
let csrf="old",rejoining=false,answers=[],calls=0;
const rejoinName=()=>"Gill";
async function rejoinAfterRestart(){calls++;return answers.shift()}
global.setTimeout=(resolve)=>resolve();
"""
    checks = r"""
(async()=>{
  answers=[null,true];
  assert.equal(await rejoinForSearch("old"),true,"retries while the restarted server is down");
  assert.equal(calls,2);
  answers=[false];calls=0;
  assert.equal(await rejoinForSearch("old"),false,"an expiry or PIN room still asks for login");
  assert.equal(calls,1);
  csrf="new";calls=0;
  assert.equal(await rejoinForSearch("old"),true,"the status poll already rejoined");
  assert.equal(calls,0);
})().catch(error=>{console.error(error);process.exitCode=1});
"""
    subprocess.run(["node", "-"], input=harness + source + checks, text=True, check=True, timeout=30)
    assert "if(err&&err.status===401&&job.generation===generation&&rejoinedFor!==job.q){" in html


def test_identified_film_reaches_the_search_reply_and_is_published_early():
    seen, published = [], []
    films = _fetch(seen)

    def fetch(url):
        if url.startswith(("https://itunes.apple.com/", "https://www.wikidata.org/w/api.php?action=query")):
            return films(url)
        return []

    def live(name, stopped, deadline):
        return find_lookup.live_candidates(name, fetch, stopped, deadline)

    lookup = find_lookup.with_live_fallback(None, live, lambda: False, broad=True)
    calls = []

    def counted(name):
        calls.append(name)
        return lookup(name)

    def classify(once, coverage):
        return find_classify.classify_with_works(
            "robin hood kevin", once, None, coverage=coverage)[2]

    once, finish = find_lookup.publish_early(counted, classify, published.append)
    payload = link_acquisition.magnet_discovery_response(
        lambda: [], "robin hood kevin", None, once, lambda: False)
    finish()
    assert [(w["title"], w["match_rank"]) for w in payload["works"] if w["kind"] == "film"] == [(FILM, 0)]
    assert [w["title"] for w in published[0]["works"] if w["kind"] == "film"] == [FILM]
    assert len(calls) == 1, "the final reply reuses the early observation"
