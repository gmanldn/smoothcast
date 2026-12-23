"""Smart Upload progress follows each file and the host-confirmed resume position."""
import shutil
import subprocess

import pytest

import portal_page_js


@pytest.mark.skipif(not shutil.which("node"), reason="requires Node.js")
@pytest.mark.parametrize("mode", ["batch", "resume", "verify", "invalid"])
def test_smart_upload_progress_uses_current_file_and_confirmed_offset(mode):
    source = portal_page_js.JS
    controller = "async function smartUploadRun()" + source.split(
        "async function smartUploadRun()", 1)[1].split(
        '$("smartUploadFiles").addEventListener("change"', 1)[0]
    harness = r'''
const assert=require("node:assert/strict"),crypto=require("node:crypto");
const mode=process.argv[2],id="a".repeat(32),session="auth";
const files=[new Blob([Buffer.alloc(100)])];files[0].name="first.mp4";
if(mode==="batch"){const b=new Blob([Buffer.alloc(100)]);b.name="second.mp4";files.push(b)}
const nodes={smartUploadFiles:{files,value:""},smartUploadProgress:{value:mode==="batch"?0:17},smartUploadStatus:{textContent:"previous status"}};
const $=key=>nodes[key],showError=(key,text)=>nodes[key].textContent=text;
let csrf=session,stalePage=false,smartRunning=false,uploading=false,smartPaused=false,smartShareMode=false,pendingUpload=null,batchFiles=null;
let smartTransfer=mode==="batch"?null:{files,index:0,id,digest:"b".repeat(64),session};
function syncSmartUpload(){}function updateUploadControls(){}function resetSmartUpload(){smartTransfer=null}
const loginButton={},window={dispatchEvent(){}};
function scSha256(){const hash=crypto.createHash("sha256");return {update:bytes=>hash.update(bytes),hex:()=>hash.digest("hex")}}
const validUploadProgress=(v,s)=>Number.isSafeInteger(v)&&v>=0&&v<=s&&s>0;
const validUploadChunkSize=s=>s===100,initialUploadChunkSize=s=>s,nextUploadChunkSize=s=>s,fileUnits=String;
let offset=mode==="resume"||mode==="invalid"?40:mode==="verify"?100:0,stored=false;
const reservations=[],puts=[],completions=[];
const progress=()=>nodes.smartUploadProgress.value;
const message=()=>nodes.smartUploadStatus.textContent;
async function uploadRequest(method,path,body){
  if(path==="/api/openapi.json")return {components:{schemas:{UploadStart:{properties:{storage_only:{type:"boolean"},expected_sha256:{type:"string"}}}}}};
  if(path==="/api/uploads"){
    reservations.push([JSON.parse(body).name,progress()]);offset=0;stored=false;
    return {id,storage_only:true};
  }
  if(method==="PUT"){puts.push([offset,progress(),message()]);offset+=body.size;return {size:100,received:offset,committed:offset,ready_to_cast:false}}
  if(method==="POST"){completions.push(progress());stored=true;return {storage_only:true,receipt_saved:true,dispatch_state:"stored"}}
  return {storage_only:mode!=="invalid",id,size:100,received:offset,committed:offset,ready_to_cast:false,
    chunk_size:100,complete:stored,receipt_saved:stored,dispatch_state:stored?"stored":"not_submitted"};
}
'''
    scenario = r'''
(async()=>{
  await smartUploadRun();
  if(mode==="invalid"){
    assert.equal(progress(),17,"unconfirmed host state cannot move progress");
    assert.equal(puts.length,0);assert.equal(completions.length,0);
    assert.match(message(),/reservation not confirmed/);return;
  }
  assert.match(message(),/verified and stored/);
  assert.equal(progress(),100);
  if(mode==="batch"){
    assert.deepEqual(reservations,[["first.mp4",0],["second.mp4",0]],"new file must not inherit completed progress");
    assert.deepEqual(puts.map(x=>x.slice(0,2)),[[0,0],[0,0]]);
  }else if(mode==="resume"){
    assert.deepEqual(puts.map(x=>x.slice(0,2)),[[40,40]],"resume paints confirmed received bytes before sending more");
    assert.match(puts[0][2],/40 received/);
    assert.match(puts[0][2],/40 durable/);
  }else{
    assert.equal(puts.length,0);assert.deepEqual(completions,[100],"all bytes received before verification");
  }
})().catch(err=>{console.error(err);process.exitCode=1});
'''
    subprocess.run(["node", "-", mode], input=harness + controller + scenario,
                   text=True, check=True, timeout=10)
