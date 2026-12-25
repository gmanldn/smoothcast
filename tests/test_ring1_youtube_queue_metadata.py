"""Fast offline coverage of native YouTube display metadata and queue artwork."""
from __future__ import annotations

import json
import shutil
import subprocess
from types import SimpleNamespace

import pytest

import link_acquisition as links
import native_youtube as yt
import portal
import portal_cover
from portal_page_js import JS
from queue_metadata import portal_queue_id
from test_queue_cancel_transferring import DOM
import youtube_queue_metadata as qm

VIDEO = "abcdefghijk"
OTHER = "ABCDEFGHIJK"
ITEM = yt.item(VIDEO)
ART = portal_cover.Art(b"\xff\xd8\xffthumbnail", "image/jpeg")


def fixture():
    calls, jobs, changes, clock, enabled = [], [], [], [1.0], [True]

    def resolve(video, cancelled):
        assert not cancelled()
        calls.append(video)
        return {"id": video, "title": "Verified title", "channel": "Verified channel",
                "duration": 181, "thumbnail_url": "https://private.example/secret"}

    provider = SimpleNamespace(youtube_metadata=resolve)
    cache = qm.QueueYouTubeMetadata(jobs.append, lambda: provider, lambda: enabled[0],
                                   lambda: changes.append(True), clock=lambda: clock[0])
    return cache, calls, jobs, changes, clock, enabled


def test_pasted_link_hydrates_exact_row_without_blocking_and_reuses_image(monkeypatch):
    cache, calls, jobs, changes, _, _ = fixture()
    requested = []

    def art(cover, provider, cancelled):
        assert not cancelled()
        requested.append(cover.url)
        # Text must already be visible and notified before the image request.
        assert cache.view(ITEM) == {"title": "Verified title", "channel": "Verified channel",
                                    "duration": 181.0}
        assert changes == [True]
        return ART

    monkeypatch.setattr(portal_cover, "fetch_external", art)
    cache.sync([ITEM])
    cache.sync([ITEM])
    assert len(jobs) == 1 and not calls and cache.view(ITEM) == {}
    jobs.pop()()
    facts = cache.view(ITEM)
    assert facts == {"title": "Verified title", "channel": "Verified channel",
                     "duration": 181.0, "thumbnail": facts["thumbnail"]}
    assert VIDEO not in json.dumps(facts)
    assert requested == [f"https://i.ytimg.com/vi/{VIDEO}/hqdefault.jpg"]
    assert cache.image(portal_queue_id(ITEM), facts["thumbnail"]) == ART
    assert cache.image(portal_queue_id(yt.item(OTHER)), facts["thumbnail"]) is None
    assert cache.image(portal_queue_id(ITEM), "bad-token") is None
    cache.sync([ITEM])
    assert not jobs and calls == [VIDEO] and changes == [True, True]


def test_find_seed_has_title_channel_and_duration_before_network(monkeypatch):
    import youtube_captions

    monkeypatch.setattr(youtube_captions, "_tracks", {})
    youtube_captions.remember_captions(VIDEO, {"subtitles": {"en": []}, "automatic_captions": {}})
    cache, calls, jobs, changes, clock, _ = fixture()
    monkeypatch.setattr(portal_cover, "fetch_external", lambda *a: ART)
    cache.seed([{"id": VIDEO, "title": "Find title", "channel": "Find channel",
                 "duration": 65, "url": "https://private.example/secret"}])
    cache.sync([ITEM])
    assert cache.view(ITEM) == {"title": "Find title", "channel": "Find channel", "duration": 65.0}
    assert len(jobs) == 1 and not calls
    jobs.pop()()
    assert not calls and changes == [True]
    assert cache.view(ITEM)["title"] == "Find title"
    assert cache.image(portal_queue_id(ITEM), cache.view(ITEM)["thumbnail"]) == ART
    clock[0] += qm.TTL
    cache.sync([ITEM])
    assert len(jobs) == 1
    jobs.pop()()
    assert calls == [VIDEO] and cache.view(ITEM)["title"] == "Verified title"


def test_find_seeded_video_still_looks_up_its_caption_tracks(monkeypatch):
    import youtube_captions

    monkeypatch.setattr(youtube_captions, "_tracks", {})
    cache, calls, jobs, _, _, _ = fixture()
    monkeypatch.setattr("portal_cover.fetch_external", lambda *a: None)
    cache.seed([{"id": VIDEO, "title": "Find title", "channel": "Find channel", "duration": 9}])
    cache.sync([ITEM])
    jobs.pop()()
    assert calls == [VIDEO]


