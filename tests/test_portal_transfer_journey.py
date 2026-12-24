"""Browser-only transfer-stage and queue control contracts (no GUI or receiver)."""
from __future__ import annotations

from html.parser import HTMLParser
import re
import shutil
import subprocess
import pytest
import portal
import portal_pool_panel


class Elements(HTMLParser):
    def __init__(self):
        super().__init__()
        self.ids = {}

    def handle_starttag(self, tag, attrs):
        data = dict(attrs)
        if "id" in data:
            assert data["id"] not in self.ids
            self.ids[data["id"]] = data


def test_upload_journey_and_queue_accessibility():
    page = Elements()
    page.feed(portal._HTML)
    for name in ("transferSteps", "transferStage", "transferBytes", "transferRate",
                 "transferEta", "transferDestination", "transferPercent",
                 "pauseUpload", "cancelUpload", "uploadProgress", "queueFeedback",
                 "transferLiveHeading", "transferFileName", "transferOperation",
                 "transferElapsed", "transferInFlight", "transferResponse",
                 "transferDelivery", "transferAck", "transferEvents", "transferRoomState"):
        assert name in page.ids
    assert page.ids["queueFeedback"]["aria-live"] == "polite"
    assert page.ids["uploadProgress"]["aria-label"] == "File transfer bytes received"
    # Five transfer steps; the stylesheet also has one [data-stage] selector.
    assert len(re.findall(r'<[a-zA-Z][^>]*\sdata-stage="', portal._HTML)) == 5
    assert "Cross-node routing will appear only when" in portal._HTML
    assert 'if(pauseRequested)throw Error("Transfer paused")' in portal._HTML
    assert 'state=await uploadRequest("GET","/api/uploads/"+pendingUpload.id)' in portal._HTML
    assert 'queue_revision:queueRevision' in portal._HTML
    assert 'body.queue_command_id=' in portal._HTML
    assert "Queue action was not applied:" in portal._HTML
    assert "Play requested; waiting for the TV or speaker to start." in portal._HTML


def test_smart_share_is_separate_arbitrary_file_flow_with_reselect():
    page = Elements()
    page.feed(portal_pool_panel.panel_html())
    assert "smartShareOpen" in page.ids and "smartShareResults" in page.ids
    assert "smartShareLinks" in page.ids
    script = portal._HTML.split("<script>", 1)[1].split("</script>", 1)[0]
    assert 'files.removeAttribute("accept")' in script
    assert 'request("POST","/api/share"' in script
    assert "notLocalBody.reselect_id=pendingReselectShareId" in script
    assert "shareBody.reselect_id=pendingReselectShareId" in script
    assert "Not local · link can pull while this page keeps the source open" in script


def test_real_browser_progress_code_reports_only_acknowledged_bytes():
    if not shutil.which("node"):
        pytest.skip("Node.js needed for the headless JS contract")
    script = portal._HTML.split("<script>", 1)[1].split("</script>", 1)[0]
    helper = script[script.index("const TRANSFER_STAGES="):
                    script.index("const MAX_UPLOAD_CHUNK_BYTES=")]
    harness = """
const assert=require("node:assert/strict");
let now=0;const performance={now:()=>now};
const steps=["choose","prepare","transfer","verify","deliver"].map(stage=>({
  dataset:{stage},classList:{v:new Set(),toggle(k,v){if(v)this.v.add(k);else this.v.delete(k)},
    contains(k){return this.v.has(k)}},attrs:{},
  setAttribute(k,v){this.attrs[k]=v},removeAttribute(k){delete this.attrs[k]}}));
const el={transferSteps:{children:steps},uploadQueue:{checked:true},
  transferDestination:{},transferPercent:{},transferBytes:{},transferRate:{},
  transferEta:{},transferStage:{},uploadProgress:{max:1,value:0}};
const $=id=>el[id];
let batchCastTargetName=null;  // selected cast target; declared later on the real page
function localUploadProgress(){}  // list painting lives outside the extracted slice
let pendingUpload=null;  // page-level resume record, declared outside the extracted slice
"""
    checks = """
transferView("choose");
assert.equal(el.uploadProgress.value,0);
transferView("prepare",0,10485760);
assert(steps[1].classList.contains("active"));
transferView("transfer",0,10485760);
now=1500;transferView("transfer",2097152,10485760);
assert.equal(el.transferPercent.textContent,"20%");
assert.equal(el.uploadProgress.value,2097152);
assert(el.transferRate.textContent.includes("MiB/s"));
assert(el.transferEta.textContent.includes("remaining"));
assert.equal(el.transferDestination.textContent,"Up Next");
el.uploadQueue.checked=false;
transferView("verify",10485760,10485760);
assert.equal(el.transferPercent.textContent,"100%");
assert(steps[3].classList.contains("active"));
assert.equal(steps[3].attrs["aria-current"],"step");
assert.equal(el.transferDestination.textContent,"TV or speaker (pending)");
batchCastTargetName="Living Room TV";
transferView("verify",10485760,10485760);
assert.equal(el.transferDestination.textContent,
  "Living Room TV (requested; playback unconfirmed)","selected target must be shown");
batchCastTargetName=null;
transferView("deliver",10485760,10485760);
assert(steps[4].classList.contains("active"));
transferView("transfer",10485761,10485760);
assert.equal(el.uploadProgress.value,0,"invalid byte count must never be displayed");
"""
    subprocess.run(["node", "-"], input=harness+helper+checks,
                   check=True, timeout=30, text=True)

