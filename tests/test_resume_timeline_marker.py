"""Source resume marker uses the full duration, never a new transport axis."""
import os
import shutil
import subprocess

import pytest

import portal
from test_portal import PortalRig

SCRIPT = portal._HTML.split("<script>", 1)[1].split("</script>", 1)[0]


def _slice(source, start, end):
    return source[source.index(start):source.index(end, source.index(start))]


def _script():
    js = SCRIPT
    helper = _slice(js, "function sourceResumeStart(", "function liveSnapshotOf(")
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
const assert=require("node:assert/strict"),nodes={},window={};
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
    """The served room page, fed by its own status poll."""
    from playwright.sync_api import sync_playwright

    film = {"title": "Film", "state": "BUFFERING", "active": True, "source_start": 1800,
            "position": 2550, "duration": 7200, "can_seek": False, "queue": []}
    room = PortalRig()
    room.server.pin_required = False
    served = room.server.dispatch
    room.server.dispatch = lambda action, payload: dict(film) if action == "status" else served(action, payload)
    origin = f"http://{room.host}"
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True, args=["--disable-background-networking"])
            try:
                page = browser.new_context(viewport={"width": 760, "height": 900},
                                           service_workers="block").new_page()
                page.route("**/*", lambda r: r.continue_() if r.request.url.startswith(origin + "/") else r.abort())
                page.goto(origin + "/", wait_until="domcontentloaded")
                page.locator("#name").fill("Owner")
                page.locator("#loginForm button").click()
                page.locator("#dashboard").wait_for()
                marker = page.locator("#timelineResumeMarker")
                for width in (320, 760):
                    page.set_viewport_size({"width": width, "height": 900})
                    for seekable in (False, True):
                        film.update(source_start=1800, can_seek=seekable)
                        control = page.locator("#seek" if seekable else "#progress")
                        control.wait_for()
                        marker.wait_for()
                        track = page.locator("#timelineTrack").bounding_box()
                        box = marker.bounding_box()
                        assert box is not None and track is not None
                        assert abs(box["x"] + box["width"] / 2 - (track["x"] + track["width"] / 4)) <= 1
                        assert marker.evaluate("e=>getComputedStyle(e).pointerEvents") == "none"
                        assert control.evaluate("e=>Number(e.max)") == 7200
                        assert control.evaluate("e=>Number(e.value)") >= 2550
                        assert page.locator("#timelineStartLabel").inner_text() == "Resume from"
                        film.update(source_start=0)
                        marker.wait_for(state="hidden")
            finally:
                browser.close()
    finally:
        room.close()


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
def test_resume_marker_requires_a_finite_numeric_duration():
    _assert_node(r'''
for(const duration of ["7200",[7200],{valueOf:()=>7200},0,NaN,Infinity]){
  renderTimelineStart({...film,duration});
  assert.equal($("timelineResumeMarker").hidden,true);
  assert.equal($("timelineStart").textContent,"1800");
}
renderTimelineStart(film);
assert.equal($("timelineResumeMarker").hidden,false);
assert.equal($("timelineResumeMarker").style.left,"25%");
renderTimelineStart({...film,external_view:true});
assert.equal($("timelineResumeMarker").hidden,true);
renderTimelineStart({...film,cast_elapsed:42},true);
assert.equal($("timelineResumeMarker").hidden,true);
assert.equal($("timelineStart").textContent,"42");
''')
