"""The pasted-link queue action keeps a retryable request until the host accepts it."""
from __future__ import annotations

import shutil
import subprocess
import threading
import time
from pathlib import Path

import pytest

import link_acquisition


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js required")
def test_pasted_link_submits_to_up_next_and_retries_same_request_id():
    import portal

    markup = portal._HTML
    start = markup.index("function updateLinkControls(){")
    end = markup.index("function renderLinkJobs(state){", start)
    controls = markup[start:end]
    submit_start = markup.index("if(linkForm&&typeof linkForm.addEventListener", end)
    submit_end = markup.index("let libraryCopySignature=", submit_start)
    submitter = markup[submit_start:submit_end]
    # Keep the real control validation and form submission logic; renderLinkJobs is not needed.
    harness = r"""
const assert=require("node:assert/strict");
class Element {
  constructor(){this.listeners={};this.hidden=false;this.disabled=false;this.value="";this.textContent="";this.open=false;this.attrs={}}
  addEventListener(type,fn){this.listeners[type]=fn}
  setAttribute(key,value){this.attrs[key]=value}
  getAttribute(key){return this.attrs[key]||null}
}
const ids=["linkForm","linkInput","linkSubmit","linkAvailability","linkFeedback","youtubeSearch","youtubeAvailability","magnetSearch","magnetAvailability"];
const elements=Object.fromEntries(ids.map(id=>[id,new Element()]));
const $=id=>elements[id];
const linkForm=$("linkForm");
let linkCapabilities={youtube:true,magnet:true},linkOwnerEnabled={youtube:true},linkLocalPrerequisites={},linkStorageAvailable=true,linkPosting=false,linkAttempt=null;
let calls=[],fail=true,refreshes=0,feedback="";
function showError(_id,message){feedback=message}
async function refresh(){refreshes++}
async function post(path,body){calls.push({path,body});if(fail){fail=false;throw Error("response lost")}return {message:"Download accepted; Up Next updates when ready"}}
"""
    checks = r"""
(async()=>{
  const input=$("linkInput"),button=$("linkSubmit");
  input.value="https://youtu.be/dQw4w9WgXcQ";
  assert.equal(updateLinkControls(),true);assert.equal(button.textContent,"Add YouTube video to Up Next");
  const event={preventDefault(){}};
  await linkForm.listeners.submit(event);
  assert.equal(calls.length,1);assert.equal(calls[0].path,"/api/link-jobs");
  assert.equal(calls[0].body.url,"https://youtu.be/dQw4w9WgXcQ");
  // #9754/#9788: the Magnet button's description must not promise reviewed-only results.
  linkCapabilities={youtube:true,magnet:true,magnet_search:true};updateLinkControls();
  assert.match($("magnetAvailability").textContent,/open films and the addons the host has installed/);
  linkCapabilities={youtube:true,magnet:true};
  assert.match(calls[0].body.request_id,/^link-/);
  assert.equal(input.value,"https://youtu.be/dQw4w9WgXcQ","failed acknowledgement preserves the pasted link");
  assert.match(feedback,/response lost/);
  await linkForm.listeners.submit(event);
  assert.equal(calls[1].body.request_id,calls[0].body.request_id,"retry remains idempotent");
  assert.equal(input.value,"");assert.equal(linkAttempt,null);assert.equal(refreshes,1);
  assert.equal(feedback,"Download accepted; Up Next updates when ready");
  linkCapabilities={youtube:false,magnet:true};input.value="https://youtu.be/dQw4w9WgXcQ";
  // #10581: allowed by the host but no worker yet: the add is sent and waits in Up Next.
  assert.equal(updateLinkControls(),true);assert.match($("linkAvailability").textContent,/waits in Up Next/);
  linkStorageAvailable=null;assert.equal(updateLinkControls(),false,"no job store to keep it in");linkStorageAvailable=true;
  linkOwnerEnabled={youtube:false};
  assert.equal(updateLinkControls(),false,"unavailable source cannot submit");
  assert.equal(button.disabled,true);assert.match($("linkAvailability").textContent,/unavailable in this room/);
  input.value="magnet:?xt=urn:btih:"+"a".repeat(40);
  assert.equal(updateLinkControls(),true);assert.equal(button.textContent,"Add torrent media to Up Next");
  await linkForm.listeners.submit(event);
  assert.equal(calls.length,3);assert.equal(calls[2].body.url,"magnet:?xt=urn:btih:"+"a".repeat(40));
  assert.notEqual(calls[2].body.request_id,calls[0].body.request_id);
  assert.equal(input.value,"");assert.equal(refreshes,2);
  // Native YouTube does not need an acquisition worker or download storage.
  linkCapabilities={youtube:false,magnet:false,youtube_playback:true};linkStorageAvailable=false;
  input.value="https://youtu.be/dQw4w9WgXcQ";
  assert.equal(updateLinkControls(),true);
  assert.match($("linkAvailability").textContent,/no download needed/);
  await linkForm.listeners.submit(event);
  assert.equal(calls.length,4);assert.equal(calls[3].path,"/api/link-jobs/playback");
  assert.equal(calls[3].body.url,"https://youtu.be/dQw4w9WgXcQ");
  assert.equal(input.value,"");assert.equal(refreshes,3);
})().catch(error=>{console.error(error);process.exitCode=1});
"""
    subprocess.run(["node", "-"], input=harness + controls + submitter + checks,
                   text=True, check=True, timeout=30)