def test_stalled_transfer_stops_showing_a_stale_rate_and_eta():
    """A paused or stalled upload must not keep advertising its last speed and 'remaining' time (#570)."""
    if not shutil.which("node"):
        pytest.skip("Node.js needed for the headless JS contract")
    script = portal._HTML.split("<script>", 1)[1].split("</script>", 1)[0]
    helper = script[script.index("const TRANSFER_STAGES="):
                    script.index("const MAX_UPLOAD_CHUNK_BYTES=")]
    harness = """
const assert=require("node:assert/strict");
let now=0;const performance={now:()=>now};
const el={transferSteps:{children:[]},uploadQueue:{checked:true},
  transferDestination:{},transferPercent:{},transferBytes:{},transferRate:{},
  transferEta:{},transferStage:{},uploadProgress:{max:1,value:0}};
const $=id=>el[id];
const clock=s=>String(s);
let batchCastTargetName=null;
function localUploadProgress(){}
let pendingUpload=null;
"""
    checks = """
const TOTAL=10485760;
transferView("transfer",0,TOTAL);
now=1000;transferView("transfer",1048576,TOTAL);
assert(el.transferRate.textContent.includes("/s")&&el.transferEta.textContent.includes("remaining"));
now=2000;transferView("transfer",2097152,TOTAL);
// The connection goes quiet; a later call with the same byte count (pause, retry note) must not repeat the old rate.
now=12000;transferView("transfer",2097152,TOTAL,"Paused — Resume available");
assert(!el.transferRate.textContent.includes("MiB/s"),"stale rate: "+el.transferRate.textContent);
assert(!el.transferEta.textContent.includes("remaining"),"stale ETA: "+el.transferEta.textContent);
assert.equal(el.transferRate.textContent,"Waiting for data…");
// Progress resumes: a fresh rate is measured from the stall point, not averaged over the silence.
now=13000;transferView("transfer",3145728,TOTAL);
assert(el.transferRate.textContent.includes("MiB/s"),el.transferRate.textContent);
assert(el.transferEta.textContent.includes("remaining"));
"""
    subprocess.run(["node", "-"], input=harness+helper+checks,
                   check=True, timeout=30, text=True)


def test_pause_aborts_chunk_retry_without_implicit_resend():
    if not shutil.which("node"):
        pytest.skip("Node.js needed for the headless JS contract")
    script = portal._HTML.split("<script>", 1)[1].split("</script>", 1)[0]
    segment = script[script.index("async function sendChunk("):
                     script.index("// Keep only upload metadata.", script.index("async function sendChunk("))]
    harness = """
const assert=require("node:assert/strict");
let pauseRequested=false,cancelUpload=false,csrf="session";
let calls=0;
const file={size:12,slice:(a,b)=>({start:a,end:b})};
async function uploadRequest(){
  calls++;
  if(calls===1){pauseRequested=true;throw Error("aborted by user");}
  return {received:12};
}
function showError(){throw Error("Retry should not run after pause")}
"""
    checks = """
(async()=>{
 await assert.rejects(sendChunk("/api/uploads/example",file,0,12),/Transfer paused/);
 assert.equal(calls,1,"must not retry a paused chunk");
 pauseRequested=false;
 const state=await sendChunk("/api/uploads/example",file,0,12);
 assert.equal(state.received,12);
 assert.equal(calls,2);
})().catch(e=>{console.error(e);process.exitCode=1});
"""
    subprocess.run(["node", "-"], input=harness+segment+checks,
                   check=True, timeout=30, text=True)


