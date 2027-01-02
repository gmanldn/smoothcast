"""The Live card says what subtitles a film has and offers the right next step (Refs #8526)."""
import shutil
import subprocess
from types import SimpleNamespace

import pytest

import cast_receiver_subtitles as subs
from headless_portal_subtitles import HeadlessSubtitlesMixin
import js_slice
import portal
import portal_live_subtitles

SRT = "1\n00:00:01,000 --> 00:00:02,000\nHello\n"


def track(index, supported=True):
    return SimpleNamespace(index=index, codec="subrip", label=f"T{index}", forced=False, default=False,
                           language="en", is_supported=supported)


class Port(subs.CastReceiverSubtitlesMixin):
    def preview_media(self, media):
        return object()


def load(port, folder, *, tracks=(), sidecar=False, audio_only=False, mode="auto"):
    path = folder / "Film.mkv"
    path.write_bytes(b"x")
    if sidecar:
        (folder / "Film.srt").write_text(SRT)
    port._subtitle_args(str(path), SimpleNamespace(path=path, subtitle_tracks=list(tracks),
                        is_audio_only=audio_only, browser_source=None), {"subs": mode})
    return str(path)


def test_none_available_and_on_are_told_apart(tmp_path):
    port = Port()
    media = load(port, tmp_path)
    assert port.subtitle_summary(media) == {"state": "none", "count": 0, "unsupported": 0}
    media = load(port, tmp_path, tracks=[track(0), track(1)])
    found = port.subtitle_summary(media)
    assert (found["state"], found["count"], found["showing"]) == ("available", 2, "")
    media = load(port, tmp_path, tracks=[track(0)], sidecar=True)
    found = port.subtitle_summary(media)
    assert (found["state"], found["count"], found["showing"]) == ("on", 2, "File: Film.srt")


def test_tracks_that_cannot_be_shown_are_counted_not_hidden(tmp_path):
    port = Port()
    media = load(port, tmp_path, tracks=[track(0, supported=False)])
    assert port.subtitle_summary(media) == {"state": "none", "count": 0, "unsupported": 1}


def test_unknown_is_never_reported_as_none(tmp_path):
    port = Port()
    assert port.subtitle_summary("/not/loaded.mkv") is None
    media = load(port, tmp_path, audio_only=True)
    assert port.subtitle_summary(media) is None
    media = load(port, tmp_path)
    assert port.subtitle_summary("/another.mkv") is None
    port.preview_media = lambda _media: None
    assert port.subtitle_summary(media) is None


def test_captions_that_would_not_burn_in_are_said(tmp_path):
    port = Port()
    media = load(port, tmp_path, sidecar=True)
    port._captions_blamed = media
    port._subtitle_loaded["selected"] = subs.OFF
    found = port.subtitle_summary(media)
    assert found["failed"] is True and found["state"] == "available"


def test_a_restart_keeps_the_facts_and_another_film_does_not(tmp_path):
    answers, loading = {"/a.mkv": {"state": "none", "count": 0, "unsupported": 0}}, [False]
    host = HeadlessSubtitlesMixin()
    host.owner = SimpleNamespace(subtitle_summary=answers.get, subtitle_view=lambda _m: None,
                                 loading=lambda: loading[0])
    first = host._subtitle_status("/a.mkv")
    assert first == {"subtitle_info": answers["/a.mkv"]}
    answers.clear()
    loading[0] = True
    assert host._subtitle_status("/a.mkv") == first
    assert host._subtitle_status("/b.mkv") == {}
    assert host._subtitle_status("/a.mkv") == {}


