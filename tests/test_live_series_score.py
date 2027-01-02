"""The TVmaze series score on Now Playing: TV only, sourced, linked, never invented (#10765)."""
from __future__ import annotations

import os
import shutil
import subprocess
from types import SimpleNamespace

import pytest

import external_identify
import js_slice
import portal_page_js
from external_metadata_cache import MetadataCache, clean_record

EPISODE_QUERY = ("episode", "example series", 2, 3)
LINKS = [{"label": "IMDb", "href": "https://www.imdb.com/title/tt1234567/"},
         {"label": "TVmaze", "href": "https://www.tvmaze.com/shows/55"}]


def _catalogue(rating, calls=None):
    """A TVmaze that scores the series *rating* and always scores the single episode 9.9."""
    def fetch(url):
        if calls is not None:
            calls.append(url)
        if "/search/shows?" in url:
            return [{"show": {"id": 55, "name": "Example Series", "premiered": "2001-02-03",
                              "summary": "<p>A synopsis.</p>", "rating": rating}}]
        if "/episodebynumber?" in url:
            return {"season": 2, "number": 3, "name": "Part Three", "rating": {"average": 9.9}}
        return {"results": []}
    return fetch


@pytest.mark.parametrize("query,kind", [(EPISODE_QUERY, "episode"),
                                       (("programme", "example series", 0, 0), "series")])
def test_the_series_score_survives_lookup_and_durable_cache(tmp_path, query, kind):
    calls, plain = [], []
    record = external_identify.metadata(query, _catalogue({"average": 8.14}, calls))
    assert (record["kind"], record["series_score"]) == (kind, 8.1)
    external_identify.metadata(query, _catalogue(None, plain))
    assert calls == plain  # the score comes from the replies already fetched, not another request
    cache = MetadataCache(tmp_path / "metadata.sqlite3")
    assert cache.put(query, record)
    assert cache.get(query)["series_score"] == 8.1


@pytest.mark.parametrize("rating", [None, {}, {"average": None}, {"average": 0}, {"average": 0.01}, {"average": 10.1},
                                    {"average": "8.1"}, {"average": True}, {"average": float("nan")}, 8.1])
def test_a_missing_or_malformed_score_is_absent_not_guessed(rating):
    record = external_identify.metadata(EPISODE_QUERY, _catalogue(rating))
    assert record["description"] == "A synopsis."
    assert "series_score" not in record and "series_score" not in clean_record(record)


@pytest.mark.parametrize("change", [
    {"kind": "film", "provider": "Apple", "season": None, "episode": None},
    {"kind": "music", "provider": "Apple", "season": None, "episode": None},
    {"kind": "film", "provider": "Wikidata", "provider_id": None, "imdb_id": "tt1234567",
     "season": None, "episode": None},
])
def test_no_other_source_or_kind_can_carry_a_score(change):
    record = external_identify.metadata(EPISODE_QUERY, _catalogue({"average": 8.1}))
    assert clean_record(record)["series_score"] == 8.1
    other = clean_record({**record, **change, "identity_id": None, "match_basis": "exact_title_year_unique"})
    assert other is not None and "series_score" not in other


def test_a_peer_offer_does_not_carry_the_score():
    from external_metadata_cache import TTL
    from external_metadata_exchange import build_offer
    from external_metadata_merge import TIMED_FIELDS, seed_field_evidence

    record = clean_record(external_identify.metadata(EPISODE_QUERY, _catalogue({"average": 8.1})))
    record = {**seed_field_evidence(record, 1000), "observed_at": 1000, "expires_at": 1000 + TTL}
    offer = build_offer(record, record["identity_id"], authorised=True,
                        eligible_fields=frozenset(TIMED_FIELDS), now=1001)
    assert offer and b"synopsis" in offer and b"score" not in offer