class _PastedLinkProvider:
    def __init__(self):
        self.started = threading.Event()
        self.resume = threading.Event()

    def capabilities(self):
        return {"youtube": True, "magnet": True}

    def acquire(self, source, root, stage, progress, cancelled):
        stage("downloading")
        progress(1, 4)
        self.started.set()
        while not self.resume.wait(0.01):
            if cancelled():
                raise link_acquisition.LinkError(409, "Download cancelled.")
        path = root / "pasted.mp4"
        path.write_bytes(b"verified video")
        return path


@pytest.mark.parametrize("url", ["https://youtu.be/dQw4w9WgXcQ", "magnet:?xt=urn:btih:" + "a" * 40],
                         ids=["youtube", "magnet"])
def test_pasted_link_http_becomes_authoritative_queue_row_only_when_ready(url):
    from browser_journeys import Room
    from test_portal import decode, login

    room = Room([])
    provider = _PastedLinkProvider()
    upload_root = Path(room.server.uploads.root)

    def deliver(owner, path):
        return room.app.dispatch("queue_add", {
            "path": str(path), "name": path.name,
            "_portal_source": "link", "_portal_auth_key": owner,
        })

    jobs = link_acquisition.LinkJobs(upload_root / "link_jobs", provider, deliver,
                                     room.server.session_key_active)
    room.server.link_jobs = jobs
    try:
        _, joined, cookie = login(room, name="Pasted link")
        body = {"url": url, "request_id": "paste-browser-1"}
        origin = "http://" + room.host
        status, response, _ = room.request("POST", "/api/link-jobs", body, cookie=cookie,
                                           csrf=joined["csrf"], origin=origin)
        assert status == 202
        assert provider.started.wait(2)
        assert room.app.queue == [], "accepted link request is pending, not yet a committed queue row"
        provider.resume.set()
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and not room.app.queue:
            time.sleep(0.01)
        job_id = decode(response)["id"]
        import os
        assert [os.path.realpath(row) for row in room.app.queue] == [
            os.path.realpath(upload_root / "link_jobs" / job_id / "pasted.mp4")]
        assert room.app.now_playing is None, "queue-only link addition leaves playback alone"
        assert room.app.actions[-1] == "queue_add", "the real queue authority accepted the media"
    finally:
        provider.resume.set()
        jobs.close()
        room.close()


@pytest.mark.skipif(__import__("browser_journeys").OPT_IN is False,
                    reason=__import__("browser_journeys").SKIP_REASON)
