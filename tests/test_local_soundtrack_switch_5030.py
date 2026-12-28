"""A soundtrack switch never stops what this device is already playing (#5030).

The alternative rendition is prepared before it disturbs the live one, so a refused
or failed track leaves the current soundtrack playing, keeps the picker truthful and
never touches the room or the television. Node only: no browser, no receiver.
"""
import shutil
import subprocess

import pytest

import portal_local_preview as local

NODE = shutil.which("node")

HARNESS = r"""
const assert=require("node:assert/strict");
global.window={dispatchEvent(){}};
const nodes={};
function el(id){
  if(nodes[id])return nodes[id];
  const node={id,textContent:"",disabled:false,hidden:false,open:false,dataset:{},style:{},
    attrs:{},children:[],listeners:{},loads:0,removed:0,
    append(child){this.children.push(child)},
    replaceChildren(){this.children.length=0},
    addEventListener(kind,fn){(this.listeners[kind]||(this.listeners[kind]=[])).push(fn)},
    setAttribute(k,v){this.attrs[k]=String(v)},
    set value(v){if(this.select&&v!==""&&!this.children.some(c=>c.value===v))return;this._value=v},
    get value(){return this._value??""},
    getAttribute(k){return k in this.attrs?this.attrs[k]:null},
    hasAttribute(k){return k in this.attrs},
    removeAttribute(k){delete this.attrs[k];this.removed+=1},
    load(){this.loads+=1},
    pause(){this.paused=true},
    play(){this.paused=false;return Promise.resolve()},
    canPlayType(){return "probably"}};
  nodes[id]=node;
  return node;
}
const document={getElementById:el,createElement:()=>({value:"",textContent:"",disabled:false,dataset:{}})};
const root=el("localPreview"),video=el("localPreviewVideo"),play=el("localPreviewPlay"),
      stop=el("localPreviewStop"),status=el("localPreviewStatus"),controls=el("localPreviewControls"),
      rate=el("localPreviewRate"),mute=el("localPreviewMute"),volume=el("localPreviewVolume"),
      volumeText=el("localPreviewVolumeText"),back=el("localPreviewBack"),forward=el("localPreviewForward"),
      framePrev=el("localPreviewFramePrev"),frameNext=el("localPreviewFrameNext"),
      previous=el("localPreviewPrevious"),nextItem=el("localPreviewNext"),picker=el("localPreviewItem"),
      audioRow=el("localPreviewAudioRow"),audioPick=el("localPreviewAudio"),
      replay=el("localDialogueReplay"),picture=el("localPicture");
const queueViewSwitch=el("localPreviewViewSwitch"),queueTitle=el("localPreviewTitle"),
      queueAudioCard=el("localPreviewAudioCard");
const rates=new Set([.25,.5,.75,1,1.25,1.5,1.75,2]);
audioPick.select=true;
Object.assign(video,{paused:false,ended:false,error:null,currentTime:0,duration:600,volume:1,muted:false,
  playbackRate:1,defaultPlaybackRate:1,readyState:4,videoWidth:1920,preload:"none"});
Object.defineProperty(video,"src",{get(){return this.attrs.src||""},set(v){this.attrs.src=v}});
function localReady(){return running&&video.hasAttribute("src")&&!video.hidden}
function localTransportLive(){return localReady()&&!video.ended&&!video.error}
function endDialogue(){}
function syncPreviewSubtitleEntry(){}
function clearPreviewSubtitles(){}
const GENERATION="a".repeat(64),RENDITION="b".repeat(64);
const urls=[],replies=[];
function reply(status,data){return {status,json:async()=>data}}
const fetch=async url=>{
  urls.push(url);
  if(url.includes("&tracks=1"))return reply(200,{ok:true,generation:GENERATION,audio_tracks:[
    {index:1,label:"eng · AAC 2ch",available:true,reason:""},
    {index:2,label:"Commentary · AAC 2ch",available:true,reason:""}]});
  const next=replies.shift();
  if(!next)throw new Error("unexpected local request "+url);
  return next;
};
"""

# The switch machinery: control synchronisation, the audio choice and preparation.
SLICE_START = "function syncControls(){"
SLICE_END = "async function begin("

PREAMBLE = r"""
const settle=()=>new Promise(resolve=>setTimeout(resolve,25));
// A rendition is already live on this device: this is the pre-switch state.
function live(track,url){
  video.setAttribute("src",url);video.hidden=false;video.paused=false;video.ended=false;video.error=null;
  metadataReady=true;video.currentTime=42;running=true;audioChoice=track;playingAudio=track;
  source={id:"sample",title:"Sample",kind:"video",key:"local",position:0};session="csrf";
}
function listTracks(){
  updateAudio([{index:1,label:"eng · AAC 2ch",available:true,reason:""},
               {index:2,label:"Commentary · AAC 2ch",available:true,reason:""}]);
}
"""


def run(scenario: str):
    script = local.SCRIPT
    block = script[script.index(SLICE_START):script.index(SLICE_END)]
    assert "function prepareLocal" in block and "function chooseAudio" in block
    return subprocess.run([NODE, "-"], input=HARNESS + block + PREAMBLE + scenario,
                          capture_output=True, text=True, timeout=30)


