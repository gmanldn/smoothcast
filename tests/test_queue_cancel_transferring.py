"""Lane Q (#324/#570/#588): a transferring Up Next row can be cancelled from the row itself.

The web queue showed in-flight uploads and link downloads as pinned rows with only a
status chip and a meter, so a mid-transfer item could not be cancelled where it was
seen. These tests drive the real page script under Node with a minimal DOM, and the
real link worker/process runner for the backend halves.

The page-script half depends on the interrupted-row rendering in ``src/portal_page_js.py``
(user-cancelled rows drop, interrupted rows stay retryable), so a snapshot needs those source
fixes together with this test.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

import link_acquisition as la
import portal

YOUTUBE = "https://www.youtube.com/watch?v=dQw4w9WgXcQ"

DOM = r"""
const assert=require("node:assert/strict");
class El{
  constructor(tag){this.tagName=tag;this.children=[];this.dataset={};this.attributes={};this.listeners={};this.parent=null;
    this.className="";this.textContent="";this.hidden=false;this.disabled=false;this.max=0;this.value=0}
  get firstChild(){return this.children[0]||null}
  get parentNode(){return lenient(this.parent||(this.host??=new El("div")))}
  append(...n){for(const c of n){c.parent=this;this.children.push(c)}}
  replaceChildren(...n){this.children=[];this.append(...n)}
  hasAttribute(name){return name==="value"?this.value!==undefined:name in this.attributes}
  removeAttribute(name){if(name==="value")this.value=undefined;else delete this.attributes[name]}
  addEventListener(k,f){this.listeners[k]=f}
  click(){if(!this.disabled&&this.listeners.click)return this.listeners.click()}
  setAttribute(k,v){this.attributes[k]=String(v)}
  getAttribute(k){return this.attributes[k]??null}
  remove(){if(this.parent)this.parent.children=this.parent.children.filter(c=>c!==this)}
  insertBefore(n,ref){n.remove();n.parent=this;const i=ref?this.children.indexOf(ref):-1;if(i<0)this.children.push(n);else this.children.splice(i,0,n)}
  querySelector(){return this.children.find(c=>c.className.includes("empty"))||null}
  querySelectorAll(){return this.children.filter(c=>c.className.includes("pinned"))}
}
const queue=new El("ul"),els={cancelUpload:new El("button"),queueFeedback:new El("p"),linkFeedback:new El("p"),queueTransferSummary:new El("p")};
const $=id=>els[id]||(els[id]=new El("x"));
const document={createElement:t=>new El(t)};
const queueElement=queue;
let paints=0,cancelUpload=false,batchTotal=0,posts=[],uploadClicks=0;
const requestAnimationFrame=f=>{f();return 0};
const fileUnits=n=>n+"B",clock=n=>String(n),mediaKindLabel=x=>x||"",performance={now:()=>0};
const meterTransfer=()=>({rate:null,elapsed:0}),transferLine=()=>"";
function showError(id,msg){$(id).textContent=msg}
async function refresh(){}
let postImpl=async()=>({message:"Cancellation requested"});
async function post(path,body){posts.push([path,body]);return postImpl(path,body)}
els.cancelUpload.listeners.click=()=>{uploadClicks++;cancelUpload=true};
"""


def _script():
    source = portal._HTML.split("<script>", 1)[1].split("</script>", 1)[0]
    # monitorText is a later page helper paintIncoming calls; stubbed here exactly as the page defines it.
    stub = "function monitorText(id,value){const node=$(id),text=String(value);if(node&&node.textContent!==text)node.textContent=text}\n"
    # Reasons a waiting row shows on a platform or room that cannot download (#10581).
    stub += ('function linkPlatformGap(){return ""}\n'
             'function linkWorkerExplanation(){return "Ask the host to enable guest downloads."}\n')
    return source[source.index("let queueLinkJobs=[]"):source.index("function playbackFeedback(")] + stub


def _check_node(checks: str) -> None:
    if not shutil.which("node"):
        pytest.skip("Node.js needed for the headless JS contract")
    subprocess.run(["node", "-"], input=DOM + _script() + checks, check=True, timeout=30, text=True)


def test_transferring_link_row_has_cancel_that_says_cancelling_then_goes():
    _check_node("""
