"""Network inspector: observed sample age, bounded read and session ownership."""
import json
import shutil
import subprocess

import mesh_acquisition_activity
import mesh_model
import network_activity
import peer_discovery
import portal_screens
import pytest
from portal_network_panel import panel_html


def test_network_map_scroll_region_is_keyboard_accessible_and_motion_safe():
    markup = panel_html()
    assert ('<div id="netMapScroll" tabindex="0" role="region" '
            'aria-label="Scrollable live network map">' in markup)
    assert ('#netMapScroll:focus-visible{'
            'outline:2px solid var(--accent);outline-offset:2px}' in markup)
    assert '#netMapScroll{overflow:auto;max-height:min(60vh,32rem)}' in markup
    assert '@media(max-width:640px){#netMap{min-width:620px}' in markup
    assert '@media(prefers-reduced-motion:no-preference)' in markup


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js unavailable")
def test_network_map_draws_only_observed_local_peer_links():
    script = panel_html().split("<script>", 1)[1].split("</script>", 1)[0]
    harness = r"""
const assert=require("node:assert/strict");
let csrf="room",blade="meshPanel";
class Element {
  constructor(tag="div"){this.tagName=tag;this.children=[];this.attrs={};this.dataset={};this.style={};this.listeners={};this.namespaceURI=tag==="svg"?"svg":null;this.hidden=false;this.value="";this.scrollWidth=0;this.clientWidth=0}
  set textContent(value){this.children=[];this.text=String(value)}
  get textContent(){return this.text||this.children.map(child=>child.textContent||"").join("")}
  append(...items){this.children.push(...items)}
  replaceChildren(...items){this.children=items}
  setAttribute(name,value){this.attrs[name]=String(value)}
  getAttribute(name){return name==="data-room-blade"?blade:this.attrs[name]||null}
  addEventListener(name,fn){this.listeners[name]=fn}
}
const elements={};
const document={hidden:false,getElementById:id=>elements[id]||(elements[id]=new Element(id==="netMap"?"svg":"div")),createElement:tag=>new Element(tag),createElementNS:(_ns,tag)=>new Element(tag)};
const window={};
class MutationObserver{constructor(fn){this.fn=fn}observe(){}}
const setInterval=()=>1,clearInterval=()=>{},setTimeout=()=>1,clearTimeout=()=>{};
const fetch=()=>new Promise(()=>{});
__SCRIPT__
const local={node_id:"local",name:"This room",role:"This device",platform:"Linux",version:"2.8.0",headline:"local",
  targets:[],clients:[],links:[{peer:"Joined computer",peer_kind:"target",healthy:true,text:"12 ms"}]};
const joined={node_id:"joined",name:"Joined computer",role:"Node",platform:"Linux",version:"2.8.0",headline:"joined",
  targets:[],clients:[],links:[]};
window.scRenderMeshProfiles([local,joined]);
window.scRenderNetwork({peers:[{id:"candidate",name:"Found candidate",joined:false,compatible:true}]});
const lines=()=>elements.netMap.children.filter(item=>item.tagName==="line");
assert.equal(lines().length,0,"discovery and target-name collisions do not imply a peer edge");
local.links=[{peer:"joined",peer_kind:"node",healthy:true,text:"12 ms"}];
window.scRenderMeshProfiles([local,joined]);
assert.equal(lines().length,1,"the measured local-to-peer edge is shown");
assert.equal(lines()[0].attrs.x1,"360");assert.equal(lines()[0].attrs.y1,"200");
assert.notEqual(lines()[0].attrs.x2,"360");
assert.match(elements.netMap.textContent,/Found candidate/);
const peer=()=>elements.netMap.children.find(item=>item.attrs["data-node-id"]==="joined");
assert.equal(peer().attrs.role,"button");assert.equal(peer().attrs.tabindex,"0");
assert.equal(peer().attrs["aria-pressed"],"false");
const select=elements.netNodeSelect;select.value="local";select.listeners.change();
assert.equal(elements.netNodeName.textContent,"This room");
let prevented=false;
peer().listeners.keydown({key:"Enter",preventDefault(){prevented=true}});
assert.ok(prevented);assert.equal(elements.netNodeName.textContent,"Joined computer");
assert.equal(peer().attrs["aria-pressed"],"true");
select.value="local";select.listeners.change();
peer().listeners.click();
assert.equal(elements.netNodeName.textContent,"Joined computer","pointer selection opens the same safe inspector");
const many=Array.from({length:20},(_,index)=>({node_id:"peer-"+index,name:"Mesh peer "+index,role:"Node",platform:"Linux",version:"2.8.0",
  headline:"peer",targets:[],clients:[],links:[]}));
const positions=()=>new Map(elements.netMap.children.filter(item=>item.attrs["data-node-id"])
  .map(item=>[item.attrs["data-node-id"],[item.attrs.cx,item.attrs.cy]]));
window.scRenderMeshProfiles([local,...many]);
window.scRenderNetwork({peers:[{id:"potential",name:"Potential peer",joined:false,compatible:true}]});
assert.equal(elements.netMap.attrs.viewBox,"0 0 2400 620");
assert.equal(positions().size,20,"the dense map includes every peer in a 20-node mesh");
const candidate=elements.netMap.children.find(item=>item.attrs["data-candidate-id"]==="potential");
assert.ok(candidate,"potential peers appear in the dense map");
const outerRadius=((Number(candidate.attrs.cx)-1200)/930)**2+((Number(candidate.attrs.cy)-310)/250)**2;
assert.ok(Math.abs(outerRadius-1)<1e-9,"potential peers use the outer orbit");
const first=positions();
window.scRenderMeshProfiles([local,...many.slice().reverse()]);
assert.deepEqual(positions(),first,"peer positions follow stable identities rather than feed order");
""".replace("__SCRIPT__", script)
    subprocess.run(["node", "-e", harness], check=True, timeout=15)


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js unavailable")
def test_network_measurement_freshness_and_delayed_session_fence():
    script = panel_html().split("<script>", 1)[1].split("</script>", 1)[0]
    harness = r"""
const assert=require("node:assert/strict");
let now=100000,csrf="first",pane="meshPanel",hidden=false,seq=0,observer;
const timers=new Map(),intervals=new Map(),requests=[];
Date.now=()=>now;
Date.prototype.toLocaleTimeString=function(){return String(this.getTime())};
class Element {
  constructor(){this.children=[];this.dataset={};this.style={};this.listeners={};this.textContent="";this.namespaceURI="svg";this.hidden=false}
  setAttribute(){}
  getAttribute(){return pane}
  append(...nodes){this.children.push(...nodes)}
  replaceChildren(...nodes){this.children=nodes}
  addEventListener(name,fn){this.listeners[name]=fn}
  get firstElementChild(){return this.children[0]||(this.children[0]=new Element())}
}
const elements={};
const document={hidden:false,getElementById:id=>elements[id]||(elements[id]=new Element()),
  createElement:()=>new Element(),createElementNS:()=>new Element()};
const window={};
class MutationObserver{constructor(fn){observer=fn}observe(){}}
const setInterval=(fn,ms)=>{intervals.set(++seq,fn);return seq};
const clearInterval=id=>intervals.delete(id);
const setTimeout=(fn,ms)=>{timers.set(++seq,{fn,ms});return seq};
const clearTimeout=id=>timers.delete(id);
const fetch=(_path,options)=>new Promise((resolve,reject)=>{
  requests.push({resolve,options});
  options.signal.addEventListener("abort",()=>reject(Object.assign(Error("aborted"),{name:"AbortError"})),{once:true});
});
BLOCK
const flush=()=>new Promise(setImmediate);
const tick=async()=>{for(const fn of intervals.values())fn();await flush()};
const reading=(address)=>({link:{available:true,kind:"wired",address,rx_bps:1000,tx_bps:2000,neighbours:2,summary:"Measured"}});
const age=()=>elements.netLinkAge.textContent;
(async()=>{
  assert.equal(requests.length,1);
  requests[0].resolve({ok:true,json:async()=>reading("192.0.2.1")});
  await flush();
  assert.equal(age(),"Updated 100000");
  now+=5000;window.scRenderNetwork({});assert.equal(age(),"Updated 100000");
  await tick();assert.equal(requests.length,2);
  now+=1000;requests[1].resolve({ok:false});await flush();
  assert.match(age(),/Last measured 100000/);
  assert.match(elements.netVerdict.textContent,/Last known/);
  now+=10000;await tick();assert.equal(requests.length,3);
  let release;requests[2].resolve({ok:true,json:()=>new Promise(done=>{release=done})});await flush();
  csrf="second";window.scRenderNetwork({});
  assert.equal(elements.netAddress.textContent,"—");
  release(reading("192.0.2.99"));await flush();
  assert.equal(elements.netAddress.textContent,"—");
  await tick();assert.equal(requests.length,4);
  assert.equal(timers.size,1);
  const deadline=[...timers.values()][0];assert.equal(deadline.ms,8000);
  deadline.fn();await flush();assert.equal(requests[3].options.signal.aborted,true);
  assert.equal(timers.size,0);
  // The obsolete response must not reset the established failure backoff.
  now+=10000;await tick();assert.equal(requests.length,4);
  now+=10000;await tick();assert.equal(requests.length,5);
  requests[4].resolve({ok:true,json:async()=>reading("192.0.2.2")});await flush();
  assert.equal(elements.netAddress.textContent,"192.0.2.2");
  assert.equal(age(),"Updated "+now);
  now+=16000;window.scRenderNetwork({});assert.match(age(),/Last measured/);
  await tick();assert.equal(requests.length,6);
  pane="livePanel";observer();await flush();assert.equal(requests[5].options.signal.aborted,true);
  assert.equal(timers.size,0);
  assert.equal(intervals.size,0);
})().catch(e=>{console.error(e);process.exitCode=1});
""".replace("BLOCK", script)
    subprocess.run(["node", "-e", harness], check=True, timeout=10)


