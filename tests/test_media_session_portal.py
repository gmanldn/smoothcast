"""#430: lock-screen controls via the Media Session API on the web remote."""
from __future__ import annotations

import json
from pathlib import Path
import shutil
import struct
import subprocess
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import portal
from test_room_conformance import RoomHarness

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")


def media_code() -> str:
    html = portal._page().decode("utf-8")
    start = html.index("const MEDIA=")
    end = html.index('(()=>{\n  const box=$("lockControls")')
    # Media Session reuses the already-tested source-second projection helper.
    projection = next(line for line in html.splitlines()
                      if line.startswith("function projectPosition("))
    return projection + "\n" + html[start:end]


HARNESS = """
const calls=[],handlers={},store={},windowEvents={};
let previewActive=false,csrf="test-csrf",stalePage=false;
global.window={scLocalPreview:{active:()=>previewActive},
  addEventListener:(name,fn)=>{windowEvents[name]=fn}};
let shortcutState={state:"PAUSED",title:"Remote",position:50};
const localCalls=[],videoEvents={};
const video={src:"local",paused:false,hidden:false,ended:false,error:null,readyState:4,
 duration:100,currentTime:20,playbackRate:1,getAttribute(){return this.src},
 addEventListener(n,f){videoEvents[n]=f},
 play(){this.paused=false;localCalls.push("play");return Promise.resolve()},
 pause(){this.paused=true;localCalls.push("pause")}};
const nodes={localPreviewVideo:video,localPreviewItem:{selectedOptions:[{textContent:"Episode"}]},
 localPreviewNext:{click:()=>localCalls.push("next")},
 localPreviewPrevious:{click:()=>localCalls.push("previous")}};
const fileEvents={},fileCalls=[];
const fileVideo={...video,src:"",currentTime:4,
 addEventListener(n,f){fileEvents[n]=f},
 play(){this.paused=false;fileCalls.push("play");return Promise.resolve()},
 pause(){this.paused=true;fileCalls.push("pause")}};
nodes.openLocal={hidden:true};nodes.openLocalVideo=fileVideo;
nodes.openLocalTitle={textContent:"Private file"};
const $=id=>nodes[id];
const act=(a,v)=>calls.push([a,v]);
global.localStorage={getItem:k=>store[k]??null,setItem:(k,v)=>{store[k]=v}};
global.MediaMetadata=function(o){Object.assign(this,o)};
const played=[],sourceAssignments=[];
global.Audio=function(src){this.paused=true;this.attrs={};this.setAttribute=(k,v)=>{this.attrs[k]=v};
  let source;
  Object.defineProperty(this,"src",{get:()=>source,set:value=>{source=value;
    sourceAssignments.push({src:value,remoteDisabled:Object.hasOwn(this.attrs,"disableremoteplayback")})}});
  if(src!==undefined)this.src=src;
  this.play=()=>{this.paused=false;played.push(this.src);return Promise.resolve()};this.pause=()=>{this.paused=true}};
// Node 22+ has a read-only built-in global.navigator accessor; replace it
// explicitly rather than relying on an ignored assignment.
Object.defineProperty(global,"navigator",{configurable:true,value:{mediaSession:{
  playbackState:"none",metadata:null,position:null,
  setActionHandler:(n,f)=>{handlers[n]=f},setPositionState:p=>{navigator.mediaSession.position=p}
}}});
%s
%s
"""


def run(body: str) -> dict:
    script = HARNESS % (media_code(), body + "\nconsole.log(JSON.stringify(out));")
    result = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout.strip().splitlines()[-1])


def test_playing_sets_metadata_position_state_and_silent_audio():
    out = run("""
const sample={state:"PLAYING",title:"Paddington 2",receiver:"Lounge TV",duration:5400,position:120,rate:1.5};
syncMediaSession(sample);syncMediaSession(sample);
const ms=navigator.mediaSession;
const out={title:ms.metadata.title,album:ms.metadata.album,state:ms.playbackState,pos:ms.position,
 played,sourceAssignments,vol:MEDIA.audio.volume,loop:MEDIA.audio.loop,names:Object.keys(handlers).sort()};
""")
    assert out["title"] == "Paddington 2" and out["album"] == "SmoothCast - Lounge TV"
    assert out["state"] == "playing"
    assert out["pos"] == {"duration": 5400, "position": 120, "playbackRate": 1.5}
    assert out["played"] == ["/silence.wav"] and out["loop"] is True and out["vol"] < 0.001
    assert out["sourceAssignments"] == [{"src": "/silence.wav", "remoteDisabled": True}]
    assert out["names"] == ["nexttrack", "pause", "play", "previoustrack",
                            "seekbackward", "seekforward", "seekto"]


def test_lock_screen_source_rate_age_and_buffering_are_truthful():
    out = run("""
syncMediaSession({state:"PLAYING",title:"Film",duration:100,position:40,
                  rate:2,speed:0.5,snapshot_age_ms:750});
const playing={state:navigator.mediaSession.playbackState,
               position:{...navigator.mediaSession.position}};
syncMediaSession({state:"BUFFERING",title:"Film",duration:100,position:41,
                  rate:2,snapshot_age_ms:2500});
const buffering={state:navigator.mediaSession.playbackState,
                 position:{...navigator.mediaSession.position}};
syncMediaSession({state:"PAUSED",title:"Film",duration:100,position:20,
                  rate:0.5,snapshot_age_ms:2500});
const paused={state:navigator.mediaSession.playbackState,
              position:{...navigator.mediaSession.position}};
syncMediaSession({state:"PLAYING",title:"Film",duration:100,position:10,
                  rate:"3",snapshot_age_ms:1000});
const malformed=navigator.mediaSession.position;
const out={playing,buffering,paused,malformed};
""")
    assert out["playing"] == {
        "state": "playing",
        "position": {"duration": 100, "position": 41.5, "playbackRate": 2},
    }
    assert out["buffering"] == {
        "state": "paused",
        "position": {"duration": 100, "position": 41, "playbackRate": 2},
    }
    assert out["paused"] == {
        "state": "paused",
        "position": {"duration": 100, "position": 20, "playbackRate": 0.5},
    }
    assert out["malformed"] == {"duration": 100, "position": 11, "playbackRate": 1}


def test_handlers_call_existing_actions_with_source_seconds():
    out = run("""
syncMediaSession({state:"PAUSED",title:"T",duration:100,position:50});
shortcutState={state:"PAUSED",title:"T",position:50};
handlers.play();handlers.pause();                // pause is a no-op while paused
shortcutState={state:"PLAYING",title:"T",position:50};
handlers.play();handlers.pause();                // play is a no-op while playing
handlers.nexttrack();handlers.previoustrack();
handlers.seekto({seekTime:30});handlers.seekto({seekTime:-5});handlers.seekto({});
handlers.seekbackward({});handlers.seekforward({seekOffset:20});
const out={calls};
""")
    assert out["calls"] == [["play_pause", None], ["play_pause", None], ["next", None],
                            ["previous", None], ["seek", 30], ["seek", 0],
                            ["seek", 40], ["seek", 70]]


def test_idle_or_disabled_clears_the_session_and_stops_the_audio():
    out = run("""
syncMediaSession({state:"PLAYING",title:"T",duration:10,position:1});
syncMediaSession({state:"IDLE",title:""});
const idle={state:navigator.mediaSession.playbackState,paused:MEDIA.audio.paused};
syncMediaSession({state:"PLAYING",title:"T",duration:10,position:1});
store.sc_lockscreen="0";
navigator.mediaSession.playbackState="x";
syncMediaSession({state:"PAUSED",title:"T2"});
const out={idle,disabledState:navigator.mediaSession.playbackState,metadata:navigator.mediaSession.metadata};
""")
    assert out["idle"] == {"state": "none", "paused": True}
    assert out["disabledState"] == "none" and out["metadata"] is None


def test_local_media_session_controls_only_the_local_player_and_fences_old_actions():
    out = run("""
shortcutState={state:"PLAYING",title:"Remote",duration:100,position:20};
syncMediaSession(shortcutState);
const oldRoom=handlers.pause;
previewActive=true;
windowEvents["sc-local-preview-change"]();
const local={state:navigator.mediaSession.playbackState,title:navigator.mediaSession.metadata.title,
             album:navigator.mediaSession.metadata.album,paused:MEDIA.audio.paused};
oldRoom();handlers.pause();handlers.play();handlers.seekto({seekTime:60});
handlers.seekbackward({seekOffset:5});handlers.seekforward({seekOffset:10});
handlers.nexttrack();handlers.previoustrack();
const oldLocal=handlers.seekto;
previewActive=false;
windowEvents["sc-local-preview-change"]();
oldRoom();oldLocal({seekTime:90});
const remote={state:navigator.mediaSession.playbackState,title:navigator.mediaSession.metadata.title};
handlers.pause();
const out={local,remote,calls,localCalls,position:video.currentTime};
""")
    assert out["local"] == {"state": "playing", "title": "Episode",
                            "album": "SmoothCast - This device", "paused": True}
    assert out["remote"] == {"state": "playing", "title": "Remote"}
    assert out["calls"] == [["play_pause", None]]
    assert out["localCalls"] == ["pause", "play", "next", "previous"]
    assert out["position"] == 65


def test_unsupported_browser_is_a_silent_noop():
    script = HARNESS % (
        media_code().replace('typeof navigator!=="undefined"', "false"),
        "syncMediaSession({state:'PLAYING',title:'T'});console.log(JSON.stringify({ok:true}));")
    result = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stderr


def test_page_wires_status_updates_the_toggle_and_the_silent_audio_route():
    html = portal._page().decode("utf-8")
    assert "shortcutState=s;" in html and "syncMediaSession(s)" in html
    assert 'id="lockControls"' in html and "Lock-screen controls" in html
    harness = RoomHarness(count=1)
    try:
        from http.client import HTTPConnection
        port = harness.server.server_address[1]
        conn = HTTPConnection("127.0.0.1", port, timeout=3)
        conn.request("GET", "/silence.wav", headers={"Host": harness.host})
        reply = conn.getresponse()
        data = reply.read()
        assert reply.status == 200 and reply.getheader("Content-Type") == "audio/wav"
        assert data[:4] == b"RIFF" and data[8:12] == b"WAVE"
        assert struct.unpack("<I", data[40:44])[0] == len(data) - 44 == 8000
        assert set(data[44:]) == {128}
    finally:
        harness.close()


def test_external_lock_screen_actions_respect_receiver_permissions():
    out = run("""
shortcutState={state:"PLAYING",title:"External",duration:100,position:20,
               external_view:true,can_play_pause:false,can_seek:false};
syncMediaSession(shortcutState);
handlers.pause();handlers.nexttrack();handlers.previoustrack();
handlers.seekto({seekTime:25});handlers.seekbackward({});handlers.seekforward({});
const denied=calls.slice();
shortcutState={...shortcutState,can_play_pause:true,can_seek:true};
handlers.pause();handlers.seekto({seekTime:25});handlers.nexttrack();handlers.previoustrack();
shortcutState={...shortcutState,state:"PAUSED"};
handlers.play();
const out={denied,calls};
""")
    assert out["denied"] == []
    assert out["calls"] == [["play_pause", None], ["seek", 25], ["play_pause", None]]


def test_silent_audio_is_local_and_retired_media_handlers_cannot_cast():
    out = run("""
shortcutState={state:"PLAYING",active:true,title:"Room film",position:20,duration:100};
syncMediaSession(shortcutState);
const remoteDisabled=Object.hasOwn(MEDIA.audio.attrs,"disableremoteplayback");
function press(){handlers.play();handlers.pause();handlers.nexttrack();
  handlers.previoustrack();handlers.seekto({seekTime:10});}
for(const state of ["IDLE","FINISHED","OFFLINE","UNKNOWN"]){
  shortcutState={state,active:false};press();
}
shortcutState={state:"PAUSED",active:true,title:"Room film"};
csrf="";press();csrf="test-csrf";
stalePage=true;press();stalePage=false;
store.sc_lockscreen="0";press();delete store.sc_lockscreen;
previewActive=true;press();previewActive=false;
const denied=calls.slice();
handlers.play();
const out={remoteDisabled,denied,calls};
""")
    assert out["remoteDisabled"] is True
    assert out["denied"] == []
    assert out["calls"] == [["play_pause", None]]


