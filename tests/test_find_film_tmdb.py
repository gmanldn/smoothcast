"""#8908: TMDB film posters and synopses in Find (fake HTTP only, no network)."""
import json
import shutil
import subprocess
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest

import headless_owner
import headless_portal
import find_film_tmdb
import find_lookup
import find_watch
import portal_catalogue_art
import portal_find_watch
import task_runtime
from test_portal import PIN, PortalRig

KEY = "abcdef0123456789abcdef0123456789"
WORKS = [{"kind": "film", "title": "Alien", "year": 1979, "match_rank": 2},
         {"kind": "show", "title": "Alien", "year": 1979, "match_rank": 2}]
ROW = {"title": "Alien", "release_date": "1979-05-25", "poster_path": "/abc_1.jpg",
       "overview": "A crew wakes. See https://example.com now."}


class Get:
    def __init__(self, results=(ROW,), fail=False):
        self.urls, self.results, self.fail = [], list(results), fail

    def __call__(self, url, timeout=None, max_bytes=None):
        self.urls.append(url)
        if self.fail:
            raise OSError("down " + url)
        return json.dumps({"results": self.results}).encode()


@pytest.fixture
def runtime():
    found = task_runtime.Runtime()
    yield found
    found.shutdown(0.5)


def host(tmp_path, runtime, get, *, key=KEY, allowed=True):
    service = find_watch.WatchService(tmp_path / "k.json", http_get=get, runtime=runtime)
    if key:
        service.set_key(key)
    return SimpleNamespace(find_watch=service, title_lookup_enabled=lambda: allowed,
                           session_key_active=lambda owner: True)


def test_film_gets_synopsis_and_opaque_poster_and_repeat_is_cached(tmp_path, runtime):
    get = Get()
    server = host(tmp_path, runtime, get)
    film, show = portal_find_watch.enrich_works(server, "me", WORKS)
    assert film["description"] == "A crew wakes. See now." and film["details_source"] == "TMDB"
    assert film["poster"].startswith(portal_find_watch.ART_PATH)
    assert show == WORKS[1]
    assert KEY not in json.dumps([film, show]) and "image.tmdb.org" not in json.dumps(film)
    assert portal_find_watch.enrich_works(server, "me", WORKS)[0] == film
    assert len(get.urls) == 1
    assert urlsplit(get.urls[0]).path == "/3/search/movie"
    assert parse_qs(urlsplit(get.urls[0]).query)["primary_release_year"] == ["1979"]


@pytest.mark.parametrize("key,allowed", [("", True), (KEY, False)])
def test_no_key_or_lookup_off_makes_no_request(tmp_path, runtime, key, allowed):
    get = Get()
    server = host(tmp_path, runtime, get, key=key, allowed=allowed)
    assert portal_find_watch.enrich_works(server, "me", WORKS) == WORKS
    del server.title_lookup_enabled
    assert portal_find_watch.enrich_works(server, "me", WORKS) == WORKS
    assert get.urls == []


@pytest.mark.parametrize("results", [
    [{**ROW, "release_date": "1980-01-01"}], [{**ROW, "title": "Aliens"}], [ROW, ROW], []])
def test_doubtful_matches_fill_nothing(tmp_path, runtime, results):
    server = host(tmp_path, runtime, Get(results))
    assert portal_find_watch.enrich_works(server, "me", WORKS) == WORKS


def test_fault_leaves_works_alone_and_is_retried_only_after_a_cooldown(tmp_path, runtime, monkeypatch):
    get = Get(fail=True)
    server = host(tmp_path, runtime, get)
    assert portal_find_watch.enrich_works(server, "me", WORKS) == WORKS
    assert portal_find_watch.enrich_works(server, "me", WORKS) == WORKS
    assert len(get.urls) == 1
    monkeypatch.setattr(find_film_tmdb, "FAULT_TTL", -1.0)
    server.find_watch._films.clear()
    portal_find_watch.enrich_works(server, "me", WORKS)
    portal_find_watch.enrich_works(server, "me", WORKS)
    assert len(get.urls) == 3