def test_upload_stage_reset_gracefully_handles_minimal_status_dom():
    """Expiring a session cannot crash when a test/partial DOM omits stage children."""
    if not shutil.which("node"):
        pytest.skip("Node.js needed for headless browser contract")
    script = portal._HTML.split("<script>", 1)[1].split("</script>", 1)[0]
    helper = script[script.index("const TRANSFER_STAGES="):
                    script.index("const MAX_UPLOAD_CHUNK_BYTES=")]
    harness = """
const assert = require("node:assert/strict");
const performance = {now:()=>0};
const elements = {};
const $ = id => elements[id] ||= {textContent:"",value:0,checked:true};
function localUploadProgress(){}  // list painting lives outside the extracted slice
let pendingUpload=null;  // page-level resume record, declared outside the extracted slice
"""
    checks = """
transferView("choose");
assert.equal($("transferStage").textContent,"Choose media");
assert.equal($("uploadProgress").value,0);
assert.equal($("transferPercent").textContent,"—");
transferView("transfer",2,4);
assert.equal($("transferPercent").textContent,"50%");
assert.equal($("uploadProgress").value,2);
"""
    subprocess.run(["node", "-"], input=harness + helper + checks,
                   check=True, timeout=30, text=True)


def test_live_monitor_separates_sender_progress_from_host_ack_and_records_failure():
    if not shutil.which("node"):
        pytest.skip("Node.js needed for headless browser contract")
    script = portal._HTML.split("<script>", 1)[1].split("</script>", 1)[0]
    monitor = script[script.index("let transferEvents=[];"):
                     script.index("async function sendChunk(")]
    formatter = script[script.index("function fileUnits("):
                       script.index("function transferView(")]
    validator = script[script.index("function validUploadProgress("):
                       script.index("function validSavedUpload(")]
    # uploadRequest reads Retry-After through the page-level 429 helpers.
    retry = script[script.index("function retryAfterSeconds("):
                   script.index("const STALE_PAGE_COPY=")]
    harness = """
const assert=require("node:assert/strict");
const elements={};
const $=id=>elements[id] ||= {textContent:""};
let stalePage=false,csrf="secret",clientHeaders={"X-SmoothCast-Client-Build":"build"};
let activeUploadController=null,abortCalls=0,request=null;
const showUpdateNotice=()=>{};
class XMLHttpRequest {
  constructor(){this.upload={};this.headers={};request=this;}
  open(method,path){this.method=method;this.path=path;}
  setRequestHeader(name,value){this.headers[name]=value;}
  getResponseHeader(){return null;}
  send(body){this.upload.onprogress({lengthComputable:true,loaded:body.size,total:body.size});}
  abort(){abortCalls++;this.onabort();}
}
const fetch=async()=>({status:503,ok:false,headers:{get:()=>null},
  json:async()=>({ok:false,error:"Host storage unavailable",code:"upload.disk_full"})});
"""
    checks = """
(async()=>{
  resetTransferMonitor();
  const pending=uploadRequest("PUT","/api/uploads/private-id",{size:4096},
    {"Content-Range":"bytes 0-4095/8192"});
  assert.equal(request.headers["X-CSRF-Token"],"secret");
  assert.equal(request.headers["X-SmoothCast-Client-Build"],"build");
  assert($("transferInFlight").textContent.includes("not yet confirmed"));
  assert.equal($("transferAck").textContent,"—");
  assert($("transferOperation").textContent.includes("waiting for host storage"));
  request.status=200;
  request.responseText=JSON.stringify({ok:true,received:4096,size:8192});
  request.onload();
  await pending;
  assert.equal($("transferAck").textContent,"4.0 KiB");
  assert.equal($("transferInFlight").textContent,"Chunk acknowledged by host");
  assert.equal(activeUploadController,null);
  const malformed=uploadRequest("PUT","/api/uploads/private-id",{size:4096});
  request.status=200;
  request.responseText=JSON.stringify({ok:true,received:9000,size:8192});
  request.onload();
  await assert.rejects(malformed,/unexpected reply/);
  assert.equal($("transferAck").textContent,"4.0 KiB");
  assert.notEqual($("transferInFlight").textContent,"Chunk acknowledged by host");
  const interrupted=uploadRequest("PUT","/api/uploads/private-id",{size:4096});
  activeUploadController.abort();
  await assert.rejects(interrupted,/interrupted/);
  assert.equal(abortCalls,1);
  await assert.rejects(uploadRequest("POST","/api/uploads/private-id/complete","{}"),
    {status:503,code:"upload.disk_full"});
  assert($("transferResponse").textContent.includes("HTTP 503"));
  assert($("transferEvents").textContent.includes("Host storage unavailable"));
  assert(!$("transferEvents").textContent.includes("private-id"));
  assert(!$("transferEvents").textContent.includes("secret"));
  for(let n=0;n<40;n++)transferEvent("event "+n);
  assert.equal(transferEvents.length,24);
  assert($("transferEvents").textContent.split("\\n")[0].includes("event 39"));
  resetTransferMonitor();
  assert.equal(transferEvents.length,0);
})().catch(e=>{console.error(e);process.exitCode=1});
"""
    subprocess.run(["node", "-"], input=harness+retry+formatter+validator+monitor+checks,
                   check=True, timeout=30, text=True)


