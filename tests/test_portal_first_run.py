"""Web first-run "Get started" card (#2007, #211): driven by real status, honest, removable."""
from __future__ import annotations

import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import portal  # noqa: E402
import portal_first_run  # noqa: E402
import portal_page_js  # noqa: E402

# Same jargon rule as tests/test_portal_guest_ux.py (#599): the card is guest-visible.
JARGON = re.compile(r"\b(receivers?|hosts?|acquisitions?|acquire|worker|chunk|offset|advertised)\b", re.I)


def test_status_render_syncs_the_card_as_it_stores_the_state():
    # The card reads shortcutState; the render that stores it must repaint the card at once.
    assert "shortcutState=s;window.scSyncGetStarted&&window.scSyncGetStarted();" in portal_page_js.JS
    assert "setInterval" not in portal_first_run.SCRIPT


def test_card_ships_in_the_room_page_and_builds_dom_safely():
    assert portal_first_run.SCRIPT in portal_page_js.JS
    assert portal_first_run.SCRIPT in portal._page().decode("utf-8")
    script = portal_first_run.SCRIPT
    assert "innerHTML" not in script and "document.write" not in script and "eval(" not in script
    assert portal_first_run.HIDE_KEY in script and "__HIDE_KEY__" not in script


def test_card_links_only_to_sections_the_page_has():
    html = portal._page().decode("utf-8")
    for target in re.findall(r'link\("#([A-Za-z]+)"', portal_first_run.SCRIPT):
        assert f'id="{target}"' in html, target
    assert 'id="playback"' in html and "home-player-column" in html


def test_card_copy_uses_plain_words():
    strings = re.findall(r'"([^"\n;=(){}]*[A-Za-z]{3,}[^"\n;=(){}]*)"', portal_first_run.SCRIPT)
    visible = [text for text in strings if " " in text]
    assert "Switch the TV or speaker on and check it is on the same Wi-Fi, or open the screen page on a TV, tablet or laptop." in visible
    assert [text for text in visible if JARGON.search(text)] == []


HARNESS = r"""
const assert=require("node:assert/strict");
class Node{constructor(tag){this.tagName=tag;this.attrs={};this.children=[];this.dataset={};this.hidden=false;this.textContent="";this.listeners={}}
  setAttribute(k,v){this.attrs[k]=String(v);if(k==="id")this.id=String(v)}
  append(...kids){for(const k of kids)this.children.push(k)}
  addEventListener(name,fn){this.listeners[name]=fn}
  after(node){this.parentInserted=node}
  closest(sel){return sel===".home-workspace"?column:null}}
const column=new Node("div"),playback=new Node("section");playback.id="playback";
let intervals=[];
const store=new Map();
global.localStorage={getItem:k=>store.has(k)?store.get(k):null,setItem:(k,v)=>store.set(k,String(v))};
global.setInterval=(fn)=>{intervals.push(fn);return intervals.length};
global.document={getElementById:id=>id==="playback"?playback:null,createElement:tag=>new Node(tag)};
global.shortcutState=null;
const events={};let localActive=false;
global.window={scLocalPreview:{active:()=>localActive},addEventListener:(n,f)=>{events[n]=f}};
"""

SCENARIO = r"""
const card=column.parentInserted;
assert.ok(card,"card is inserted after the player workspace, not inside it");
assert.equal(card.id,"getStarted");
assert.equal(card.children[0].attrs.class,"get-started-head");
assert.equal(card.children[0].children[1].id,"getStartedHide");
assert.equal(card.children[0].children[1].attrs["aria-label"],"Dismiss getting started");
assert.equal(card.children.length,3,"no redundant introduction or full-width dismissal row");
// No timer: the status render syncs the card in the same frame as the player (#3396).
assert.equal(intervals.length,0,"the card must not lag status on a timer");
assert.equal(typeof window.scSyncGetStarted,"function");
const tick=()=>window.scSyncGetStarted();
const find=(node,id)=>{if(node.id===id)return node;for(const c of node.children||[]){if(c instanceof Node){const r=find(c,id);if(r)return r}}return null};
const text=node=>[node.textContent,...(node.children||[]).map(c=>c instanceof Node?text(c):String(c))].join(" ");
assert.equal(card.hidden,true,"no status yet: nothing is claimed");
// Fresh install: no TV or speaker, nothing waiting.
shortcutState={state:"IDLE",active:false,receiver:"",queue:[],queue_total:0,screens:[]};tick();
assert.equal(card.hidden,false);
const target=find(card,"getStartedTarget"),media=find(card,"getStartedMedia");
assert.equal(card.children[1].children[0],media,"media first");
assert.match(text(target),/optional/i);
assert.equal(target.dataset.done,"0");assert.match(text(target),/Optional/);
assert.equal(media.dataset.done,"0");assert.match(text(media),/Nothing yet/);
// Open browser screens are counted but do not count as chosen.
shortcutState={...shortcutState,screens:[{id:"a"},{id:"b"}]};tick();
assert.equal(target.dataset.done,"0");assert.match(text(target),/2 screens are open/);
// Discovery rows from the daemon status are listed; health line follows scanning and emptiness.
const health=find(card,"getStartedHealth");
shortcutState={...shortcutState,screens:[],receivers:[],receivers_scanning:true};tick();
assert.match(health.textContent,/Looking for TVs and speakers/);assert.equal(health.hidden,false);
shortcutState={...shortcutState,receivers_scanning:false};tick();
assert.match(health.textContent,/Nothing found on your network yet/);
shortcutState={...shortcutState,receivers:[{name:"Kitchen speaker",selectable:true},{name:"Bedroom TV",selectable:false}]};tick();
assert.match(text(target),/Choose in Settings on this computer: Kitchen speaker\./);
assert.match(text(target),/Not available yet: Bedroom TV\./);
assert.equal(health.textContent,"");assert.equal(health.hidden,true);
shortcutState={...shortcutState,receivers:undefined,screens:[{id:"a"},{id:"b"}]};tick();
// Something queued, still no TV or speaker: stays, media step done.
shortcutState={...shortcutState,queue_total:3};tick();
assert.equal(card.hidden,false);assert.equal(media.dataset.done,"1");assert.match(text(media),/3 items are waiting/);
assert.match(text(media),/no TV needed/);
localActive=true;events["sc-local-preview-change"]();assert.equal(card.hidden,true);
localActive=false;events["sc-local-preview-change"]();assert.equal(card.hidden,false);
// A TV or speaker chosen and something waiting: setup is complete, card goes.
shortcutState={...shortcutState,receiver:"Living room TV"};tick();
assert.equal(card.hidden,true);
// Chosen but the queue emptied again: the next step is shown again.
shortcutState={...shortcutState,queue_total:0};tick();
assert.equal(card.hidden,false);assert.equal(target.dataset.done,"1");assert.match(text(target),/Selected: Living room TV/);
assert.doesNotMatch(text(target),/Ready to play/);
shortcutState={...shortcutState,state_label:"Ready"};tick();assert.equal(health.hidden,true,"room playback label is not connection evidence");
// Anything playing hides it.
shortcutState={...shortcutState,active:true};tick();
assert.equal(card.hidden,true);
// Hide is remembered on this device.
shortcutState={...shortcutState,active:false,receiver:""};tick();
assert.equal(card.hidden,false);
find(card,"getStartedHide").listeners.click();
assert.equal(card.hidden,true);
assert.equal(store.get("__HIDE_KEY__"),"1");
tick();assert.equal(card.hidden,true,"hidden for good after Hide");
"""


