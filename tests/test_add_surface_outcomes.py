"""#7349: the link form, library rows and the upload button report all four results.

Accepted, refused, a lost request, and a second press before the answer: one request each,
a message, and a control that works again. The page's own handlers run under Node with a
scripted room. ``test_find_add_outcomes.py`` and ``test_media_row_outcomes.py`` do the same
for Find's other rows and the Media pane.
"""
from __future__ import annotations

import json
import shutil
import subprocess

import pytest

import js_slice
import portal
from portal_page_js import JS

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="Node.js required")

FAILURES = {"rejected": "The room refused this", "network": "Failed to fetch"}

HARNESS = r"""
const assert=require("node:assert/strict");
class El{
  constructor(){this.children=[];this.listeners={};this.dataset={};this.attrs={};this.textContent="";this.value="";
    this.disabled=false;this.hidden=false;this.classList={add(){},remove(){}}}
  append(...nodes){this.children.push(...nodes)}
  setAttribute(k,v){this.attrs[k]=v}
  addEventListener(type,fn){this.listeners[type]=fn}
  fire(type){return this.listeners[type]({preventDefault(){}})}
  click(){if(!this.disabled)return this.fire("click")}  // as a browser does
}
const elements={},$=id=>elements[id]??=new El();
const document={createElement:()=>new El(),querySelectorAll:()=>[]};
let csrf="paired",stalePage=false,queueRevision=3,queueCommandSeq=0,refreshes=0;
const refresh=async()=>{refreshes++};
const showError=(id,text)=>{$(id).textContent=text};
const settle=async()=>{for(let i=0;i<8;i++)await new Promise(resolve=>setImmediate(resolve))};
const failures=FAILURES,sent=[];
let reply=async()=>({message:"Accepted by the room"});
const post=(path,body)=>{sent.push([path,body]);return reply()};
// Press once, or twice before the answer; then once more after a failure.
async function outcome(press,ok=reply){
  const out={};
  if(OUTCOME in failures)reply=async()=>{throw Error(failures[OUTCOME])};
  if(OUTCOME==="duplicate"){
    let answer;const held=new Promise(resolve=>{answer=resolve}),first=reply;
    reply=async(...a)=>{await held;return first(...a)};
    press();press();await settle();press();await settle();out.pending=sent.length;answer();
  }else press();
  await settle();
  Object.assign(out,look());
  if(OUTCOME in failures){reply=ok;press();await settle();out.retried=look()}
  return out;
}
const run=main=>main().then(out=>process.stdout.write(JSON.stringify(out)))
  .catch(error=>{console.error(error);process.exitCode=1});
"""


def _node(outcome: str, *parts: str):
    program = "\n".join((f"const OUTCOME={json.dumps(outcome)};",
                         HARNESS.replace("=FAILURES,", f"={json.dumps(FAILURES)},"), *parts))
    done = subprocess.run(["node", "-"], input=program, text=True, capture_output=True, timeout=30)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


def _between(source: str, start: str, end: str) -> str:
    assert source.count(start) == 1, (source.count(start), start)
    at = source.index(start)
    return source[at:source.index(end, at)]


# --- the link form in Up Next, and the link box on Live -----------------------------------

LINK = r"""
let linkCapabilities={youtube:true,magnet:true},linkOwnerEnabled=null,linkLocalPrerequisites=null,
  linkStorageAvailable=true,linkPosting=false,linkAttempt=null;
const linkForm=$("linkForm");
"""
LINK_PRESS = r"""
const [form,input,status]=BOX.map($),url="https://youtu.be/dQw4w9WgXcQ";
input.value=url;
const look=()=>({sent:sent.length,ids:new Set(sent.map(([,body])=>body.request_id)).size,
  urls:[...new Set(sent.map(([,body])=>body.url))],kept:input.value===url,said:status.textContent,
  ready:input.value===url?updateLinkControls()||BOX[0]!=="linkForm":!linkPosting});
run(()=>outcome(()=>form.fire("submit")));
"""


def _link(box, outcome):
    controls = _between(JS, "function updateLinkControls(){", "function renderLinkJobs(state){")
    submit = _between(JS, 'if(linkForm&&typeof linkForm.addEventListener', "let libraryCopySignature=")
    return _node(outcome, LINK, controls, submit, f"const BOX={json.dumps(box)};", LINK_PRESS)


BOXES = pytest.mark.parametrize("box", [("linkForm", "linkInput", "linkFeedback"),
                                        ("liveLinkForm", "liveLinkInput", "liveLinkStatus")], ids=["Queue", "Live"])


@BOXES
def test_an_accepted_link_is_sent_once_and_the_box_empties(box):
    done = _link(box, "success")
    assert (done["sent"], done["said"], done["kept"]) == (1, "Accepted by the room", False)


@BOXES
@pytest.mark.parametrize("outcome", FAILURES)
def test_a_failed_link_stays_in_the_box_and_a_retry_is_the_same_request(box, outcome):
    done = _link(box, outcome)
    assert (done["sent"], done["said"], done["kept"], done["ready"]) == (1, FAILURES[outcome], True, True)
    again = done["retried"]
    assert (again["sent"], again["ids"], again["said"], again["kept"]) == (2, 1, "Accepted by the room", False)


@BOXES
def test_a_second_submit_before_the_answer_sends_nothing(box):
    done = _link(box, "duplicate")
    assert (done["pending"], done["sent"], done["said"]) == (1, 1, "Accepted by the room")


# --- a library result's Add and Play ------------------------------------------------------

LIBRARY = r"""
const input=$("findInput"),run_=()=>{},clock=String,where=()=>"On This computer",location={hash:""};
const confirmDeviceTarget=async()=>"f".repeat(64);
"""
LIBRARY_PRESS = r"""
const row=item({id:"lib-1",title:"Sintel",copies:[{online:true,origin:"local"}]},"films");
const [text,actions]=row.children,status=text.children[3];
const button=actions.children.find(b=>b.textContent===BUTTON);
const look=()=>({sent:sent.map(([path,body])=>[path,body.action,body.key]),
  ids:new Set(sent.map(([,body])=>body.queue_command_id)).size,text:button.textContent,
  disabled:button.disabled,said:status.textContent});
run(()=>outcome(()=>button.click()));
"""
LIBRARY_BUTTONS = {"Add to Up Next": ("queue_add_key", "Requested", True), "Play": ("play_key", "Play", False)}


def _library(button, outcome):
    return _node(outcome, LIBRARY, js_slice.function(portal._HTML, "item", "it,type"),
                 f"const BUTTON={json.dumps(button)};", LIBRARY_PRESS)


@pytest.mark.parametrize("button", LIBRARY_BUTTONS)
def test_an_accepted_library_press_sends_one_request_and_shows_the_answer(button):
    action, text, disabled = LIBRARY_BUTTONS[button]
    done = _library(button, "success")
    assert done["sent"] == [["/api/action", action, "lib-1"]]
    assert (done["said"], done["text"], done["disabled"]) == ("Accepted by the room", text, disabled)


@pytest.mark.parametrize("outcome", FAILURES)
@pytest.mark.parametrize("button", LIBRARY_BUTTONS)
def test_a_failed_library_press_says_why_and_can_be_tried_again(button, outcome):
    done = _library(button, outcome)
    assert (len(done["sent"]), done["said"], done["text"], done["disabled"]) == (1, FAILURES[outcome], button, False)
    assert (len(done["retried"]["sent"]), done["retried"]["said"]) == (2, "Accepted by the room")


@pytest.mark.parametrize("button", LIBRARY_BUTTONS)
def test_a_second_library_press_before_the_answer_sends_nothing(button):
    done = _library(button, "duplicate")
    assert done["pending"] == len(done["sent"]) == 1


# --- the upload button: Upload and add, and Upload and cast -------------------------------

UPLOAD = r"""
let uploading=false,pendingUpload=null,batchFiles=null,batchIndex=0,batchAdded=0,batchTotal=0,batchQueueOnly=false,
  batchCastTarget=null,batchCastTargetName=null,cancelUpload=false,pauseRequested=false,casting=false,
  quickCastFlow=false,quickCastTarget=null,asked=0;
const quiet=()=>{},MAX_UPLOAD_CHUNK_BYTES=100,file={name:"clip.mp4",size:10,lastModified:1,slice:(a,b)=>b-a};
const [resetTransferMonitor,monitorText,transferEvent,transferView,announceBatch,retireLocalUpload,endQuickCastFlow,
  uploadStorage,startMp4Boxes,mp4BoxesWithin,redeemAlreadyHave]=Array(11).fill(quiet);
const fileUnits=String,validUploadChunkSize=n=>n>0,initialUploadChunkSize=()=>100,nextUploadChunkSize=()=>100;
const validUploadProgress=(n,size)=>n>=0&&n<=size;
const updateUploadControls=()=>{$("uploadButton").disabled=uploading};
const prepareUploadAdmission=async()=>({fingerprint:"f"}),matchesPendingFile=async()=>true;
const clearPendingUpload=async()=>{pendingUpload=null};
const askCast=async()=>{asked++;return true};
$("videoFile").files=[file];$("uploadQueue").checked=MODE==="add";$("transferSteps").children=[];
// A room that takes the file; ``reply`` decides only the request that starts the upload.
const starts=[];let bytes=0,finished=[];
async function uploadRequest(method,path,body){
  if(path==="/api/uploads/target")return {receiver:"Test TV",target_id:"a".repeat(64),active:false};
  if(path==="/api/uploads"){starts.push(JSON.parse(body));sent.push(path);await reply();
    return {id:"u".repeat(32),chunk_size:100,received:0,size:10}}
  if(method==="PUT"){bytes+=body;return {received:10,size:10}}
  if(path.endsWith("/complete")){finished.push(JSON.parse(body).queue);return {queue_only:MODE==="add"}}
  throw Error("unexpected request "+method+" "+path);
}
"""
UPLOAD_PRESS = r"""
const button=$("uploadButton");
const look=()=>({starts:starts.map(s=>[s.name,s.queue,!!s.cast_target]),bytes,finished:finished.slice(),asked,
  said:$("uploadStatus").textContent,disabled:button.disabled});
run(()=>outcome(()=>button.click()));
"""
UPLOADS = {"add": (["clip.mp4", True, False], 0, "Added to shared Up Next."),
           "cast": (["clip.mp4", False, True], 1, "Play requested; waiting for the TV or speaker to start.")}


def _upload(mode, outcome):
    html = portal._HTML
    functions = "\n".join(js_slice.function(html, name) for name in
                          ("recoverUnstartedCast", "finishUpload", "sendChunk", "completeUpload"))
    handler = _between(html, '$("uploadButton").addEventListener("click",async()=>{', '$("pauseUpload").addEventListener')
    return _node(outcome, f"const MODE={json.dumps(mode)};", UPLOAD, functions, handler, UPLOAD_PRESS)


@pytest.mark.parametrize("mode", UPLOADS)
def test_an_accepted_upload_is_sent_once_and_says_where_it_went(mode):
    start, asked, said = UPLOADS[mode]
    done = _upload(mode, "success")
    assert done["starts"] == [start] and done["bytes"] == 10 and done["finished"] == [mode == "add"]
    assert (done["asked"], done["said"], done["disabled"]) == (asked, said, False)


@pytest.mark.parametrize("outcome", FAILURES)
@pytest.mark.parametrize("mode", UPLOADS)
def test_a_failed_upload_says_why_and_the_same_button_sends_it(mode, outcome):
    start, asked, said = UPLOADS[mode]
    done = _upload(mode, outcome)
    assert done["starts"] == [start] and done["bytes"] == 0 and not done["disabled"]
    assert done["said"].startswith(FAILURES[outcome]) and "retry" in done["said"], done["said"]
    again = done["retried"]
    assert again["starts"] == [start, start] and again["finished"] == [mode == "add"]
    assert (again["asked"], again["said"]) == (asked, said)


@pytest.mark.parametrize("mode", UPLOADS)
def test_a_second_upload_press_before_the_answer_sends_nothing(mode):
    done = _upload(mode, "duplicate")
    assert done["pending"] == 1 and len(done["starts"]) == 1 and done["bytes"] == 10
    assert done["asked"] == UPLOADS[mode][1] and done["said"] == UPLOADS[mode][2]
