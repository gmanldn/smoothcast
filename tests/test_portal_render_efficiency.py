"""Portal avoids idle animation and redundant snapshot DOM rebuilding."""
import shutil
import subprocess

import pytest
import portal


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
