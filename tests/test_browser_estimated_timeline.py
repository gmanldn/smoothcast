"""Catalogue estimates must never stop the browser's source clock (#9085)."""
import json
import shutil
import subprocess

import pytest

import portal


HARNESS = r"""
const assert=require('node:assert/strict');
let now=0,timer=null,delay=0;
const document={hidden:false},csrf='token',stalePage=false,editingControls=new Set(),performance={now:()=>now};
const nodes={};
const $=id=>nodes[id]??={value:0,textContent:'',present:true,hasAttribute(){return this.present},removeAttribute(){this.present=false}};
const clock=x=>x.toFixed(1);
function setTimeout(fn,ms){timer=fn;delay=ms;return 1}function clearTimeout(){timer=null}
function tick(ms){now+=ms;const f=timer;timer=null;assert.ok(f,'timer stopped');f()}
"""


@pytest.mark.parametrize("flags", [{}, {"duration_catalogue_estimate": True},
                                  {"external_provenance": "provider"},
                                  {"external_provenance": "estimate"}])
def test_estimate_is_not_a_playback_endpoint(flags):
    if not shutil.which("node"):
        pytest.skip("node is not installed")
    source = portal._HTML
    start = source.index("function projectPosition(")
    end = source.index("let queueRenderKey=", start)
    scenario = r"""
const flags=FLAGS;
const state={title:'Film',session_id:'s',state:'PLAYING',position:99,duration:100,rate:1,...flags};
trackPlayhead(state);
assert.equal($('elapsed').textContent,'99.0');
tick(1000);
assert.equal($('elapsed').textContent,'100.0');
if(Object.keys(flags).length){
  tick(1000);assert.equal($('elapsed').textContent,'101.0');assert.equal($('duration').textContent,'Length unknown');assert.equal($('progress').present,false);assert.equal(delay,250);
  tick(1000);assert.equal($('elapsed').textContent,'102.0');
}else{assert.equal(timer,null);assert.equal(projectPosition(state,0,5000),100)}
""".replace("FLAGS", json.dumps(flags))
    result = subprocess.run(["node", "-"], input=HARNESS + source[start:end] + scenario,
                            capture_output=True, text=True, timeout=30, check=False)
    assert result.returncode == 0, result.stderr
