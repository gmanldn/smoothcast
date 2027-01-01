"""#413/#414 (local slice): the Find tab contract and queue_add_key."""
from __future__ import annotations

from pathlib import Path
import shutil
import subprocess
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import library_folders as lf
import library_index_v2 as li
import js_slice
import portal
from cast_portal_queue import PortalQueueMixin
from test_room_conformance import RoomHarness


def page() -> str:
    return portal._page().decode("utf-8")


def test_find_section_is_labelled_and_announces_results():
    html = page()
    assert 'id="findInput"' in html and 'for="findInput"' in html
    assert 'id="findStatus" class="muted" role="status" aria-live="polite"' in html
    assert 'href="#findPanel"' in html and 'id="findResults"' in html
    # actions go through the existing authenticated, CSRF-protected post helper
    # and carry the same revision/command fence as every other queue edit (#414)
    assert 'post("/api/action",{action:"queue_add_key",key:it.id,queue_revision:queueRevision,' in html
    assert 'queue_command_id:"qa"+Date.now().toString(36)' in html
    # stale searches are cancelled and typing is debounced
    assert "source.close()" in html and "controller.abort()" in html and "setTimeout(run,120)" in html
    # all result text is inserted with textContent, never innerHTML
    find_js = html.partition('const input=$("findInput")')[2]
    assert find_js
    assert "innerHTML" not in find_js


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_page_script_is_valid_javascript(tmp_path):
    html = page()
    script = html[html.rindex("<script>") + len("<script>"):html.rindex("</script>")]
    path = tmp_path / "page.js"
    path.write_text(script, encoding="utf-8")
    result = subprocess.run(["node", "--check", str(path)], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


class Host(PortalQueueMixin):
    def __init__(self, tmp_path):
        self.lib = tmp_path / "lib"
        self.lib.mkdir()
        (self.lib / "Alien (1979).mkv").write_bytes(b"x" * 64)
        self._library_indexer = li.LibraryIndexer(tmp_path / "i.sqlite3", probe=lambda p: {})
        self._library_indexer.set_folders([lf.LibraryFolder("f_1", str(self.lib), "Films")])
        self._library_indexer.scan_all()
        self.key = next(iter(self._library_indexer.snapshot_page(None)[0]))["content_key"]
        self.queue, self.queue_durations, self.busy = [], {}, False
        self.enqueued = []

    def _enqueue(self, paths):
        self.enqueued += paths
        self.queue += paths


def test_queue_add_key_resolves_inside_the_library_and_enqueues(tmp_path):
    host = Host(tmp_path)
    assert host._portal_queue_action("queue_add_key", {"key": host.key}) == "Added to the queue."
    assert host.enqueued == [str((host.lib / "Alien (1979).mkv").resolve())]


def test_queue_add_key_refuses_unknown_remote_and_escaped_paths(tmp_path):
    host = Host(tmp_path)
    with pytest.raises(portal.PortalRequestError) as unknown:
        host._portal_queue_action("queue_add_key", {"key": "qh:" + "0" * 32})
    assert unknown.value.status == 404 and "asleep" in unknown.value.message
    # a changed index row pointing outside the folder must be refused
    host._library_indexer._conn.execute(
        "UPDATE entries SET rel_path='../../../etc/passwd' WHERE content_key=?", (host.key,))
    host._library_indexer._conn.commit()
    with pytest.raises(portal.PortalRequestError) as escaped:
        host._portal_queue_action("queue_add_key", {"key": host.key})
    assert escaped.value.status == 404 and host.enqueued == []
    # Up Next edits do not own the receiver: a busy transport still accepts the add (#324).
    host.busy = True
    host._library_indexer._conn.execute(
        "UPDATE entries SET rel_path='Alien (1979).mkv' WHERE content_key=?", (host.key,))
    host._library_indexer._conn.commit()
    assert host._portal_queue_action("queue_add_key", {"key": host.key}) == "Added to the queue."
    assert host.enqueued == [str((host.lib / "Alien (1979).mkv").resolve())]


def test_queue_add_key_over_http_validates_key_and_requires_session():
    harness = RoomHarness(count=1)
    try:
        key = "qh:" + "a" * 32
        body = {"action": "queue_add_key", "key": key}
        status, _, _ = harness.request("POST", "/api/action", body)
        assert status in (401, 403)
        guest = harness.login("Alice")
        for bad in ("../etc/passwd", "qh:short", 5, None, "qh:" + "G" * 32):
            status, reply, _ = guest.action({"action": "queue_add_key", "key": bad})
            assert status == 400, bad
        # The add is fenced like every other queue edit: a command ID and the
        # revision the client saw are required before dispatch (#414).
        for missing in ({}, {"queue_revision": 0}, {"queue_command_id": "kq-add-1"}):
            status, _, _ = guest.action({**body, **missing})
            assert status == 400, missing
        command = {**body, "queue_revision": 0, "queue_command_id": "kq-add-1"}
        status, reply, _ = guest.action(command)
        assert status == 202
        assert harness.calls[-1][0] == "queue_add_key" and harness.calls[-1][1]["key"] == key
        # An identical retry replays the receipt without a second enqueue.
        status, replay, _ = guest.action(command)
        assert status == 202 and replay == reply
        assert [action for action, _ in harness.calls].count("queue_add_key") == 1
        # The same command ID carrying different data is refused.
        status, _, _ = guest.action({**command, "key": "qh:" + "b" * 32})
        assert status == 409
    finally:
        harness.close()


def test_play_key_over_http_validates_key_and_routes_through_the_receipt():
    harness = RoomHarness(count=1)
    try:
        key = "qh:" + "a" * 32
        body = {"action": "play_key", "key": key}
        status, _, _ = harness.request("POST", "/api/action", body)
        assert status in (401, 403)
        guest = harness.login("Alice")
        for bad in ("../etc/passwd", "qh:short", 5, None, "qh:" + "G" * 32):
            status, _, _ = guest.action({"action": "play_key", "key": bad})
            assert status == 400, bad
        for missing in ({}, {"queue_revision": 0}, {"queue_command_id": "kq-play-1"}):
            status, _, _ = guest.action({**body, **missing})
            assert status == 400, missing
        command = {**body, "queue_revision": 0, "queue_command_id": "kq-play-1"}
        status, reply, _ = guest.action(command)
        assert status == 202
        assert harness.calls[-1][0] == "play_key" and harness.calls[-1][1]["key"] == key
        status, replay, _ = guest.action(command)
        assert status == 202 and replay == reply
        assert [action for action, _ in harness.calls].count("play_key") == 1
    finally:
        harness.close()


def test_add_button_is_enabled_for_any_online_copy_and_disabled_when_all_are_offline():
    html = page()
    assert 'if(!(it.copies||[]).some(c=>c.online)){add.disabled=true;add.title="Its computer is offline"}' in html
    assert "coming soon" not in html.split('const input=$("findInput")')[1]


def test_find_has_explicit_sources_and_recovery_controls():
    html = page()
    for ident in ("findForm", "findSubmit", "findClear", "findReset", "findEmpty", "findBrowse"):
        assert html.count(f'id="{ident}"') == 1
    assert 'role="search" aria-label="Search shared libraries"' in html
    assert 'id="youtubeSearch" type="button"' in html
    assert 'SmartFind searches shared libraries, configured torrent catalogues and YouTube in parallel' in html
    assert 'input.dispatchEvent(new Event("input"));run()' in html
    assert 'if(ul.children.length)out.append(h,ul)' in html
    assert 'if(current!==generation||csrf!==session)return;' in html
    assert 'No currently available matches. Turn off Available now' in html


def test_shared_library_commands_explicitly_use_canonical_primary_style():
    html = page()
    for markup in (
        'id="findBrowse" data-entry-action="true"',
        'href="#uploadCard" data-entry-action="true"',
        'href="#linkAcquisition" data-entry-action="true"',
        'id="findPlaylistOpen" type="button" data-entry-action="true"',
    ):
        assert markup in html
    renderer = html.split("  function item(it,type){", 1)[1].split("  // Open a playlist file", 1)[0]
    for command in ("play", "add", "go", "all"):
        assert f'{command}.dataset.entryAction="true"' in renderer
    assert renderer.count('go.dataset.entryAction="true"') == 2
    assert 'choice.className="tiny secondary"' in renderer


def test_find_open_torrents_are_explicit_and_use_existing_acquisition():
    html = page()
    for ident in ("magnetSearch", "magnetResultsPanel"):
        assert html.count(f'id="{ident}"') == 1
    assert '<p id="magnetSearchStatus" class="sr-only" role="status" aria-live="polite">' in html
    assert html.index('id="magnetLiveSummary"') < html.index('id="magnetResults"')
    assert "Manual website searches" not in html and "magnetSearchLinks" not in html   # addons replaced them (#9462)
    assert 'id="magnetAuto"' not in html
    assert 'sc_magnet_fallback' not in html
    assert 'id="findSubmit" data-entry-action="true" aria-describedby="smartFindHint">SmartFind</button>' in html
    # Owner order (#10131): library, Magnet, YouTube; the two sources are compact pills.
    assert html.index('id="findInput"') < html.index('id="findSubmit"') < html.index('id="magnetSearch"') < html.index('id="youtubeSearch"')
    assert 'id="youtubeSearch" type="button" class="tiny secondary" aria-describedby=' in html
    assert 'id="magnetSearch" type="button" class="tiny secondary" aria-describedby=' in html
    assert html.count('input.addEventListener("sc-find-external",request)') == 2
    assert 'sc-youtube-miss' not in html and 'sc-local-miss' not in html
    assert 'input.dispatchEvent(new Event("sc-find-external"))' in html
    assert 'postMagnetStream(job.kind?{q:job.q,kind:job.kind}:{q:job.q}' in html
    assert 'url:"magnet:?xt=urn:btih:"+result.id' in html
    assert 'job.generation===generation&&csrf===job.session' in html


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js required")
def test_explicit_smartfind_completion_once_and_magnet_cascade():
    html = page()
    source = js_slice.functions(html, "submitFind")
    harness = r"""
const assert=require("node:assert/strict");
let csrf="paired",events=[],local=0,kind="film",availableOnly=true;
const input={value:"Open film",dispatchEvent:e=>events.push(e.type)};
function run(){events.push("local");local++}
"""
    checks = r"""
submitFind();
assert.deepEqual(events,["sc-find-submit","sc-find-external","local"]);
events=[];submitFind();assert.deepEqual(events,["sc-find-submit","sc-find-external","local"]);
for(const q of ["Open film: The sequel","A second: An example: Part two","The Artist: A story"]){
  input.value=q;events=[];submitFind();
  assert.deepEqual(events,["sc-find-submit","sc-find-external","local"],q);
}
for(const q of ["", "ab", "artist:local","Kind:film Open film",'artist:"Local person"',
  "album:private","year:1990s","on:bedroom","creator:local","https://example.invalid/private",
  "C:\\private\\film.mkv","magnet:?xt=urn:btih:example","mailto:name@example.invalid"]){
  input.value=q;events=[];submitFind();
  assert.deepEqual(events,["sc-find-submit","local"],q);
}
input.value="Other film";csrf="";events=[];submitFind();
assert.deepEqual(events,["sc-find-submit","local"]);
assert.equal(local,19);
"""
    subprocess.run(["node", "-"], input=harness + source + checks,
                   text=True, check=True, timeout=30)


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js required")
def test_explicit_find_youtube_then_magnet_on_hit_empty_failure_or_unavailable():
    html = page()
    start = html.index('(()=>{\n  const input=$("findInput"),search=$("youtubeSearch")')
    end = html.index('// #591:', start)
    source = html[start:end]
    harness = r"""
const assert=require("node:assert/strict");
class Element {
  constructor(){this.listeners={};this.children=[];this.dataset={};this.value="Open film";this.checked=false;this.textContent="Unavailable"}
  addEventListener(type,fn){(this.listeners[type]??=[]).push(fn)}
  dispatchEvent(e){for(const fn of this.listeners[e.type]||[])fn(e)}
  replaceChildren(){this.children=[]} append(...children){this.children.push(...children)} before(){}
  setAttribute(){} focus(){}
  contains(node){return this===node||this.children.some(child=>child.contains(node))}
  querySelectorAll(selector){return this.children.flatMap(child=>[...(selector==="."+child.className?[child]:[]),...child.querySelectorAll(selector)])}
}
const elements={},$=id=>elements[id]??=new Element();
const created=[],document={createElement:()=>{const element=new Element();created.push(element);return element}};
const localStorage={getItem:()=>null,setItem(){}};
let csrf="paired",youtubeSearchBusy=false,linkCapabilities={youtube_search:true,magnet_search:true};
const linkWaitsForWorker=()=>false;
let linkStorageAvailable=true, calls=[],mode="empty",resolveOld,resolveMagnetStream,staleSource,streamSignal;
let submissions=[],admission="reject",resolveSubmission,refreshes=0;
const updateLinkControls=()=>{},clock=()=>"",refresh=()=>{refreshes++};
async function post(url,body){
  const {q}=body;
  if(url==="/api/link-jobs"){
    submissions.push(body);
    if(admission==="reject")throw Error("Worker unavailable");
    return new Promise(resolve=>{resolveSubmission=resolve});
  }
  calls.push([url,q]);
  if(url.endsWith("youtube")){
    if(mode==="error")throw Error("provider failed");
    if(mode==="hit")return {results:[{id:"abcdefghijk"}]};
    if(mode==="delay")return new Promise(resolve=>{resolveOld=resolve});
  }
  return {results:[{id:"a".repeat(40),title:"Open film",kind:"film"}],
          ...(url.endsWith("magnets")&&mode==="error"?{incomplete:true}:{})};
}
async function postMagnetStream(body,signal,onSource){
  if(mode==="delayed-stream"){
    streamSignal=signal;staleSource=onSource;
    return new Promise(resolve=>{resolveMagnetStream=resolve});
  }
  calls.push(["/api/search/magnets",body.q]);
  onSource({results:[{id:"a".repeat(40),title:"Open film",kind:"film",source:"Fixture Streams"}]});
  return {results:[{id:"a".repeat(40),title:"Open film",kind:"film",source:"Fixture Streams"}],
          ...(mode==="error"?{incomplete:true}:{}),
          ...(mode==="held"?{incomplete:true,discovery_error:"Magnet search is busy. Try again shortly."}:{})};
}
const input=$("findInput"),tick=()=>new Promise(resolve=>setImmediate(resolve));
const copiedMagnets=[];async function copyField(field){copiedMagnets.push(field.value);return true}
const event=type=>input.dispatchEvent(new Event(type));
"""
    checks = r"""
(async()=>{
  event("input");await tick();assert.deepEqual(calls,[]);
  event("sc-find-submit");event("sc-find-external");await tick();
  assert.deepEqual(calls.map(c=>c[0]),["/api/search/youtube","/api/search/magnets"]);
  assert.equal($("magnetResults").querySelectorAll(".queue-item").length,1);
  mode="held";event("sc-find-submit");event("sc-find-external");await tick();
  assert.match($("magnetSearchStatus").textContent,/^1 magnet result\. .*Incomplete search: Magnet search is busy/);
  for(const next of ["hit","error","unavailable"]){
    calls=[];mode=next;linkCapabilities.youtube_search=next!=="unavailable";
    event("sc-find-submit");event("sc-find-external");await tick();
    const expected=next==="unavailable"?["/api/search/magnets"]:["/api/search/youtube","/api/search/magnets"];
    assert.deepEqual(calls.map(c=>c[0]),expected);
    if(next==="error")assert.match($("magnetSearchStatus").textContent,/Incomplete search: one of the addons did not answer/);
    if(next==="unavailable")assert.doesNotMatch($("magnetSearchStatus").textContent,/Incomplete search/);
    if(next==="hit"){
      assert.equal($("youtubeResults").children.length,1);
      const add=$("youtubeResults").children[0].children[1].children[0];
      linkCapabilities.youtube=false;linkStorageAvailable=false;
      add.dispatchEvent(new Event("click"));await tick();
      assert.equal(submissions.length,1);
      assert.equal(submissions[0].url,"https://www.youtube.com/watch?v=abcdefghijk");
      assert.equal($("youtubeSearchStatus").textContent,"Worker unavailable");
      assert.equal(add.disabled,false);
      assert.equal(add.textContent,"Retry add to Up Next");
      admission="accept";
      add.dispatchEvent(new Event("click"));add.dispatchEvent(new Event("click"));
      assert.equal(submissions.length,2);
      assert.equal(submissions[0].request_id,submissions[1].request_id);
      assert.equal(add.disabled,true);
      resolveSubmission({message:"Accepted"});await tick();
      assert.equal(add.textContent,"Download requested");
      assert.equal($("youtubeSearchStatus").textContent,"Accepted");
      assert.equal(refreshes,1);
      linkStorageAvailable=true;
      assert.equal($("magnetResults").querySelectorAll(".queue-item").length,1);
    }
  }
  calls=[];mode="delay";linkCapabilities.youtube_search=true;resolveOld=undefined;
  event("sc-find-submit");event("sc-find-external");await tick();
  assert.deepEqual(calls,[["/api/search/youtube","Open film"],["/api/search/magnets","Open film"]]);
  assert.equal(typeof resolveOld,"function");
  input.value="Another film";event("input");event("sc-find-submit");event("sc-find-external");
  mode="empty";resolveOld({results:[]});await tick();await tick();
  assert.deepEqual(calls,[["/api/search/youtube","Open film"],["/api/search/magnets","Open film"],["/api/search/magnets","Another film"],["/api/search/youtube","Another film"]]);
  linkCapabilities.youtube_search=false;mode="delayed-stream";event("sc-find-external");await tick();
  assert.equal(typeof staleSource,"function");
  staleSource({results:[{id:"c".repeat(40),title:"First streamed result"}]});
  assert.match($("magnetSearchStatus").textContent,/1 result found/,"progress is announced while later sources are still pending");
  const progressiveList=created.find(element=>element.className.includes("find-progress-results"));
  assert.equal(progressiveList.children.length,1);
  const sameRow=progressiveList.children[0];
  staleSource({results:[{id:"c".repeat(40),title:"First streamed result"}]});
  assert.equal(progressiveList.children.length,1,"repeated source event must not duplicate a row");
  assert.equal(progressiveList.children[0],sameRow,"do not replace a streamed row");
  const firstCopy=progressiveList.children[0].children[1].children[0];
  assert.deepEqual(progressiveList.children[0].children[1].children.map(button=>button.textContent),["Copy magnet"],
    "a row still arriving can be copied, never queued or cast");
  firstCopy.dispatchEvent(new Event("click"));await tick();
  assert.deepEqual(copiedMagnets,["magnet:?xt=urn:btih:"+"c".repeat(40)]);
  assert.equal(firstCopy.textContent,"Copied");
  staleSource({results:Array.from({length:50},(_,i)=>({id:i.toString(16).padStart(40,"0"),title:"Fixture "+i}))});
  const budget=50-$("magnetResults").querySelectorAll(".queue-item").length;
  assert.equal(progressiveList.children.length,budget,"previous and incoming rows share one cap");
  staleSource({results:[{id:"c".repeat(40),title:"Updated existing row"},{id:"not-a-hash",title:"Invalid"}]});
  assert.equal(progressiveList.children.length,budget);
  assert.equal(progressiveList.children[0]._title.textContent,"Updated existing row");
  input.value="Replacement query";event("input");
  firstCopy.dispatchEvent(new Event("click"));await tick();
  assert.equal(copiedMagnets.length,1,"superseded rows cannot copy");
  assert.equal(streamSignal.aborted,true,"superseded stream is cancelled");
  staleSource({results:[{id:"c".repeat(40),title:"Stale result"}]});
  assert.equal(progressiveList.children.length,0,"supersession clears partial results and the old stream cannot repaint them");
  resolveMagnetStream({results:[]});await tick();await tick();
})().catch(err=>{console.error(err);process.exitCode=1});
"""
    subprocess.run(["node", "-"], input=harness + source + checks,
                   text=True, check=True, timeout=30)


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js required")
def test_magnet_stream_parser_handles_chunked_source_and_final_events():
    html = page()
    start = html.index("async function postMagnetStream(body,signal,onSource,repeat=false){")
    end = html.index("\n}\n", start) + 2
    source = html[start:end]
    harness = r"""
const assert=require("node:assert/strict");
let stalePage=false,csrf="paired",clientHeaders={"X-SmoothCast-Client-Build":"build"};
const STALE_PAGE_COPY="stale",FAILED_REQUEST_COPY="failed";
let rateDelayUntil=0;
const retryAfterSeconds=()=>1,waitCopy=()=>"wait";
let observed,streamError=false;
async function fetch(url,options){
  observed={url,options};
  const chunks=streamError?[
    "event: source\ndata: {\"source\":\"archive\",\"results\":[{\"id\":\"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa\"}]}\n\n",
    "event: error\ndata: {\"status\":503,\"error\":\"WebTorrent is unavailable.\"}\n\n"
  ]:[
    "event: source\ndata: {\"source\":\"archive\",\"results\":[",
    "{\"id\":\"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa\"}]}\n\n",
    "event: final\ndata: {\"results\":[{\"id\":\"bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb\"}]}\n\nevent: done\ndata: {}\n\n"
  ];
  let index=0;
  return {ok:true,body:{getReader:()=>({read:async()=>index<chunks.length
    ?{done:false,value:new TextEncoder().encode(chunks[index++])}:{done:true}})}};
}
"""
    checks = r"""
(async()=>{
  const events=[];
  const result=await postMagnetStream({q:"Open film"},"abort-controller",payload=>events.push(payload));
  assert.equal(observed.url,"/api/search/magnets/stream");
  assert.equal(observed.options.method,"POST");
  assert.equal(observed.options.credentials,"same-origin");
  assert.equal(observed.options.signal,"abort-controller");
  assert.equal(observed.options.headers["X-CSRF-Token"],"paired");
  assert.equal(events.length,1);
  assert.equal(events[0].source,"archive");
  assert.equal(result.results[0].id,"b".repeat(40));
  streamError=true;const partial=[];
  await assert.rejects(postMagnetStream({q:"Open film"},"abort-controller",payload=>partial.push(payload)),/WebTorrent is unavailable/);
  assert.equal(partial.length,1,"a later source failure keeps earlier source events available to the view");
})().catch(error=>{console.error(error);process.exitCode=1});
"""
    subprocess.run(["node", "-"], input=harness + source + checks,
                   text=True, check=True, timeout=30)


def test_magnets_are_copyable_without_acquisition_worker():
    html = page()
    assert 'copy.textContent="Copy magnet"' in html
    assert 'link.value="magnet:?xt=urn:btih:"+result.id' in html
    # #8950: copying goes through the shared helper, which also works over plain http.
    assert 'await copyField(link)' in html
    assert 'navigator.clipboard.writeText(field.value)' in html
    assert 'document.execCommand("copy")' in html
    assert "no qualified download worker available" in html
    assert 'field.hidden=false;field.focus();field.select()' in html


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js required")
def test_book_rows_are_copy_only_and_media_rows_keep_their_actions():
    """#7985: a discovery-only book never offers Add/Cast or selection."""
    html = page()
    start = html.index('(()=>{\n  const input=$("findInput"),button=$("magnetSearch")')
    end = html.index("\n})();", start) + len("\n})();")
    source = html[start:end]
    harness = FIND_HARNESS + r"""
postMagnetStream=async()=>({results:[
  {id:"a".repeat(40),title:"The Green Book",kind:"book",source:"Internet Archive books",format:"EPUB",size:2097152,discovery_only:true},
  {id:"b".repeat(40),title:"Open film",kind:"film",source:"Internet Archive",duration:90}]});
"""
    checks = r"""
(async()=>{
  search.listeners.click[0]();
  let tries=0;while(!out.querySelectorAll(".queue-item").length&&tries++<200)await new Promise(resolve=>setImmediate(resolve));
  const rows=out.querySelectorAll(".queue-item");
  assert.equal(rows.length,2,"both results render");
  const book=rows.find(row=>row.children[0].children[0].textContent==="The Green Book");
  const film=rows.find(row=>row.children[0].children[0].textContent==="Open film");
  assert.ok(book&&film,"book and film rows are distinguishable");
  assert.deepEqual(book.children[1].children.map(b=>b.textContent),["Copy magnet"],"a book offers only copying");
  assert.match(book.children[0].children[1].textContent,/Discovery only/,"the row states book downloads are unsupported");
  assert.equal(book.castNow,undefined,"no cast intent is bound to a document");
  assert.equal(book.children.length,2,"no selection checkbox on a copy-only row");
  assert.deepEqual(film.children[1].children.map(b=>b.textContent),["Add to queue","Copy magnet","Cast now"],"media rows keep every action");
  assert.equal(film.children.length,3,"media rows keep their checkbox");
})().catch(error=>{console.error(error);process.exitCode=1});
"""
    subprocess.run(["node", "-"], input=harness + source + checks,
                   text=True, check=True, timeout=30)
    # The page ships the copy-only discovery contract for book rows (#7985).
    assert "Discovery only; book downloads are not supported yet" in html


FIND_HARNESS = r"""
const assert=require("node:assert/strict");
class Element {
  constructor(){this.listeners={};this.children=[];this.dataset={};this.value="Open film";this.checked=false;this.hidden=false;this.textContent="";this.className="";this.attrs={};this.parentNode=null}
  addEventListener(type,fn){(this.listeners[type]??=[]).push(fn)}
  dispatchEvent(e){for(const fn of this.listeners[e.type]||[])fn(e)}
  append(...children){for(const child of children){child.parentNode?.remove(child);child.parentNode=this;this.children.push(child)}}
  replaceChildren(...children){for(const child of this.children)child.parentNode=null;this.children=[];this.append(...children)}
  remove(child){this.children=this.children.filter(item=>item!==child);if(child)child.parentNode=null}
  setAttribute(k,v){this.attrs[k]=v}
  contains(node){return this===node||this.children.some(child=>child.contains(node))}
  querySelectorAll(selector){return this.children.flatMap(child=>[...(selector==="."+child.className?[child]:[]),...child.querySelectorAll(selector)])}
}
const elements={},$=id=>elements[id]??=new Element();
const document={createElement:()=>new Element(),activeElement:null};
const input=$("findInput"),search=$("magnetSearch"),panel=$("magnetResultsPanel"),status=$("magnetSearchStatus"),out=$("magnetResults");
let csrf="paired",linkCapabilities={magnet_search:true,magnet:true},linkStorageAvailable=true,calls=[],fail=true,refreshes=0;
let waitsForWorker=false;const linkWaitsForWorker=()=>waitsForWorker;
const clock=()=>"90 seconds",groupOpen={},kindFilter="",lastStatus="",staleNote="";
// Harvest follow-ups (#9183) wait up to minutes: record them so a test fires them itself.
const timers=[],setTimeout=(fn,ms)=>timers.push({fn,ms}),clearTimeout=()=>{};
async function refresh(){refreshes++}
async function post(url,body){calls.push({url,body});if(fail){fail=false;throw Error("response lost")}return {message:"Download accepted; Up Next updates when ready"}}
async function postMagnetStream(){return {results:[{id:"a".repeat(40),title:"Open film",kind:"film",source:"Internet Archive",duration:90}]}}
"""


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js required")
def test_magnet_find_add_retries_the_same_up_next_request_without_consent():
    html = page()
    start = html.index('(()=>{\n  const input=$("findInput"),button=$("magnetSearch")')
    end = html.index("\n})();", start) + len("\n})();")
    source = html[start:end]
    harness = FIND_HARNESS
    checks = r"""
(async()=>{
  search.listeners.click[0]();await new Promise(resolve=>setImmediate(resolve));
  const row=out.querySelectorAll(".queue-item")[0];assert.ok(row,"Find shows a magnet result");
  const add=row.children[1].children[0];assert.equal(add.textContent,"Add to queue");
  linkCapabilities.magnet=false;linkStorageAvailable=false;
  await add.listeners.click[0]();assert.equal(add.disabled,false,"failed acknowledgement leaves a retry action");
  assert.equal(status.textContent,"response lost");
  await Promise.all([add.listeners.click[0](),add.listeners.click[0]()]);
  assert.equal(calls.filter(c=>c.url==="/api/link-jobs").length,2);
  const [first,retry]=calls.filter(c=>c.url==="/api/link-jobs");
  assert.equal(first.body.url,"magnet:?xt=urn:btih:"+"a".repeat(40));
  assert.equal(first.body.request_id,retry.body.request_id,"retry preserves idempotency");
  assert.equal(Object.hasOwn(first.body,"authorised"),false);
  assert.equal(add.textContent,"Download requested");assert.equal(refreshes,1);
})().catch(error=>{console.error(error);process.exitCode=1});
"""
    subprocess.run(["node", "-"], input=harness + source + checks,
                   text=True, check=True, timeout=30)


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js required")
@pytest.mark.parametrize("allowed", [True, False])
def test_find_add_without_a_worker_waits_only_where_the_host_allows_magnets(allowed):
    """#10581: Add makes a waiting row; Cast now stays off; searching alone sends nothing."""
    _check_find(r"""
fail=false;linkCapabilities.magnet=false;waitsForWorker=%s;
post=async(url,body)=>{calls.push({url,body});return {message:"Saved in Up Next. Waiting for a download worker."}};
//SOURCE
(async()=>{
  search.listeners.click[0]();await new Promise(resolve=>setImmediate(resolve));
  assert.equal(calls.length,0,"a search never adds anything");
  const buttons=out.querySelectorAll(".queue-item")[0].children[1].children;
  const add=buttons.find(b=>/^(Add|Download)/.test(b.textContent)),cast=buttons.find(b=>b.textContent==="Cast now");
  assert.equal(cast.disabled,true);
  assert.equal(add.disabled,!waitsForWorker);
  if(!waitsForWorker){assert.match(add.title,/copy the magnet instead/);await add.listeners.click[0]();assert.equal(calls.length,0);return}
  assert.match(add.title,/Waits in Up Next/);
  await add.listeners.click[0]();
  assert.deepEqual(calls.map(c=>[c.url,c.body.url]),[["/api/link-jobs","magnet:?xt=urn:btih:"+"a".repeat(40)]]);
  assert.equal(Object.hasOwn(calls[0].body,"cast_when_ready"),false);
  assert.equal(add.textContent,"Waiting in Up Next");assert.equal(cast.disabled,true);
  assert.equal(status.textContent,"Saved in Up Next. Waiting for a download worker.");
})().catch(error=>{console.error(error);process.exitCode=1});
""" % ("true" if allowed else "false"))


def _check_find(script: str) -> None:
    html = page()
    start = html.index('(()=>{\n  const input=$("findInput"),button=$("magnetSearch")')
    end = html.index("\n})();", start) + len("\n})();")
    subprocess.run(["node", "-"], input=FIND_HARNESS + script.replace("//SOURCE", html[start:end]),
                   text=True, check=True, timeout=30)


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js required")
def test_search_dropped_by_a_restart_rejoins_and_shows_results():
    _check_find(r"""
let sent=0,rejoined=0;
postMagnetStream=async()=>{if(++sent===1)throw Object.assign(Error("Session expired"),{status:401});
  return {results:[{id:"a".repeat(40),title:"Open film",kind:"film",source:"Internet Archive",duration:90}]}};
async function rejoinForSearch(){rejoined++;csrf="rejoined";return true}
//SOURCE
(async()=>{
  search.listeners.click[0]();for(let i=0;i<5;i++)await new Promise(resolve=>setImmediate(resolve));
  assert.equal(rejoined,1);assert.equal(sent,2);
  assert.equal(out.querySelectorAll(".queue-item").length,1);
  assert.doesNotMatch(status.textContent,/Rejoining|Session expired/);
})().catch(error=>{console.error(error);process.exitCode=1});
""")


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js required")
def test_title_named_with_extra_words_is_searched_for_downloads():
    _check_find(r"""
const sent=[];
postMagnetStream=async body=>{sent.push(body.q);return sent.length===1
  ?{results:[],works:[{kind:"film",title:"Open film",year:2009,match_rank:0},
                      {kind:"film",title:"The Open Film",year:1991,match_rank:0}]}
  :{results:[{id:"a".repeat(40),title:"Open film",kind:"film",source:"Internet Archive",duration:90}],
    works:[{kind:"film",title:"Open film",year:1991,match_rank:2}]}};
//SOURCE
(async()=>{
  input.value="open film kevin";
  search.listeners.click[0]();for(let i=0;i<5;i++)await new Promise(resolve=>setImmediate(resolve));
  assert.deepEqual(sent,["open film kevin","Open film"]);
  assert.equal(input.value,"Open film");
  assert.match(status.textContent,/Showing downloads for “Open film”, matched from “open film kevin”/);
})().catch(error=>{console.error(error);process.exitCode=1});
""")


def test_find_play_button_sends_play_key_and_shows_server_message():
    html = page()
    assert 'play.textContent="Play"' in html
    # #5291: Play needs the confirmed device target, so the request carries cast_target.
    assert 'const target=await confirmDeviceTarget(session);' in html
    assert 'action:"play_key",cast_target:target,key:it.id' in html
    assert 'if(!target){feedback.textContent="Device playback not requested.";return}' in html
    assert 'feedback.textContent=err.message||"Could not play media. Retry."' in html
    assert 'a.append(play,add)' in html
    assert 'if(!(it.copies||[]).some(c=>c.online)){play.disabled=true' in html


def test_activity_describes_and_classifies_play_key():
    html = page()
    assert 'play_key:"played"+q+" from search"' in html
    # Not a queue_ action, so the Playback filter (not Queue) matches it.
    assert 'a.startsWith("queue_")' in html


def test_find_kind_chip_shows_reason_and_overrides_in_session_only():
    """#8070: chip + change menu, override sent as `kind`, never persisted."""
    html = page()
    assert 'const kindNames={show:"TV show",film:"Film",music:"Music",book:"Book",unknown:"Not sure"}' in html
    assert 'kindChip.title=typeof c.reason==="string"?c.reason:""' in html
    assert 'kindChip.setAttribute("aria-label","Identified as "' in html
    assert 'kindChip.setAttribute("aria-haspopup","true")' in html
    assert 'event.key==="Escape"' in html and 'event.key==="ArrowDown"' in html
    assert 'postMagnetStream(job.kind?{q:job.q,kind:job.kind}:{q:job.q}' in html
    assert 'showKind(response.classification)' in html
    assert 'pending={q,session,generation:current,kind:kindOverride}' in html
    assert 'function syncKindSession(session){if(kindSession!==session){kindSession=session;kindOverride=""' in html
    start = html.index("let kindOverride")
    end = html.index("async function drain", start)
    assert "localStorage" not in html[start:end] and "sessionStorage" not in html[start:end]
    assert ".find-kind-chip" in html


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js required")
def test_related_results_do_not_masquerade_as_matching_work():
    html = page()
    start = html.index("  const groupKind=result=>")
    source = html[start:html.index("  function boundedMagnetRows", start)]
    checks = r"""
const assert=require("node:assert/strict");
const kindNames={film:"Film",show:"TV show",book:"Book",music:"Music"};
assert.equal(groupKind({kind:"film",title_match_rank:0}),"related");
assert.equal(groupKind({kind:"film",title_match_rank:2}),"film");
assert.equal(groupKind({kind:"show",title_match_rank:1}),"show");
assert.equal(groupKind({kind:"unknown"}),"other");
assert.equal(workSummary({title:"Example Film",kind:"film",year:2020,runtime:5400}),
             "Identified work: Example Film (2020) · Film · 90 min (catalogue estimate). ");
assert.equal(workSummary({title:"",kind:"film"}),"");
assert.equal(workSummary(null),"");
"""
    subprocess.run(["node", "-"], input=source + checks, text=True, check=True, timeout=30)
    assert 'box.open=groupOpen[kind]??(kind!=="related")' in html
    assert 'matched+relatedOnly' in html
    assert 'summary.textContent=workSummary(response?.work)' in html


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js required")
def test_addon_outage_marks_previous_rows_stale_and_reports_failure():
    html = page()
    retain = js_slice.functions(html, "retainUnavailableRows")
    coverage = js_slice.functions(html, "coverageNote")
    checks = r"""
const assert=require("node:assert/strict");
const magnetResultLimit=50;
const row={remove(){throw Error("a shown row should survive an addon outage")}};
const entry={row,kind:"film",meta:{},freshMeta:"Original observation"};
const rows=new Map([["a",entry]]),seen=new Set(),groups={film:[]};
const response={discovery_error:"Magnet discovery could not complete. Try again."};
assert.equal(retainUnavailableRows(rows,seen,groups,response),1);
assert.equal(groups.film[0],row);
assert.match(entry.meta.textContent,/Previous result; seed count not refreshed/);
assert.match(coverageNote(response),/Incomplete search/);
assert.equal(coverageNote({}),"");
const partial=coverageNote({incomplete:true});
assert.match(partial,/one of the addons did not answer. The others may have more results/);
for(const reason of ["Magnet search is busy. Try again shortly.","Your addons did not answer. Try again shortly."]){
  assert.equal(coverageNote({incomplete:true,discovery_error:reason}),"Incomplete search: "+reason);
}
"""
    subprocess.run(["node", "-"], input=retain + coverage + checks,
                   text=True, check=True, timeout=30)
    assert 'response.discovery_error&&!results.length?"No fresh results."' in html


def test_find_header_is_one_field_with_clear_info_and_smartfind():
    """#10131: SmartFind and Clear are the only header buttons; the rest fold in."""
    html = page()
    start = html.index('<div class="find-field">')
    field = html[start:html.index("</form>", start)]
    order = [field.index(f'id="{ident}"') for ident in ("findInput", "findClear", "findSubmit")]
    assert order == sorted(order) and field.count("<button") == 2
    assert 'id="findClear" type="button" class="find-icon" aria-label="Clear search and filters" title="Clear (Esc)" hidden>' in field
    assert '<label for="findInput" class="sr-only">' in html
    assert "find-sources" not in html[html.index('id="findPanel"'):html.index('id="peoplePanel"')]
    pills = html[html.index('<div class="find-pills">'):html.index('id="magnetAvailability"')]
    assert pills.index('id="findSourcePills"') < pills.index('id="magnetSearch"') < pills.index('id="youtubeSearch"') < pills.index('id="findChips"') < pills.index('id="findInfo"')
    assert 'id="findInfo" type="button" class="find-icon" aria-label="Online sources and what SmartFind sends" aria-expanded="false" aria-controls="findInfoPop">' in pills
    # The popover holds the two source choices and the privacy note (#10133).
    popover = pills[pills.index('<div id="findInfoPop" class="find-popover" hidden>'):]
    assert popover.index('id="findUseMagnet" type="checkbox" checked') < popover.index('id="findUseYoutube" type="checkbox" checked') < popover.index('<p id="smartFindHint" class="field-hint">')
    assert 'aria-pressed="true">Magnet</button>' in pills and 'aria-pressed="true">YouTube</button>' in pills


def test_find_result_sections_run_library_magnet_youtube():
    html = page()
    order = [html.index(f'id="{ident}"') for ident in ("findResults", "magnetResultsPanel", "youtubeResultsPanel", "findOnlineOffers")]
    assert order == sorted(order)


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js required")
def test_magnet_setup_summary_distinguishes_missing_addon_from_empty_and_partial():
    html = page()
    source = js_slice.functions(html, "needsStreamAddon", "magnetSummary")
    checks = r"""
const assert=require("node:assert/strict");
const setup="No addon that lists torrents is installed. The host can add one in Settings, under Addons.";
assert.equal(needsStreamAddon(setup),true);
for(const other of [null,"Your addons did not answer. Try again shortly.","Magnet search is busy. Try again shortly."]){
  assert.equal(needsStreamAddon(other),false);
}
assert.equal(magnetSummary(0,0,true,true),"No reviewed built-in match · No enabled torrent-listing addon");
assert.equal(magnetSummary(0,0,true,true,true),"Open films switched off · No enabled torrent-listing addon");
assert.equal(magnetSummary(0,0,false,false),"No magnets found");
assert.equal(magnetSummary(0,0,true,false),"No magnets found · Search incomplete");
assert.equal(magnetSummary(0,2,false,false),"No magnets match this filter");
assert.equal(magnetSummary(1,1,true,true),"1 magnet result · Search incomplete");
"""
    subprocess.run(["node", "-"], input=source + checks, text=True, check=True, timeout=30)
    assert 'magnetSetupNeeded=needsStreamAddon(response.discovery_error)' in html
    assert 'magnetSetupNeeded=needsStreamAddon(message)' in html
    assert 'magnetSetupNeeded=false;addonHint("");' in html


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js required")
def test_magnet_coverage_is_explicit_bounded_and_legacy_compatible():
    html = page()
    source = js_slice.functions(html, "magnetCoverageNote")
    checks = r"""
const assert=require("node:assert/strict");
assert.equal(magnetCoverageNote(undefined),"");
assert.equal(magnetCoverageNote({webtorrent:"not_applicable",addons:"not_configured"}),
 "Open films: no matching title · Addons: not configured");
assert.equal(magnetCoverageNote({webtorrent:"incomplete",addons:"partial"}),
 "Open films: incomplete · Addons: partial");
assert.equal(magnetCoverageNote({webtorrent:"cached",addons:"searched",secret:"private"}),
 "Open films: cached · Addons: checked");
assert.equal(magnetCoverageNote({webtorrent:"not_searched",addons:"constructor"}),"Open films: not checked");
assert.equal(magnetCoverageNote({webtorrent:"switched_off",addons:"searched"}),"Open films: switched off · Addons: checked");
for(const [state,label] of [["no_title_lookup","none enabled can look up this title"],["not_applicable","no matching title"],
  ["no_torrent_lookup","none enabled lists torrents for this kind of title"],["no_torrents","answered, no torrents listed"]])
  assert.equal(magnetCoverageNote({addons:state}),"Addons: "+label);
"""
    subprocess.run(["node", "-"], input=source + checks, text=True, check=True, timeout=30)


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js required")
def test_the_host_s_addon_counts_and_next_step_promise_only_what_test_checks():
    """#10463: Test reads a manifest, so it cannot show which addon left a search unanswered."""
    source = js_slice.functions(page(), "addonAttemptsNote")
    checks = r"""
const assert=require("node:assert/strict");
const made={addons:2,title_lookups:1,title_answers:1,torrent_lookups:2,torrent_answers:1};
const counts="2 addons on · Title lookups answered: 1 of 1 · Torrent lists answered: 1 of 2";
for(const bad of [undefined,null,"x",{},{...made,addons:-1},{...made,torrent_answers:"1"}])assert.equal(addonAttemptsNote(bad,"partial"),"");
assert.equal(addonAttemptsNote(made,"searched"),counts);
assert.equal(addonAttemptsNote(made,"constructor"),counts);
for(const state of ["partial","incomplete"])
  assert.equal(addonAttemptsNote(made,state),counts+". Try again shortly. Test in Settings checks an addon's manifest only, not its searches.");
for(const [state,step] of [["no_title_lookup","Add or switch on an addon that names titles"],["not_applicable","Check the spelling."],
  ["no_torrent_lookup","Add an addon that lists torrents"],["no_torrents","Your addons answered, but list no torrents"]])
  assert.ok(addonAttemptsNote(made,state).startsWith(counts+". "+step),state);
"""
    subprocess.run(["node", "-"], input=source + checks, text=True, check=True, timeout=30)