def test_partial_find_seed_still_resolves_missing_facts(monkeypatch):
    cache, calls, jobs, _, _, _ = fixture()
    monkeypatch.setattr(portal_cover, "fetch_external", lambda *a: ART)
    cache.seed([{"id": VIDEO, "title": "Find title"}])
    cache.sync([ITEM])
    jobs.pop()()
    assert calls == [VIDEO]
    assert cache.view(ITEM)["duration"] == 181.0
    assert cache.view(ITEM)["channel"] == "Verified channel"


def test_artwork_failure_retains_already_published_metadata(monkeypatch):
    cache, calls, jobs, changes, clock, _ = fixture()

    def fail_image(*args):
        assert cache.view(ITEM)["title"] == "Verified title" and changes == [True]
        raise RuntimeError("fixture image outage")

    monkeypatch.setattr(portal_cover, "fetch_external", fail_image)
    cache.sync([ITEM])
    jobs.pop()()
    assert cache.view(ITEM) == {"title": "Verified title", "channel": "Verified channel",
                                "duration": 181.0}
    cache.sync([ITEM])
    assert not jobs and calls == [VIDEO]
    clock[0] += qm.RETRY
    monkeypatch.setattr(portal_cover, "fetch_external", lambda *a: ART)
    cache.sync([ITEM])
    jobs.pop()()
    assert cache.image(portal_queue_id(ITEM), cache.view(ITEM)["thumbnail"]) == ART


@pytest.mark.parametrize("cancel", ["remove", "consent"])
def test_cancel_during_artwork_never_publishes_image(cancel, monkeypatch):
    cache, _, jobs, changes, _, enabled = fixture()

    def revoke(cover, provider, cancelled):
        assert cache.view(ITEM)["title"] == "Verified title"
        assert changes == [True]
        if cancel == "consent":
            enabled[0] = False
            cache.sync([ITEM])
        else:
            cache.sync([])
        assert cancelled()
        return ART

    monkeypatch.setattr(portal_cover, "fetch_external", revoke)
    cache.sync([ITEM])
    jobs.pop()()
    assert "thumbnail" not in cache.view(ITEM)
    assert cache.image(portal_queue_id(ITEM), "a" * 16) is None
    if cancel == "consent":
        assert not cache.view(ITEM)


@pytest.mark.parametrize("cancel", ["remove", "consent"])
def test_removed_or_revoked_work_never_publishes(cancel, monkeypatch):
    cache, calls, jobs, _, _, enabled = fixture()
    monkeypatch.setattr(portal_cover, "fetch_external",
                        lambda *a: pytest.fail("cancelled artwork request"))
    cache.sync([ITEM])
    if cancel == "consent":
        enabled[0] = False
        cache.sync([ITEM])
    else:
        cache.sync([])
    jobs.pop()()
    assert not calls and not cache.view(ITEM)
    assert cache.image(portal_queue_id(ITEM), "a" * 16) is None


def test_failed_lookup_does_not_prevent_art_and_does_not_spin(monkeypatch):
    cache, _, jobs, _, clock, _ = fixture()
    cache.provider().youtube_metadata = lambda *_: None  # fixture provider is stable
    monkeypatch.setattr(portal_cover, "fetch_external", lambda *a: ART)
    cache.sync([ITEM])
    jobs.pop()()
    facts = cache.view(ITEM)
    assert set(facts) == {"thumbnail"}
    assert cache.image(portal_queue_id(ITEM), facts["thumbnail"]) == ART
    cache.sync([ITEM])
    assert not jobs
    clock[0] += qm.RETRY
    cache.sync([ITEM])
    assert len(jobs) == 1