def check(result):
    assert result.returncode == 0 and result.stdout.strip() == "ok", result.stderr + result.stdout



@pytest.mark.skipif(not NODE, reason="requires Node.js")
def test_a_refused_switch_leaves_the_live_rendition_playing_and_the_picker_truthful():
    check(run(r"""
(async()=>{
  live(null,"/api/media/sample?preview=1&generation="+GENERATION);listTracks();
  // The first switch is accepted by the server and becomes what plays here.
  replies.push(reply(200,{ok:true,generation:GENERATION,rendition:RENDITION,mime:"video/mp4",audio:1}));
  chooseAudio("1");
  await settle();
  assert.equal(audioChoice,1);
  assert.equal(audioPick.value,"1");
  assert.ok(video.attrs.src.includes("&audio=1"),video.attrs.src);
  // A track the server refuses must not disturb it.
  const attached=video.attrs.src;
  replies.push(reply(422,{ok:false,error:"That soundtrack cannot play on this device."}));
  video.currentTime=57;
  chooseAudio("2");
  await settle();
  assert.equal(video.attrs.src,attached);
  assert.equal(video.loads,0);              // the live rendition was never torn down
  assert.equal(video.hidden,false);
  assert.equal(video.paused,false);
  assert.equal(video.currentTime,57);
  assert.equal(running,true);
  assert.equal(audioChoice,1);              // the picker still names what is playing
  assert.equal(audioPick.value,"1");
  assert.equal(preparedAttempted,false);    // the choice can be retried later
  assert.ok(status.textContent.includes("still playing here"),status.textContent);
  assert.ok(urls.every(url=>url.startsWith("/api/media/")),urls.join(" "));
  console.log("ok");
})().catch(err=>{console.error(err);process.exit(1)});
"""))


@pytest.mark.skipif(not NODE, reason="requires Node.js")
def test_a_failed_switch_restores_the_native_default_instead_of_claiming_the_track():
    check(run(r"""
(async()=>{
  // Direct play of the file's own soundtrack: no chosen track yet.
  live(null,"/api/media/sample?preview=1&generation="+GENERATION);listTracks();
  assert.equal(audioPick.children.length,3);
  const attached=video.attrs.src;
  replies.push(reply(422,{ok:false,error:"That soundtrack cannot play on this device."}));
  chooseAudio("2");
  await settle();
  assert.equal(video.attrs.src,attached);
  assert.equal(video.loads,0);
  assert.equal(audioChoice,null);
  assert.equal(audioPick.value,"");
  assert.equal(audioPick.children.length,3);
  assert.ok(status.textContent.includes("still playing here"),status.textContent);
  console.log("ok");
})().catch(err=>{console.error(err);process.exit(1)});
"""))


@pytest.mark.skipif(not NODE, reason="requires Node.js")
def test_preparing_a_source_that_never_played_still_reports_the_failure_and_stops():
    check(run(r"""
(async()=>{
  live(null,"/api/media/sample?preview=1&generation="+GENERATION);
  replies.push(reply(422,{ok:false,error:"internal detail"}));
  void prepareLocal(null,0);
  await settle();
  assert.equal(video.hasAttribute("src"),false);
  assert.equal(video.hidden,true);
  assert.equal(running,false);
  assert.equal(status.textContent,"Could not prepare local media. Retry or choose another item.");
  console.log("ok");
})().catch(err=>{console.error(err);process.exit(1)});
"""))


@pytest.mark.skipif(not NODE, reason="requires Node.js")
def test_successful_soundtrack_handover_uses_current_clock_and_transport_intent():
    check(run(r"""
(async()=>{
  for(const [name,position,paused,ended,expected,shouldPlay] of [
    ["playing",73,false,false,73,true],
    ["seek forward",180,false,false,180,true],
    ["seek backward",8,false,false,8,true],
    ["paused while preparing",88,true,false,88,false],
    ["ended while preparing",600,false,true,600,false],
    ["unknown clock",NaN,false,false,42,true]
  ]){
    live(null,"/api/media/sample?preview=1&generation="+GENERATION);listTracks();
    nativeGeneration=GENERATION;preparedAttempted=false;wantsPlayback=true;
    let played=0;
    video.play=()=>{played++;video.paused=false;return Promise.resolve()};
    replies.push({status:200,json:async()=>{
      // Transport changes while the alternative is still being prepared.
      video.currentTime=position;video.paused=paused;video.ended=ended;
      return {ok:true,generation:GENERATION,rendition:RENDITION,mime:"video/mp4",audio:1};
    }});
    audioChoice=1;
    await prepareLocal(GENERATION,42,1,true);
    assert.equal(startAt,expected,name+" position at handover");
    assert.equal(wantsPlayback,shouldPlay,name+" playback intent");
    assert.equal(played,shouldPlay?1:0,name+" no unexpected play");
    assert.ok(video.attrs.src.includes("&audio=1"),name+" selected track");
    assert.equal(playingAudio,1,name+" actual soundtrack");
  }
  console.log("ok");
})().catch(err=>{console.error(err);process.exit(1)});
"""))