@pytest.mark.parametrize("url,source_label", [
    ("https://youtu.be/dQw4w9WgXcQ", "YouTube"),
    ("magnet:?xt=urn:btih:" + "a" * 40, "BitTorrent"),
], ids=["youtube", "magnet"])
def test_pasted_link_pending_row_is_visible_then_becomes_committed_up_next(url, source_label):
    from browser_journeys import Guest, Room, chromium, wait_until

    room = Room([])
    provider = _PastedLinkProvider()
    upload_root = Path(room.server.uploads.root)

    def deliver(owner, path):
        return room.app.dispatch("queue_add", {
            "path": str(path), "name": path.name,
            "_portal_source": "link", "_portal_auth_key": owner,
        })

    jobs = link_acquisition.LinkJobs(upload_root / "link_jobs", provider, deliver,
                                     room.server.session_key_active)
    room.server.link_jobs = jobs
    try:
        with chromium() as browser:
            guest = Guest(browser, room, "Pasted link UI", (390, 844))
            guest.open("queuePanel")
            page = guest.page
            page.locator("#openUploadEntry").click()
            page.locator("#openLinkAcquisition").click()
            page.locator("#linkInput").fill(url)
            add = page.locator("#linkSubmit")
            assert add.is_enabled()
            add.click()
            assert provider.started.wait(2)
            pending = page.locator("#queue li.incoming")
            pending.wait_for(state="visible")
            assert source_label in pending.inner_text()
            assert any(label in pending.inner_text() for label in ("Downloading", "Resolving video", "Resolving torrent"))
            assert room.app.queue == [] and room.app.now_playing is None
            provider.resume.set()
            wait_until(lambda: bool(room.app.queue), "the host to commit the link into Up Next", pump=page)
            page.locator("#queue li.incoming").wait_for(state="detached")
            committed = page.locator("#queue .queue-item:not(.pinned)")
            committed.wait_for(state="visible")
            assert committed.count() == 1, "the pending row was replaced by one committed queue row"
            assert room.app.now_playing is None
            guest.assert_clean()
    finally:
        provider.resume.set()
        jobs.close()
        room.close()


@pytest.mark.parametrize("url", ["https://youtu.be/dQw4w9WgXcQ", "magnet:?xt=urn:btih:" + "a" * 40],
                         ids=["youtube", "magnet"])
def test_pasted_link_expiring_session_cannot_commit_download_to_queue(url):
    from browser_journeys import Room
    from test_portal import login

    room = Room([])
    provider = _PastedLinkProvider()
    upload_root = Path(room.server.uploads.root)
    jobs = link_acquisition.LinkJobs(
        upload_root / "link_jobs", provider,
        lambda owner, path: room.app.dispatch("queue_add", {
            "path": str(path), "name": path.name,
            "_portal_source": "link", "_portal_auth_key": owner,
        }), room.server.session_key_active)
    room.server.link_jobs = jobs
    try:
        _, joined, cookie = login(room, name="Expiring link")
        status, _, _ = room.request(
            "POST", "/api/link-jobs",
            {"url": url, "request_id": "paste-expiry-1"},
            cookie=cookie, csrf=joined["csrf"], origin="http://" + room.host)
        assert status == 202 and provider.started.wait(2)
        owner = room.server._session_key(cookie.split("=", 1)[1])
        room.server._sessions[owner].expiry = 0
        provider.resume.set()
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and jobs.snapshot()[0]["stage"] not in {"cancelled", "failed"}:
            time.sleep(0.01)
        assert jobs.snapshot()[0]["stage"] == "cancelled"
        assert room.app.queue == [] and "queue_add" not in room.app.actions
    finally:
        provider.resume.set()
        jobs.close()
        room.close()


class _MagnetFindProvider(_PastedLinkProvider):
    def __init__(self):
        super().__init__()
        self.queries = []
        self.sources = []

    def magnet_search_available(self):
        return True

    def search_magnets(self, query, cancelled, on_source=None):
        assert not cancelled()
        self.queries.append(query)
        return [{"id": "a" * 40, "title": "Open fixture film", "kind": "film",
                 "source": "Fixture catalogue", "size": 14}]

    def acquire(self, source, root, stage, progress, cancelled):
        self.sources.append(source)
        return super().acquire(source, root, stage, progress, cancelled)