def test_batch_announcement_does_not_own_live_upload_controller():
    if not shutil.which("node"):
        pytest.skip("Node.js needed for headless browser contract")
    script = portal._HTML.split("<script>", 1)[1].split("</script>", 1)[0]
    helper = script[script.index("function announceBatch("):
                    script.index("function finishUpload(")]
    harness = """
const assert=require("node:assert/strict");
let csrf="session",batchQueueOnly=false;
const clientHeaders={"X-SmoothCast-Client-Build":"build"};
const live=new AbortController();
let activeUploadController=live, sent;
function uploadRequest(){throw Error("announcement must not use live upload request")}
const fetch=async(path,options)=>{sent={path,options};return {ok:true}};
"""
    checks = """
announceBatch([{name:"a.mp4",size:10},{name:"b.mp4",size:20}],1);
assert.equal(activeUploadController,live);
assert.notEqual(sent.options.signal,live.signal);
assert.equal(sent.path,"/api/uploads/announce");
assert.equal(sent.options.headers["X-CSRF-Token"],"session");
assert.deepEqual(JSON.parse(sent.options.body),{files:[{name:"b.mp4",size:20,queue:true}]});
live.abort();
assert.equal(sent.options.signal.aborted,false);
"""
    subprocess.run(["node", "-"], input=harness+helper+checks,
                   check=True, timeout=30, text=True)


def test_status_poll_applies_queue_snapshot_during_transport_command():
    if not shutil.which("node"):
        pytest.skip("Node.js needed for headless browser contract")
    script = portal._HTML.split("<script>", 1)[1].split("</script>", 1)[0]
    helper = script[script.index("async function refresh()"):
                    script.index("function initials(")]
    harness = """
const assert=require("node:assert/strict");
let csrf="session",stalePage=false,busy=true,statusRequest=null,statusTimer=null;
let applied=0,scheduled=0;
const document={hidden:false};
const roomEvents={start(){}};
function scheduleRefresh(){scheduled++}
function reportRoomInterruption(){throw Error("successful refresh must not report an interruption")}
function applyStatus(d){assert.equal(d.state.queue_revision,17);applied++;return true}
const fetch=async()=>({status:200,ok:true,json:async()=>({state:{queue_revision:17}})});
"""
    checks = """
(async()=>{
  await refresh();
  assert.equal(applied,1);
  assert.equal(scheduled,1);
  assert.equal(statusRequest,null);
  assert.equal(busy,true);
})().catch(e=>{console.error(e);process.exitCode=1});
"""
    subprocess.run(["node", "-"], input=harness+helper+checks,
                   check=True, timeout=30, text=True)