def test_extractor_failure_uses_exact_oembed_without_trusting_html(monkeypatch):
    provider = object.__new__(links.CommandProvider)
    provider.launcher = "/fixture/isolator"
    provider.tools = {"youtube": "/fixture/yt-dlp"}
    provider.archive_curl = "/fixture/curl"
    monkeypatch.setattr(provider, "_read_only_verified", lambda name, executable: True)
    def unavailable(*args, **kwargs):
        raise links.LinkError(502, "extractor unavailable")
    monkeypatch.setattr(links, "_youtube_search_command", unavailable)
    response = {"provider_name": "YouTube", "type": "video", "title": "Public title",
                "author_name": "Public channel", "html": "<iframe src=evil>",
                "thumbnail_url": f"https://i.ytimg.com/vi/{VIDEO}/hqdefault.jpg"}
    seen = []

    def fetch(launcher, curl, url, limit, cancelled, deadline):
        seen.append(url)
        return json.dumps(response).encode()

    monkeypatch.setattr(links, "_archive_fetch", fetch)
    assert provider.youtube_metadata(VIDEO, lambda: False) == {
        "id": VIDEO, "title": "Public title", "channel": "Public channel", "duration": None}
    assert seen == ["https://www.youtube.com/oembed?format=json&url="
                    "https%3A%2F%2Fwww.youtube.com%2Fwatch%3Fv%3D" + VIDEO]
    response["thumbnail_url"] = f"https://i.ytimg.com/vi/{OTHER}/hqdefault.jpg"
    assert provider.youtube_metadata(VIDEO, lambda: False) is None
    assert provider.youtube_metadata("https://private.example", lambda: False) is None
    assert len(seen) == 2


def test_same_origin_image_route_validates_token_and_authentication():
    responses, requests = [], []
    queue_id, token = portal_queue_id(ITEM), "a" * 16
    handler = SimpleNamespace(
        path="/api/link-jobs/thumbnail?id=" + queue_id + "&v=" + token,
        server=SimpleNamespace(youtube_queue_image=lambda i, t: requests.append((i, t)) or ART),
        _authorized=lambda path, method: True, _throttle=lambda _: False,
        _send=lambda status, body, **kw: responses.append((status, body, kw)),
        _error=lambda status, message: responses.append((status, message)))
    portal._Handler._youtube_queue_image(handler, "/api/link-jobs/thumbnail")
    assert requests == [(queue_id, token)]
    assert responses == [(200, ART.data, {"content_type": "image/jpeg"})]
    handler.path += "&v=" + token
    portal._Handler._youtube_queue_image(handler, "/api/link-jobs/thumbnail")
    assert responses[-1][0] == 400 and len(requests) == 1
    handler._authorized = lambda path, method: False
    portal._Handler._youtube_queue_image(handler, "/api/link-jobs/thumbnail")
    assert len(requests) == 1 and len(responses) == 2


