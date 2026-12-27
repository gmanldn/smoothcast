"""#7708: Find "Where to watch" chips behind an optional TMDB key (fake HTTP only)."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import api_spec
import find_watch
import portal
import task_runtime
from test_portal import PIN, PortalRig, decode

KEY = "k3yABCDEF0123456789secretXYZ"
LINK = "https://www.themoviedb.org/movie/348/watch?locale=GB"


class FakeGet:
    def __init__(self):
        self.urls = []

    def __call__(self, url, timeout=None, max_bytes=None):
        self.urls.append(url)
        if "/search/movie" in url:
            return json.dumps({"results": [{"id": 348, "title": "Alien", "release_date": "1979-05-25"}]})
        return json.dumps({"results": {"GB": {"link": LINK, "flatrate": [{"provider_name": "Disney Plus"}],
                                               "rent": [{"provider_name": "Disney Plus"}, {"provider_name": "Apple TV"}]}}})


@pytest.fixture
def service(tmp_path):
    runtime = task_runtime.Runtime()
    getter = FakeGet()
    svc = find_watch.WatchService(tmp_path / "tmdb.json", http_get=getter, runtime=runtime, country="GB")
    svc.getter = getter
    yield svc
    runtime.shutdown(0.5)


def test_no_key_means_no_outbound_call_and_no_chips(service):
    assert service.configured() is False
    assert service.providers("Alien (1979)", "film") == []
    assert service.getter.urls == []


def test_key_returns_deduped_chips_caches_and_never_leaks_the_key(service, tmp_path):
    assert service.set_key(KEY) is True
    rows = service.providers("Alien (1979)", "film")
    assert rows == [{"provider": "Disney Plus", "offer_type": "subscription", "link": LINK},
                    {"provider": "Apple TV", "offer_type": "rent", "link": LINK}]
    assert KEY not in json.dumps(rows)
    calls = len(service.getter.urls)
    assert service.providers("alien (1979)", "film") == rows and len(service.getter.urls) == calls
    assert service.providers("Alien (1979)", "music") == [] and len(service.getter.urls) == calls
    if os.name != "nt":  # Windows has no POSIX mode bits; the per-user profile ACL is the boundary
        assert oct((tmp_path / "tmdb.json").stat().st_mode & 0o777) == "0o600"


def test_bad_key_shape_is_refused_and_empty_clears(service):
    with pytest.raises(ValueError):
        service.set_key("short")
    with pytest.raises(ValueError):
        service.set_key(5)
    service.set_key(KEY)
    service.set_key("")
    assert service.configured() is False


def test_getter_failure_yields_no_chips_and_is_cached_only_briefly(tmp_path):
    runtime = task_runtime.Runtime()
    try:
        def boom(url, timeout=None, max_bytes=None):
            raise OSError("down " + url)
        svc = find_watch.WatchService(tmp_path / "k.json", http_get=boom, runtime=runtime, country="GB")
        svc.set_key(KEY)
        assert svc.providers("Alien (1979)", "film") == []
        (expires, rows), = svc._cache.values()
        assert rows == [] and expires - svc._clock() <= find_watch.EMPTY_TTL
    finally:
        runtime.shutdown(0.5)


def test_https_get_refuses_other_hosts():
    with pytest.raises(ValueError):
        find_watch.https_get("https://example.com/3/search/movie?api_key=x")
    with pytest.raises(ValueError):
        find_watch.https_get("http://api.themoviedb.org/3/search/movie")


def test_routes_are_host_only_for_key_and_key_never_appears_in_any_response(tmp_path):
    rig = PortalRig()
    runtime = task_runtime.Runtime()
    try:
        getter = FakeGet()
        rig.server.find_watch = find_watch.WatchService(
            tmp_path / "k.json", http_get=getter, runtime=runtime, country="GB")
        host_token, host_csrf, _ = rig.server.login("127.0.0.1", PIN, "Host")
        guest_token, guest_csrf, _ = rig.server.login("127.0.0.2", PIN, "Guest")
        host, guest = f"sc_portal_session={host_token}", f"sc_portal_session={guest_token}"
        origin, key_path, watch = f"http://{rig.host}", "/api/settings/tmdb", "/api/find/watch"

        def post(path, body, cookie, csrf):
            return rig.request("POST", path, body, cookie=cookie, csrf=csrf, origin=origin)

        seen = []
        status, body, _ = post(watch, {"q": "Alien (1979)", "kind": "film"}, guest, guest_csrf)
        seen.append(body)
        assert status == 200 and decode(body) == {"ok": True, "configured": False, "providers": []}
        assert getter.urls == [], "no outbound call without a key"
        assert rig.request("GET", key_path, cookie=guest)[0] == 403
        assert post(key_path, {"key": KEY}, guest, guest_csrf)[0] == 403
        assert post(key_path, {"key": "bad"}, host, host_csrf)[0] == 400
        status, body, _ = post(key_path, {"key": KEY}, host, host_csrf)
        seen.append(body)
        assert status == 200 and decode(body) == {"ok": True, "configured": True}
        status, body, _ = rig.request("GET", key_path, cookie=host)
        seen.append(body)
        assert decode(body) == {"ok": True, "configured": True}
        status, body, _ = post(watch, {"q": "Alien (1979)", "kind": "film"}, guest, guest_csrf)
        seen.append(body)
        data = decode(body)
        assert status == 200 and data["configured"] is True
        assert [p["provider"] for p in data["providers"]] == ["Disney Plus", "Apple TV"]
        assert getter.urls, "key present: lookup goes through the injected getter"
        status, body, _ = rig.request("GET", "/", cookie=host)
        seen.append(body)
        status, body, _ = rig.request("GET", "/api/settings", cookie=host)
        seen.append(body)
        assert all(KEY.encode() not in raw for raw in seen)
        assert KEY not in portal._page().decode("utf-8")
    finally:
        runtime.shutdown(0.5)
        rig.close()


def test_spec_declares_routes():
    assert api_spec.ROUTE_CAPABILITIES[("/api/settings/tmdb", "post")] == "room:host"
    assert api_spec.ROUTE_CAPABILITIES[("/api/find/watch", "post")] == "link:search"


def test_portal_requests_providers_only_when_the_server_advertises_a_key():
    html = portal._page().decode("utf-8")
    assert "response.watch_available!==true" in html
    assert 'post("/api/find/watch"' in html and 'a.rel="noopener noreferrer"' in html
    assert 'url.protocol!=="https:"' in html


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js required")
def test_watch_chips_render_https_only_and_no_request_without_a_key():
    html = portal._page().decode("utf-8")
    start = html.index("  let watchSeq=0")
    end = html.index("  // #9100:", start)
    harness = r"""
