"""#9777 unverified results: the link box opens before it is filled, and the panel reads."""
from __future__ import annotations

import json
import shutil
import subprocess

import pytest

import torznab_settings_view

_HARNESS = r"""
const all=[],listeners={};
const make=(tag,text,cls)=>{const n={tag,textContent:text||"",style:{},kids:[],hidden:false,
  append(...k){this.kids.push(...k)},replaceChildren(...k){this.kids=k},setAttribute(){},after(){}};all.push(n);return n};
const box={hidden:true,value:"",dispatchEvent(){},scrollIntoView(){},select(){},
  focus(){this.focusedOpen=!this.hidden}};
const anchor=make("div"),el=id=>id==="linkInput"?box:id==="magnetResultsPanel"?anchor:null;
const buttons={},button=(text,why,fn)=>buttons[text]=fn;
global.location={hash:"#findPanel"};
global.Event=class{};
global.openLinkAcquisition=()=>{box.hidden=false};
global.addEventListener=(type,fn)=>(listeners[type]=listeners[type]||[]).push(fn);
addEventListener("hashchange",openLinkAcquisition);   // the page's own, registered first
eval(SCRIPT);
const note=()=>all.filter(n=>n.cls!==0&&n.tag==="p").pop().textContent;
const out={};
showUnverified([],true,true);out.searching=note();
showUnverified([],false);out.backoff=note().includes("try again later");
showUnverified([{id:"a".repeat(40),title:"Film",size:null,seeders:null}],true);
buttons["Put in link box"]();out.early=box.value;out.hash=location.hash;
for(const fn of listeners.hashchange)fn();
out.open=box.focusedOpen;out.filled=box.value.startsWith("magnet:?");
out.block=all.find(n=>n.tag==="strong").style.display;
console.log(JSON.stringify(out));
"""


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
def test_unverified_results_open_the_link_box_and_say_what_is_happening():
    html = torznab_settings_view.section_html()
    script = html[html.index("let unverifiedSeq="):html.index("async function findUnverified")]
    source = f"const SCRIPT={json.dumps(script)};\n{_HARNESS}"
    done = subprocess.run(["node", "-e", source], capture_output=True, text=True, timeout=30, check=True)
    assert json.loads(done.stdout) == {
        "searching": "Searching your indexer…", "backoff": True, "early": "", "hash": "linkInput",
        "open": True, "filled": True, "block": "block"}


_SWITCHED_OFF = r"""
const note=[];let hidden=null;
global.lastRoom={can_rename:true};
global.fetch=async()=>({ok:true,json:async()=>({show_unverified:true})});
global.post=async()=>({enabled:false,unverified:[],complete:true});   // switched off mid-search
const make=(tag,text)=>({tag,textContent:text||"",style:{},append(){},replaceChildren(){},setAttribute(){},after(){}});
let panel;
const el=id=>id==="findInput"?{value:"sintel"}:id==="magnetResultsPanel"?{after(n){panel=n}}:null;
eval(SCRIPT);
findUnverified().then(()=>console.log(JSON.stringify({hidden:panel.hidden})));
"""


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
def test_switching_off_mid_search_leaves_no_searching_note():
    html = torznab_settings_view.section_html()
    script = html[html.index("let unverifiedSeq="):html.index('el("findForm")?.addEventListener')]
    source = f"const SCRIPT={json.dumps(script)};\n{_SWITCHED_OFF}"
    done = subprocess.run(["node", "-e", source], capture_output=True, text=True, timeout=30, check=True)
    assert json.loads(done.stdout) == {"hidden": True}
