"""All file-drop surfaces must select for review, never implicitly cast."""
import shutil
import subprocess

import pytest

import portal_page_js


@pytest.mark.skipif(not shutil.which("node"), reason="requires Node.js")
def test_all_file_drop_surfaces_clear_stale_cast_intent_and_preserve_busy_upload():
    source = portal_page_js.JS
    start = "function canDropQueueFiles(event)"
    script = start + source.split(start, 1)[1].split(
        '$("cancelUpload").addEventListener("click"', 1)[0]
    harness = r"""
const assert=require("node:assert/strict");
let uploading=false,pendingUpload=null,batchFiles=null,quickCastIntent=false,csrf="fixture";
let starts=0,changes=0,errors=[],focuses=0;
const location={hash:"#homePanel"};
class Element{
  constructor(){this.files=[];this.listeners={};this.checked=false;this.disabled=false;this.hidden=false;this.classList={add(){},remove(){}}}
  addEventListener(name,fn){this.listeners[name]=fn}
  dispatchEvent(e){changes++;this.listeners[e.type]?.(e)}
  click(){starts++}
  focus(){focuses++}
  contains(){return false}
  scrollIntoView(){}
}
const uploadPanel=new Element(),queuePanel=new Element(),window=new Element();
const nodes={videoFile:new Element(),uploadQueue:new Element(),uploadButton:new Element(),queueFeedback:new Element()};
const $=id=>nodes[id];
const Event=class{constructor(type){this.type=type}};
function showError(id,text){errors.push(text)}
function updateUploadControls(){}
function lengthFor(){}
function setLocalUploads(){}
function transferView(){}
function drop(target,file){
  const e={dataTransfer:{types:["Files"],files:[file]},target:{closest(){return null}},
           defaultPrevented:false,preventDefault(){this.defaultPrevented=true}};
  target.listeners.drop(e);return e;
}
"""
    checks = r"""
const file={name:"fixture.mp4",size:100};
for(const panel of [uploadPanel,queuePanel,window]){
  quickCastIntent=true;nodes.uploadQueue.checked=false;nodes.videoFile.files=[];
  const n=changes, priorStarts=starts, priorFocus=focuses;
  assert.equal(drop(panel,file).defaultPrevented,true);
  assert.equal(starts,priorStarts);assert.equal(changes,n+1);
  assert.equal(quickCastIntent,false);assert.equal(nodes.uploadQueue.checked,true);
  assert.equal(nodes.videoFile.files[0],file);assert.equal(focuses,priorFocus+1);
  for(const state of ["active","pending","batch"]){
    uploading=state==="active";pendingUpload=state==="pending"?{}:null;batchFiles=state==="batch"?[]:null;
    quickCastIntent=true;nodes.uploadQueue.checked=false;
    assert.equal(drop(panel,{name:"other.mp4",size:100}).defaultPrevented,true);
    assert.equal(starts,priorStarts);assert.equal(changes,n+1);
    assert.equal(quickCastIntent,true);assert.equal(nodes.uploadQueue.checked,false);
    assert.equal(nodes.videoFile.files[0],file);
    uploading=false;pendingUpload=null;batchFiles=null;
  }
}
assert.equal(starts,0);
"""
    subprocess.run(["node", "-"], input=harness + script + checks,
                   text=True, check=True, timeout=30)