@pytest.mark.skipif(not shutil.which("node"), reason="Node required for queue renderer contract")
def test_renderer_updates_existing_row_with_image_channel_and_duration():
    labels = JS[JS.index("function mediaKindLabel("):JS.index("function renderQueue(items")]
    clock = JS[JS.index("function clock("):JS.index("// Format only recognisable dot-separated")]
    render = JS[JS.index("function renderQueue(items"):JS.index("let statusRequest=null")]
    dom = DOM.replace('clock=n=>String(n),mediaKindLabel=x=>x||"",', "")
    assert dom != DOM
    start = JS.index("function appendQueueFacts(")
    facts = JS[start:JS.index("function paintIncoming()", start)]
    setup = r"""
let queuePressed=false,deferredQueue=null,queueRevision=1,queueState=[],queueLimit=100,
    queuePlayingId=null,queueRenderKey=null,pendingQueueAnnouncement=null,queueBulkRemoving=false;
const selectedQueueIds=new Set(),updateQueueBulkControls=()=>{},announceQueueMove=()=>{},paintIncoming=()=>{};
let csrf="guest",stalePage=false,requests=[];
let fetchImpl=async()=>({ok:true,json:async()=>({url:"https://www.youtube.com/watch?v=abcdefghijk"})});
async function fetch(url,options){requests.push([url,options]);return fetchImpl(url,options)}
"""
    checks = r"""
const base={id:"0123456789ab",title:"YouTube video",duration:0,source_kind:"youtube",media_kind:"video"};
renderQueue([base]);
const row=queue.children[0],text=row.children[0],actions=row.children[1];
assert.equal(text.children.length,5);
renderQueue([{...base,title:"Exact title",channel:"Channel",duration:181}]);
assert.equal(queue.children[0],row);assert.equal(row.children[1],actions);
assert.equal(text.children[0].textContent,"Exact title");
assert.match(text.children[1].textContent,/Channel.*3:01/);
assert.equal(text.children.length,5);
renderQueue([{...base,title:"Exact title",channel:"Channel",duration:181,thumbnail:"a".repeat(16)}]);
assert.equal(queue.children[0],row);assert.equal(row.children[1],actions);
assert.equal(text.children[0].textContent,"Exact title");
assert.match(text.children[1].textContent,/Channel.*3:01/);
const image=text.children[5];
assert.equal(image.src,"/api/link-jobs/thumbnail?id="+base.id+"&v="+"a".repeat(16));
assert.equal(image.width,64);assert.equal(image.height,36);
assert.equal(actions.children.length,6);
renderQueue([{...base,title:"Exact title",channel:"New channel",duration:181,thumbnail:"a".repeat(16)}]);
assert.equal(text.children[5],image);assert.match(text.children[1].textContent,/New channel/);
renderQueue([base]);
assert.equal(text.children.length,5);assert.equal(row.dataset.hasThumbnail,"false");
assert.equal(queue.children[0],row);
(async()=>{
  const [watch,reveal]=row.children[2].children[1].children;
  assert.equal(watch.textContent,"Open in YouTube");
  assert.equal(requests.length,0);
  let complete;
  fetchImpl=()=>new Promise(resolve=>{complete=resolve});
  const pending=reveal.click();reveal.click();
  assert.equal(requests.length,1);
  assert.equal(requests[0][0],"/api/link-jobs/watch?queue_id="+base.id+"&format=url");
  assert.equal(requests[0][1].redirect,"error");
  assert.equal(requests[0][1].cache,"no-store");
  renderQueue([{...base,title:"Updated"}]);
  complete({ok:true,json:async()=>({url:"https://www.youtube.com/watch?v=abcdefghijk"})});
  await pending;
  assert.equal(watch.textContent,"https://www.youtube.com/watch?v=abcdefghijk");
  assert.equal(watch.href,"/api/link-jobs/watch?queue_id="+base.id);
  assert.equal(reveal.hidden,true);
  assert.equal(queue.children[0],row);
  clearQueueWatchLinks();
  assert.equal(watch.textContent,"Open in YouTube");
  fetchImpl=async()=>({ok:true,json:async()=>({url:"https://evil.example/private"})});
  await reveal.click();
  assert.equal(watch.textContent,"Open in YouTube");
  assert.equal(reveal.textContent,"Retry link");
  fetchImpl=()=>new Promise(resolve=>{complete=resolve});
  const revoked=reveal.click();csrf="new-session";clearQueueWatchLinks();
  complete({ok:true,json:async()=>({url:"https://www.youtube.com/watch?v=abcdefghijk"})});
  await revoked;
  assert.equal(watch.textContent,"Open in YouTube");
  const removed=reveal.click();renderQueue([]);
  complete({ok:true,json:async()=>({url:"https://www.youtube.com/watch?v=abcdefghijk"})});
  await removed;
  assert.equal(watch.textContent,"Open in YouTube");
})().catch(error=>{console.error(error);process.exitCode=1});
"""
    subprocess.run(["node", "-"], input=dom + setup + labels + clock + render + facts + checks,
                   text=True, check=True, capture_output=True, timeout=60)


def test_compact_queue_spacing_uses_the_existing_four_pixel_token():
    import re
    import portal_page_queue_finish_css
    import ui_tokens

    css = portal_page_queue_finish_css.CSS
    assert ui_tokens.SPACING["xs"] == 4
    assert not re.search(r"(?<![\\w-])(?:gap|padding|margin)(?:-[a-z]+)?:(?:[^;}]* )?(?:4|8|12|16|22)px(?=[ ;}])", css)
    assert "padding:var(--sc-space-xs) var(--sc-space-xs)" in css
    assert "gap:var(--sc-space-xs) var(--sc-space-sm)" in css
    assert "min-width:44px;min-height:44px" in css


@pytest.mark.parametrize("method, path, expected", [
    ("GET", "/api/link-jobs/thumbnail?id=private&v=token", "media"),
    ("HEAD", "/api/link-jobs/thumbnail?id=private", "media"),
    ("GET", "/api/link-jobs/watch?id=private", "action"),
    ("POST", "/api/link-jobs/playback", "action"),
    ("POST", "/api/link-jobs/thumbnail", "other"),
    ("GET", "/api/link-jobs/playback", "other"),
    ("GET", "/api/link-jobs/watch/private", "other"),
])
def test_native_youtube_routes_have_bounded_private_metric_labels(method, path, expected):
    import portal_route_label as labels
    import portal_routing
    import latency_stats

    assert labels.classify(method, path) == expected
    stats = latency_stats.Stats()
    labels.record(stats, "portal.request", method, path, 1)
    assert set(stats.snapshot()["metrics"]) == {"portal.request", "portal.request." + expected}
    assert len(labels.LABELS) <= 8
    assert all(labels.classify(r.method, r.path + ("x" if r.prefix else "")) != "other"
               for r in portal_routing.ROUTES)