@pytest.mark.parametrize("change", [
    'csrf="new";syncMediaSession(shortcutState)',
    'csrf="";windowEvents["sc-local-preview-change"]()',
    'stalePage=true;syncMediaSession(shortcutState)',
    'store.sc_lockscreen="0";syncMediaSession(shortcutState)',
    'shortcutState={...shortcutState,session_id:"new"};syncMediaSession(shortcutState)',
    'shortcutState={state:"IDLE",title:""};syncMediaSession(shortcutState)',
])
def test_old_room_media_callback_cannot_act_after_ownership_changes(change):
    out = run("""
shortcutState={state:"PLAYING",title:"Remote",session_id:"old"};
syncMediaSession(shortcutState);const old=handlers.pause;
""" + change + """;
old();const out={calls};
""")
    assert out["calls"] == []


def test_local_media_session_fences_source_replacement_and_unknown_duration():
    out = run("""
previewActive=true;syncMediaSession(null);
const old=handlers.seekto;video.src="new";videoEvents.loadedmetadata();
old({seekTime:90});const before=video.currentTime;
handlers.seekto({seekTime:30});const after=video.currentTime;
video.readyState=0;handlers.seekto({seekTime:70});
video.readyState=4;video.duration=Infinity;videoEvents.durationchange();handlers.seekforward({});
const out={before,after,position:video.currentTime,calls,played,metadata:navigator.mediaSession.metadata.title};
""")
    assert out == {"before": 20, "after": 30, "position": 30, "calls": [],
                   "played": [], "metadata": "Episode"}


def test_pending_local_source_never_falls_back_to_tv_controls():
    out = run("""
previewActive=true;video.src="";video.hidden=true;syncMediaSession(null);
handlers.play();handlers.nexttrack();handlers.seekto({seekTime:30});
const out={calls,localCalls,played,state:navigator.mediaSession.playbackState};
""")
    assert out == {"calls": [], "localCalls": [], "played": [], "state": "none"}


@pytest.mark.parametrize("change", ['csrf=""', "stalePage=true"])
def test_session_expiry_or_update_notice_releases_lock_screen_ownership(change):
    out = run("""
shortcutState={state:"PLAYING",title:"Remote",session_id:"old"};
syncMediaSession(shortcutState);const old=handlers.pause;const audio=MEDIA.audio;
""" + change + """;window.scReleaseMediaSession();old();
const out={calls,handlers:Object.values(handlers).filter(Boolean).length,
 metadata:navigator.mediaSession.metadata,state:navigator.mediaSession.playbackState,
 audioPaused:audio.paused};
""")
    assert out == {"calls": [], "handlers": 0, "metadata": None,
                   "state": "none", "audioPaused": True}


def test_expiry_and_update_paths_release_media_session_in_the_page():
    html = portal._page().decode("utf-8")
    for name in ("function expireSession(){", "function showUpdateNotice(){"):
        start = html.index(name)
        body = html[start:html.index("\n}\n", start)]
        assert "window.scReleaseMediaSession?.()" in body, name


def test_open_file_owns_media_keys_while_room_cast_continues():
    out = run("""
shortcutState={state:"PLAYING",title:"Room film",session_id:"room-a",duration:600,position:120};
syncMediaSession(shortcutState);const oldRoom=handlers.pause;
nodes.openLocal.hidden=false;fileVideo.src="blob:private-a";
oldRoom(); // guard already closes before the ownership event
windowEvents["sc-open-local-change"]();
const local={title:navigator.mediaSession.metadata.title,owner:MEDIA.owner.kind,
             silentPaused:MEDIA.audio.paused,next:handlers.nexttrack};
handlers.pause();handlers.seekto({seekTime:45});handlers.play();
shortcutState={...shortcutState,session_id:"room-b",title:"Replacement"};
syncMediaSession(shortcutState);handlers.seekforward({seekOffset:5});
const oldFile=handlers.seekto;fileVideo.src="blob:private-b";
oldFile({seekTime:90});fileEvents.loadedmetadata();
const replacementPosition=fileVideo.currentTime;
handlers.seekto({seekTime:12});
const retired=handlers.pause;
nodes.openLocal.hidden=true;fileVideo.src="";windowEvents["sc-open-local-change"]();
retired();oldRoom();handlers.pause();
const out={local,replacementPosition,position:fileVideo.currentTime,fileCalls,calls,
           remote:navigator.mediaSession.metadata.title};
""")
    assert out["local"] == {"title": "Private file", "owner": "file",
                            "silentPaused": True, "next": None}
    assert out["replacementPosition"] == 50 and out["position"] == 12
    assert out["fileCalls"] == ["pause", "play"]
    assert out["calls"] == [["play_pause", None]]
    assert out["remote"] == "Replacement"


