"""#10131: clearing Find (the x and Esc) empties every kind of result, not only the box."""
from __future__ import annotations

import shutil
import subprocess

import pytest

from portal_page_js import JS

HARNESS = r"""
const assert=require("node:assert/strict");
class El{
  constructor(tag="x"){this.tagName=tag;this.children=[];this.dataset={};this.attributes={};this.listeners={};
    this.value="";this.textContent="";this.className="";this.hidden=false;this.disabled=false}
  addEventListener(type,fn){(this.listeners[type]??=[]).push(fn)}
  dispatchEvent(e){for(const fn of this.listeners[e.type]||[])fn(e)}
  click(){this.dispatchEvent({type:"click",preventDefault(){}})}
  append(...nodes){this.children.push(...nodes)} replaceChildren(...nodes){this.children=nodes} before(){} after(){} prepend(){}
  setAttribute(k,v){this.attributes[k]=String(v)} getAttribute(k){return this.attributes[k]??null}
  focus(){} matches(){return false} getClientRects(){return []}
  contains(node){return this===node||this.children.some(c=>c instanceof El&&c.contains(node))}
  querySelector(){return null}
  querySelectorAll(css){return this.children.flatMap(c=>c instanceof El?[...(css==="."+c.className?[c]:[]),...c.querySelectorAll(css)]:[])}
}
const elements={},$=id=>elements[id]??=new El();
$("findInfoPop").hidden=true;   // closed, as the page serves it; an open one would take Escape first
const film=new El("button");film.dataset.kind="film";
const document={createElement:tag=>new El(tag),addEventListener(){},
  querySelectorAll:css=>css.startsWith("#findChips")?[film]:[]};
const window={addEventListener(){}},location={hash:"#findPanel"};
const streams=[];
class EventSource{constructor(url){this.url=url;this.on={};this.closed=false;streams.push(this)}
  addEventListener(type,fn){this.on[type]=fn} close(){this.closed=true}
  emit(type,data){this.on[type]({data:JSON.stringify(data)})}}
let csrf="paired",youtubeSearchBusy=false,linkStorageAvailable=true;
const linkCapabilities={youtube_search:true,magnet_search:true};
const updateLinkControls=()=>{},clock=String,refresh=async()=>{};
const post=async()=>({results:[{id:"abcdefghijk",title:"Sintel clip"}]});
const postMagnetStream=async()=>({results:[{id:"a".repeat(40),title:"Sintel",kind:"film",source:"Fixture"}]});
const tick=()=>new Promise(resolve=>setImmediate(resolve));
"""

CHECKS = r"""
const input=$("findInput"),rows=()=>[$("findResults").children.length,$("youtubeResults").children.length,
  $("magnetResults").querySelectorAll(".queue-item").length];
const found={groups:[{type:"films",items:[{id:"f1",title:"Sintel",copies:[{origin:"local",online:true}]}]}],pending_origins:[]};
async function search(){
  input.value="Sintel";$("findForm").dispatchEvent({type:"submit",preventDefault(){}});
  streams.at(-1).emit("results",found);await tick();await tick();
  assert.deepEqual(rows(),[2,1,1],"the library heading and list, one video and one magnet are shown");
}
const clearWith={
  button:()=>$("findClear").click(),
  escape:()=>input.dispatchEvent({type:"keydown",key:"Escape",defaultPrevented:false,preventDefault(){}}),
};
(async()=>{
  for(const [how,clear] of Object.entries(clearWith)){
    await search();
    const live=streams.at(-1),asked=streams.length;
    clear();
    assert.equal(input.value,"",how);
    assert.deepEqual(rows(),[0,0,0],how+" leaves no result behind");
    assert.equal($("findStatus").textContent,"",how);
    assert.ok($("youtubeResultsPanel").hidden&&$("magnetResultsPanel").hidden,how);
    assert.ok(live.closed,how+" stops the search");
    assert.equal(streams.length,asked,how+" starts no other search");
    live.emit("more",found);await tick();
    assert.deepEqual(rows(),[0,0,0],how+": a late answer does not bring results back");
  }
  film.click();
  assert.equal(film.getAttribute("aria-pressed"),"true");
  await search();clearWith.escape();
  assert.equal(film.getAttribute("aria-pressed"),"false","the filter is cleared too");
  assert.deepEqual(rows(),[0,0,0]);
})().catch(error=>{console.error(error);process.exitCode=1});
"""


def _panel(opening: str, last: str) -> str:
    start = JS.index(opening)
    return JS[start:JS.index(last, start)]


def test_the_clear_button_and_escape_empty_library_youtube_and_magnet_results():
    if shutil.which("node") is None:
        pytest.skip("Node.js required")
    library = _panel('(()=>{\n  const input=$("findInput"),out=$("findResults")', "  // Every link to the folder browser") + "})();\n"
    external = _panel('(()=>{\n  const input=$("findInput"),search=$("youtubeSearch")', "// #591:")
    done = subprocess.run(["node", "-"], input=HARNESS + library + external + "{" + CHECKS + "}",
                          text=True, capture_output=True, timeout=30)
    assert done.returncode == 0, done.stderr
