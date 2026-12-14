"""Guest queue keeps idle acquisition UI compact without relaxing worker permissions."""
import shutil
import subprocess

import pytest
import portal
from test_portal_pane_contract import _tree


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
  linkAcquisition:{hidden:true},
  linkInput:{focused:false,focus(){this.focused=true}}
};
const $=id=>elements[id];
"""
    checks = r"""
elements.openLinkAcquisition.listeners.click();
assert.equal(elements.linkAcquisition.hidden,false);
assert.equal(elements.openLinkAcquisition.attrs["aria-expanded"],"true");
assert.equal(elements.linkInput.focused,true);
"""
    subprocess.run(["node", "-"], input=harness + controls + checks,
                   text=True, check=True, timeout=30)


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
"""
    subprocess.run(["node", "-"], input=harness + controls + checks,
                   text=True, check=True, timeout=30)


@pytest.mark.skipif(shutil.which("node") is None, reason="requires Node.js")
def test_download_progress_preserves_pending_cancel_control():
    from test_queue_cancel_transferring import DOM, _script

    page = portal._HTML
    render = page[page.index("function renderLinkJobs("):
                  page.index("if(linkForm&&", page.index("function renderLinkJobs("))]
    harness = r"""
let linkCapabilities={},linkOwnerEnabled=null,linkLocalPrerequisites=null,linkStorageAvailable=null,linkSignature="";
const updateLinkControls=()=>{};
const openLinkAcquisition=()=>{throw Error("download opened the entry form")};
"""
    checks = r"""
(async()=>{
  for(const kind of ["youtube","magnet"]){
    const job={id:kind,kind,title:"Film",stage:"downloading",received:10,total:100,can_cancel:true};
    const render=()=>renderLinkJobs({link_jobs:[job]});
    render();
    const row=queue.children[0], cancel=row.children[1].children[1];
    let resolvePost;
    postImpl=()=>new Promise(resolve=>{resolvePost=resolve});
    const before=posts.length,pending=cancel.click();
    job.received=20;render();
    assert.equal(queue.children[0],row);
    assert.equal(row.children[1].children[1],cancel);
    assert.equal(cancel.disabled,true);
    cancel.click();assert.equal(posts.length,before+1);
    assert.equal(row.children[2].value,20);
    job.total=null;render();assert(!row.children[2].hasAttribute("value"));
    resolvePost({message:"Cancellation requested"});await pending;
    job.stage="failed";job.error="Download unavailable";job.can_cancel=false;job.can_retry=true;render();
    assert.equal(queue.children[0],row);assert.equal(cancel.textContent,"Retry");
    job.superseded=true;render();assert.equal(queue.children.length,0);
    job.superseded=false;job.stage="cancelled";job.interrupted=false;render();
    assert.equal(queue.children.length,0,"user cancellation must remove its retry row");
    job.interrupted=true;render();
    assert.equal(queue.children[0].children[1].children[1].textContent,"Retry");
    job.stage="pending";job.can_retry=false;job.can_cancel=true;render();
    renderLinkJobs({link_jobs:[]});assert.equal(queue.children.length,0);
  }
})().catch(error=>{console.error(error);process.exitCode=1});
"""
    subprocess.run(["node", "-"], input=DOM + _script() + harness + render + checks,
                   text=True, check=True, timeout=30)


@pytest.mark.skipif(shutil.which("node") is None, reason="requires Node.js")
def test_youtube_result_actions_respect_storage_and_request_lifecycle():
    page = portal._HTML
    start = page.index('(()=>{\n  const input=$("findInput"),search=$("youtubeSearch"),panel=')
    render = page[start:page.index("// #591:", start)]
    harness = r"""
class Node {
  constructor(){this.children=[];this.listeners={};this.value="";this.checked=false;this.disabled=false;this.hidden=true;this.textContent=""}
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
const requests=[];let finishAdd;
const post=(url,body)=>{
  requests.push([url,body]);
  if(url==="/api/search/youtube")return Promise.resolve({results:[{id:"abcdefghijk",title:"Example"}]});
  return new Promise(resolve=>{finishAdd=resolve});
};
"""
    checks = r"""(async()=>{
  const assert=(ok,msg)=>{if(!ok)throw Error(msg)};
  $("findInput").value="example";
  await $("youtubeSearch").listeners.click();
  const add=$("youtubeResults").children[0].children[1].children[0];
  linkStorageAvailable=false;
  const blocked=add.listeners.click();
  assert(requests.length===1,"unavailable storage must not submit");
  await blocked;
  assert($("youtubeSearchStatus").textContent.includes("storage is unavailable"),"explain storage problem");
  assert($("youtubeResults").children.length===1,"preserve search results");
  linkStorageAvailable=true;
  const pending=add.listeners.click();
  const duplicate=add.listeners.click();
  assert(requests.length===2,"duplicate result action submitted");
  await duplicate;
  finishAdd({message:"Accepted"});await pending;
  const accepted=add.listeners.click();
  assert(requests.length===2,"accepted result submitted again");
  await accepted;
  await $("youtubeSearch").listeners.click();
  const stale=$("youtubeResults").children[0].children[1].children[0];
  $("findInput").value="new query";$("findInput").listeners.input();
  const staleAttempt=stale.listeners.click();
  assert(requests.length===3,"stale result submitted");
  await staleAttempt;
})().catch(error=>{console.error(error);process.exitCode=1});"""
    subprocess.run(["node", "-"], input=harness + render + checks,
                   text=True, check=True, timeout=30)
