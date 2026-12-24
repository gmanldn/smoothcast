"""Source resume marker uses the full duration, never a new transport axis."""
import os
from pathlib import Path
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[1] / "src"


def _slice(source, start, end):
    return source[source.index(start):source.index(end, source.index(start))]


def _script():
    js = (ROOT / "portal_page_js.py").read_text(encoding="utf-8")
    helper = (_slice(js, "function sourceResumeStart(", "function liveSnapshotOf(")
              if "function sourceResumeStart(" in js else "")
    snapshot = _slice(js, "function liveSnapshotOf(", "\n// localStorage is client-controlled")
    paint = _slice(js, "  const duration=s.duration,position=duration>0?", "  const volume=$(\"volume\");volume.disabled=true")
    live = _slice(js, "    const duration=Number(s.duration)||0,position=projectPosition", "    const seekable=!!s.can_seek&&duration>0;")
    return helper + snapshot + "\nfunction paint(s){\n" + paint + "}\n" + (
        "function live(s,mirrorView=false,sourceClock=false,manualClock=false){\n" + live +
        'const seekable=!!s.can_seek&&duration>0;seek.hidden=!seekable;pr.hidden=seekable;}\n')


_COMMON = r'''
const clock=s=>String(s),editingControls=new Set();
const monitorText=(id,value)=>{$(id).textContent=value};
const projectPosition=s=>s.position;
const film={active:true,state:"BUFFERING",source_start:1800,position:1800,duration:7200,can_seek:false,length_label:""};
'''
_NODE = r'''
const assert=require("node:assert/strict"),nodes={};
const $=id=>nodes[id]??={style:{},hidden:true,value:0,max:1,textContent:"",title:""};
'''


def _assert_node(case):
    result = subprocess.run(["node", "-"], input=_NODE + _COMMON + _script() + case,
                            capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
def test_resumed_live_and_stale_first_paint_keep_full_source_axis():
    _assert_node(r'''
live(film);
assert.equal($("timelineStartLabel").textContent,"Resume from");
assert.equal($("timelineStart").textContent,"1800");
assert.equal($("timelineResumeMarker").hidden,false);
assert.equal($("timelineResumeMarker").style.left,"25%");
assert.equal($("progress").max,7200);assert.equal($("progress").value,1800);
live({...film,state:"PLAYING",position:2550,can_seek:true});
assert.equal($("seek").max,7200);assert.equal($("seek").value,2550);
assert.equal($("timelineResumeMarker").style.left,"25%");
const stored=JSON.parse(JSON.stringify(liveSnapshotOf(film,2550)));
assert.equal(stored.source_start,1800);
paint(stored);
assert.equal($("timelineStart").textContent,"1800");
assert.equal($("timelineResumeMarker").style.left,"25%");
assert.equal($("progress").max,7200);assert.equal($("progress").value,2550);
assert.equal($("seek").disabled,true);
''')


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
def test_origin_marker_clears_for_new_media_external_and_invalid_data():
    _assert_node(r'''
live(film);assert.equal($("timelineResumeMarker").hidden,false);
for(const patch of [{source_start:0},{source_start:null},{source_start:true},{source_start:"1800"},
  {source_start:NaN},{source_start:Infinity},{source_start:-1},{source_start:7201},{active:false},{external_view:true},{state:"EXTERNAL"}]){
  live({...film,...patch});assert.equal($("timelineResumeMarker").hidden,true,JSON.stringify(patch));
  assert.equal($("timelineStartLabel").textContent,"Start");
  assert.equal(liveSnapshotOf({...film,...patch},1800).source_start,null);
}
live({...film,duration:0});assert.equal($("timelineResumeMarker").hidden,true);
assert.equal($("timelineStart").textContent,"1800");
live({...film,cast_elapsed:42},true);assert.equal($("timelineStartLabel").textContent,"Cast elapsed");
assert.equal($("timelineStart").textContent,"42");assert.equal($("timelineResumeMarker").hidden,true);
paint(liveSnapshotOf({...film,source_start:0},0));
assert.equal($("timelineStartLabel").textContent,"Start");assert.equal($("timelineStart").textContent,"0:00");
''')


@pytest.mark.skipif(os.environ.get("SMOOTHCAST_BROWSER_SMOKE") != "1", reason="opt-in browser geometry")
def test_resume_marker_geometry_and_pointer_transparency():
    from playwright.sync_api import sync_playwright

    html = (ROOT / "portal.py").read_text(encoding="utf-8")
    markup = _slice(html, '<div class="row np-time-labels">', '<p id="seekHelp"')
    css = (ROOT / "portal_page_css.py").read_text(encoding="utf-8")
    styles = _slice(css, "#playback #progress{margin:", "#playback #seekHelp,#playback #sourceTabHint")
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=shutil.which("chromium"), headless=True,
                                     args=["--disable-background-networking", "--no-sandbox"])
        try:
            page = browser.new_page()
            for width in (320, 760):
                page.set_viewport_size({"width": width, "height": 400})
                page.set_content('<style>:root{--sc-space-md:12px;--text:#fff;--card:#111}'
                                 '*{box-sizing:border-box}progress,input{width:100%}input{padding:0;border:0}'
                                 '.row{display:flex;justify-content:space-between}' + styles +
                                 '</style><section id="playback">' + markup + '<p id="seekHelp"></p></section>')
                page.add_script_tag(content='const $=id=>document.getElementById(id);' + _COMMON + _script())
                for seekable in (False, True):
                    page.evaluate('seekable=>live({...film,can_seek:seekable,position:2550})', seekable)
                    marker = page.locator('#timelineResumeMarker')
                    track = page.locator('#timelineTrack').bounding_box()
                    box = marker.bounding_box()
                    assert box is not None and track is not None
                    assert abs(box['x'] + box['width']/2 - (track['x'] + track['width']/4)) <= 1
                    assert marker.evaluate('e=>getComputedStyle(e).pointerEvents') == 'none'
                    control = page.locator('#seek' if seekable else '#progress')
                    assert control.evaluate('e=>Number(e.max)') == 7200
                    assert control.evaluate('e=>Number(e.value)') == 2550
                    page.evaluate('live({...film,source_start:0})')
                    assert not marker.is_visible()
        finally:
            browser.close()
