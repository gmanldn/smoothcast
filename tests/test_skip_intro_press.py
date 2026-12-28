"""#9330: pressing Skip intro in the page sends one seek to the end of the intro."""
from __future__ import annotations

import shutil
import subprocess

import pytest

import js_slice
from portal_page_js import JS

HARNESS = r"""
const assert=require("node:assert/strict");
const node=()=>({hidden:true,textContent:"",title:"",listeners:{},addEventListener(k,f){this.listeners[k]=f},
  click(){this.listeners.click()}});
const els={skipMarkRow:node(),skipMark:node()},$=id=>els[id];
const clock=String,extraTransportClient="page-1",sent=[];
let extraTransportSequence=0,busy=false,stalePage=false,csrf="paired",shortcutState=null,now=1000;
Date.now=()=>now;
const act=async(...call)=>{sent.push(call)};
var skipMarkKey="",skipMarkSince=0,skipMarkDone="";
const intro={kind:"intro",label:"Skip intro",start:60,end:150};
const show=(position,more={})=>{shortcutState={active:true,can_seek:true,position,title:"Film",
  session_id:"s".repeat(32),revision:7,skip_marks:[intro],...more};renderSkipMark(shortcutState)};
"""

CHECKS = r"""
show(59);assert.equal(els.skipMarkRow.hidden,true,"not offered before the intro");
els.skipMark.click();assert.equal(sent.length,0);
show(60);assert.equal(els.skipMarkRow.hidden,false);assert.equal(els.skipMark.textContent,"Skip intro");
now+=60000;show(100);
assert.equal(sent.length,0,"nothing is skipped until somebody presses it");
els.skipMark.click();
assert.deepEqual(sent,[["seek",undefined,{client_id:"page-1",command_id:"control-1",
  expected_session_id:"s".repeat(32),expected_revision:7,payload:{value:150}}]]);
show(150);assert.equal(els.skipMarkRow.hidden,true,"nothing left to skip");
els.skipMark.click();assert.equal(sent.length,1,"one press, one seek");
show(100);
for(const block of [()=>{busy=true},()=>{busy=false;stalePage=true},()=>{stalePage=false;csrf=""}]){
  block();els.skipMark.click();assert.equal(sent.length,1);
}
csrf="paired";show(100,{can_seek:false});
assert.equal(els.skipMarkRow.hidden,true,"a source that cannot seek offers no skip");
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js required")
def test_pressing_skip_intro_sends_exactly_one_seek_to_the_end_of_the_intro():
    functions = js_slice.functions(JS, "currentSkipMark", "sendSkipMark", "renderSkipMark")
    start = JS.index('$("skipMark")?.addEventListener("click"')
    wiring = JS[start:JS.index('$("chapterJump")', start)]
    done = subprocess.run(["node", "-"], input=HARNESS + functions + "\n" + wiring + CHECKS,
                          text=True, capture_output=True, timeout=30)
    assert done.returncode == 0, done.stderr