def test_another_apps_programme_publishes_the_score_with_its_source_link():
    import headless_external

    model = headless_external.ExternalPlayback(
        cfg=lambda: {}, provider=lambda: SimpleNamespace(
            title_metadata=lambda query, cancelled: external_identify.metadata(query, _catalogue({"average": 8.1}))))
    pending = []
    model._submit = lambda work, done: pending.append((work, done)) or True
    model.observe("tv", {"player_state": "PLAYING", "current_time": 10.0, "title": "Example Series S02E03",
                         "display_name": "Example App", "content_id": "opaque-1"}, ours=False)
    while pending:
        work, done = pending.pop(0)
        work()
        done()
    view = model.snapshot()
    assert view["rich_metadata"]["series_score"] == 8.1
    assert LINKS[1] in view["industry_links"]


def test_our_own_playback_publishes_the_score_with_its_source_link(tmp_path, monkeypatch):
    import portal_catalogue_art
    from portal_cover_cache import PreparedCoverCache
    from test_ring1_owned_art import FRAME, Host

    path = tmp_path / "opaque.mkv"
    path.write_bytes(b"synthetic source")
    monkeypatch.setattr(portal_catalogue_art, "resolve", lambda *args: None)
    host = Host(path, PreparedCoverCache(tmp_path / "local", generate=lambda _: FRAME))
    host.owner.external = SimpleNamespace(duration_cache=SimpleNamespace(path=tmp_path / "metadata.sqlite3"))
    host._portal_queue_display_names[str(path)] = "Example Series S02E03"
    host._portal.server.link_readiness_provider = SimpleNamespace(
        title_metadata=lambda query, cancelled: external_identify.metadata(query, _catalogue({"average": 8.1})))

    def status():
        doc = {"duration": 1500, "position": 5, "can_seek": True, "busy": False, "state": "PLAYING"}
        host._publish_preview(doc, str(path))
        return doc

    status()
    while host.jobs:
        host.jobs.pop(0)()
    doc = status()
    assert doc["rich_metadata"]["series_score"] == 8.1
    assert LINKS[1] in doc["industry_links"]


@pytest.mark.skipif(not shutil.which("node"), reason="requires Node.js")
def test_the_page_shows_the_score_only_on_a_verified_series_link():
    harness = r"""
const assert=require("node:assert/strict");
const els={};const $=id=>els[id]||={textContent:"",hidden:true,title:"",dataset:{},replaceChildren(...nodes){this.children=nodes}};
const document={createElement:()=>({textContent:""})};
const monitorText=(id,text)=>{$(id).textContent=text};
"""
    scenario = r"""
const tvmaze={label:"TVmaze",href:"https://www.tvmaze.com/shows/55"},links=$("nowLinks");
const show=(rich,industry_links=[tvmaze])=>{
  renderNowIdentity({active:true,media_kind:"video",rich_metadata:rich,industry_links},"Example Series");
  return links.children.map(a=>a.textContent).filter(text=>!/ search ↗$/.test(text))};
for(const kind of ["series","episode"])assert.deepEqual(show({kind,series_score:8}),["TVmaze series 8.0/10 ↗"]);
const link=links.children.find(a=>a.textContent.startsWith("TVmaze"));
assert.equal(link.href,tvmaze.href);assert.equal(link.rel,"noopener noreferrer");
assert.match(link.title,/^Average TVmaze score for the whole series\./);
for(const score of [undefined,null,0,-1,10.5,NaN,Infinity,"8.1",true])
  assert.deepEqual(show({kind:"series",series_score:score}),["TVmaze ↗"],String(score));
for(const kind of ["film","music",undefined])assert.deepEqual(show({kind,series_score:8}),["TVmaze ↗"]);
assert.deepEqual(show({kind:"series",series_score:8},[]),[]);  // no source link, no score
assert.deepEqual(show({kind:"series",series_score:8},[{label:"TVmaze",href:"https://evil.invalid/shows/55"}]),[]);
renderNowIdentity({active:false,rich_metadata:{kind:"series",series_score:8},industry_links:[tvmaze]},"Nothing playing");
assert.equal(links.children.length,0);assert.equal(links.hidden,true);
// Another app's card passes through its own allow-list first.
const external=value=>liveView({state:"EXTERNAL",external:{title:"Example Series",
  rich_metadata:{kind:"series",series_score:value},industry_links:[tvmaze]}}).rich_metadata.series_score;
assert.equal(external(8.1),8.1);assert.equal(external("<b>8</b>"),null);
"""
    result = subprocess.run(["node", "-"], input=harness + js_slice.functions(
        portal_page_js.JS, "nowPlayingTitle", "renderNowIdentity", "liveView") + scenario,
        text=True, capture_output=True, timeout=30)
    assert result.returncode == 0, result.stderr