def test_accepted_and_skipped_upload_placeholders_retire_without_shifting_batch():
    if not shutil.which("node"):
        pytest.skip("Node.js needed for headless browser contract")
    script = portal._HTML.split("<script>", 1)[1].split("</script>", 1)[0]
    helper = script[script.index("function setLocalUploads("):
                    script.index("function paintIncomingSoon(")]
    harness = """
const assert=require("node:assert/strict");
let localUploads=[],localUploadIndex=0,paints=0;
function paintIncomingSoon(){paints++}
"""
    checks = """
setLocalUploads([{name:"first.mp4",size:100},{name:"second.mp4",size:200}]);
localUploadProgress("deliver",100,100,"");
retireLocalUpload(0);
assert.equal(localUploads[0],null);
assert.equal(localUploads[1].stage,"waiting");
localUploadProgress("prepare",0,200,"File 2 of 2");
localUploadProgress("transfer",50,200,"");
assert.equal(localUploads[1].received,50);
assert.equal(localUploads[1].stage,"receiving");
retireLocalUpload(1);
assert.deepEqual(localUploads,[null,null]);
retireLocalUpload(1);
setLocalUploads([]);
assert.deepEqual(localUploads,[]);
assert(paints>0);
"""
    subprocess.run(["node", "-"], input=harness+helper+checks,
                   check=True, timeout=30, text=True)


def test_browser_range_source_serves_only_requested_file_bytes():
    if not shutil.which("node"):
        pytest.skip("Node.js needed for the headless JS contract")
    script = portal._HTML.split("<script>", 1)[1].split("</script>", 1)[0]
    helper = script[script.index("async function runBrowserRangeSource("):
                    script.index("async function uploadRequest(")]
    harness = """
const assert=require("node:assert/strict");
let csrf="authenticated",stalePage=false,clientHeaders={};
const sourceId="s".repeat(32),requestId="r".repeat(32);
const controller=new AbortController();
const reads=[],requests=[];
const file={size:1000000000,slice(a,b){reads.push([a,b]);return {size:b-a}}};
let polls=0;
async function fetch(path,options){
  requests.push({path,options});
  assert.equal(options.credentials,"same-origin");
  assert.equal(options.headers["X-CSRF-Token"],"authenticated");
  if(options.method==="GET"){
    polls++;
    return {status:200,ok:true,json:async()=>({ok:true,request:{
      id:requestId,offset:999999900,length:100}})};
  }
  assert.equal(options.body.size,100);
  return {status:200,ok:true,json:async()=>({ok:true})};
}
"""
    checks = """
(async()=>{
  const result=await runBrowserRangeSource(file,sourceId,controller.signal,n=>{
    assert.equal(n,100);
    controller.abort();
  });
  assert.equal(result,"cancelled");
  assert.deepEqual(reads,[[999999900,1000000000]]);
  assert.equal(polls,1);
  assert.equal(requests.length,2);
  assert.equal(requests[1].path,"/api/browser-source/"+sourceId+"/"+requestId);
})().catch(e=>{console.error(e);process.exitCode=1});
"""
    subprocess.run(["node", "-"], input=harness+helper+checks,
                   check=True, timeout=30, text=True)


def test_browser_range_source_rejects_out_of_bounds_and_expired_session():
    if not shutil.which("node"):
        pytest.skip("Node.js needed for the headless JS contract")
    script = portal._HTML.split("<script>", 1)[1].split("</script>", 1)[0]
    helper = script[script.index("async function runBrowserRangeSource("):
                    script.index("async function uploadRequest(")]
    harness = """
const assert=require("node:assert/strict");
let csrf="authenticated",stalePage=false,clientHeaders={};
const sourceId="s".repeat(32),requestId="r".repeat(32);
const file={size:8,slice(){throw Error("must not read")}};
let expired=false,calls=0;
async function fetch(path,options){
  calls++;
  if(expired)return {status:403,ok:false};
  return {status:200,ok:true,json:async()=>({ok:true,request:{
    id:requestId,offset:7,length:2}})};
}
"""
    checks = """
(async()=>{
  await assert.rejects(runBrowserRangeSource(file,sourceId,new AbortController().signal),
                       /Invalid decoder byte range/);
  assert.equal(calls,1);
  expired=true;
  assert.equal(await runBrowserRangeSource(file,sourceId,new AbortController().signal),
               "source-ended");
  assert.equal(calls,2);
})().catch(e=>{console.error(e);process.exitCode=1});
"""
    subprocess.run(["node", "-"], input=harness+helper+checks,
                   check=True, timeout=30, text=True)


