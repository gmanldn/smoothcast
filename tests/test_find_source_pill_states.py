"""Each Find source pill shows searching, a result count or unavailable (#10133).

The served pill script runs in Node against a small page double; no browser, search or network.
"""
from __future__ import annotations

import shutil
import subprocess

import pytest

import portal_find_sources_js

PAGE = r"""
const assert=require("node:assert/strict");
const observers=new Map(),nodes={},linkCapabilities={youtube_search:true,magnet_search:true};
class Element{
  constructor(id){this.id=id;this.dataset={};this.attrs={};this.rows=0;this._text="";this._hidden=true;this.listeners={}}
  get textContent(){return this._text} set textContent(v){this._text=v;changed(this)}
  get hidden(){return this._hidden} set hidden(v){this._hidden=v;changed(this)}
  setAttribute(k,v){this.attrs[k]=v} addEventListener(n,f){this.listeners[n]=f}
  querySelectorAll(){return Array(this.rows).fill({})}
}
const changed=node=>{for(const run of observers.get(node)||[])run()};
class MutationObserver{constructor(run){this.run=run}observe(node){observers.set(node,[...(observers.get(node)||[]),this.run])}}
const $=id=>nodes[id]??=new Element(id),window={},localStorage={getItem:()=>null,setItem(){}};
const settle=()=>new Promise(setImmediate);
const pill=name=>[$(name+"Search").dataset.state,$(name+"Search").dataset.note,$(name+"Search").title];
"""

CHECKS = r"""
(async()=>{
  for(const name of ["magnet","youtube"]){
    const label={magnet:"Magnet",youtube:"YouTube"}[name],other=name==="magnet"?"youtube":"magnet";
    const panel=$(name+"ResultsPanel"),status=$(name+"SearchStatus"),out=$(name+"Results"),avail=$(name+"Availability");
    assert.equal(pill(name)[0],"idle");assert.equal(pill(name)[1],undefined);
    panel.hidden=false;status.textContent="Searching "+label+"…";await settle();
    assert.deepEqual(pill(name),["searching","…","Searching "+label+"…"]);
    assert.equal(pill(other)[0],"idle","one source's search is not shown on the other");
    out.rows=1;changed(out);await settle();
    assert.deepEqual(pill(name).slice(0,2),["results","1"]);
    out.rows=12;changed(out);await settle();
    assert.deepEqual(pill(name).slice(0,2),["results","12"],"the count follows the rows");
    out.rows=0;status.textContent="No results.";await settle();
    assert.equal(pill(name)[0],"idle","a finished search does not keep saying it is searching");
    linkCapabilities[name+"_search"]=false;avail.textContent=label+" search is not set up.";avail.hidden=false;await settle();
    assert.deepEqual(pill(name),["unavailable","unavailable",label+" search is not set up."]);
    linkCapabilities[name+"_search"]=true;avail.hidden=true;await settle();
    assert.equal(pill(name)[0],"idle","and it recovers when the source is back");
    assert.equal(pill(name)[1],undefined);
    panel.hidden=true;await settle();
  }
})().catch(error=>{console.error(error);process.exitCode=1});
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="requires Node.js")
def test_each_pill_shows_searching_a_count_or_unavailable():
    result = subprocess.run(["node", "-"], input=PAGE + portal_find_sources_js.JS + CHECKS,
                            capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