@pytest.mark.skipif(os.environ.get("SMOOTHCAST_BROWSER_SMOKE") != "1",
                    reason="browser journey: set SMOOTHCAST_BROWSER_SMOKE=1")
def test_the_score_fits_a_phone_reaches_the_keyboard_and_never_moves_the_page():
    from playwright.sync_api import Error as PlaywrightError, sync_playwright
    from test_portal_live_external import ExternalRoom

    room, state = ExternalRoom(), {"kind": "episode", "score": None}

    def snapshot():
        rich = {"kind": state["kind"], "genres": []}
        if state["score"] is not None:
            rich["series_score"] = state["score"]
        return {"title": "Example Series S02E03", "app": "Example App", "position": 62.0, "duration": 1500.0,
                "duration_label": "25:00", "duration_provenance": "receiver", "paused": True, "can_pause": True,
                "can_seek": True, "can_stop": False, "volume": 35, "receiver": "Example TV",
                "rich_metadata": rich, "industry_links": LINKS}

    room.external_sample = SimpleNamespace(snapshot=snapshot)
    origin = f"http://{room.rig.host}"
    layout = """() => { const box=id=>document.getElementById(id).getBoundingClientRect();
      return {row:box('nowLinks').height, below:box('seek').top-box('title').top,
        fits:document.documentElement.scrollWidth<=document.documentElement.clientWidth}; }"""
    try:
        with sync_playwright() as pw:
            try:
                browser = pw.chromium.launch(headless=True, args=["--disable-background-networking"])
            except PlaywrightError as exc:
                if "Executable doesn't exist" not in str(exc):
                    raise
                pytest.skip(f"Chromium is not installed: {exc}")
            page = browser.new_context(viewport={"width": 320, "height": 800}, service_workers="block").new_page()
            asked = []

            def only_this_room(route):
                url = route.request.url
                asked.append(url)
                route.continue_() if url.startswith(origin + "/") else route.abort()

            page.route("**/*", only_this_room)
            page.goto(origin + "/", wait_until="domcontentloaded")
            page.locator("#name").fill("Score")
            page.locator("#loginForm button").click()
            page.locator("#dashboard").wait_for()
            for width in (320, 1280):
                page.set_viewport_size({"width": width, "height": 800})
                state["score"] = None
                page.evaluate("() => { refresh(); }")
                page.get_by_role("link", name="TVmaze ↗", exact=True).wait_for()
                before = page.evaluate(layout)
                state["score"] = 8.1
                page.evaluate("() => { refresh(); }")
                link = page.get_by_role("link", name="TVmaze series 8.1/10 ↗", exact=True)
                link.wait_for()
                assert page.evaluate(layout) == before and before["fits"], width
            page.locator("#nowLinks a").first.focus()
            page.keyboard.press("Tab")
            assert link.evaluate("el => el===document.activeElement && el.matches(':focus-visible')")
            assert link.evaluate("el => getComputedStyle(el).outlineStyle") != "none"
            state["kind"] = "film"
            page.evaluate("() => { refresh(); }")
            page.get_by_role("link", name="TVmaze ↗", exact=True).wait_for()
            assert not [url for url in asked if "tvmaze" in url or "imdb" in url]
            browser.close()
    finally:
        room.close()
