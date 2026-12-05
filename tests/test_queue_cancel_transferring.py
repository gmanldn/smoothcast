"""Lane Q (#324/#570/#588): a transferring Up Next row can be cancelled from the row itself.

The web queue showed in-flight uploads and link downloads as pinned rows with only a
status chip and a meter, so a mid-transfer item could not be cancelled where it was
seen. These tests drive the real page script under Node with a minimal DOM, and the
real link worker/process runner for the backend halves.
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
  append(...n){for(const c of n){c.parent=this;this.children.push(c)}}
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
const fileUnits=n=>n+"B",clock=n=>String(n);
function showError(id,msg){$(id).textContent=msg}
async function refresh(){}
let postImpl=async()=>({message:"Cancellation requested"});
async function post(path,body){posts.push([path,body]);return postImpl(path,body)}
els.cancelUpload.listeners.click=()=>{uploadClicks++;cancelUpload=true};
"""


def _script():
    source = portal._HTML.split("<script>", 1)[1].split("</script>", 1)[0]
    return source[source.index("let queueLinkJobs=[]"):source.index("function playbackFeedback(")]


def _node(checks: str) -> None:
    if not shutil.which("node"):
        pytest.skip("Node.js needed for the headless JS contract")
    subprocess.run(["node", "-"], input=DOM + _script() + checks, check=True, timeout=30, text=True)


def test_transferring_link_row_has_cancel_that_says_cancelling_then_goes():
    _node("""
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
    _node("""
(async()=>{
  queueLinkJobs=[{id:"abc",title:"Clip",stage:"resolving",can_cancel:true}];paintIncoming();
  const stop=queue.children[0].children[1].children[1];
  postImpl=async()=>{throw Error("That download has already finished or is already in Up Next.")};
  await stop.click();
  assert.equal(els.queueFeedback.textContent,"That download has already finished or is already in Up Next.");
  assert.equal(stop.disabled,false);assert.equal(stop.textContent,"Cancel");
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_own_upload_row_cancels_through_the_upload_flow_but_foreign_and_cast_rows_do_not():
    _node("""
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


def test_cancel_mid_transfer_is_idempotent_cleans_partial_and_never_delivers(tmp_path):
    provider, deliveries = _Blocking(), []
    jobs = la.LinkJobs(tmp_path, provider, lambda *a: deliveries.append(a), lambda owner: True)
    try:
        job_id = jobs.submit("owner", YOUTUBE, "request-1")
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