@pytest.mark.parametrize("change", ['csrf=""', "stalePage=true", 'csrf="renewed"'])
def test_private_file_controls_survive_room_authority_changes(change):
    out = run("""
shortcutState={state:"PLAYING",title:"Room film",session_id:"room-a",duration:600,position:120};
syncMediaSession(shortcutState);const retiredRoom=handlers.pause;
nodes.openLocal.hidden=false;fileVideo.src="blob:private";
windowEvents["sc-open-local-change"]();
const privateSeek=handlers.seekto;
""" + change + """;
window.scReleaseMediaSession();
retiredRoom();privateSeek({seekTime:31});
handlers.pause();handlers.play();handlers.seekforward({seekOffset:4});
const privateState={owner:MEDIA.owner.kind,position:fileVideo.currentTime,
                    title:navigator.mediaSession.metadata.title,paused:MEDIA.audio.paused};
const retiredFile=handlers.seekto;
nodes.openLocal.hidden=true;fileVideo.src="";
windowEvents["sc-open-local-change"]();
retiredFile({seekTime:90});
const out={privateState,position:fileVideo.currentTime,calls,fileCalls,
           finalOwner:MEDIA.owner?.kind||null};
""")
    assert out["privateState"] == {"owner": "file", "position": 35,
                                   "title": "Private file", "paused": True}
    assert out["position"] == 35
    assert out["calls"] == [] and out["fileCalls"] == ["pause", "play"]
    assert out["finalOwner"] == ("room" if change == 'csrf="renewed"' else None)


def test_private_file_does_not_grant_authority_to_queued_preview_or_nonblob_source():
    out = run("""
nodes.openLocal.hidden=false;fileVideo.src="blob:private";
csrf="";previewActive=true;syncMediaSession(null);
const assertKind=MEDIA.owner.kind;
handlers.seekto({seekTime:40});
fileVideo.src="https://example.invalid/other";
const retired=handlers.seekto;retired({seekTime:80});syncMediaSession(null);
const out={assertKind,position:fileVideo.currentTime,owner:MEDIA.owner,calls,localCalls};
""")
    assert out == {"assertKind": "file", "position": 40, "owner": None,
                   "calls": [], "localCalls": []}


def test_private_file_opt_out_and_replacement_revoke_old_media_callbacks():
    out = run("""
nodes.openLocal.hidden=false;fileVideo.src="blob:private";csrf="";
syncMediaSession(null);const original=handlers.seekto;
fileVideo.src="blob:replacement";original({seekTime:90});
fileEvents.loadedmetadata();handlers.seekto({seekTime:24});
const replacement=handlers.seekto;
store.sc_lockscreen="0";replacement({seekTime:75});syncMediaSession(null);
delete store.sc_lockscreen;syncMediaSession(null);
replacement({seekTime:90});handlers.seekto({seekTime:28});
const out={position:fileVideo.currentTime,calls,owner:MEDIA.owner.kind};
""")
    assert out == {"position": 28, "calls": [], "owner": "file"}


def test_media_key_jump_defaults_are_local_validated_and_live():
    out = run("""
store.sc_jump_back="5";store.sc_jump_forward="20";
shortcutState={state:"PLAYING",title:"Remote",session_id:"a",duration:100,position:50};
syncMediaSession(shortcutState);
handlers.seekbackward({});handlers.seekforward({});handlers.seekforward({seekOffset:7});
store.sc_jump_back="-3";handlers.seekbackward({seekOffset:NaN});
store.sc_jump_forward="garbage";handlers.seekforward({});
const room=calls.slice();
previewActive=true;syncMediaSession(shortcutState);video.currentTime=40;
store.sc_jump_back="15";store.sc_jump_forward="30";
handlers.seekbackward({});handlers.seekforward({});handlers.seekforward({seekOffset:5});
const out={room,calls,position:video.currentTime};
""")
    assert out["room"] == [["seek", 45], ["seek", 70], ["seek", 57], ["seek", 40], ["seek", 60]]
    assert out["calls"] == out["room"]
    assert out["position"] == 60