const assert=require("node:assert/strict");
class El{constructor(){this.children=[];this.attrs={};this.after_=null}
 setAttribute(k,v){this.attrs[k]=v} append(...c){this.children.push(...c)} replaceChildren(...c){this.children=[...c]}
 after(n){this.after_=n}}
const document={createElement:()=>new El()},watchBox=new El(),summary=new El();
const $=id=>({findOnlineWatch:watchBox,findOnlineSummary:summary}[id]||null),workSummary=()=>"";
let calls=[],reply={providers:[]};
async function post(url,body){calls.push({url,body});return reply}
"""
    checks = r"""
(async()=>{
  const live=()=>true;
  await showWatch({classification:{kind:"film"}},{q:"Alien"},live);
  assert.equal(calls.length,0,"no key advertised: no request");
  await showWatch({watch_available:true,classification:{kind:"music"}},{q:"x"},live);
  assert.equal(calls.length,0,"unsupported kind: no request");
  reply={providers:[{provider:"Good",offer_type:"rent",link:"https://www.themoviedb.org/m"},
    {provider:"Plain",offer_type:"rent",link:"http://www.themoviedb.org/m"},
    {provider:"Script",offer_type:"rent",link:"javascript:alert(1)"}]};
  await showWatch({watch_available:true,classification:{kind:"film"}},{q:"Alien"},live);
  assert.deepEqual(calls[0],{url:"/api/find/watch",body:{q:"Alien",kind:"film"}});
  assert.equal(watchBox.children.length,1);
  const a=watchBox.children[0];
  assert.equal(a.textContent,"Good");assert.equal(a.href,"https://www.themoviedb.org/m");assert.equal(a.rel,"noopener noreferrer");
  await showWatch({classification:{kind:"film"}},{q:"Alien"},live);
  assert.equal(watchBox.children.length,0,"a new search without a key clears stale chips");
})().catch(e=>{console.error(e);process.exitCode=1});
"""
    subprocess.run(["node", "-"], input=harness + html[start:end] + checks, text=True, check=True, timeout=30)
