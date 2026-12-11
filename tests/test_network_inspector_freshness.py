"""Network inspector: observed sample age, bounded read and session ownership."""
import shutil
import subprocess

import pytest
from portal_network_panel import panel_html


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


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js unavailable")
def test_mesh_node_inspector_search_selection_and_session_privacy():
    script = panel_html().split("<script>", 1)[1].split("</script>", 1)[0]
    harness = r"""
const assert=require("node:assert/strict");
let csrf="room-one",blade="meshPanel",next=0,observer;
const elements={},fetches=[];
class Element {
  constructor(tag="div"){
    this.tagName=tag;this.children=[];this.dataset={};this.style={};this.attributes={};
    this.listeners={};this.namespaceURI=tag==="svg"?"svg":null;this.hidden=false;
    this.disabled=false;this.value="";this.scrollWidth=0;this.clientWidth=0;this.scrollLeft=0;
  }
  set textContent(value){this.children=[];this._text=String(value)}
  get textContent(){return this._text!==undefined?this._text:this.children.map(child=>typeof child==="string"?child:child.textContent).join("")}
  append(...nodes){if(this._text!==undefined){this.children.push(this._text);this._text=undefined}this.children.push(...nodes)}
  replaceChildren(...nodes){this.children=nodes;this._text=undefined}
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
    headline:"v2.8.0 · up 5 min",capabilities:["portal"],addresses:[],ports:"mesh 7001",targets:[],clients:["Sam (room participant)"],sources:[],links:[]};
  const remote={node_id:"remote",name:"Office <img src=x onerror=alert(1)>",role:"Primary",platform:"Linux",version:"2.7.0",uptime:"Not reported",
    headline:"v2.7.0",capabilities:["relay"],addresses:[],ports:"mesh 7002",targets:["TV (dlna, ready)"],clients:["controller (controller)"],sources:[],links:[]};
  window.scRenderMeshProfiles([remote,local]);
  const search=elements.netNodeSearch,select=elements.netNodeSelect;
  const detail=document.getElementById("netNodeDetail");
  assert.equal(select.disabled,false);
  assert.deepEqual(select.children.map(option=>option.value),["local","remote"],"mesh computers sort by name");
  assert.equal(select.value,"local","local computer is the safe initial selection");
  assert.equal(elements.netNodeName.textContent,"Living room");
  assert.match(elements.netNodeFacts.textContent,/Private to each computer/);
  assert.doesNotMatch(elements.netNodeFacts.textContent,/192\.0\.2\./);

  search.value="relay";search.dispatch("input");
  assert.deepEqual(select.children.map(option=>option.value),["remote"],"search covers reported capability");
  assert.equal(select.value,"remote");
  assert.equal(elements.netNodeName.textContent,remote.name,"untrusted names remain text");
  assert.ok(elements.netNodeFacts.children.every(row=>row.tagName!=="img"));
  assert.doesNotMatch(elements.netNodeFacts.textContent,/Sam \(room participant\)/,"remote participant names stay private");

  search.value="";search.dispatch("input");select.value="remote";select.dispatch("change");
  const updated={...remote,name:"Office renamed",uptime:"6 min",headline:"v2.7.0 · up 6 min"};
  window.scRenderMeshProfiles([local,updated]);
  assert.equal(select.value,"remote","refresh preserves selected node identity");
  assert.equal(elements.netNodeName.textContent,"Office renamed","selected facts refresh in place");
  assert.equal(fetches.length,1,"search and selection do not trigger discovery or device actions");
  assert.deepEqual(fetches,["/api/network"]);

  csrf="room-two";window.scRenderNetwork({});
  assert.equal(search.value,"");
  assert.equal(select.disabled,true);
  assert.doesNotMatch(detail.textContent,/Office renamed|Sam \(room participant\)/,
    "a new room session clears prior node details");
})().catch(error=>{console.error(error);process.exitCode=1});
"""
    subprocess.run(["node", "-e", harness], check=True, timeout=10)