(async()=>{
  const job={id:"abc",title:"Clip",stage:"downloading",received:5,total:10,can_cancel:true};
  queueLinkJobs=[job];paintIncoming();
  let row=queue.children[0];
  const stop=row.children[1].children[1];
  assert.equal(stop.hidden,false);assert.equal(stop.textContent,"Cancel");
  assert.equal(stop.getAttribute("aria-label"),"Cancel download of Clip");
  const done=stop.click();
  assert.equal(stop.textContent,"Cancelling…");assert.equal(stop.disabled,true);
  await done;
  assert.deepEqual(posts,[["/api/link-jobs/cancel",{id:"abc"}]]);
  assert.equal(els.linkFeedback.textContent,"Cancellation requested");
  stop.click();stop.click();   // double click while cancelling never posts twice
  assert.equal(posts.length,1);
  queueLinkJobs=[];paintIncoming();
  assert.equal(queue.children.length,0);
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_failed_link_cancel_is_explained_and_can_be_retried():
    _check_node("""
(async()=>{
  queueLinkJobs=[{id:"abc",title:"Clip",stage:"resolving",can_cancel:true}];paintIncoming();
  const stop=queue.children[0].children[1].children[1];
  postImpl=async()=>{throw Error("That download has already finished or is already in Up Next.")};
  await stop.click();
  assert.equal(els.queueFeedback.textContent,"That download has already finished or is already in Up Next.");
  assert.equal(stop.disabled,false);assert.equal(stop.textContent,"Cancel");
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_queue_keeps_failed_download_and_explains_what_to_retry():
    _check_node("""
(async()=>{
  const job={id:"abc",kind:"youtube",title:"Clip",stage:"resolving"};
  queueLinkJobs=[job];paintIncoming();
  const row=queue.children[0],chip=row.children[1].firstChild;
  assert.equal(chip.textContent,"Resolving video");
  job.stage="failed";job.error="Source unavailable";job.can_retry=true;paintIncoming();
  assert.equal(queue.children[0],row);
  assert.equal(chip.textContent,"Failed");
  assert.equal(row.children[0].children[1].textContent,"YouTube · Source unavailable");
  assert.equal(row.children[2].hidden,true);
  const retry=row.children[1].children[1];
  assert.equal(retry.textContent,"Retry");
  await retry.click();
  assert.deepEqual(posts,[["/api/link-jobs/retry",{id:"abc"}]]);
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_own_upload_row_cancels_through_the_upload_flow_but_foreign_and_cast_rows_do_not():
    _check_node("""
const id1="a".repeat(24),id2="b".repeat(24),id3="c".repeat(24);
localUploads=[{name:"mine.mp4",size:100,received:10,stage:"receiving",transferId:id1}];
serverTransfers=[
  {id:id1,title:"mine.mp4",received:10,size:100,stage:"receiving",intent:"queue"},
  {id:id2,title:"theirs.mp4",received:1,size:100,stage:"receiving",intent:"queue"},
  {id:id3,title:"cast.mp4",received:1,size:100,stage:"buffering",intent:"cast"}];
paintIncoming();
const stops=queue.children.map(li=>li.children[1].children[1]);
assert.deepEqual(stops.map(s=>s.hidden),[false,true,true]);
stops[0].click();
assert.equal(uploadClicks,1);
assert.equal(stops[0].textContent,"Cancelling…");assert.equal(stops[0].disabled,true);
stops[0].click();assert.equal(uploadClicks,1);
""")


# --- backend ---------------------------------------------------------------------------

class _Blocking:
    def __init__(self):
        self.started = threading.Event()
        self.release = threading.Event()
        self.sawcancel = threading.Event()

    def capabilities(self):
        return {"youtube": True, "magnet": True}

    def acquire(self, source, root, stage, progress, cancelled):
        stage("downloading")
        (root / "partial.mp4.part").write_bytes(b"half")
        self.started.set()
        while not self.release.wait(0.005):
            if cancelled():
                self.sawcancel.set()
                raise la.LinkError(409, "cancelled")
        stage("verifying")
        path = root / "sample.mp4"
        path.write_bytes(b"data")
        return path


def _wait_for(predicate, timeout=30):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if predicate():
            return
        time.sleep(0.005)
    assert predicate()


@pytest.mark.parametrize("url", [YOUTUBE, "magnet:?xt=urn:btih:" + "a" * 40],
                         ids=["youtube", "magnet"])
def test_cancel_mid_transfer_is_idempotent_cleans_partial_and_never_delivers(tmp_path, url):
    provider, deliveries = _Blocking(), []
    jobs = la.LinkJobs(tmp_path, provider, lambda *a: deliveries.append(a), lambda owner: True)
    try:
        job_id = jobs.submit("owner", url, "request-1")
        assert provider.started.wait(5)
        jobs.cancel("owner", job_id)
        jobs.cancel("owner", job_id)  # double click before the worker noticed
        assert provider.sawcancel.wait(5)
        _wait_for(lambda: jobs.snapshot("owner")[0]["stage"] == "cancelled")
        jobs.cancel("owner", job_id)  # and after: no error, no state change
        row = jobs.snapshot("owner")[0]
        assert row["stage"] == "cancelled" and row["can_cancel"] is False and row["cancelling"] is False
        assert not (tmp_path / job_id).exists()
        assert deliveries == []
        with pytest.raises(la.LinkError) as exc:
            jobs.cancel("intruder", job_id)
        assert exc.value.status == 404
    finally:
        provider.release.set()
        jobs.close()


def test_cancel_reports_cancelling_until_the_worker_stops(tmp_path):
    provider = _Blocking()
    jobs = la.LinkJobs(tmp_path, provider, lambda *a: None, lambda owner: True)
    try:
        job_id = jobs.submit("owner", YOUTUBE, "request-1")
        assert provider.started.wait(5)
        assert jobs.snapshot("owner")[0]["cancelling"] is False
        jobs.cancel("owner", job_id)
        row = jobs.snapshot("owner")[0]
        assert row["cancelling"] is True or row["stage"] == "cancelled"
    finally:
        provider.release.set()
        jobs.close()


def test_cancel_racing_completion_delivers_once_or_cancels_never_both(tmp_path):
    provider, deliveries = _Blocking(), []
    jobs = la.LinkJobs(tmp_path, provider, lambda owner, path: deliveries.append(path), lambda owner: True)
    try:
        job_id = jobs.submit("owner", YOUTUBE, "request-1")
        assert provider.started.wait(5)
        provider.release.set()          # transfer finishes ...
        try:
            jobs.cancel("owner", job_id)  # ... while the user cancels
        except la.LinkError as exc:
            assert exc.status == 409      # lost the race: explained, not hidden
        _wait_for(lambda: jobs.snapshot("owner")[0]["stage"] in {"ready", "cancelled"})
        stage = jobs.snapshot("owner")[0]["stage"]
        assert (stage == "ready") == (len(deliveries) == 1)
        if stage == "ready":
            with pytest.raises(la.LinkError) as exc:
                jobs.cancel("owner", job_id)
            assert exc.value.status == 409  # in Up Next now: remove it there, not here
    finally:
        provider.release.set()
        jobs.close()


@pytest.mark.skipif(os.name != "posix", reason="process group semantics")
def test_cancel_reaps_the_worker_and_its_grandchildren(tmp_path, monkeypatch):
    monkeypatch.setattr(la.shutil, "disk_usage",
                        lambda _p: SimpleNamespace(total=64 * 1024**3, used=0, free=64 * 1024**3))
    pids = tmp_path / "grandchild.pid"
    script = tmp_path / "worker.py"
    script.write_text(
        "import subprocess, sys, time\n"
        "g = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(600)'])\n"
        f"open({str(pids)!r} + '.tmp', 'w').write(str(g.pid))\n"
        f"import os; os.replace({str(pids)!r} + '.tmp', {str(pids)!r})\n"
        "time.sleep(600)\n")
    provider = object.__new__(la.CommandProvider)
    provider.launcher = sys.executable
    workdir = tmp_path / "w"
    workdir.mkdir()
    started = time.monotonic()
    with pytest.raises(la.LinkError) as exc:
        provider._run(script, [], workdir, pids.exists, lambda *a: None, time.monotonic() + 60)
    assert exc.value.status == 409
    assert time.monotonic() - started < 30
    grandchild = int(pids.read_text())

    def dead():
        try:
            return Path(f"/proc/{grandchild}/stat").read_text().rsplit(")", 1)[1].split()[0] == "Z"
        except OSError:
            return True
    _wait_for(dead, 10)


FULL_PAGE = r"""
const vm=require("node:vm"),assert=require("node:assert/strict");
class El{
  constructor(tag){this.tagName=tag;this.children=[];this.dataset={};this.attributes={};this.listeners={};this.parent=null;
    this.className="";this.textContent="";this.hidden=false;this.disabled=false;this.max=0;this.value="";this.options=[]}
  get firstChild(){return this.children[0]||null}
  get parentNode(){return lenient(this.parent||(this.host??=new El("div")))}
  append(...n){for(const c of n){c.parent=this;this.children.push(c)}}
  replaceChildren(...n){this.children=[];this.append(...n)}
  addEventListener(k,f){this.listeners[k]=f}
  setAttribute(k,v){this.attributes[k]=String(v)}
  getAttribute(k){return this.attributes[k]??null}
  remove(){if(this.parent)this.parent.children=this.parent.children.filter(c=>c!==this)}
  insertBefore(n,ref){n.remove();n.parent=this;const i=ref?this.children.indexOf(ref):-1;if(i<0)this.children.push(n);else this.children.splice(i,0,n)}
  querySelector(){return this.children.find(c=>c.className.includes("empty"))||null}
  querySelectorAll(){return this.children.filter(c=>c.className.includes("pinned"))}
}
const lenient=o=>new Proxy(o,{
  get(t,k){if(k in t||typeof k==="symbol"||k==="then")return t[k];const f=function(){return lenient(new El("x"))};
    return new Proxy(f,{get:(_,p)=>p===Symbol.toPrimitive?()=>"":p==="length"?0:undefined,apply:()=>undefined})},
  set(t,k,v){t[k]=v;return true}});
const els={};
const document={getElementById:id=>els[id]||(els[id]=lenient(new El("x"))),createElement:t=>lenient(new El(t)),
  querySelector:()=>null,querySelectorAll:()=>[],addEventListener(){},body:lenient(new El("body")),documentElement:lenient(new El("html"))};
const errors=[];
const ctx={console:{log(){},warn(){},error:(...a)=>errors.push(a.join(" "))},document,
  setTimeout:()=>0,setInterval:()=>0,clearTimeout(){},clearInterval(){},requestAnimationFrame:f=>{f();return 1},cancelAnimationFrame(){},
  fetch:async()=>({ok:true,status:200,json:async()=>({}),text:async()=>"",headers:{get:()=>null}}),
  localStorage:{getItem:()=>null,setItem(){},removeItem(){}},sessionStorage:{getItem:()=>null,setItem(){},removeItem(){}},
  navigator:{},location:{href:"http://x/",search:"",hash:"",origin:"http://x",pathname:"/"},history:{replaceState(){}},
  EventSource:function(){this.addEventListener=()=>{};this.close=()=>{}},performance:{now:()=>Date.now()},
  addEventListener(){},removeEventListener(){},matchMedia:()=>({matches:false,addEventListener(){}}),
  URL,URLSearchParams,Promise,Map,Set,Math,Date,JSON,Array,Object,Number,String,Error,Symbol,Intl,TextEncoder,AbortController};
ctx.window=ctx;vm.createContext(ctx);
process.on("unhandledRejection",e=>errors.push("rejection "+e));
vm.runInContext(SOURCE,ctx);
const run=code=>vm.runInContext(code,ctx);
(async()=>{
  await new Promise(r=>setImmediate(r));
  assert.equal(run("typeof transferMeters"),"object");
  run("serverTransfers=[{id:'t1',title:'Mesh clip',stage:'receiving',received:5,size:10}];paintIncoming()");
  run("serverTransfers=[{id:'t1',title:'Mesh clip',stage:'receiving',received:8,size:10}];paintIncoming()");
  assert.equal(run("queueElement.children.length"),1);
  run("serverTransfers=[];paintIncoming()");
  assert.equal(run("queueElement.children.length"),0);
  assert.equal(run("transferMeters.size"),0);
  assert.deepEqual(errors,[]);
})().catch(e=>{console.error(e);process.exit(1)});
"""


def _rendered_client_script():
    for block in portal._page().decode("utf-8").split("<script>")[1:]:
        script = block.split("</script>", 1)[0]
        if "const PAGE_BUILD=" in script:
            return script
    pytest.fail("Rendered room page is missing the client script")


def test_full_page_script_paints_an_incoming_row_then_its_completion_without_error():
    if not shutil.which("node"):
        pytest.skip("Node.js needed for the headless JS contract")
    source = _rendered_client_script()
    program = "const SOURCE=" + __import__("json").dumps(source) + ";\n" + FULL_PAGE
    subprocess.run(["node", "-"], input=program, check=True, timeout=60, text=True)


def test_full_page_pending_link_cancel_survives_progress_repaints_and_polls():
    """Owner complaint: a download in progress 'can't be cancelled'. The pending cancel must
    survive every progress repaint and status poll, then vanish with the job; a failed cancel is
    explained and re-enabled; a retried job (same id) starts fresh."""
    if not shutil.which("node"):
        pytest.skip("Node.js needed for the headless JS contract")
    source = _rendered_client_script()
    prelude = FULL_PAGE.split("(async()=>{", 1)[0]
    checks = r"""
(async()=>{
  await new Promise(r=>setImmediate(r));
  let posts=[],release,fail=false;
  run("refresh=async()=>{}");
  ctx.requestAnimationFrame=f=>{Promise.resolve().then(f);return 1};
  const tick=()=>new Promise(r=>setImmediate(r));
  run("post=(path,body)=>{globalThis.__post(path,body);return new Promise((ok,no)=>{globalThis.__settle=[ok,no]})}");
  ctx.__post=(p,b)=>posts.push([p,b]);
  const job=(extra={})=>({id:"j1",title:"Clip",kind:"youtube",stage:"downloading",received:5,total:100,can_cancel:true,...extra});
  const poll=jobs=>{run("renderLinkJobs("+JSON.stringify({link_jobs:jobs})+");paintIncoming()")};
  const stop=()=>run("queueElement.children[0]").children[1].children[1];
  poll([job()]);
  const li=run("queueElement.children[0]"),btn=stop();
  assert.equal(btn.hidden,false);assert.equal(btn.textContent,"Cancel");assert.equal(btn.disabled,false);
  btn.listeners.click();await tick();
  assert.equal(btn.textContent,"Cancelling\u2026");assert.equal(btn.disabled,true);
  for(const received of [20,40,60]){
    poll([job({received})]);                    // progress repaint + status poll
    assert.equal(run("queueElement.children[0]"),li,"progress replaced the row");
    assert.equal(stop(),btn);assert.equal(btn.textContent,"Cancelling\u2026");assert.equal(btn.disabled,true);
  }
  poll([job({received:70,cancelling:true})]);   // host acknowledges
  assert.equal(btn.textContent,"Cancelling\u2026");assert.equal(btn.disabled,true);
  btn.listeners.click();assert.equal(posts.length,1,"double click posted twice");
  ctx.__settle[0]({message:"Cancellation requested"});
  await new Promise(r=>setImmediate(r));
  assert.equal(btn.textContent,"Cancelling\u2026");assert.equal(btn.disabled,true,"reply must not re-enable it");
  poll([job({received:80,cancelling:true})]);
  assert.equal(btn.textContent,"Cancelling\u2026");assert.equal(btn.disabled,true);
  poll([job({stage:"cancelled",can_cancel:false,can_retry:true,interrupted:false})]);
  assert.equal(run("queueElement.children.length"),0,"a user-cancelled row must disappear");
  poll([job({stage:"cancelled",can_cancel:false,can_retry:true,interrupted:true})]);
  assert.equal(run("queueElement.children.length"),1,"an interrupted retryable row must remain visible");
  assert.equal(stop().textContent,"Retry");
  poll([job({stage:"pending",can_cancel:true,can_retry:false,received:0})]);   // retried: same id
  assert.equal(stop().textContent,"Cancel");assert.equal(stop().disabled,false,"retry inherited a stale cancel");
  stop().listeners.click();await tick();
  ctx.__settle[1](Error("That download has already finished or is already in Up Next."));
  await new Promise(r=>setImmediate(r));
  poll([job({received:1})]);
  assert.equal(stop().textContent,"Cancel");assert.equal(stop().disabled,false);
  assert.equal(run("document.getElementById('queueFeedback').textContent"),"That download has already finished or is already in Up Next.");
  assert.deepEqual(errors,[]);
})().catch(e=>{console.error(e);process.exit(1)});
"""
    program = "const SOURCE=" + __import__("json").dumps(source) + ";\n" + prelude + checks
    subprocess.run(["node", "-"], input=program, check=True, timeout=60, text=True)


def test_failed_row_has_retry_and_remove_and_blocks_cross_clicks():
    _check_node("""
(async()=>{
  queueLinkJobs=[{id:"abc",kind:"youtube",title:"Clip",stage:"failed",can_retry:true,can_remove:true}];
  paintIncoming();
  const [chip,retry,remove]=queue.children[0].children[1].children;
  assert.equal(chip.textContent,"Failed");
  assert.equal(retry.hidden,false);assert.equal(retry.textContent,"Retry");
  assert.equal(remove.hidden,false);assert.equal(remove.textContent,"Remove");
  assert.equal(remove.getAttribute("aria-label"),"Remove failed download of Clip");
  let resolve;postImpl=()=>new Promise(r=>{resolve=r});
  const done=remove.click();
  assert.equal(remove.textContent,"Removing…");assert.equal(retry.disabled,true);
  retry.click();remove.click();
  assert.deepEqual(posts,[["/api/link-jobs/remove",{id:"abc"}]]);
  resolve({message:"Failed download removed"});await done;
  queueLinkJobs=[];paintIncoming();assert.equal(queue.children.length,0);
  queueLinkJobs=[{id:"def",title:"Foreign",stage:"failed",can_retry:false,can_remove:false}];
  paintIncoming();
  assert.equal(queue.children[0].children[1].children[1].hidden,true);
  assert.equal(queue.children[0].children[1].children[2].hidden,true);
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_a_waiting_row_says_why_and_offers_only_actions_that_can_work():
    """#10581: accepted with no download worker; the submitter cancels, others retry an orphan."""
    _check_node("""
globalThis.linkOwnerEnabled={magnet:true};
const job={id:"abc",kind:"magnet",title:"Film",stage:"blocked",error:"Waiting for a worker. The host can set it up.",can_cancel:true};
const row=()=>queue.children[0],side=()=>row().children[1].children;
queueLinkJobs=[job];paintIncoming();
assert.equal(side()[0].textContent,"Waiting for a download worker");
assert.match(row().children[0].children[1].textContent,/The host can set it up/);
assert.equal(side()[1].textContent,"Cancel");assert.equal(side()[2].hidden,true);
queueLinkJobs=[{...job,can_cancel:false,can_retry:true,can_remove:true}];paintIncoming();
assert.equal(side()[1].textContent,"Retry");assert.equal(side()[2].hidden,false);
assert.equal(side()[2].getAttribute("aria-label"),"Remove waiting download of Film");
globalThis.linkOwnerEnabled={magnet:false};paintIncoming();
assert.match(row().children[0].children[1].textContent,/enable guest downloads/);
""")


def test_failed_row_remove_error_restores_both_actions():
    _check_node("""
(async()=>{
  queueLinkJobs=[{id:"abc",title:"Clip",stage:"failed",can_retry:true,can_remove:true}];
  paintIncoming();
  const [,retry,remove]=queue.children[0].children[1].children;
  postImpl=async()=>{throw Error("Failed to save")};
  await remove.click();
  assert.equal(els.queueFeedback.textContent,"Failed to save");
  assert.equal(remove.disabled,false);assert.equal(retry.disabled,false);
  assert.equal(remove.textContent,"Remove");
  postImpl=async()=>({message:"Retry accepted"});
  await retry.click();
  assert.equal(remove.disabled,true);
  assert.deepEqual(posts,[["/api/link-jobs/remove",{id:"abc"}],["/api/link-jobs/retry",{id:"abc"}]]);
})().catch(e=>{console.error(e);process.exitCode=1});
""")
