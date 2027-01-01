"""Guest queue keeps idle acquisition UI compact without relaxing worker permissions."""
import shutil
import subprocess

import pytest
import js_slice
import portal
from test_portal_pane_contract import _tree


def _check_node(script):
    """Run a Node harness; a failed JavaScript assert fails the test."""
    subprocess.run(["node", "-"], input=script, text=True, check=True, timeout=30)


def test_idle_transfer_panels_start_hidden_and_link_disclosure_is_present():
    page = portal._HTML
    tree = _tree()
    for panel, heading in (("libraryCopiesPanel", "libraryCopiesHeading"),):
        assert "hidden" in tree.attrs[panel]
        assert tree.attrs[panel]["aria-labelledby"] == heading
        assert "queuePanel" in tree.ancestors[panel]
    assert tree.tags["linkAcquisition"] == "section"
    assert "hidden" not in tree.attrs["linkAcquisition"]    # owner, 1 January 2027: always open (#10652)
    assert tree.parent["linkAcquisition"] == "queuePanel"
    assert tree.tags["linkHeading"] == "h3"
    assert tree.parent["linkHeading"] == "linkAcquisition"
    for gone in ("linkDismiss", "openLinkAcquisition", "queueAddDialog"):
        assert gone not in tree.attrs
    assert tree.attrs["linkInput"]["aria-describedby"] == "linkAvailability"
    assert 'panel.hidden=!rows?.some(row=>row.stage!=="copying"&&row.stage!=="ready")' in page
    assert "linkJobPanel" not in tree.attrs
    assert "linkJobs" not in tree.attrs
    assert "hidden" in tree.attrs["queueTransferDiagnostics"]


@pytest.mark.skipif(shutil.which("node") is None, reason="requires Node.js")
def test_a_paste_away_from_queue_reports_in_place_and_keeps_a_refused_link():
    """#10652: no navigation; the reason is shown where the viewer is and the link survives in Queue."""
    from portal_page_js import JS

    place = JS[JS.index("let pasteNoticeTimer=null;"):JS.index("function submitLinkBox(){")]
    _check_node(r"""
const assert=require("node:assert/strict");
const made=()=>({value:"",textContent:"",hidden:true,dataset:{}});
const elements={pasteNotice:made(),pasteNoticeText:made(),linkInput:made(),
  dashboard:{blade:"findPanel",getAttribute(){return this.blade}}};
const $=id=>elements[id],timers=[],listeners={};
const setTimeout=(fn,ms)=>timers.push({fn,ms}),clearTimeout=()=>{};
const window={addEventListener:(n,f)=>{listeners[n]=f}};
const classifyLink=()=>({kind:"youtube"}),updateLinkControls=()=>{};
const stageMagnet=()=>assert.fail("left the current pane"),submitLinkBox=stageMagnet,revealLinkBox=stageMagnet;
let csrf="s",linkPosting=false,refusal="",fail=null,sent=[];
const linkRefusal=()=>refusal,sendLink=async url=>{sent.push(url);if(fail)throw Error(fail);return "Saved in Up Next."};
const url="https://youtu.be/dQw4w9WgXcQ",tick=()=>new Promise(r=>setImmediate(r));
"""+place+r"""
(async()=>{
  addPageLink(url);await tick();
  assert.deepEqual(sent,[url]);assert.equal($("pasteNoticeText").textContent,"Saved in Up Next.");
  assert.equal($("pasteNotice").hidden,false);assert.equal($("linkInput").value,"");
  timers.at(-1).fn();assert.equal($("pasteNotice").hidden,true);
  fail="Guest downloads are off.";const before=timers.length;addPageLink(url);await tick();
  assert.match($("pasteNoticeText").textContent,/Guest downloads are off\. The link is kept in Queue/);
  assert.equal($("pasteNotice").dataset.tone,"error");assert.equal($("linkInput").value,url);
  assert.equal(timers.length,before+1,"a problem does not time out");   // only the 'Adding' step set one
  listeners.hashchange();assert.equal($("pasteNotice").hidden,true);
  refusal="Magnets unavailable in this room.";fail=null;sent=[];addPageLink(url);await tick();
  assert.deepEqual(sent,[]);assert.match($("pasteNoticeText").textContent,/^Magnets unavailable/);
  refusal="";linkPosting=true;addPageLink(url);await tick();
  assert.deepEqual(sent,[]);assert.match($("pasteNoticeText").textContent,/Still sending/);
  linkPosting=false;$("pasteNoticeText").textContent="";
  addPageLink(url);csrf="other";await tick();   // the session ended: nothing is claimed
  assert.equal($("pasteNoticeText").textContent,"Adding link…");
})().catch(error=>{console.error(error);process.exitCode=1});
""")


@pytest.mark.skipif(shutil.which("node") is None, reason="requires Node.js")
def test_source_readiness_distinguishes_disabled_owner_and_missing_worker():
    page = portal._HTML
    controls = page[page.index("function updateLinkControls("):
                    page.index("function renderLinkJobs(")]
    harness = """
const assert=require("node:assert/strict");
const elements={linkInput:{value:"https://youtu.be/dQw4w9WgXcQ"}};const $=id=>elements[id]||= {};let linkCapabilities={},linkOwnerEnabled={youtube:false},linkStorageAvailable=null,linkPosting=false,youtubeSearchBusy=false;
"""
    checks = """
assert.equal(updateLinkControls(),false);assert($("linkAvailability").textContent.includes("enable guest downloads"));assert.equal($("linkInput").disabled,false);linkOwnerEnabled.youtube=true;updateLinkControls();assert($("linkAvailability").textContent.includes("check the acquisition worker"));linkCapabilities.youtube=true;assert.equal(updateLinkControls(),true);linkStorageAvailable=false;assert.equal(updateLinkControls(),false);
linkPosting=true;updateLinkControls();assert.equal($("linkSubmit").disabled,true);assert.equal($("linkSubmit").textContent,"Adding…");
linkStorageAvailable=null;linkPosting=false;updateLinkControls();assert.equal($("linkSubmit").disabled,false);assert.equal($("linkSubmit").textContent,"Add");
"""
    _check_node(harness + controls + checks)


@pytest.mark.skipif(shutil.which("node") is None, reason="requires Node.js")
def test_link_row_visibility_distinguishes_cancellation_interruption_and_authority():
    """Mixed host snapshots, independent of DOM layout or a preceding row transition."""
    page = portal._HTML
    render = js_slice.functions(page, "hostLinkReadiness", "renderHostLinkReadiness", "renderLinkJobs")
    harness = r"""
const assert=require("node:assert/strict");
let linkCapabilities={},linkOwnerEnabled=null,linkLocalPrerequisites=null,linkStorageAvailable=null,linkSignature="",queueLinkJobs=[];
const updateLinkControls=()=>{},paintIncomingSoon=()=>{},$=()=>null;
"""
    checks = r"""
for(const kind of ["youtube","magnet"]){
  const row=(id,stage,flags={})=>({id,kind,title:"Film",stage,can_cancel:false,can_retry:false,...flags});
  const jobs=[row("plain","cancelled",{interrupted:false,can_retry:true}),
    row("legacy","cancelled",{can_retry:true}),row("restart","cancelled",{interrupted:true,can_retry:true}),
    row("denied","cancelled",{interrupted:true,can_retry:false}),row("failed","failed",{can_retry:true}),
    row("superseded","failed",{can_retry:true,superseded:true}),row("ready","ready"),
    row("pending","pending",{can_cancel:true}),row("foreign","downloading")];
  const original=JSON.stringify(jobs);
  const expected=["restart","failed","pending","foreign"];
  renderLinkJobs({link_jobs:jobs});
  assert.deepEqual(queueLinkJobs.map(j=>j.id),expected,kind+": visibility must follow interruption and permission, not retry alone");
  assert.equal(queueLinkJobs.find(j=>j.id==="restart").can_retry,true);
  assert.equal(queueLinkJobs.find(j=>j.id==="foreign").can_retry,false);
  assert.equal(queueLinkJobs.find(j=>j.id==="foreign").can_cancel,false);
  assert.equal(JSON.stringify(jobs),original,"render mutated the host snapshot");
  renderLinkJobs({link_jobs:jobs});
  assert.deepEqual(queueLinkJobs.map(j=>j.id),expected,"repeated poll changed visibility");
  renderLinkJobs({link_jobs:[]});
  assert.equal(queueLinkJobs.length,0,"completed poll left stale rows");
}
"""
    _check_node(harness + render + checks)


@pytest.mark.skipif(shutil.which("node") is None, reason="requires Node.js")
def test_download_progress_preserves_pending_cancel_control():
    from test_queue_cancel_transferring import DOM, _script

    page = portal._HTML
    render = page[page.index("function hostLinkReadiness("):
                  page.index("if(linkForm&&", page.index("function renderLinkJobs("))]
    harness = r"""
let linkCapabilities={},linkOwnerEnabled=null,linkLocalPrerequisites=null,linkStorageAvailable=null,linkSignature="";
const updateLinkControls=()=>{};
const openLinkAcquisition=()=>{throw Error("download opened the entry form")};
"""
    checks = r"""
(async()=>{
  for(const kind of ["youtube","magnet"]){
    const job={id:kind,kind,title:"Film",stage:"downloading",received:10,total:100,can_cancel:true,can_retry:false,interrupted:false};
    const render=()=>renderLinkJobs({link_jobs:[job]});
    render();
    const rowFor=()=>queue.children.find(node=>node.dataset.incomingId==="j"+kind);
    const descendants=node=>node.children.flatMap(child=>[child,...descendants(child)]);
    const controlFor=(node,verb)=>{
      assert.ok(node,kind+": queue row missing for "+verb);
      const button=descendants(node).find(child=>child.tagName==="button"&&
        child.getAttribute("aria-label")===verb+" download of Film");
      assert.ok(button,kind+": accessible "+verb+" control missing");
      return button;
    };
    const row=rowFor(),cancel=controlFor(row,"Cancel");
    const meter=descendants(row).find(child=>child.tagName==="progress");
    assert.ok(meter,kind+": progress control missing");
    assert.equal(cancel.hidden,false);assert.equal(cancel.disabled,false);
    let resolvePost;
    postImpl=()=>new Promise(resolve=>{resolvePost=resolve});
    const before=posts.length,pending=cancel.click();
    job.received=20;render();
    assert.equal(rowFor(),row);
    assert.equal(controlFor(row,"Cancel"),cancel);
    assert.equal(cancel.disabled,true);
    cancel.click();assert.equal(posts.length,before+1);
    assert.deepEqual(posts[before],["/api/link-jobs/cancel",{id:kind}]);
    assert.equal(descendants(row).find(child=>child.tagName==="progress"),meter);
    assert.equal(meter.value,20);
    job.total=null;render();assert(!meter.hasAttribute("value"));
    resolvePost({message:"Cancellation requested"});await pending;
    job.stage="failed";job.error="Download unavailable";job.can_cancel=false;job.can_retry=true;render();
    assert.equal(rowFor(),row);assert.equal(controlFor(row,"Retry"),cancel);
    assert.equal(cancel.textContent,"Retry");
    job.superseded=true;render();assert.equal(queue.children.length,0);
    job.superseded=false;job.stage="cancelled";job.interrupted=false;render();
    assert.equal(queue.children.length,0,"user cancellation must remove its retry row");
    job.interrupted=true;render();
    const retry=controlFor(rowFor(),"Retry");
    assert.equal(retry.textContent,"Retry");assert.equal(retry.hidden,false);
    assert.equal(retry.disabled,false);
    job.stage="pending";job.interrupted=false;job.error=null;job.received=0;
    job.can_retry=false;job.can_cancel=true;render();
    const restarted=controlFor(rowFor(),"Cancel");
    assert.equal(restarted.textContent,"Cancel");assert.equal(restarted.disabled,false);
    renderLinkJobs({link_jobs:[]});assert.equal(queue.children.length,0);
  }
})().catch(error=>{console.error(error);process.exitCode=1});
"""
    _check_node(DOM + _script() + harness + render + checks)


@pytest.mark.skipif(shutil.which("node") is None, reason="requires Node.js")
def test_youtube_result_actions_respect_storage_and_request_lifecycle():
    page = portal._HTML
    start = page.index('(()=>{\n  const input=$("findInput"),search=$("youtubeSearch"),panel=')
    render = page[start:page.index("// #591:", start)]
    harness = r"""
class Node {
  constructor(){this.children=[];this.listeners={};this.dataset={};this.value="";this.checked=false;this.disabled=false;this.hidden=true;this.textContent=""}
  addEventListener(name,fn){this.listeners[name]=fn}
  append(...nodes){this.children.push(...nodes)}
  replaceChildren(){this.children=[]}
  setAttribute(){}
  focus(){this.focused=true}
}
const elements=Object.fromEntries(["findInput","youtubeSearch","youtubeResultsPanel","youtubeSearchStatus","youtubeResults"].map(id=>[id,new Node()]));
const $=id=>elements[id],document={createElement:()=>new Node()};
let youtubeSearchBusy=false,linkCapabilities={youtube:true},linkStorageAvailable=true;
let csrf="csrf-token";
const clock=String,updateLinkControls=()=>{},refresh=()=>{};
const requests=[];let finishAdd,rejectAdd=true;
const post=(url,body)=>{
  requests.push([url,body]);
  if(url==="/api/search/youtube")return Promise.resolve({results:[{id:"abcdefghijk",title:"Example"}]});
  if(rejectAdd)return Promise.reject(Error("storage is unavailable"));
  return new Promise(resolve=>{finishAdd=resolve});
};
"""
    checks = r"""(async()=>{
  const assert=(ok,msg)=>{if(!ok)throw Error(msg)};
  $("findInput").value="example";
  await $("youtubeSearch").listeners.click();
  const add=$("youtubeResults").children[0].children[1].children[0];
  linkStorageAvailable=false;
  await add.listeners.click();
  assert(requests.length===2 && requests[1][0]==="/api/link-jobs","the server decides storage admission");
  assert($("youtubeSearchStatus").textContent.includes("storage is unavailable"),"explain storage problem");
  assert($("youtubeResults").children.length===1,"preserve search results");
  rejectAdd=false;
  const pending=add.listeners.click();
  const duplicate=add.listeners.click();
  assert(requests.length===3,"duplicate result action submitted");
  await duplicate;
  finishAdd({message:"Accepted"});await pending;
  const accepted=add.listeners.click();
  assert(requests.length===3,"accepted result submitted again");
  await accepted;
  await $("youtubeSearch").listeners.click();
  const stale=$("youtubeResults").children[0].children[1].children[0];
  $("findInput").value="new query";$("findInput").listeners.input();
  const staleAttempt=stale.listeners.click();
  assert(requests.length===4,"stale result submitted");
  await staleAttempt;
})().catch(error=>{console.error(error);process.exitCode=1});"""
    _check_node(harness + render + checks)
