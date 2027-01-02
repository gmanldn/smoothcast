"""Why details or artwork are absent: a small closed set, in plain words, without titles (#10755)."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from types import SimpleNamespace

import pytest

import external_identify
import js_slice
import portal_catalogue_art
import portal_page_js
from portal_cover_cache import PreparedCoverCache

TITLE = "Example Film"
QUERY = ("programme", "example film", 0, 0)
IMAGE = "https://is1-ssl.mzstatic.com/image/thumb/Video123/v4/aa/bb/cc/film.jpg/100x100bb.jpg"
JPEG = b"\xff\xd8\xffsynthetic\xff\xd9"


def _film(year, number):
    return {"kind": "feature-movie", "trackName": TITLE, "releaseDate": f"{year}-01-02", "trackId": number,
            "artworkUrl100": IMAGE, "longDescription": "A synopsis."}


def _catalogue(case):
    def fetch(url):
        if case == "down":
            raise OSError("synthetic outage")
        if "itunes.apple.com" in url and "media=movie" in url:
            return {"results": {"one": [_film(1990, 1)], "two": [_film(1990, 1), _film(2004, 2)]}.get(case, [])}
        if "tvmaze.com" in url:
            return []
        if "wbsearchentities" in url:
            return {"search": []}
        return {"batchcomplete": ""}
    return fetch


def _lookup(case):
    return lambda query, cancelled: external_identify.metadata(query, _catalogue(case))


def _drain(jobs):
    while jobs:
        work, done = jobs.pop(0)
        work()
        done()


SAMPLE = {"player_state": "PLAYING", "current_time": 10.0, "title": TITLE,
          "display_name": "Example App", "content_id": "opaque-1"}


def _external(case, cfg=None, **changes):
    import headless_external
    jobs, published = [], []
    model = headless_external.ExternalPlayback(
        cfg=lambda: cfg or {}, provider=lambda: SimpleNamespace(title_metadata=_lookup(case)),
        on_change=lambda: published.append(1))
    model._submit = lambda work, done: jobs.append((work, done)) or True
    model.observe("tv", {**SAMPLE, **changes}, ours=False)
    return model, jobs, published


@pytest.mark.parametrize("case,reason", [("two", "ambiguous"), ("down", "provider_failed")])
def test_another_apps_programme_says_why_it_has_no_details(case, reason):
    paused = {"player_state": "PAUSED"}
    model, jobs, published = _external(case, **paused)
    assert "details_reason" not in model.snapshot()  # still looking: nothing to explain yet
    _drain(jobs)
    assert model.snapshot()["details_reason"] == reason
    # The next regular read carries it to the page, once, even while nothing else changes.
    assert not published
    assert [model.observe("tv", {**SAMPLE, **paused}, ours=False) for _ in range(2)] == [True, False]


def test_a_match_or_an_honest_miss_gives_no_reason():
    for case in ("one", "none"):
        model, jobs, _ = _external(case)
        _drain(jobs)
        view = model.snapshot()
        assert "details_reason" not in view, case
        assert bool(view["rich_metadata"]) is (case == "one")


def test_switched_off_lookup_is_named_only_for_a_title_that_could_be_looked_up():
    off = {"external_title_duration_lookup": False}
    model, jobs, _ = _external("one", off)
    _drain(jobs)
    assert model.snapshot()["details_reason"] == "lookup_off"
    video, jobs, _ = _external("one", off, display_name="YouTube", app_id="233637DE", content_id="dQw4w9WgXcQ")
    _drain(jobs)
    assert "details_reason" not in video.snapshot()


def test_a_new_title_never_inherits_the_previous_reason():
    model, jobs, _ = _external("two")
    _drain(jobs)
    assert model.snapshot()["details_reason"] == "ambiguous"
    model.observe("tv", {"player_state": "PLAYING", "current_time": 1.0, "title": "Another Example",
                         "display_name": "Example App", "content_id": "opaque-2"}, ours=False)
    assert "details_reason" not in model.snapshot()


def test_a_missing_episode_is_not_called_a_provider_failure():
    def fetch(url):
        if "/episodebynumber?" in url:
            raise OSError("catalogue HTTP failure")  # the catalogue answers 404 for an unknown episode
        return [{"show": {"id": 5, "name": "Example Series"}}]

    import lookup_reason
    with lookup_reason.watching() as seen:
        assert external_identify.metadata(("episode", "example series", 1, 99), fetch) is None
    assert seen.reason is None


def test_two_remembered_works_for_one_title_are_ambiguous(tmp_path):
    import lookup_reason
    from external_metadata_cache import MetadataCache

    cache = MetadataCache(tmp_path / "metadata.sqlite3")
    for number in (1, 2):
        cache.put(QUERY, {"kind": "film", "title": TITLE, "year": 1990, "provider": "Apple", "provider_id": number,
                          "confidence": 0.99, "match_basis": "exact_title_year_unique"})
    with lookup_reason.watching() as seen:
        assert cache.get(QUERY) is None
    assert seen.reason == "ambiguous"


class _Room:
    """Our own playback, with both lookups answered by one synthetic catalogue."""

    def __init__(self, tmp_path, monkeypatch, case, *, image=None, local=None):
        from test_ring1_owned_art import Host

        monkeypatch.delenv("SMOOTHCAST_LINK_SANDBOX", raising=False)
        real = portal_catalogue_art.resolve
        pictures = PreparedCoverCache(tmp_path / "catalogue")
        monkeypatch.setattr(portal_catalogue_art, "resolve", lambda query, provider, cancelled, **known: real(
            query, provider, cancelled, cache=pictures, fetch=_catalogue(case), fetch_image=lambda url: image, **known))
        self.path = tmp_path / "opaque.mkv"
        self.path.write_bytes(b"synthetic source")
        self.host = Host(self.path, PreparedCoverCache(tmp_path / "local", generate=lambda _: local))
        self.host.owner.external = SimpleNamespace(
            duration_cache=SimpleNamespace(path=tmp_path / "metadata.sqlite3"))
        self.host._portal_queue_display_names[str(self.path)] = TITLE
        self.host._portal.server.link_readiness_provider = SimpleNamespace(title_metadata=_lookup(case))

    def status(self, item=True):
        doc = {"duration": 5400, "position": 5, "can_seek": True, "busy": False, "state": "PLAYING"}
        self.host._publish_preview(doc, str(self.path) if item else None)
        return doc

    def settle(self):
        self.status()
        while self.host.jobs:
            self.host.jobs.pop(0)()
        return self.status()


@pytest.mark.parametrize("case,details,artwork", [
    ("two", "ambiguous", "ambiguous"), ("down", "provider_failed", "provider_failed"),
    ("one", None, "image_failed"), ("none", None, None)])
def test_our_own_playback_says_why_details_and_artwork_are_absent(tmp_path, monkeypatch, case, details, artwork):
    room = _Room(tmp_path, monkeypatch, case)
    first = room.status()
    assert "details_reason" not in first and "artwork_reason" not in first
    doc = room.settle()
    assert (doc.get("details_reason"), doc.get("artwork_reason")) == (details, artwork)
    idle = room.status(item=False)
    assert "details_reason" not in idle and "artwork_reason" not in idle


def test_artwork_that_is_shown_needs_no_reason(tmp_path, monkeypatch):
    from test_ring1_owned_art import FRAME

    for name in ("a", "b"):
        (tmp_path / name).mkdir()
    with monkeypatch.context() as patch:
        assert "artwork_reason" not in _Room(tmp_path / "a", patch, "one", image=JPEG).settle()
    local = _Room(tmp_path / "b", monkeypatch, "down", local=FRAME).settle()  # a frame from the file itself
    assert "artwork_reason" not in local and local["details_reason"] == "provider_failed"


def test_switching_lookup_off_is_named_for_our_own_film(tmp_path, monkeypatch):
    room = _Room(tmp_path, monkeypatch, "one")
    room.host.cfg["external_title_duration_lookup"] = False
    doc = room.settle()
    assert (doc["details_reason"], doc["artwork_reason"]) == ("lookup_off", "lookup_off")
    room.host._portal_queue_display_names[str(room.path)] = "https://example.invalid/private"
    doc = room.settle()
    assert "details_reason" not in doc and "artwork_reason" not in doc


def test_a_changed_reason_wakes_open_pages():
    import portal

    state = [{"title": TITLE, "state": "PLAYING"}]
    handler = SimpleNamespace(server=SimpleNamespace(
        status_peek=lambda: (1, state[0]), uploads=None, link_jobs=None, room=SimpleNamespace(seq=1)))
    plain = portal._Handler._event_key(handler)
    for field in ("details_reason", "artwork_reason"):
        state[0] = {"title": TITLE, "state": "PLAYING", field: "ambiguous"}
        assert portal._Handler._event_key(handler) != plain, field


def test_diagnostics_hold_labels_and_counts_but_no_title_or_path(tmp_path, monkeypatch):
    import diagnose_bundle
    import lookup_reason

    lookup_reason.publish({}, details=None, artwork=None)
    before = lookup_reason.summary()["details"]["appeared"]["ambiguous"]
    room = _Room(tmp_path, monkeypatch, "two")
    room.settle()
    room.status()
    found = diagnose_bundle.collect(tmp_path)["lookup_reasons"]
    assert found == lookup_reason.summary()
    assert found["details"]["now"] == "ambiguous"
    assert found["details"]["appeared"]["ambiguous"] == before + 1  # one appearance, not one per status
    assert set(found) == {"details", "artwork"}
    assert all(set(row["appeared"]) == set(lookup_reason.REASONS) for row in found.values())
    text = json.dumps(found).lower()
    assert "example" not in text and str(tmp_path).lower() not in text
    doc = {}
    lookup_reason.publish(doc, details=TITLE, artwork=str(room.path))  # free text is not a reason
    assert doc == {} and lookup_reason.summary()["details"]["now"] is None


@pytest.mark.skipif(not shutil.which("node"), reason="requires Node.js")
def test_the_page_uses_plain_words_and_clears_them():
    harness = r"""
