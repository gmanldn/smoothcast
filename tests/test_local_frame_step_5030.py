"""Local frame-step (#5030): static contract; never touches a receiver."""
import re
import shutil
import subprocess

import pytest

import portal_local_preview as local


def test_frame_step_buttons_are_local_accessible_and_start_disabled():
    for ident, label in (("localPreviewFramePrev", "Local fine seek backward"), ("localPreviewFrameNext", "Local fine seek forward")):
        tag = re.search(r'<button id="%s"[^>]*>' % ident, local.HTML).group(0)
        assert 'type="button"' in tag and "disabled" in tag and 'aria-label="%s"' % label in tag


def test_frame_step_is_video_only_paused_and_bounded_without_receiver_calls():
    body = local.SCRIPT.split("function stepFrame", 1)[1].split("framePrev.addEventListener", 1)[0]
    assert 'source?.kind!=="video"' in body and "video.pause()" in body and "seekLocal(" in body
    assert "fetch(" not in body and "/api/" not in body
    assert 'key==="," || key==="."'.replace(" ", "") in local.SCRIPT.replace(" ", "")

@pytest.mark.skipif(not shutil.which("node"), reason="requires Node.js")
def test_fine_seek_is_honest_about_unknown_frame_timing_and_bounded():
    assert "Exact frame timing is unavailable." in local.HTML
    script = local.SCRIPT
    block = script[script.index("function seekLocal(seconds)"):script.index("framePrev.addEventListener")]
    harness = r"""
const assert=require("node:assert/strict");
let source={kind:"video"},metadataReady=true,wantsPlayback=true,ready=true;
let pauses=0,dialogues=0;
const video={videoWidth:1920,duration:10,currentTime:5,paused:false,error:null,
 pause(){this.paused=true;pauses++}};
const localReady=()=>ready;
const endDialogue=()=>{dialogues++};
"""
    checks = r"""
stepFrame(1);
assert.equal(video.currentTime,5.033);assert.equal(pauses,1);assert.equal(wantsPlayback,false);
stepFrame(-1);assert.ok(Math.abs(video.currentTime-5)<1e-9);
video.currentTime=0.01;stepFrame(-1);assert.equal(video.currentTime,0);
video.currentTime=9.99;stepFrame(1);assert.equal(video.currentTime,10);
const count=dialogues;stepFrame(2);assert.equal(dialogues,count);
source={kind:"audio"};stepFrame(-1);assert.equal(dialogues,count);
source={kind:"video"};video.duration=Infinity;stepFrame(-1);assert.equal(dialogues,count);
video.duration=10;video.error={};stepFrame(-1);assert.equal(dialogues,count);
video.error=null;video.currentTime=NaN;stepFrame(1);assert.equal(dialogues,count);
"""
    result = subprocess.run(["node", "-"], input=harness + block + checks, capture_output=True,
                            text=True, timeout=20)
    assert result.returncode == 0, result.stderr