@pytest.mark.skipif(not shutil.which("node"), reason="requires Node.js")
def test_card_follows_status_and_hides_when_set_up_playing_or_dismissed():
    scenario = SCENARIO.replace("__HIDE_KEY__", portal_first_run.HIDE_KEY)
    subprocess.run(["node", "-"], input=HARNESS + portal_first_run.SCRIPT + scenario,
                   text=True, check=True, timeout=30)


@pytest.mark.skipif(not shutil.which("node"), reason="requires Node.js")
def test_first_run_upload_opens_guarded_picker_without_changing_active_transfer():
    main = portal_page_js.JS
    helper = "function chooseQueueUpload(){" + main.split(
        "function chooseQueueUpload(){", 1)[1].split(
        '$("homeUpload").addEventListener', 1)[0]
    fixture = r"""
let uploading=false,pendingUpload=null,batchFiles=null,quickCastIntent=true;
let opens=0,updates=0,errors=0,ended=0;
function endQuickCastFlow(keep){assert.equal(keep,0);ended++}
const picker={click(){opens++},focus(){}},queue={checked:false};
const lookup=document.getElementById;
document.getElementById=id=>id==="videoFile"?picker:id==="uploadQueue"?queue:lookup(id);
const $=id=>document.getElementById(id);
function updateUploadControls(){updates++}
function showError(){errors++}
"""
    checks = r"""
const findUpload=node=>node.attrs?.href==="#uploadCard"?node:node.children?.map(findUpload).find(Boolean);
const uploadLink=findUpload(column.parentInserted);
assert.ok(uploadLink);
assert.equal(typeof uploadLink.listeners.click,"function");
uploadLink.listeners.click();
assert.equal(opens,1);assert.equal(updates,1);assert.equal(ended,1);assert.equal(quickCastIntent,false);assert.equal(queue.checked,true);
for(const state of ["upload","pending","batch"]){
  uploading=state==="upload";pendingUpload=state==="pending"?{}:null;batchFiles=state==="batch"?[]:null;
  quickCastIntent=true;queue.checked=false;
  const before=errors;
  uploadLink.listeners.click();
  assert.equal(opens,1);assert.equal(updates,1);assert.equal(ended,1);assert.equal(errors,before+1);
  assert.equal(quickCastIntent,true);assert.equal(queue.checked,false);
}
"""
    subprocess.run(["node", "-"], input=HARNESS + fixture + helper + portal_first_run.SCRIPT + checks,
                   text=True, check=True, timeout=30)



@pytest.mark.skipif(not shutil.which("node"), reason="requires Node.js")
def test_dismissal_survives_unavailable_browser_storage():
    fixture = r"""
let reads=0;
localStorage.getItem=()=>{reads++;throw Error("blocked")};
localStorage.setItem=()=>{throw Error("blocked")};
shortcutState={active:false,receiver:"",queue_total:0};
"""
    checks = r"""
const card=column.parentInserted;
assert.equal(card.hidden,false);
for(let i=0;i<50;i++){
  shortcutState.queue_total=i%2;window.scSyncGetStarted();
}
assert.equal(reads,1);
card.children[0].children[1].listeners.click();
assert.equal(card.hidden,true);
shortcutState.queue_total=2;window.scSyncGetStarted();
assert.equal(card.hidden,true);
"""
    subprocess.run(["node", "-"], input=HARNESS + fixture + portal_first_run.SCRIPT + checks,
                   text=True, check=True, timeout=30)