def test_magnet_find_http_result_delivers_one_authoritative_queue_item():
    from browser_journeys import Room
    from test_portal import decode, login

    room = Room([])
    provider = _MagnetFindProvider()
    jobs = link_acquisition.LinkJobs(
        Path(room.server.uploads.root) / "link_jobs", provider,
        lambda owner, path: room.app.dispatch("queue_add", {
            "path": str(path), "name": path.name,
            "_portal_source": "link", "_portal_auth_key": owner,
        }), room.server.session_key_active)
    room.server.link_jobs = jobs
    try:
        _, joined, cookie = login(room, name="Magnet finder")
        origin = "http://" + room.host
        query = {"q": "Open fixture film"}
        route = "/api/search/magnets"
        assert room.request("POST", route, query, cookie=cookie, origin=origin)[0] == 403
        auth = {"cookie": cookie, "csrf": joined["csrf"], "origin": origin}
        status, response, _ = room.request("POST", route, query, **auth)
        assert status == 200
        result = decode(response)["results"][0]
        assert result["id"] == "a" * 40
        assert provider.queries == [query["q"]] and provider.sources == []
        assert room.app.queue == []
        url = "magnet:?xt=urn:btih:" + result["id"]
        body = {"url": url, "request_id": "magnet-find-1"}
        status, response, _ = room.request("POST", "/api/link-jobs", body, **auth)
        assert status == 202 and provider.started.wait(2)
        ident = decode(response)["id"]
        status, response, _ = room.request("POST", "/api/link-jobs", body, **auth)
        assert status == 202 and decode(response)["id"] == ident
        assert room.app.queue == []
        provider.resume.set()
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and not room.app.queue:
            time.sleep(0.01)
        assert len(room.app.queue) == 1
        assert provider.sources == [link_acquisition.parse_link(url)]
        assert room.app.actions.count("queue_add") == 1
        assert room.app.now_playing is None
    finally:
        provider.resume.set()
        jobs.close()
        room.close()


@pytest.mark.skipif(__import__("browser_journeys").OPT_IN is False,
                    reason=__import__("browser_journeys").SKIP_REASON)
def test_magnet_find_browser_result_adds_one_queue_row():
    from browser_journeys import Guest, Room, chromium, wait_until

    room = Room([])
    provider = _MagnetFindProvider()
    jobs = link_acquisition.LinkJobs(
        Path(room.server.uploads.root) / "link_jobs", provider,
        lambda owner, path: room.app.dispatch("queue_add", {
            "path": str(path), "name": path.name,
            "_portal_source": "link", "_portal_auth_key": owner,
        }), room.server.session_key_active)
    room.server.link_jobs = jobs
    try:
        with chromium() as browser:
            guest = Guest(browser, room, "Magnet finder", (390, 844))
            guest.open("findPanel")
            page = guest.page
            page.locator("#findInput").fill("Open fixture film")
            page.locator("#magnetSearch").click()
            result = page.locator("#magnetResults .queue-item").filter(has_text="Open fixture film")
            result.wait_for(state="visible")
            result.get_by_role("button", name="Add to queue").click()
            assert provider.started.wait(2)
            assert room.app.queue == []
            guest.open("queuePanel")
            page.locator("#queue li.incoming").wait_for(state="visible")
            provider.resume.set()
            wait_until(lambda: bool(room.app.queue), "magnet queue commit", pump=page)
            page.locator("#queue li.incoming").wait_for(state="detached")
            assert page.locator("#queue .queue-item:not(.pinned)").count() == 1
            assert room.app.now_playing is None
            assert provider.sources == [link_acquisition.parse_link("magnet:?xt=urn:btih:" + "a" * 40)]
            guest.assert_clean()
    finally:
        provider.resume.set()
        jobs.close()
        room.close()