def test_fully_received_queue_upload_recovers_without_source_file():
    """Run the real recovery helper; no file access and no receiver required."""
    if not shutil.which("node"):
        pytest.skip("Node.js needed for browser upload recovery contract")
    script = portal._HTML
    start = script.index("function savedUploadMatchesStatus(")
    end = script.index("async function restoreUpload(", start)
    progress = script[script.index("function validUploadProgress("):
                      script.index("function validSavedUpload(")]
    harness = r"""
const assert=require("node:assert/strict");
let csrf="session",calls=[],fail=false,change=false;
const record={id:"A".repeat(32),name:"film.mkv",size:100};
const state={id:record.id,name:record.name,size:100,received:100,committed:100,
  queue_only:true,ready_to_cast:false,receipt_saved:false,dispatch_state:"not_submitted",complete:false};
let result={...state,receipt_saved:true,dispatch_state:"accepted",complete:true};
async function completeUpload(path,queue,headers,session){
  calls.push(["complete",path,queue,session]);
  if(fail)throw Error("disk full");
  if(change)csrf="new-session";
}
async function uploadRequest(method,path){calls.push([method,path]);return result}
"""
    checks = r"""
(async()=>{
  assert.equal(await recoverFullQueueUpload(record,state,"session"),result);
  assert.equal(calls.length,2); assert.equal(calls[0][2],true);
  assert(savedUploadMatchesStatus({...record,name:"  cafe\u0301.mkv "},{...state,name:"café.mkv"}));
  for(const invalid of [{received:99},{size:101},{id:"B".repeat(32)},
      {name:"other.mkv"},{queue_only:false},{ready_to_cast:true},{receipt_saved:undefined}]){
    calls=[];
    assert.equal(await recoverFullQueueUpload(record,{...state,...invalid},"session"),null);
    assert.equal(calls.length,0);
  }
  calls=[];fail=true;
  await assert.rejects(recoverFullQueueUpload(record,state,"session"),/disk full/);
  assert.equal(calls.length,1);fail=false;
  result={...result,receipt_saved:false};calls=[];
  await assert.rejects(recoverFullQueueUpload(record,state,"session"),/not confirmed/);
  assert.equal(calls.length,2);
  calls=[];change=true;
  await assert.rejects(recoverFullQueueUpload(record,state,"session"),/access changed/);
  assert.equal(calls.length,1);
})().catch(e=>{console.error(e);process.exitCode=1});
"""
    subprocess.run(["node", "-"], input=harness+progress+script[start:end]+checks,
                   text=True, check=True, timeout=30)


def test_restore_keeps_checkpoint_when_current_node_cannot_find_it():
    """A node-local miss must leave the checkpoint available for a later reconnect."""
    if not shutil.which("node"):
        pytest.skip("Node.js needed for browser upload recovery contract")
    script = portal._HTML
    restore = script[script.index("async function restoreUpload("):
                     script.index("function updateUploadControls(", script.index("async function restoreUpload("))]
    harness = r"""
const assert=require("node:assert/strict");
let csrf="session",uploading=false,pendingUpload=null,stalePage=false;
const first={id:"A".repeat(32),name:"offline.mkv",size:100,started:2};
const second={id:"B".repeat(32),name:"reachable.mkv",size:100,started:1};
const records=[first,second], requested=[], deleted=[], messages=[];
let originalNode=false;
function updateUploadControls(){}
function finishUpload(){uploading=false}
function validSavedUpload(){return true}
function savedUploadMatchesStatus(){return true}
function savedUploadReceipt(){return false}
function validUploadChunkSize(){return true}
function initialUploadChunkSize(){return 1024}
function monitorText(){}
function transferEvent(){}
function transferView(){}
function setLocalUploads(){}
function showError(field,message){messages.push(message)}
const checkbox={};
function $(){return checkbox}
async function uploadStorage(mode,operation){
  return operation({getAll:()=>records,delete:id=>deleted.push(id)});
}
async function uploadRequest(method,path){
  requested.push(path);
  if(path.endsWith(first.id)&&!originalNode)throw Object.assign(Error("Missing"),{status:404});
  return {received:42,chunk_size:1024,queue_only:true};
}
(async()=>{
  await restoreUpload();
  assert.equal(requested.length,2);
  assert.deepEqual(deleted,[]);
  assert.equal(pendingUpload.id,second.id);
  assert(!messages.some(message=>message.includes(first.name)));
  originalNode=true;
  pendingUpload=null;
  await restoreUpload();
  assert.equal(pendingUpload.id,first.id);
  assert.equal(pendingUpload.received,42);
})().catch(e=>{console.error(e);process.exitCode=1});
"""
    subprocess.run(["node", "-"], input=restore+harness, text=True, check=True, timeout=30)