def test_served_artwork_route_honours_the_session_receipt(tmp_path, runtime, monkeypatch):
    rig = PortalRig()
    try:
        rig.server.title_lookup_enabled = lambda: True
        rig.server.find_watch = host(tmp_path, runtime, Get()).find_watch
        mine = rig.server.login("127.0.0.1", PIN, "Host")[0]
        other = rig.server.login("127.0.0.2", PIN, "Guest")[0]
        owner = rig.server._session_key(mine)
        path = portal_find_watch.enrich_works(rig.server, owner, WORKS)[0]["poster"]
        monkeypatch.setattr(portal_catalogue_art, "candidate_art",
                            lambda *a: SimpleNamespace(data=b"img", mime="image/jpeg"))
        status, body, _ = rig.request("GET", path, cookie=f"sc_portal_session={mine}")
        assert (status, body) == (200, b"img")
        assert rig.request("GET", path, cookie=f"sc_portal_session={other}")[0] == 404
    finally:
        rig.close()


def test_the_hosted_portal_wires_the_online_title_lookup_switch():
    cfg = {}
    served = headless_portal.HostedPortal(headless_portal.HeadlessPortalHost(
        headless_owner.HeadlessOwner(), cfg=cfg, save=lambda value: None), ("127.0.0.1", 0), "246810")
    try:
        assert served.server.title_lookup_enabled() is True
        served.host.cfg["external_title_duration_lookup"] = False
        assert served.server.title_lookup_enabled() is False
    finally:
        served.close()


def test_poster_is_served_only_to_the_session_that_got_the_receipt(tmp_path, runtime, monkeypatch):
    server = host(tmp_path, runtime, Get())
    token = portal_find_watch.enrich_works(server, "me", WORKS)[0]["poster"].rsplit("=", 1)[1]
    fetched, sent = [], []

    def art(url, provider, cancelled):
        fetched.append(url)
        return SimpleNamespace(data=b"img", mime="image/jpeg")

    monkeypatch.setattr(portal_catalogue_art, "candidate_art", art)
    handler = SimpleNamespace(server=server, _error=lambda code, message: sent.append(code),
                              _send=lambda code, data, content_type: sent.append(code))
    portal_find_watch.send_art(handler, "me", token)
    portal_find_watch.send_art(handler, "me", token)
    portal_find_watch.send_art(handler, "someone else", token)
    server.title_lookup_enabled = lambda: False
    portal_find_watch.send_art(handler, "me", token)
    assert sent == [200, 200, 404, 404]
    assert fetched == ["https://image.tmdb.org/t/p/w500/abc_1.jpg"]


def test_tmdb_image_policy_is_exact():
    good = "https://image.tmdb.org/t/p/w500/abc_1.jpg"
    assert portal_catalogue_art.image_url(good) == good
    for bad in (good + "?x=1", good.replace("w500", "original"), good.replace("image.", "evil."),
                "https://image.tmdb.org/t/p/w500/../x.jpg"):
        assert portal_catalogue_art.image_url(bad) is None


def test_first_list_is_published_before_enrichment(runtime):
    events = []

    def enrich(works):
        events.append("enrich")
        return [{**works[0], "description": "x"}]

    _, finish = find_lookup.publish_early(
        lambda name: [], lambda once, coverage: [{"title": "Alien"}],
        lambda data: events.append(data["works"]), enrich)
    finish()
    assert events == [[{"title": "Alien"}], "enrich", [{"title": "Alien", "description": "x"}]]


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js unavailable")
def test_key_status_never_claims_no_key_after_a_failed_read_and_retries():
    script = portal_find_watch._PANEL.split('<script type="text/javascript">')[1].split("</script>")[0]
    harness = r"""
const assert=require("node:assert/strict");
let now=1000,tick,ok=false,reads=0;
Date.now=()=>now;
const elements={},lastRoom={can_rename:true};
const document={getElementById:id=>elements[id]||(elements[id]={hidden:true,textContent:"",value:"",addEventListener(){}})};
const setInterval=fn=>{tick=fn};
const fetch=async()=>{reads++;return{ok,json:async()=>ok?{configured:true}:{error:"restarting"}}};
""" + script + r"""
const settle=()=>new Promise(resolve=>setImmediate(resolve));
(async()=>{
  tick();await settle();
  assert.equal(elements.tmdbStatus.textContent,"Could not read the setting. Retrying.");
  ok=true;tick();await settle();
  assert.equal(reads,1,"a failed read is not retried on every tick");
  now+=15000;tick();await settle();
  assert.equal(elements.tmdbStatus.textContent,"Configured: yes");
  tick();await settle();
  assert.equal(reads,2);
})().catch(error=>{console.error(error);process.exit(1)});
"""
    result = subprocess.run(["node", "-e", harness], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
