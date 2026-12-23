"""Portal avoids idle animation and redundant snapshot DOM rebuilding."""
import json
import shutil
import subprocess

import mesh_beacon
import mesh_model
import network_activity
import portal
import portal_network_panel
import portal_screens
import pytest


@pytest.mark.skipif(shutil.which("node") is None, reason="requires Node.js")
def test_playhead_scheduler_stops_on_idle_hidden_end_and_expiry():
    html = portal._HTML
    # Isolate timing from the unrelated media identity and DOM renderer.
    clock = html[html.index("function clock(s){"):html.index("function nowPlayingTitle(")]
    code = html[html.index("function projectPosition("):html.index("let queueRenderKey=")]
    harness = """
const assert=require("node:assert/strict");
let csrf="session",stalePage=false;
const document={hidden:false};
let now=0,serial=0;
const timers=new Map();
const performance={now:()=>now};
const setTimeout=(f,ms)=>{timers.set(++serial,f);return serial};
const clearTimeout=id=>timers.delete(id);
const fields={progress:{},elapsed:{},seek:{}};
const $=id=>fields[id];
const editingControls=new Set();
const tick=(ms)=>{now+=ms;const callbacks=[...timers.values()];timers.clear();for(const f of callbacks)f()};
"""
    checks = """
assert.equal(timers.size,0);
trackPlayhead({state:"PAUSED",position:3,duration:10});
assert.equal(timers.size,0);
// A direct re-arm (e.g. visibility change) must also refuse paused playback.
schedulePlayhead();
assert.equal(timers.size,0);
trackPlayhead({state:"PLAYING",position:3,duration:10});
assert.equal(timers.size,1);
tick(200);
assert.equal(timers.size,1);
trackPlayhead({state:"PLAYING",position:9.95,duration:10});
tick(200);
assert.equal(fields.progress.value,10);
assert.equal(timers.size,0);
trackPlayhead({state:"PLAYING",position:1,duration:10});
document.hidden=true;stopPlayhead();
assert.equal(timers.size,0);
document.hidden=false;schedulePlayhead();
assert.equal(timers.size,1);
csrf="";tick(200);
assert.equal(timers.size,0);
"""
    subprocess.run(["node", "-"], input=harness + clock + code + checks,
                   text=True, check=True, timeout=30)


@pytest.mark.skipif(shutil.which("node") is None, reason="requires Node.js")
def test_snapshot_renderers_guard_unchanged_content():
    html = portal._HTML
    network = html[html.index("function renderNetworkActivity("):html.index("function renderSharedQueue(")]
    people = html[html.index("let homePeopleKey=null;"):html.index("// Recovery hint for the standalone offline page")]
    initials = html[html.index("function initials("):html.index("const activityLines=")]
    harness = r"""
const assert=require("node:assert/strict");
let writes=0,replacements=0,networkActivityKey=null;
class Node {
  constructor(){this.children=[];this.style={};this.value=""}
  get textContent(){return this.value}
  set textContent(v){writes++;this.value=v}
  append(...items){this.children.push(...items)}
  replaceChildren(...items){replacements++;this.children=items}
}
const fields={homePeople:new Node(),networkActivityRows:new Node(),networkActivitySummary:new Node()};
const $=id=>fields[id],document={createElement:()=>new Node()};
const clock=s=>String(Math.floor(s));
"""
    checks = r"""
const room={me:{id:"1"},participants:[{id:"1",name:"Alex",color:"blue",online:true}]};
const stream={title:"Film",receiver:"TV",protocol:"Cast",state:"PLAYING",position:1.1,duration:60};
renderHomePeople(room);renderNetworkActivity([stream]);
const person=fields.homePeople.children[0],row=fields.networkActivityRows.children[0];
writes=replacements=0;
renderHomePeople(JSON.parse(JSON.stringify(room)));
renderNetworkActivity([{...stream,position:1.9}]);
assert.equal(writes,0);assert.equal(replacements,0);
assert.equal(fields.homePeople.children[0],person);
assert.equal(fields.networkActivityRows.children[0],row);
renderNetworkActivity([{...stream,position:2.1}]);
assert.equal(writes,1);assert.equal(replacements,0);
assert.equal(fields.networkActivityRows.children[0],row);
renderHomePeople({...room,participants:[{...room.participants[0],online:false}]});
assert.equal(replacements,1);assert.match(fields.homePeople.children[0].className,/offline/);
"""
    subprocess.run(["node", "-"], input=harness + initials + network + people + checks,
                   text=True, check=True, timeout=30)


@pytest.mark.skipif(shutil.which("node") is None, reason="requires Node.js")
def test_network_machine_list_has_a_max_input_dom_budget():
    # The feed caps permit 232 machine rows here; each refresh stays below
    # 1,500 created elements even when every mesh node reports 64 targets.
    html = portal_network_panel.panel_html()
    renderer = html[html.index("function machineRow("):html.index("function drawNodeInspector(")]
    caps = {
        "joined": mesh_model.MAX_NODES - 1,
        "targetsPerNode": mesh_model.MAX_TARGETS,
        "unjoined": mesh_beacon.MAX_PEERS,
        "localTargets": mesh_model.MAX_TARGETS,
        "activeReceivers": network_activity.MAX_RECEIVERS,
        "screens": portal_screens.MAX_SCREENS,
    }
    harness = r"""
const assert=require("node:assert/strict");
const caps=__CAPS__;
let created=0;
class Node {
  constructor(){created++;this.children=[];this.value="";this.dataset={}}
  set textContent(value){this.value=String(value)}
  get textContent(){return this.value}
  setAttribute(){}
  append(...items){this.children.push(...items)}
  replaceChildren(...items){this.children=items}
}
const fields={netMachines:new Node()};
const $=id=>fields[id],net={link:null};
const el=(tag,cls,text)=>{const n=new Node();n.tag=tag;n.className=cls||"";if(text!==undefined)n.textContent=text;return n};
const plural=(n,word)=>n+" "+word+(n===1?"":"s");
const short=(text,max)=>String(text||"").slice(0,max);
const put=()=>{};
const targets=Array.from({length:caps.targetsPerNode},(_,i)=>({name:"Target "+i,kind:"cast",state:"ready"}));
const joined=Array.from({length:caps.joined},(_,i)=>({name:"Mesh node "+i,role:i===0?"Primary":"Member",joined:true,platform:"Linux",capabilities:["Cast"],targets}));
const unjoined=Array.from({length:caps.unjoined},(_,i)=>({name:"Found node "+i,joined:false,version:"2.8.0",compatible:true,capabilities:[],targets:[]}));
const receiverCount=caps.localTargets+caps.activeReceivers+caps.screens;
const receivers=Array.from({length:receiverCount},(_,i)=>({name:"Receiver "+i,kind:"Cast",state:"ready",selected:true}));
const rowsBefore=created,rowsExpected=1+joined.length+unjoined.length+receivers.length;
"""
    checks = r"""
drawMachines({roomName:"Lab",mine:{headline:"Local node"},casting:false,others:[...joined,...unjoined],receivers});
const rows=fields.netMachines.children;
assert.equal(rows.length,rowsExpected);
assert.match(rows[1].children.at(-1).textContent,new RegExp(caps.targetsPerNode+" reported targets"));
const createdForRender=created-rowsBefore;
assert.ok(createdForRender<1500,`max supported snapshot exceeded 1,500 elements: ${createdForRender}`);
"""
    subprocess.run(
        ["node", "-"],
        input=harness.replace("__CAPS__", json.dumps(caps)) + renderer + checks,
        text=True, check=True, timeout=30,
    )