const assert=require("node:assert/strict");
const els={};const $=id=>els[id]||={textContent:"",hidden:true,title:"",dataset:{},replaceChildren(...nodes){this.children=nodes}};
const document={createElement:()=>({textContent:""})};
const monitorText=(id,text)=>{$(id).textContent=text};
"""
    scenario = r"""
const text=$("nowSynopsis"),art=$("nowArtworkWhy");
const show=s=>renderNowIdentity({active:true,...s},"Example Film");
const words={ambiguous:/more than one title matches/,lookup_off:/switched off in Settings/,provider_failed:/did not answer/};
for(const [reason,expected] of Object.entries(words)){
  show({details_reason:reason,artwork_reason:reason});
  assert.match(text.textContent,expected);assert.match(text.textContent,/^No description: /);assert.equal(text.hidden,false);
  assert.match(art.textContent,expected);assert.match(art.textContent,/^No artwork: /);assert.equal(art.hidden,false);
}
show({artwork_reason:"image_failed"});
assert.equal(art.textContent,"No artwork: the picture could not be loaded.");assert.equal(text.hidden,true);
show({details_reason:"ambiguous",rich_metadata:{kind:"film",description:"A synopsis."}});
assert.equal(text.textContent,"A synopsis.");assert.equal(art.hidden,true);
for(const unknown of ["constructor","__proto__","<b>x</b>",7,null,undefined]){
  show({details_reason:unknown,artwork_reason:unknown});
  assert.equal(text.textContent+art.textContent,"",String(unknown));assert.equal(text.hidden&&art.hidden,true);
}
show({details_reason:"ambiguous",artwork_reason:"ambiguous",active:false});
assert.equal(text.textContent+art.textContent,"");
assert.equal(liveView({state:"EXTERNAL",external:{title:"Example Film",details_reason:"ambiguous"}}).details_reason,"ambiguous");
"""
    result = subprocess.run(["node", "-"], input=harness + js_slice.functions(
        portal_page_js.JS, "nowPlayingTitle", "renderNowIdentity", "liveView") + scenario,
        text=True, capture_output=True, timeout=30)
    assert result.returncode == 0, result.stderr


@pytest.mark.skipif(os.environ.get("SMOOTHCAST_BROWSER_SMOKE") != "1",
                    reason="browser journey: set SMOOTHCAST_BROWSER_SMOKE=1")
def test_reasons_fit_a_phone_are_spoken_and_never_move_the_page():
    from playwright.sync_api import Error as PlaywrightError, sync_playwright
    from test_portal_live_external import ExternalRoom

    room, reasons = ExternalRoom(), {}
    plain = room.dispatch

    def dispatch(action, payload):
        answer = plain(action, payload)
        if action == "status":
            answer.update({key: value for key, value in reasons.items() if key == "artwork_reason"})
            answer["external"].update({key: value for key, value in reasons.items() if key == "details_reason"})
        return answer

    room.rig.server.dispatch = dispatch
    room.paused = True
    origin = f"http://{room.rig.host}"
    layout = """() => { const box=id=>document.getElementById(id).getBoundingClientRect();
      return {poster:[box('livePoster').width,box('livePoster').height], seek:box('seek').top-box('title').top,
        more:box('nowMore').height, fits:document.documentElement.scrollWidth<=document.documentElement.clientWidth}; }"""
    inside = """() => { const box=s=>document.querySelector('#livePoster '+s).getBoundingClientRect();
      const why=box('.lp-why'),title=box('.lp-card strong'),outer=document.getElementById('livePoster').getBoundingClientRect();
      return why.left>=outer.left && why.right<=outer.right && why.bottom<=outer.bottom && title.top>=outer.top; }"""
    words = {"ambiguous": "Artwork: several titles match", "lookup_off": "Artwork look-up is off",
             "provider_failed": "Artwork service did not answer", "image_failed": "Artwork could not be loaded"}
    try:
        with sync_playwright() as pw:
            try:
                browser = pw.chromium.launch(headless=True, args=["--disable-background-networking"])
            except PlaywrightError as exc:
                if "Executable doesn't exist" not in str(exc):
                    raise
                pytest.skip(f"Chromium is not installed: {exc}")
            page = browser.new_context(viewport={"width": 320, "height": 800}, service_workers="block").new_page()
            page.route("**/*", lambda r: r.continue_() if r.request.url.startswith(origin + "/") else r.abort())
            page.goto(origin + "/", wait_until="domcontentloaded")
            page.locator("#name").fill("Reasons")
            page.locator("#loginForm button").click()
            page.locator("#dashboard").wait_for()
            for width in (320, 1280):
                page.set_viewport_size({"width": width, "height": 800})
                reasons.clear()
                page.evaluate("() => { refresh(); }")
                page.wait_for_function("() => document.getElementById('title').textContent==='Big Buck Bunny'"
                                       " && document.querySelector('#livePoster .lp-why').hidden")
                before = page.evaluate(layout)
                assert before["fits"]
                for reason, text in words.items():
                    reasons.update(artwork_reason=reason, details_reason="ambiguous")
                    page.evaluate("() => { refresh(); }")
                    page.wait_for_function("t => document.querySelector('#livePoster .lp-why').textContent===t", arg=text)
                    assert page.locator("#livePoster .lp-why").is_visible()
                    assert page.evaluate(layout) == before, (width, reason)
                    assert page.evaluate(inside), (width, reason)
                    # The card is one image to a screen reader, so the reason is part of its name.
                    assert page.get_by_role("img", name=text).count() == 1
            page.set_viewport_size({"width": 320, "height": 800})
            page.locator("#nowMore > summary").focus()
            page.keyboard.press("Enter")
            for name, start in (("nowSynopsis", "No description: "), ("nowArtworkWhy", "No artwork: ")):
                line = page.locator("#" + name)
                assert line.is_visible() and line.text_content().startswith(start)
            assert page.evaluate(layout)["fits"]
            reasons.clear()
            page.evaluate("() => { refresh(); }")
            page.wait_for_function("() => document.querySelector('#livePoster .lp-why').hidden"
                                   " && document.getElementById('nowSynopsis').hidden"
                                   " && document.getElementById('nowArtworkWhy').hidden")
            browser.close()
    finally:
        room.close()