def test_mesh_node_inspector_search_selection_and_session_privacy():
    script = panel_html().split("<script>", 1)[1].split("</script>", 1)[0]
    caps = {
        "nodes": mesh_model.MAX_NODES,
        "targets": mesh_model.MAX_TARGETS,
        "unjoined": peer_discovery.MAX_PEERS,
        "activeReceivers": network_activity.MAX_RECEIVERS,
        "screens": portal_screens.MAX_SCREENS,
        "jobs": mesh_acquisition_activity.MAX_VISIBLE_JOBS,
        "eventChanges": 64,
    }
    harness = (
        r"""
const assert=require("node:assert/strict");
const caps=__CAPS__;
let createdElements=0;
let now=100000,csrf="room-one",blade="meshPanel",next=0,observer;
Date.now=()=>now;
const elements={},fetches=[];
class Element {
  constructor(tag="div"){
    createdElements++;
    this.tagName=tag;this.children=[];this.dataset={};this.style={};this.attributes={};
    this.listeners={};this.namespaceURI=tag==="svg"?"svg":null;this.hidden=false;
    this.disabled=false;this.value="";this.scrollWidth=0;this.clientWidth=0;this.scrollLeft=0;
  }
  set textContent(value){this.children=[];this._text=String(value)}
  get textContent(){return this._text!==undefined?this._text:this.children.map(child=>typeof child==="string"?child:child.textContent).join("")}
  append(...nodes){if(this._text!==undefined){this.children.push(this._text);this._text=undefined}this.children.push(...nodes)}
  replaceChildren(...nodes){this.children=nodes;this._text=undefined}
  removeChild(node){const index=this.children.indexOf(node);if(index>=0)this.children.splice(index,1);return node}
  setAttribute(name,value){this.attributes[name]=String(value)}
  getAttribute(name){return name==="data-room-blade"?blade:this.attributes[name]||null}
  addEventListener(name,fn){this.listeners[name]=fn}
  dispatch(name){if(this.listeners[name])this.listeners[name]({target:this})}
  get firstElementChild(){return this.children[0]}
}
const document={hidden:false,getElementById:id=>elements[id]||(elements[id]=new Element(id==="netMap"?"svg":"div")),
  createElement:tag=>new Element(tag),createElementNS:(_ns,tag)=>new Element(tag)};
const window={};
class MutationObserver{constructor(fn){observer=fn}observe(){}}
const setInterval=()=>++next,clearInterval=()=>{};
const setTimeout=()=>++next,clearTimeout=()=>{};
const fetch=(path,options)=>{fetches.push(String(path));return new Promise(()=>{})};
""" + script + r"""
(async()=>{
  const local={node_id:"local",name:"Living room",role:"This device",platform:"Linux",version:"2.8.0",uptime:"5 min",
    headline:"v2.8.0 · up 5 min",capabilities:["portal"],addresses:[],ports:"mesh 7001",targets:[],clients:["Sam (room participant)"],sources:[],
    links:[{peer:"remote",peer_kind:"mesh",healthy:true,text:"12 ms"}]};
  const remote={node_id:"remote",name:"Office <img src=x onerror=alert(1)>",role:"Primary",platform:"Linux",version:"2.7.0",uptime:"Not reported",
    headline:"v2.7.0",capabilities:["relay"],addresses:[],ports:"mesh 7002",targets:["TV (dlna, ready)"],clients:["controller (controller)"],sources:[],links:[]};
  const leaving={node_id:"leaving",name:"Test bench",role:"Leaving",platform:"Windows",version:"2.7.1",uptime:"Unknown",
    headline:"Leaving",capabilities:["browser","sync"],addresses:[],ports:"Not reported",targets:[],clients:[],sources:[],links:[]};
  window.scRenderMeshProfiles([remote,leaving,local]);
  const search=elements.netNodeSearch,select=elements.netNodeSelect;
  const detail=document.getElementById("netNodeDetail");
  assert.equal(select.disabled,false);
  assert.deepEqual(select.children.map(option=>option.value),["local","remote","leaving"],"mesh computers sort by name");
  assert.equal(select.value,"local","local computer is the safe initial selection");
  assert.equal(elements.netNodeName.textContent,"Living room");
  assert.ok(elements.netNodeCount.textContent.endsWith("· selected: Living room"),"the live status identifies the details shown");
  assert.match(elements.netNodeFacts.textContent,/Private to each computer/);
  assert.match(elements.netNodeFacts.textContent,/Joined mesh/);
  assert.match(elements.netNodeFacts.textContent,/Received by this browser 0 s ago/);
  assert.match(elements.netNodeFacts.textContent,/Discovery source \/ discovery age.*Not reported by the mesh profile/);
  assert.match(elements.netNodeFacts.textContent,/Unavailable/);
  assert.doesNotMatch(elements.netNodeFacts.textContent,/192\.0\.2\./);

  now+=31000;window.scRenderNetwork({});
  assert.match(elements.netNodeFacts.textContent,/Last known · Received by this browser 31 s ago/,
    "the profile age advances on the existing room update and is marked last known after 30 seconds");
  now-=62000;window.scRenderNetwork({});
  assert.match(elements.netNodeFacts.textContent,/Unknown · local clock changed/,
    "a backward local clock adjustment does not produce a negative or fabricated age");
  now+=62000;window.scRenderNetwork({});

  search.value="relay";search.dispatch("input");
  assert.deepEqual(select.children.map(option=>option.value),["remote"],"search covers reported capability");
  assert.equal(select.value,"remote");
  assert.equal(elements.netNodeName.textContent,remote.name,"untrusted names remain text");
  assert.ok(elements.netNodeCount.textContent.endsWith("· selected: "+remote.name),"selection changes are announced without inserting markup");
  assert.ok(elements.netNodeFacts.children.every(row=>row.tagName!=="img"));
  assert.doesNotMatch(elements.netNodeFacts.textContent,/Sam \(room participant\)/,"remote participant names stay private");

  search.value="";search.dispatch("input");select.value="remote";select.dispatch("change");
  const updated={...remote,name:"Office renamed",uptime:"6 min",headline:"v2.7.0 · up 6 min"};
  window.scRenderMeshProfiles([local,updated,leaving]);
  assert.equal(select.value,"remote","refresh preserves selected node identity");
  assert.equal(elements.netNodeName.textContent,"Office renamed","selected facts refresh in place");
  assert.match(elements.netNodeFacts.textContent,/Not reported/);

  const stateFilter=elements.netNodeState,roleFilter=elements.netNodeRole,platformFilter=elements.netNodePlatform,capabilityFilter=elements.netNodeCapability;
  stateFilter.value="leaving";stateFilter.dispatch("change");
  assert.deepEqual(select.children.map(option=>option.value),["leaving"],"state filter distinguishes leaving membership");
  assert.match(elements.netNodeSummary.textContent,/Leaving mesh/);
  stateFilter.value="";roleFilter.value="Primary";roleFilter.dispatch("change");
  assert.deepEqual(select.children.map(option=>option.value),["remote"],"role filters use reported profile roles");
  roleFilter.value="";platformFilter.value="Windows";platformFilter.dispatch("change");
  assert.deepEqual(select.children.map(option=>option.value),["leaving"],"platform filters use reported platforms");
  platformFilter.value="";capabilityFilter.value="browser";capabilityFilter.dispatch("change");
  assert.deepEqual(select.children.map(option=>option.value),["leaving"],"capability filters use reported capabilities");
  capabilityFilter.value="";capabilityFilter.dispatch("change");
  select.value="remote";select.dispatch("change");

  const firstState={room_transfers:[{id:"opaque-transfer",title:"Private Film.mkv",stage:"receiving"}],
    mesh_link_activity:{available:true,nodes:[{node:"remote",name:"Private node name",freshness:"live",jobs:[{id:"opaque-job",kind:"youtube",stage:"downloading",received:3,total:9,rate:1}]}]}};
  window.scRenderNetwork(firstState);
  window.scRenderMeshEvents({type:"snapshot",nodes:[local,updated]},"snapshot-1");
  assert.equal(elements.netNodeEvents.children.length,0,"snapshot seeds presence without inventing a timeline event");
  window.scRenderNetwork({room_transfers:[{id:"opaque-transfer",title:"Private Film.mkv",stage:"verifying"}],
    mesh_link_activity:{available:true,nodes:[{node:"remote",name:"Private node name",freshness:"live",jobs:[{id:"opaque-job",kind:"youtube",stage:"queueing",received:3,total:9,rate:1}]}]}});
  window.scRenderMeshProfiles([{...local,links:[{peer:"remote",peer_kind:"mesh",healthy:false,text:"Unavailable"}]},updated,leaving]);
  window.scRenderMeshEvents({type:"delta",changes:[{kind:"added",node_id:"guest-id",node:{node_id:"guest-id",name:"Private remote name"}}]},"delta-1");
  window.scRenderMeshEvents({type:"delta",changes:[{kind:"removed",node_id:"guest-id"}]},"delta-2");
  window.scRenderMeshEvents({type:"delta",changes:[{kind:"added",node_id:"guest-id",node:{node_id:"guest-id",name:"Private remote name"}}]},"delta-3");
  assert.match(elements.netNodeFacts.textContent,/active job · Queueing 1/);
  assert.match(elements.netNodeFacts.textContent,/1 room transfer · Verifying 1/);
  assert.match(elements.netNodeFacts.textContent,/Room transfers \(not attributed to a mesh node\).*1 room transfer · Verifying 1/,
    "room-wide transfer stages are not attributed to the selected computer");
  assert.match(elements.netNodeFacts.textContent,/Active data route.*Unknown · no complete hop evidence/,
    "a route stays unknown without hop-by-hop evidence");
  const eventText=elements.netNodeEvents.textContent;
  assert.match(eventText,/Room transfer · Status changed/);
  assert.match(eventText,/Mesh acquisition · Job status changed/);
  assert.match(eventText,/This computer's link · Measured link degraded/);
  assert.match(eventText,/A mesh computer rejoined/);
  assert.doesNotMatch(eventText,/guest-id|opaque-transfer|opaque-job|Private Film|Private node name|Private remote name/,
    "timeline omits node identifiers, titles and remote names");
  const changed=()=>(elements.netNodeEvents.textContent.match(/reported status changed/g)||[]).length;
  const update=(sections,cursor)=>window.scRenderMeshEvents({type:"delta",changes:[{kind:"updated",node_id:"remote",sections,node:{node_id:"remote"}}]},cursor);
  const before=changed();
  update(["edges"],"links-1");update(["edges","sources"],"links-2");
  assert.equal(changed(),before,"changes this page is never shown do not fill the timeline");
  update(["edges","targets"],"targets-1");update(undefined,"unknown-1");
  assert.equal(changed(),before+2,"visible or unspecified changes are still reported");
  window.scRenderNetwork({...firstState,room_transfers:[],mesh_link_activity:firstState.mesh_link_activity});
  assert.match(elements.netNodeEvents.textContent,/No longer reported; outcome unknown/);
  for(let index=0;index<30;index++)window.scRenderMeshEvents({type:"delta",changes:[{kind:"added",node_id:"bounded-"+index,node:{node_id:"bounded-"+index}}]},"bounded-cursor-"+index);
  assert.equal(elements.netNodeEvents.children.length,24,"timeline retains only its newest 24 events");
  assert.equal(fetches.length,1,"search and selection do not trigger discovery or device actions");
  assert.deepEqual(fetches,["/api/network"]);

  csrf="room-two";window.scRenderNetwork({});
  assert.equal(search.value,"");
  assert.equal(stateFilter.value,"");
  assert.equal(select.disabled,true);
  assert.equal(elements.netNodeEvents.children.length,0,"room changes discard prior timeline data");
  assert.doesNotMatch(detail.textContent,/Office renamed|Sam \(room participant\)/,
    "a new room session clears prior node details");
})().catch(error=>{console.error(error);process.exitCode=1});
""")
    harness = harness.replace("__CAPS__", json.dumps(caps))
    budget = r"""
const targetLabels=Array.from({length:caps.targets},(_,i)=>`Target ${i} (cast, ready)`);
const maxProfiles=Array.from({length:caps.nodes},(_,i)=>({
  node_id:i===0?"local":i===1?"remote":"mesh-"+i,
  name:i===0?"Living room":i===1?"Office renamed":"Mesh node "+i,
  role:i===0?"This device":i===1?"Primary":"Member",platform:"Linux",version:"2.8.0",uptime:"1 min",
  headline:"v2.8.0",capabilities:["cast"],addresses:[],ports:"mesh 7001",targets:targetLabels,clients:[],sources:[],links:[]
}));
const foundPeers=Array.from({length:caps.unjoined},(_,i)=>({id:"found-"+i,name:"Found node "+i,joined:false,compatible:true,version:"2.8.0"}));
const activeReceivers=Array.from({length:caps.activeReceivers},(_,i)=>({receiver:"Active receiver "+i,protocol:"Cast",title:"Media "+i,state:"PLAYING"}));
const screens=Array.from({length:caps.screens},(_,i)=>({name:"Browser screen "+i,state:"connected"}));
const jobs=Array.from({length:caps.jobs},(_,i)=>({node:maxProfiles[i].node_id,name:"Mesh node "+i,freshness:"live",
  jobs:[{id:"job-"+i,kind:"youtube",stage:"downloading",received:1,total:2,rate:1}]}));
const transfers=Array.from({length:24},(_,i)=>({id:"transfer-"+i,stage:"receiving"}));
window.scRenderNetwork({peers:foundPeers,network_activity:activeReceivers,screens,room_transfers:transfers,
  mesh_link_activity:{available:true,nodes:jobs}});
createdElements=0;
window.scRenderMeshProfiles(maxProfiles);
const rowBudget=1+(caps.nodes-1)+caps.unjoined+caps.targets+caps.activeReceivers+caps.screens;
assert.equal(elements.netMachines.children.length,rowBudget,"the list represents joined nodes, found peers and local receivers once each");
assert.equal(elements.netNodeSelect.children.length,caps.nodes,"the inspector exposes every supported mesh profile");
assert.equal(elements.netNodeFacts.children.length,16,"selection detail remains compact at maximum target count");
assert.ok(createdElements<2000,`maximum profile snapshot created ${createdElements} elements (budget: 2,000)`);

createdElements=0;
const burst=Array.from({length:caps.eventChanges},(_,i)=>({kind:"added",node_id:"burst-"+i,node:{node_id:"burst-"+i}}));
window.scRenderMeshEvents({type:"delta",changes:burst},"max-event-burst");
assert.equal(elements.netNodeEvents.children.length,24,"the timeline retains only the newest 24 events");
assert.ok(createdElements<=caps.eventChanges*3,`maximum event delta created ${createdElements} elements`);
"""
    subprocess.run(["node", "-e", harness + budget], check=True, timeout=10)