def test_status_401_reconciles_cookie_without_masking_joined_room():
    if not shutil.which("node"):
        pytest.skip("Node.js needed for headless browser contract")
    script = portal._HTML.split("<script>", 1)[1].split("</script>", 1)[0]
    helper = script[script.index("async function refresh()"):
                    script.index("function initials(")]
    harness = r"""
const assert=require("node:assert/strict");
let csrf="session",stalePage=false,busy=false,statusRequest=null,statusTimer=null;
let statusFailures=0,rejoining=false,scheduled=0,stops=0,splashes=0,expired=0,probes=0;
let result=true,dashboard={hidden:false};
const document={hidden:false},$=id=>dashboard;
const window={scBootShow(){splashes++}};
const roomEvents={stop(){stops++}};
const stale=[],notices=[];
function scheduleRefresh(){scheduled++}
function reloadForChangedBuild(){return false}
function rejoinName(){return ""}  // PIN room: never a passwordless new login.
function setRoomLive(live,why){stale.push(live)}
function reportRoomInterruption(why,message){notices.push(message)}
async function rejoinAfterRestart(saved){assert.equal(saved,"");probes++;return result}
function expireSession(){expired++}
function applyStatus(){throw Error("401 response must not apply a room snapshot")}
function retryAfterSeconds(){throw Error("401 response must not enter rate-limit handling")}
const fetch=async()=>({status:401,ok:false,json:async()=>({error:"expired"})});
"""
    checks = r"""
(async()=>{
  await refresh();
  assert.equal(probes,1);assert.equal(expired,0);assert.equal(splashes,0);
  assert.equal(stops,1);assert.deepEqual(stale,[false]);assert.equal(statusFailures,1);
  result=null;await refresh();
  assert.equal(probes,2);assert.equal(expired,0);assert.equal(splashes,0);
  assert.equal(notices.length,1);assert.equal(statusFailures,2);
  result=false;await refresh();
  assert.equal(expired,1);assert.equal(splashes,0);
  assert.equal(scheduled,3);assert.equal(statusRequest,null);
  dashboard.hidden=true;result=null;await refresh();
  assert.equal(splashes,1);assert.equal(expired,1);
})().catch(e=>{console.error(e);process.exitCode=1});
"""
    subprocess.run(["node", "-"], input=harness+helper+checks,
                   check=True, timeout=30, text=True)


def test_byte_formatter_never_shows_1024_of_a_unit():
    """#6481: a value that rounds to 1024 must move up a unit."""
    if not shutil.which("node"):
        pytest.skip("Node.js needed for the headless JS contract")
    script = portal._HTML.split("<script>", 1)[1].split("</script>", 1)[0]
    start = script.index("function fileUnits(")
    helper = script[start:script.index("function transferView(", start)]
    checks = """
const assert=require("node:assert/strict");
assert.equal(fileUnits(1048500),"1.0 MiB");
assert.equal(fileUnits(1024*1024-1),"1.0 MiB");
assert.equal(fileUnits(1024*1024*1024-1),"1.0 GiB");
assert.equal(fileUnits(1023.4*1024),"1023 KiB");
assert.equal(fileUnits(1536),"1.5 KiB");
assert.equal(fileUnits(1023),"1023 B");
assert.equal(fileUnits(1024),"1.0 KiB");
assert.equal(fileUnits(5*1024**4),"5.0 TiB");
assert.equal(fileUnits(1024**5),"1024 TiB");
"""
    subprocess.run(["node", "-"], input=helper + checks, check=True, timeout=30, text=True)


