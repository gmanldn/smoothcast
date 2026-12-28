"""Mesh stream estimates must follow fresh reports without rebuilding rows."""
from __future__ import annotations

from pathlib import Path
import shutil
import subprocess
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from portal_mesh_panel import panel_html


@pytest.mark.skipif(shutil.which("node") is None, reason="requires Node.js")
def test_fresh_identical_position_reanchors_mesh_stream_clock():
    script = panel_html().split("<script>", 1)[1].split("</script>", 1)[0]
    helpers = script[script.index("function meshRoomPlaybackSummary(state){"):
                     script.index("  function model(){")]
    harness = r"""
const assert=require("node:assert/strict");
const elements={};
const $=id=>elements[id]||=( {textContent:""} );
function element(tag){return {tag,children:[],dataset:{},attrs:{},
 append(...nodes){this.children.push(...nodes)},
 replaceChildren(...nodes){this.children=nodes},
 setAttribute(k,v){this.attrs[k]=v}}}
const document={createElement:element};
elements.meshStreamList=element("ul");
const window={};
const put=(id,value)=>{$(id).textContent=String(value)};
const plural=(n,w)=>n+" "+w+(n===1?"":"s");
const el=(tag,cls,value)=>{const n=element(tag);n.className=cls;n.textContent=value;return n};
let now=100000,tick;
const Date={now:()=>now};
const setInterval=fn=>{tick=fn;return 1};
"""
    scenario = r"""
const sample={receiver:"TV",title:"Film",protocol:"Cast",state:"PLAYING",position:30,duration:120,is_local:true,observed_age_ms:0};
const other={receiver:"Speaker",title:"Track",protocol:"DLNA",state:"PLAYING",position:10,duration:11,is_local:false,observed_age_ms:5000};
const paused={receiver:"Paused TV",title:"Film",protocol:"Cast",state:"PAUSED",position:5,duration:120,observed_age_ms:30000};
const show=(a,b=other)=>window.scRenderMeshRoom({network_activity:[paused,a,b]});
const rows=()=>elements.meshStreamList.children;
show(sample);
const first=rows()[1],second=rows()[2],frozen=rows()[0];
assert.equal(first.children[2].value,30);
assert.equal(frozen.children[2].value,5);
now+=15000;tick();
assert.equal(first.children[2].value,45);
show({...sample,observed_age_ms:0});
assert.equal(rows()[1],first,"retain DOM row");
assert.equal(first.children[2].value,30,"fresh identical position must correct old estimate");
assert.equal(first.children[3].textContent,"0:30 / 2:00");
assert.equal(second.children[2].value,11,"bounded by duration");
now+=5000;tick();
assert.equal(first.children[2].value,35);
show({...sample,observed_age_ms:5000});
assert.equal(rows()[1],first);
assert.equal(first.children[2].value,35,"cached reading with age continues the same estimate");
show({...sample,observed_age_ms:null});
assert.equal(first.children[2].value,35,"missing evidence does not reset");
now+=1000;tick();
assert.equal(first.children[2].value,36);
assert.equal(frozen.children[2].value,5,"paused is not extrapolated");
show({...sample,state:"PAUSED",observed_age_ms:0});
const stopped=rows()[1];assert.equal(stopped.children[2].value,30);
now+=10000;tick();assert.equal(stopped.children[2].value,30);
window.scRenderMeshRoom({network_activity:[]});
assert.equal(rows().length,0);
// A new observation without age is not permission to extrapolate.
show({...sample,observed_age_ms:null});
const unknown=rows()[1];
now+=1000;tick();assert.equal(unknown.children[2].value,30);
assert.match(unknown.children[3].textContent,/Awaiting fresh report/);
// A valid observation begins a bounded estimate without rebuilding the row.
show(sample);assert.equal(rows()[1],unknown);
now+=29999;tick();assert.ok(Math.abs(unknown.children[2].value-59.999)<1e-9);
assert.doesNotMatch(unknown.children[3].textContent,/Awaiting fresh report/);
now+=1;tick();assert.equal(unknown.children[2].value,60);
assert.match(unknown.children[3].textContent,/Awaiting fresh report/);
now+=60000;tick();assert.equal(unknown.children[2].value,60);
show({...sample,observed_age_ms:null});now+=1000;tick();
assert.equal(unknown.children[2].value,60,"missing age cannot renew horizon");
show({...sample,observed_age_ms:91000});
assert.equal(unknown.children[2].value,30,"already stale report shows observed position");
assert.match(unknown.children[3].textContent,/Awaiting fresh report/);
show({...sample,observed_age_ms:0});
assert.equal(rows()[1],unknown);assert.equal(unknown.children[2].value,30);
assert.doesNotMatch(unknown.children[3].textContent,/Awaiting fresh report/);
now+=1000;tick();assert.equal(unknown.children[2].value,31);
show({...sample,position:40,observed_age_ms:-1});
const invalid=rows()[1];now+=2000;tick();assert.equal(invalid.children[2].value,40);
assert.match(invalid.children[3].textContent,/Awaiting fresh report/);
"""
    subprocess.run(["node", "-"], input=harness + helpers + scenario,
                   text=True, check=True, timeout=30)