DOM = r"""
const assert=require("node:assert/strict");
class El{constructor(){this.hidden=true;this.disabled=false;this.textContent="";this.clicks=0;this.handlers={}}
  addEventListener(k,f){this.handlers[k]=f}click(){this.clicks++;if(this.onclick)this.onclick()}focus(){this.focused=true}}
const els={};globalThis.document={getElementById:id=>els[id]||(els[id]=new El())};globalThis.window={};
__SCRIPT__
"""
CASES = r"""
const live=window.scLiveSubtitles,$=id=>document.getElementById(id);
const at=(info,more)=>({active:true,subtitle_info:info,...more});
// Unknown, idle and another app's playback say nothing at all.
for(const s of [null,{active:false,subtitle_info:{state:"none"}},{active:true},{...at({state:"none"}),external_view:true},at({state:"odd"})])
  assert.equal(live.line(s),null);
const away=at({state:"elsewhere",text:"Play it on a room screen."},{session_id:"f"});
$("liveSubtitlesGo").hidden=false;live.update(away);assert.equal($("liveSubtitlesText").textContent,"Play it on a room screen.");
assert.ok(!$("liveSubtitles").hidden&&$("liveSubtitlesGo").hidden&&$("liveSubtitlesOpen").hidden&&$("subtitleFileOpen").hidden);
let view=live.line(at({state:"none",unsupported:0}));
assert.equal(view.target,"transcriptOpen");assert.match(view.text,/No usable subtitles/);
assert.match(live.line(at({state:"none",unsupported:2})).text,/format SmoothCast cannot show/);
view=live.line(at({state:"on",showing:"English",count:1}));
assert.equal(view.text,"Subtitles on: English");assert.equal(view.target,"subtitlesOpen");
assert.match(live.line(at({state:"available",count:1})).text,/1 subtitle choice available/);
assert.match(live.line(at({state:"available",count:3})).text,/3 subtitle choices available/);
assert.match(live.line(at({state:"available",count:1,failed:true})).text,/could not be added/);
assert.match(live.line({active:true,can_set_captions:true}).text,/YouTube/);
assert.equal(live.line({active:true,subtitle_tracks:[{available:false}]}),null);
assert.match(live.line({active:true,subtitle_tracks:[{available:true}]}).text,/1 subtitle track/);
// The button opens the existing dialog, and puts the keyboard on the picker.
$("subtitlesDialog").open=false;$("subtitleTrackRow").hidden=false;$("subtitlesOpen").onclick=()=>{$("subtitlesDialog").open=true};
live.update(at({state:"available",count:1}));
assert.equal($("liveSubtitles").hidden,false);$("liveSubtitlesGo").handlers.click();
assert.equal($("subtitlesOpen").clicks,1);assert.equal($("subtitleTrackJump").focused,true);
live.update(at({state:"none"}));$("liveSubtitlesGo").handlers.click();assert.equal($("transcriptOpen").clicks,1);
// The last known picture holds the row, and its button does nothing.
live.stale({active:true,subtitle_line:"Subtitles on: English",subtitle_button:"Change"});
assert.equal($("liveSubtitles").hidden,false);assert.equal($("liveSubtitlesGo").disabled,true);
live.stale({active:false,subtitle_line:"x",subtitle_button:"y"});assert.equal($("liveSubtitles").hidden,true);
live.update({active:false});assert.equal($("liveSubtitles").hidden,true);
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="requires Node.js")
def test_the_line_and_its_button():
    script = DOM.replace("__SCRIPT__", portal_live_subtitles._SCRIPT) + CASES
    done = subprocess.run(["node", "-"], input=script, text=True, capture_output=True, timeout=30)
    assert done.returncode == 0, done.stderr


FILE_CASES = r"""
const live=window.scLiveSubtitles,$=id=>document.getElementById(id),sent=[];let answer=()=>({message:"Opened."});
globalThis.post=async(path,body)=>{sent.push([path,body]);return answer()};
globalThis.FileReader=class{readAsDataURL(file){this.result="data:;base64,"+file.data;queueMicrotask(()=>this.onload())}};
const film=(session,more)=>({active:true,session_id:session,subtitle_info:{state:"none"},...more});
const choose=async file=>{$("subtitleFile").files=file?[file]:[];await $("subtitleFile").handlers.change()};
const srt={name:"Mine.SRT",size:4,data:"QUJD"};
(async()=>{
  for(const state of ["none","available","on"]){
    live.update(film("one",{subtitle_info:{state,count:2,showing:"English"}}));
    assert.equal($("liveSubtitlesOpen").hidden,false);assert.equal($("subtitleFileOpen").disabled,false);
  }
  live.stale({active:true,subtitle_line:"Subtitles on: English",subtitle_button:"Change"});
  for(const id of ["liveSubtitlesOpen","subtitleFileOpen"]){assert.equal($(id).hidden,true);assert.equal($(id).disabled,true)}
  $("liveSubtitlesOpen").handlers.click();assert.equal($("subtitleFile").clicks,0);
  live.update(film("one"));assert.equal($("liveSubtitlesOpen").hidden,false);assert.equal($("subtitleFileOpen").disabled,false);
  $("liveSubtitlesOpen").handlers.click();assert.equal($("subtitleFile").clicks,1);
  live.update(film("two"));   // the film changed while the person was choosing: the room must be able to refuse
  await choose(srt);
  assert.deepEqual(sent,[["/api/subtitles/open",{name:"Mine.SRT",data:"QUJD",expected_session_id:"one"}]]);
  assert.equal($("liveSubtitlesNote").textContent,"Opened.");assert.equal($("liveSubtitlesOpen").disabled,false);
  for(const bad of [null,{...srt,name:"film.ass"},{...srt,size:0},{...srt,size:5*1024*1024+1}])await choose(bad);
  assert.equal(sent.length,1);assert.match($("liveSubtitlesNote").textContent,/up to 5 MB/);
  answer=()=>{throw Error("Playback changed.")};await choose(srt);
  assert.equal($("liveSubtitlesNote").textContent,"Playback changed.");assert.equal($("subtitleFileOpen").disabled,false);
  for(const s of [film("",{}),film("x",{external_view:true}),film("x",{subtitle_info:{state:"odd"}}),{active:false}]){live.update(s);assert.equal($("subtitleFileOpen").hidden,true)}
  live.update(film("x",{starting:true}));assert.equal($("subtitleFileOpen").disabled,true);assert.equal($("liveSubtitlesOpen").disabled,true);
})().catch(error=>{console.error(error);process.exitCode=1});
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="requires Node.js")
def test_a_subtitle_file_goes_to_the_film_that_was_playing_when_it_was_asked_for():
    script = DOM.replace("__SCRIPT__", portal_live_subtitles._SCRIPT) + FILE_CASES
    done = subprocess.run(["node", "-"], input=script, text=True, capture_output=True, timeout=30)
    assert done.returncode == 0, done.stderr