def test_dropping_the_same_file_twice_selects_it_once_and_says_so():
    """A duplicate in one drop must not become two uploads or two 'incoming' rows (#570)."""
    if not shutil.which("node"):
        pytest.skip("Node.js needed for the headless JS contract")
    script = portal._HTML.split("<script>", 1)[1].split("</script>", 1)[0]
    helper = script[script.index("function selectQueueFiles("):
                    script.index("uploadPanel.addEventListener(\"dragover\"")]
    harness = """
const assert=require("node:assert/strict");
class DataTransfer{constructor(){this._f=[];this.items={add:f=>this._f.push(f)}}get files(){return this._f}}
globalThis.DataTransfer=DataTransfer;
let quickCastIntent=true;
const el={uploadQueue:{checked:false},uploadButton:{focus(){}},
  videoFile:{files:null,dispatchEvent(){this.changed=(this.changed||0)+1}}};
const $=id=>el[id];
const uploadPanel={scrollIntoView(){}};
class Event{constructor(t){this.type=t}}
function stageTorrentFiles(){assert.fail("no torrent was dropped")}
"""
    checks = """
const f=(name,size,lastModified)=>({name,size,lastModified});
const A=f("a.mp4",10,1),A2=f("a.mp4",10,1),B=f("a.mp4",11,1),C=f("c.mp4",10,1);
let said="";
selectQueueFiles([A,A2,B,C],t=>{said=t});
assert.deepEqual(Array.from(el.videoFile.files).map(x=>x.size+x.name),["10a.mp4","11a.mp4","10c.mp4"]);
assert(/1 duplicate/.test(said),said);
said="";
selectQueueFiles([A,C],t=>{said=t});
assert.equal(Array.from(el.videoFile.files).length,2);
assert(!/duplicate/.test(said),said);
"""
    subprocess.run(["node", "-"], input=harness+helper+checks,
                   check=True, timeout=30, text=True)


def test_chunk_reconnect_resumes_from_the_host_offset_without_duplicating_bytes():
    """After a dropped connection the chunk is re-sent only if the host did not get it (#570)."""
    if not shutil.which("node"):
        pytest.skip("Node.js needed for the headless JS contract")
    script = portal._HTML.split("<script>", 1)[1].split("</script>", 1)[0]
    segment = script[script.index("async function sendChunk("):
                     script.index("// The final room action", script.index("async function sendChunk("))]
    harness = """
const assert=require("node:assert/strict");
let pauseRequested=false,cancelUpload=false,csrf="session";
const realSetTimeout=setTimeout;
globalThis.setTimeout=(fn)=>realSetTimeout(fn,0);
const file={size:12,slice:(a,b)=>({start:a,end:b})};
let puts,gets,hostReceived,scenario;
async function uploadRequest(method){
  if(method==="PUT"){
    puts++;
    if(puts===1){
      if(scenario==="lost")throw Object.assign(Error("network"),{});
      if(scenario==="landed"){hostReceived=12;throw Object.assign(Error("network"),{});}
      if(scenario==="moved"){hostReceived=4;throw Object.assign(Error("network"),{});}
    }
    hostReceived=12;return {received:12};
  }
  gets++;return {received:hostReceived};
}
function showError(){}
function reset(s){scenario=s;puts=0;gets=0;hostReceived=0}
"""
    checks = """
(async()=>{
 reset("lost");
 assert.equal((await sendChunk("/p",file,0,12)).received,12);
 assert.equal(puts,2,"lost chunk is sent again exactly once");
 reset("landed");
 assert.equal((await sendChunk("/p",file,0,12)).received,12);
 assert.equal(puts,1,"a chunk the host already holds is never re-sent");
 assert.equal(gets,1);
 reset("moved");
 await assert.rejects(sendChunk("/p",file,0,12),e=>e.offsetMismatch===true);
 assert.equal(puts,1,"a moved host offset stops the upload instead of overwriting");
})().catch(e=>{console.error(e);process.exitCode=1});
"""
    subprocess.run(["node", "-"], input=harness+segment+checks,
                   check=True, timeout=30, text=True)
