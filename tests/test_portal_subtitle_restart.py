"""A restarting film says so and visibly locks its caption controls."""
import shutil
import subprocess

import pytest

import portal
from portal_page_js import JS


@pytest.mark.skipif(shutil.which("node") is None, reason="requires Node.js")
def test_subtitle_dialog_says_restarting_and_locks():
    code = JS[JS.index("function smartSubtitleState("):JS.index('$("subtitlesOpen").addEventListener("click"')]
    harness = """
const assert=require("node:assert/strict");
let subtitleSession="a".repeat(32);
const elements={subtitlesOpen:{},subtitlesDialog:{open:true,close(){this.open=false}},subtitleAvailability:{}};
const $=id=>elements[id];
"""
    checks = """
const state={active:true,starting:true,session_id:"a".repeat(32),revision:1,can_toggle_subtitles:true,busy:false};
assert.equal(smartSubtitleState(state).available,false);
renderSmartSubtitles(state);
assert.match(elements.subtitleAvailability.textContent,/restarting/);
assert.equal(elements.subtitlesDialog.open,true);
renderSmartSubtitles({...state,starting:false});
assert.match(elements.subtitleAvailability.textContent,/^Caption controls for/);
"""
    subprocess.run(["node", "-"], input=harness + code + checks, text=True, check=True, timeout=30)
    assert "#subtitlesDialog :is(button,select):disabled{opacity:.5}" in portal._HTML