KEEP_CASES = r"""
const live=window.scLiveSubtitles,$=id=>document.getElementById(id);
const other={active:true,external_view:true,session_id:"y",can_set_captions:true};
$("subtitlesDialog").open=true;live.update(other);
$("subtitleFeedback").textContent="Captions value True requested.";
live.update(other);   // the next status must not wipe the answer the person is reading
assert.equal($("subtitleFeedback").textContent,"Captions value True requested.");
// This row's own message still goes when its film does.
$("liveSubtitlesNote").textContent=$("subtitleFeedback").textContent="Opened.";live.update(other);
assert.equal($("liveSubtitlesNote").textContent,"");assert.equal($("subtitleFeedback").textContent,"");
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="requires Node.js")
def test_a_status_update_keeps_the_captions_answer_on_screen():
    script = DOM.replace("__SCRIPT__", portal_live_subtitles._SCRIPT) + KEEP_CASES
    done = subprocess.run(["node", "-"], input=script, text=True, capture_output=True, timeout=30)
    assert done.returncode == 0, done.stderr


def test_the_page_has_one_line_and_wakes_open_pages():
    page = portal._HTML
    assert page.count('id="liveSubtitles"') == 1 and "__SC_LIVE_SUBTITLES__" not in page
    assert page.index('id="playbackHeading"') < page.index('id="liveSubtitles"') < page.index('id="seek"')
    keys = []
    for info in ({"state": "none"}, {"state": "available", "count": 1}):
        server = SimpleNamespace(uploads=None, link_jobs=None, room=SimpleNamespace(seq=0),
                                 status_peek=lambda info=info: (1, {"subtitle_info": info}))
        keys.append(portal._Handler._event_key(SimpleNamespace(server=server)))
    assert keys[0] != keys[1]


@pytest.mark.skipif(shutil.which("node") is None, reason="requires Node.js")
def test_the_last_known_picture_keeps_the_line_across_two_reloads():
    from portal_page_js import JS
    lifted = js_slice.functions(JS, "liveSnapshotOf", "readLiveSnapshot")
    script = DOM.replace("__SCRIPT__", portal_live_subtitles._SCRIPT) + lifted + r"""
const LIVE_SNAPSHOT_MAX_AGE_MS=1000;function sourceResumeStart(){return null}
let snap=liveSnapshotOf({active:true,subtitle_info:{state:"on",showing:"English",count:1}},0);
for(let n=0;n<2;n++){snap=readLiveSnapshot(JSON.stringify({...snap,at:5}),6);
  assert.equal(snap.subtitle_line,"Subtitles on: English");assert.equal(snap.subtitle_button,"Change subtitles…")}
assert.equal(liveSnapshotOf({active:true},0).subtitle_line,"");
assert.equal(readLiveSnapshot(JSON.stringify({v:1,at:5,subtitle_line:{x:1}}),6).subtitle_line,"");
"""
    done = subprocess.run(["node", "-"], input=script, text=True, capture_output=True, timeout=30)
    assert done.returncode == 0, done.stderr
