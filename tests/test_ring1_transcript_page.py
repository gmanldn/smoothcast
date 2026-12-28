"""#9770 the live transcript panel: late guests, held refusals and where the line sits."""
from __future__ import annotations

import json
import shutil
import subprocess

import pytest

import portal
import portal_page_js
import portal_transcript

_HARNESS = r"""
const nodes={};
const node=id=>nodes[id]||(nodes[id]={hidden:id==="transcriptLine",textContent:"",open:false,
  addEventListener(_,fn){this.click=fn}});
global.document={getElementById:node,hidden:false};
global.csrf="token";
// The real page: a room document with no playback, and the status document beside it.
global.lastRoom={seq:1,name:"Home",me:"g",participants:[],activity:[],can_rename:false,can_manage_receivers:false};
global.shortcutState={state:"IDLE",active:false};
let reply={state:"ready",line:""},refuse="",asked=0,timer;
global.post=async(_,{op})=>{asked++;if(op!=="status"&&refuse)throw new Error(refuse);return reply};
global.setInterval=fn=>{timer=fn};
eval(SCRIPT);
const ticks=async n=>{for(let i=0;i<n;i++)await timer()};
(async()=>{
  const out={};
  await ticks(20);out.idle=asked;
  shortcutState={state:"PLAYING",active:true};reply={state:"running",line:"hello",cues:1,
    analysis:{processed_seconds:35,duration_seconds:100,fraction:.35,eta_seconds:[32,65]}};
  await ticks(5);out.line=node("transcriptLine").textContent;
  out.progress=node("transcriptProgress").textContent;
  reply.analysis.eta_seconds=null;await ticks(1);out.noEta=node("transcriptProgress").textContent;
  // Stop, then Start again, with the dialog closed and the same page.
  reply={state:"ready",line:""};await ticks(5);out.stopped=node("transcriptLine").hidden;out.progressHidden=node("transcriptProgress").hidden;
  reply={state:"running",line:"again",cues:1};await ticks(5);out.restarted=node("transcriptLine").textContent;
  reply={state:"ready",line:""};await ticks(1);
  // Another app casting reads as active, but is not this room's film.
  shortcutState={state:"PLAYING",active:true,external_view:true};const before=asked;await ticks(10);out.external=asked-before;
  refuse="Start a film first.";await node("transcriptStart").click();
  node("subtitlesDialog").open=true;await ticks(3);out.held=node("transcriptStatus").textContent;
  refuse="";await node("transcriptStop").click();out.cleared=node("transcriptStatus").textContent;
  console.log(JSON.stringify(out));
})();
"""


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
def test_late_guest_sees_the_line_and_a_refusal_stays():
    script = portal_transcript.panel_html().split('<script type="text/javascript">')[1]
    script = script.split("</script>")[0]
    source = f"const SCRIPT={json.dumps(script)};\n{_HARNESS}"
    done = subprocess.run(["node", "-e", source], capture_output=True, text=True, timeout=30, check=True)
    assert json.loads(done.stdout) == {
        "idle": 1, "line": "hello", "stopped": True, "restarted": "again", "external": 0,
        "held": "Start a film first.", "cleared": "Ready.",
        "progress": "Audio analysed: 0:35 · 35% · transcription ETA 0:32–1:05",
        "noEta": "Audio analysed: 0:35 · 35%", "progressHidden": True}


def test_the_page_still_keeps_the_status_document_the_panel_reads():
    with open(portal_page_js.__file__, encoding="utf-8") as handle:
        assert "shortcutState=s;" in handle.read()


def test_line_sits_under_the_title_and_preview():
    with open(portal.__file__, encoding="utf-8") as handle:
        source = handle.read()
    assert source.index('id="title"') < source.index("__SC_TRANSCRIPT_LINE__\n<div") < source.index('id="seek"')
