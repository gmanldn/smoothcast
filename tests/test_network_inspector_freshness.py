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
  constructor(){this.children=[];this.dataset={};this.style={};this.textContent="";this.namespaceURI="svg";this.hidden=false}
  setAttribute(){}
  getAttribute(){return pane}
  append(...nodes){this.children.push(...nodes)}
  replaceChildren(...nodes){this.children=nodes}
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
