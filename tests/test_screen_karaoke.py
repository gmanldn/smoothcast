"""Screen-local karaoke: exact shipped parser and lifecycle, no network (Refs #9594)."""
import json
import shutil
import subprocess

import pytest

import lyrics_sync
import portal_screen_page


def test_screen_karaoke_controls_use_local_file_and_authoritative_clock():
    html = portal_screen_page.screen_page().decode()
    for name in ("karaokeLoad", "karaokeFind", "karaokeFile", "karaokeEarlier", "karaokeLater",
                 "karaokeAlign", "karaokeSave", "karaokeReset", "karaokeClear", "karaokeLine", "karaokeNext",
                 "karaokeCadence", "karaokeBall", "karaokeCadenceToggle"):
        assert html.count(f'id="{name}"') == 1
    assert 'id="karaokeFile" accept=".lrc,text/plain" hidden' in html
    assert "karaokeAt(lines,position(),delay)" in html
    assert "globalThis.scKaraokeSync?.()" in html
    assert "span.textContent=w.text" in html


SAVED = "[00:01.350]<00:01.350>Ho <00:01.850>ho\n[00:03.250]Next\n[00:10.350]<00:10.350>Ho <00:10.850>ho\n"


def test_a_file_saved_from_the_screen_has_the_same_times_beside_its_song():
    lines = lyrics_sync.parse(SAVED)["lines"]
    assert [line["t"] for line in lines] == [1.35, 3.25, 10.35]
    assert [word["t"] for word in lines[0]["words"]] == [1.35, 1.85]


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js unavailable")
def test_karaoke_parser_and_clock_support_repeated_lines_words_and_offsets():
    html = portal_screen_page.screen_page().decode()
    start = html.index("function parseKaraokeLrc(")
    helper = html[start:html.index("(()=>{", start)]
    checks = r"""
const assert=require("node:assert/strict");
const lines=parseKaraokeLrc("[00:01.00][00:10.00]<00:01.00>Ho <00:01.50>ho\n[00:03.00]Next\n[offset:-100]");
assert.deepEqual(lines.map(l=>l.t),[1.1,3.1,10.1]);
assert.equal(lines[2].words[1].t,10.6);
const check=(pos,delay,line,word)=>assert.deepEqual(karaokeAt(lines,pos,delay),{line,word});
check(0,0,-1,-1);check(1.2,0,0,0);check(1.7,0,0,1);
check(3.2,0,1,-1);check(10.7,0,2,1);check(1.2,.25,-1,-1);
check(1.2,-.5,0,1);check(3.2,0,1,-1);check(1.2,0,0,0);
check(NaN,0,-1,-1);
assert.deepEqual(parseKaraokeLrc("Untimed words"),[]);
assert.deepEqual(parseKaraokeLrc("x".repeat(524289)),[]);
assert.deepEqual(parseKaraokeLrc("[00:99.00]Bad"),[]);
assert.equal(parseKaraokeLrc("[00:01.00]<img src=x onerror=alert(1)>")[0].text,"<img src=x onerror=alert(1)>");
assert.equal(parseKaraokeLrc("[00:01.00]x\n".repeat(6000)).length,5000);
assert.deepEqual(parseKaraokeLrc("[00:05.00]<00:04.00>bad")[0].words,[]);
const dense=parseKaraokeLrc("[00:01.00]".repeat(5000)+"<00:01.00>a".repeat(100));
assert.equal(dense.length,5000);
assert.equal(dense[0].text,"a".repeat(100));
assert.ok(dense.reduce((sum,row)=>sum+row.words.length,0)<=20000);
assert.equal(dense[4999].text,dense[0].text);
assert.equal(dense[4999].words.length,0);
assert.equal(parseKaraokeLrc("[00:01.00]<00:01.00>a<00:02.00>")[0].words.length,1);
assert.equal(karaokeAlign(lines,2.1,0),2.1-lines[1].t);
assert.equal(karaokeAlign(lines,4,0),null);
assert.equal(karaokeAlign(lines,20,0),null);
assert.equal(karaokeAlign(lines,NaN,0),null);
const shifted=parseKaraokeLrc(karaokeExport(lines,.25));
assert.deepEqual(shifted.map(l=>l.text),lines.map(l=>l.text));
assert.deepEqual(shifted.map(l=>Math.round(l.t*1000)),lines.map(l=>Math.round((l.t+.25)*1000)));
assert.deepEqual(shifted[2].words.map(w=>Math.round(w.t*1000)),lines[2].words.map(w=>Math.round((w.t+.25)*1000)));
assert.equal(karaokeExport(lines,-5),null);
assert.equal(karaokeExport([],0),null);
assert.equal(karaokeExport([{t:60000,text:"late",words:[]}],0),null);
assert.equal(karaokeExport(dense,0),null);
// Downgraded enhanced timing can expose literal LRC syntax or whitespace.
const ambiguous=parseKaraokeLrc("[00:01.00]<00:00.00>[00:02.00]literal");
assert.equal(ambiguous[0].text,"[00:02.00]literal");
assert.deepEqual(ambiguous[0].words,[]);
assert.equal(karaokeExport(ambiguous,0),null);
const leading=parseKaraokeLrc("[00:01.00]<00:00.00> leading");
assert.equal(leading[0].text," leading");
assert.equal(karaokeExport(leading,.25),null);
// A file "Save timing" wrote before + meant sooner: its times are final and it has no offset tag.
const saved=SAVED,again=parseKaraokeLrc(saved);
assert.deepEqual(again.map(l=>l.t),[1.35,3.25,10.35]);
assert.deepEqual(again[0].words.map(w=>w.t),[1.35,1.85]);
assert.equal(karaokeExport(again,0),saved);
const repeated=parseKaraokeLrc("[00:01.000]été 🎵\n[00:01.000]次\n[00:02.000]<00:02.000>Go <00:02.000>now");
const copied=parseKaraokeLrc(karaokeExport(repeated,.125));
assert.deepEqual(copied.map(r=>r.text),repeated.map(r=>r.text));
assert.deepEqual(copied.map(r=>Math.round(r.t*1000)),[1125,1125,2125]);
assert.deepEqual(copied[2].words.map(w=>Math.round(w.t*1000)),[2125,2125]);
const cadence=parseKaraokeLrc("[00:01.000]<00:01.000>One <00:01.400>two <00:02.400>three\n[00:08.000]Next");
const near=(a,b)=>assert.ok(Math.abs(a-b)<1e-8);
assert.equal(karaokeCadence(cadence,0,0).kind,"line-entry");
near(karaokeCadence(cadence,1.2,0).progress,.25);
near(karaokeCadence(cadence,1.2,0).lift,1);
near(karaokeCadence(cadence,1.9,0).progress,.75);
near(karaokeCadence(cadence,2.15,.25).progress,.75);
assert.equal(karaokeCadence(cadence,2.4,0).kind,"word-onset");
assert.equal(karaokeCadence(cadence,4,0),null);
assert.equal(karaokeCadence(cadence,7,0).kind,"line-entry");
near(karaokeCadence(cadence,7,0).remaining,1);
assert.equal(karaokeCadence(cadence,8,0).kind,"line-onset");
assert.equal(karaokeCadence(cadence,9,0),null);
const gap=parseKaraokeLrc("[00:01.000]<00:01.000>One <00:06.000>two");
assert.equal(karaokeCadence(gap,3,0),null);
assert.equal(karaokeCadence(gap,5,0).kind,"word-entry");
assert.equal(karaokeCadence(gap,6,0).kind,"word-onset");
const simultaneous=parseKaraokeLrc("[00:01.000]<00:01.000>One <00:01.000>two <00:02.000>three");
near(karaokeCadence(simultaneous,1.5,0).progress,.75);
assert.equal(karaokeCadence([],1,0),null);
assert.equal(karaokeCadence(cadence,NaN,0),null);
// A word fills over the time the lyrics give it, and all at once when they do not say.
near(karaokeWordLasts(cadence[0],0),.4);near(karaokeWordLasts(cadence[0],1),1);
assert.equal(karaokeWordLasts(cadence[0],2),0);
assert.equal(karaokeWordLasts(gap[0],0),0);                       // five seconds to the next word is not one word
near(karaokeWordLasts({words:[{t:1,end:4,text:"held"}]},0),3);
// Music is only said where it is known: before the first line and after a line whose end is given.
assert.deepEqual(karaokeBreak(cadence,0),{quiet:true,wait:1});
assert.deepEqual(karaokeBreak(cadence,6),{quiet:false,wait:0});
const ended=[{t:1,end:2,text:"One",words:[]},{t:10,text:"",words:[]},{t:12,text:"Two",words:[]}];
assert.deepEqual(karaokeBreak(ended,2.2),{quiet:false,wait:0});
assert.deepEqual(karaokeBreak(ended,4),{quiet:true,wait:8});
assert.deepEqual(karaokeBreak(ended,30),{quiet:false,wait:0});


"""
    result = subprocess.run(["node", "-e", helper + checks.replace("SAVED", json.dumps(SAVED))], capture_output=True,
                            text=True, timeout=15)
    assert result.returncode == 0, result.stderr


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js unavailable")
def test_local_file_read_is_fenced_by_play_and_session_and_nudge_is_non_disruptive():
    html = portal_screen_page.screen_page().decode()
    start = html.index("function parseKaraokeLrc(")
    script = html[start:html.index("</script>", start)]
    harness = r"""
const assert=require("node:assert/strict");
const elements=new Map();
function element(){
  return {hidden:false,value:"",textContent:"",files:[],handlers:{},children:[],attrs:{},style:{setProperty(k,v){this[k]=v}},
    setAttribute(k,v){this.attrs[k]=v},addEventListener(name,fn){this.handlers[name]=fn},
    append(child){this.children.push(child)},click(){this.clicked=true}};
}
function $(name){if(!elements.has(name))elements.set(name,element());return elements.get(name)}
const document={createElement:element};
let current={item:"one"},csrf="session",pos=2.1;
const video=element();video.ended=false;video.paused=false;
let frame=null,motion=false;
const requestAnimationFrame=fn=>{frame=fn;return 1},cancelAnimationFrame=()=>{frame=null};
const matchMedia=()=>({matches:motion});
const screenId="abcdef01";let answer,requested;
const api=async(method,path)=>{requested=[method,path];return new Promise(resolve=>{answer=resolve})};
const position=()=>pos;
const found=(text,delay=null)=>({revision:"sha256:one",delay,document:{recording:"sha256:0",source:"local-sidecar",kind:"line",
  checked:false,lines:[{t:1,text,words:[]}]}});
const event={stopPropagation(){}};
"""
    checks = r"""
(async()=>{
  const picker=$("karaokeFile"),view=$("karaokeView"),line=$("karaokeLine");
  let finish;
  picker.files=[{size:20,text:()=>new Promise(resolve=>{finish=resolve})}];
  const pending=picker.handlers.change();
  current={item:"two"};globalThis.scKaraokeSync();
  finish("[00:01.00]Old song");await pending;
  assert.equal(view.hidden,true);
  picker.files=[{size:50,text:async()=>"[00:01.00]First\n[00:02.00]Second"}];
  await picker.handlers.change();
  assert.equal(view.hidden,false);assert.equal(line.textContent,"Second");
  $("karaokeLater").handlers.click(event);
  assert.equal(line.textContent,"First");assert.equal(pos,2.1);
  $("karaokeReset").handlers.click(event);
  assert.equal(line.textContent,"Second");assert.equal(pos,2.1);
  assert.equal($("karaokeStatus").textContent,"Lyrics timing: 0.00 s");
  pos=1.5;video.handlers.timeupdate();
  $("karaokeAlign").handlers.click(event);
  assert.equal(line.textContent,"Second");assert.equal(pos,1.5);
  assert.equal($("karaokeStatus").textContent,"Lyrics timing: -0.50 s");
  $("karaokeReset").handlers.click(event);
  assert.equal(line.textContent,"First");
  pos=5;video.handlers.timeupdate();assert.equal(line.textContent,"Second");
  pos=0;video.handlers.seeked();assert.equal(line.hidden,true);
  assert.equal($("karaokeNext").textContent,"First");
  picker.files=[{size:100,text:async()=>"[00:01.00]<00:01.00>One <00:02.00>two"}];
  pos=1.5;await picker.handlers.change();
  const ball=$("karaokeBall"),guide=$("karaokeCadence"),toggle=$("karaokeCadenceToggle");
  assert.equal(guide.hidden,false);assert.equal(ball.style["--cadence-x"],"50.00%");
  assert.equal(ball.style["--cadence-y"],"-14.00px");assert.ok(frame);
  video.paused=true;video.handlers.pause();assert.equal(frame,null);
  pos=1.25;video.handlers.seeked();assert.equal(ball.style["--cadence-x"],"25.00%");
  motion=true;video.paused=false;video.handlers.playing();
  assert.equal(frame,null);assert.equal(ball.style["--cadence-x"],"0.00%");assert.equal(ball.style["--cadence-y"],"0px");
  motion=false;video.handlers.playing();assert.ok(frame);
  toggle.handlers.click(event);assert.equal(guide.hidden,true);assert.equal(frame,null);
  assert.equal(toggle.attrs["aria-pressed"],"false");
  toggle.handlers.click(event);assert.equal(guide.hidden,false);assert.ok(frame);
  current={item:"three",seq:7};pos=1.5;globalThis.scKaraokeSync();
  const find=$("karaokeFind"),status=$("karaokeStatus");
  let lookup=find.handlers.click(event);
  assert.equal(find.textContent,"Cancel lookup");
  assert.deepEqual(requested,["GET","/api/screens/abcdef01/lyrics?item=three&play_seq=7"]);
  assert.ok(status.textContent.includes("Looking"));
  find.handlers.click(event);
  answer({item:"three",play_seq:7,state:"candidate",...found("Cancelled")});await lookup;
  assert.equal(view.hidden,true);assert.equal(find.textContent,"Find lyrics");
  lookup=find.handlers.click(event);
  answer({item:"three",play_seq:7,state:"missing"});await lookup;
  assert.ok(status.textContent.includes("No lyrics beside"));
  lookup=find.handlers.click(event);
  answer({item:"three",play_seq:7,state:"candidate",...found("Local")});await lookup;
  assert.equal(line.textContent,"Local");assert.equal(pos,1.5);
  assert.ok(status.textContent.includes("not checked against the voice"));
  lookup=find.handlers.click(event);
  picker.files=[{size:30,text:async()=>"[00:01.00]Manual"}];await picker.handlers.change();
  answer({item:"three",play_seq:7,state:"candidate",...found("Stale")});await lookup;
  assert.equal(line.textContent,"Manual");assert.equal(find.textContent,"Find lyrics");
  picker.files=[{size:64,text:async()=>"[00:01.00]<00:00.00>[00:02.00]literal"}];
  await picker.handlers.change();
  assert.equal(line.textContent,"[00:02.00]literal");
  $("karaokeSave").handlers.click(event);
  assert.ok(status.textContent.includes("without losing lyric text or timing"));
  assert.equal(line.textContent,"[00:02.00]literal");assert.equal(pos,1.5);
  lookup=find.handlers.click(event);
  current={item:"four",seq:8};globalThis.scKaraokeSync();
  answer({item:"three",play_seq:7,state:"candidate",...found("Wrong")});await lookup;
  assert.equal(view.hidden,true);
  csrf="replacement";globalThis.scKaraokeSync();assert.equal(view.hidden,true);
  assert.equal(frame,null);assert.equal(guide.hidden,true);
  assert.equal($("karaokeControls").hidden,true);
})().catch(error=>{console.error(error);process.exitCode=1});
"""
    result = subprocess.run(["node", "-e", harness + script + checks],
                            capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js unavailable")
def test_vocal_pitch_estimator_is_bounded_and_rejects_unvoiced_input():
    html = portal_screen_page.screen_page().decode()
    start = html.index("function karaokePitch(samples,rate)")
    helper = html[start:html.index("function karaokeAt(", start)]
    checks = r"""
const assert=require("node:assert/strict");
const tone=(hz,rate,n=2048)=>Float32Array.from({length:n},(_,i)=>
  .3*Math.sin(2*Math.PI*hz*i/rate)+.08*Math.sin(4*Math.PI*hz*i/rate));
const errors=[];
for(const rate of [8000,16000,44100,48000,96000]){
  for(const hz of [80,110,220,261.625565,440,659.255,950]){
    const p=karaokePitch(tone(hz,rate,rate>48000?4096:2048),rate);
    assert.ok(p&&p.periodicity>=.85);
    const cents=Math.abs(1200*Math.log2(p.hz/hz));
    errors.push(cents);assert.ok(cents<20, String(cents));
  }
}
assert.equal(karaokePitch(new Float32Array(2048),48000),null);
assert.equal(karaokePitch(new Float32Array(2048).fill(.5),48000),null);
let seed=1;
const noise=Float32Array.from({length:2048},()=>{seed=(Math.imul(seed,1664525)+1013904223)>>>0;return seed/2**32-.5});
assert.equal(karaokePitch(noise,48000),null);
assert.equal(karaokePitch(new Float32Array(4097),48000),null);
const bad=tone(220,48000);bad[7]=NaN;
assert.equal(karaokePitch(bad,48000),null);
assert.equal(karaokePitch(tone(220,48000),NaN),null);
assert.equal(karaokePitchNote(440).note,"A4");
assert.equal(karaokePitchNote(440,220).cents,1200);
assert.equal(karaokePitchNote(220,440).cents,-1200);
assert.ok(Math.abs(karaokePitchNote(440*2**(25/1200),440).cents-25)<1e-8);
assert.equal(karaokePitchNote(NaN),null);
console.log(JSON.stringify({tones:errors.length,maxCents:Math.max(...errors)}));
"""
    result = subprocess.run(["node", "-e", helper + checks], capture_output=True,
                            text=True, timeout=15)
    assert result.returncode == 0, result.stderr


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js unavailable")
def test_pitch_capture_is_opt_in_and_stale_permission_grants_are_stopped():
    html = portal_screen_page.screen_page().decode()
    helper = html[html.index("function karaokePitch(samples,rate)"):html.index("function karaokeAt(")]
    start = html.index("// Explicit opt-in pitch practice")
    script = html[start:html.index("</script>", start)]
    harness = r"""
const assert=require("node:assert/strict");
const elements=new Map();
function element(){
  return {hidden:true,textContent:"",valueAsNumber:NaN,handlers:{},
    addEventListener(name,fn){this.handlers[name]=fn}};
}
function $(name){if(!elements.has(name))elements.set(name,element());return elements.get(name)}
const document=element(),video=element(),window=element();
document.hidden=false;video.ended=false;window.isSecureContext=true;
let current={item:"one"},csrf="session",asks=0,resolve,closed=0,connected=0,tick;
const navigator={mediaDevices:{getUserMedia(options){
  asks++;assert.equal(options.video,false);
  return new Promise(done=>{resolve=done});
}}};
function makeStream(){
  const track=element();track.readyState="live";track.muted=false;track.stopped=0;
  track.stop=()=>{track.stopped++;track.readyState="ended"};
  return {track,getTracks:()=>[track],getAudioTracks:()=>[track]};
}
window.AudioContext=class{
  constructor(){this.sampleRate=48000;this.state="running"}
  async resume(){}
  async close(){closed++;this.state="closed"}
  createAnalyser(){return {fftSize:0,getFloatTimeDomainData(samples){
    for(let i=0;i<samples.length;i++)samples[i]=.3*Math.sin(2*Math.PI*440*i/48000);
  }}}
  createMediaStreamSource(){return {connect(analyser){assert.ok(analyser.getFloatTimeDomainData);connected++}}}
};
const setInterval=fn=>{tick=fn;return 1},clearInterval=()=>{tick=null};
const event={stopPropagation(){}};
"""
    checks = r"""
(async()=>{
  const button=$("karaokePitchToggle"),view=$("karaokePitchView"),out=$("karaokePitchReadout");
  assert.equal(asks,0);
  const pending=button.handlers.click(event);assert.equal(asks,1);
  current={item:"two"};globalThis.scKaraokePitchSync();
  const old=makeStream();resolve(old);await pending;
  assert.equal(old.track.stopped,1);assert.equal(connected,0);assert.equal(view.hidden,true);
  const second=button.handlers.click(event),stream=makeStream();resolve(stream);await second;
  assert.equal(connected,1);assert.equal(view.hidden,false);assert.ok(out.textContent.includes("A4"));
  $("karaokePitchGuide").valueAsNumber=220;tick();
  assert.ok(out.textContent.includes("+120"));
  stream.track.muted=true;tick();assert.equal(out.textContent,"Input unavailable");
  document.hidden=true;document.handlers.visibilitychange();
  assert.equal(stream.track.stopped,1);assert.equal(closed,1);assert.equal(view.hidden,true);
  document.hidden=false;window.isSecureContext=false;
  await button.handlers.click(event);assert.equal(asks,2);
  assert.ok($("karaokePitchStatus").textContent.includes("secure browser"));
})().catch(error=>{console.error(error);process.exitCode=1});
"""
    result = subprocess.run(["node", "-e", helper + harness + script + checks],
                            capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr
