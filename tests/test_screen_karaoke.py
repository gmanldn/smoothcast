"""Screen-local karaoke: exact shipped parser and lifecycle, no network (Refs #9594)."""
import shutil
import subprocess

import pytest

import portal_screen_page


def test_screen_karaoke_controls_use_local_file_and_authoritative_clock():
    html = portal_screen_page.screen_page().decode()
    for name in ("karaokeLoad", "karaokeFile", "karaokeEarlier", "karaokeLater",
                 "karaokeAlign", "karaokeSave", "karaokeReset", "karaokeClear", "karaokeLine", "karaokeNext"):
        assert html.count(f'id="{name}"') == 1
    assert 'id="karaokeFile" accept=".lrc,text/plain" hidden' in html
    assert "karaokeAt(lines,position(),delay)" in html
    assert "globalThis.scKaraokeSync?.()" in html
    assert "span.textContent=w.text" in html


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js unavailable")
def test_karaoke_parser_and_clock_support_repeated_lines_words_and_offsets():
    html = portal_screen_page.screen_page().decode()
    start = html.index("function parseKaraokeLrc(")
    helper = html[start:html.index("(()=>{", start)]
    checks = r"""
const assert=require("node:assert/strict");
const lines=parseKaraokeLrc("[00:01.00][00:10.00]<00:01.00>Ho <00:01.50>ho\n[00:03.00]Next\n[offset:+100]");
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

"""
    result = subprocess.run(["node", "-e", helper + checks], capture_output=True,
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
  return {hidden:false,value:"",textContent:"",files:[],handlers:{},children:[],
    addEventListener(name,fn){this.handlers[name]=fn},
    append(child){this.children.push(child)},click(){this.clicked=true}};
}
function $(name){if(!elements.has(name))elements.set(name,element());return elements.get(name)}
const document={createElement:element};
let current={item:"one"},csrf="session",pos=2.1;
const video=element();video.ended=false;
const position=()=>pos;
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
  csrf="replacement";globalThis.scKaraokeSync();assert.equal(view.hidden,true);
  assert.equal($("karaokeControls").hidden,true);
})().catch(error=>{console.error(error);process.exitCode=1});
"""
    result = subprocess.run(["node", "-e", harness + script + checks],
                            capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr
