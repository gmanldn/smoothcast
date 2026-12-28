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
    assert "hidden" in tree.attrs["linkAcquisition"]
    assert tree.attrs["openLinkAcquisition"]["aria-controls"] == "linkAcquisition"
    assert tree.attrs["openLinkAcquisition"]["aria-expanded"] == "false"
    assert tree.parent["linkAcquisition"] == "queueContribution"
    assert tree.tags["linkHeading"] == "h3"
    assert tree.parent["linkHeading"] == "linkAcquisition"
    assert tree.parent["linkDismiss"] == "linkAcquisition"
    assert tree.tags["linkDismiss"] == "button"
    assert tree.attrs["linkDismiss"]["type"] == "button"
    assert tree.attrs["linkInput"]["aria-describedby"] == "linkAvailability"
    assert 'panel.hidden=!rows?.some(row=>row.stage!=="copying"&&row.stage!=="ready")' in page
    assert "linkJobPanel" not in tree.attrs
    assert "linkJobs" not in tree.attrs
    assert "hidden" in tree.attrs["queueTransferDiagnostics"]


@pytest.mark.skipif(shutil.which("node") is None, reason="requires Node.js")
def test_paste_link_toolbar_action_reveals_and_focuses_the_existing_form():
    from portal_page_js import JS

    start = JS.index('const linkShortcut=$("openLinkAcquisition");')
    end = JS.index("function focusContributionControl", start)
    controls = JS[start:end]
    harness = r"""
const assert=require("node:assert/strict");
const elements={
  openLinkAcquisition:{attrs:{"aria-expanded":"false"},listeners:{},
    addEventListener(name,fn){this.listeners[name]=fn},setAttribute(name,value){this.attrs[name]=value}},
  queueAddDialog:{open:true,close(){this.open=false}},
  linkAcquisition:{hidden:true},
  linkInput:{value:"https://youtu.be/abcdefghijk",focused:false,focus(){this.focused=true}},
  linkFeedback:{textContent:"Retry safely"},
  linkDismiss:{listeners:{},addEventListener(name,fn){this.listeners[name]=fn}},
  openUploadEntry:{focuses:0,focus(){this.focuses++}}
};
const $=id=>elements[id];
let linkPosting=false,linkAttempt={url:elements.linkInput.value,id:"original-attempt"};
const location={hash:"#linkAcquisition"};
const history={state:{keep:true},writes:0,replaceState(state,title,hash){assert.equal(state,this.state);this.writes++;location.hash=hash}};
"""
    checks = r"""
elements.openLinkAcquisition.listeners.click();
assert.equal(elements.queueAddDialog.open,false);
assert.equal(elements.linkAcquisition.hidden,false);
assert.equal(elements.openLinkAcquisition.attrs["aria-expanded"],"true");
assert.equal(elements.linkInput.focused,true);
linkPosting=true;
elements.linkDismiss.listeners.click();
assert.equal(elements.linkAcquisition.hidden,false);
assert.equal(history.writes,0);
assert.equal(elements.openUploadEntry.focuses,0);
linkPosting=false;
elements.linkDismiss.listeners.click();
assert.equal(elements.linkAcquisition.hidden,true);
assert.equal(elements.openLinkAcquisition.attrs["aria-expanded"],"false");
assert.equal(location.hash,"#queuePanel");
assert.equal(history.writes,1);
assert.equal(elements.openUploadEntry.focuses,1);
assert.equal(elements.linkInput.value,"https://youtu.be/abcdefghijk");
assert.equal(elements.linkFeedback.textContent,"Retry safely");
assert.equal(linkAttempt.id,"original-attempt");
elements.linkDismiss.listeners.click();
assert.equal(history.writes,1);
elements.openLinkAcquisition.listeners.click();
assert.equal(elements.linkAcquisition.hidden,false);
assert.equal(elements.openLinkAcquisition.attrs["aria-expanded"],"true");
location.hash="#findPanel";
elements.linkDismiss.listeners.click();
assert.equal(location.hash,"#findPanel");
assert.equal(history.writes,1);
assert.equal(elements.linkInput.value,"https://youtu.be/abcdefghijk");
"""
    _check_node(harness + controls + checks)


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
linkPosting=true;updateLinkControls();assert.equal($("linkDismiss").disabled,true);
linkPosting=false;updateLinkControls();assert.equal($("linkDismiss").disabled,false);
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
