"""Video tab groups, tooltips and the tools added in #9493 (view, loop, capture, Cast looks)."""
from __future__ import annotations

import html.parser
import shutil
import subprocess

import pytest

import portal_video_guide as guide
import portal_video_panel as video
import portal_video_tools as tools
import settings_catalog

HTML = video.panel_html()


class _Controls(html.parser.HTMLParser):
    def __init__(self):
        super().__init__()
        self.group = ""
        self.controls: list[tuple[str, dict]] = []
        self.groups: list[str] = []
        self.where: dict[str, str] = {}

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if tag == "section" and "video-group" in (values.get("class") or ""):
            self.group = values["id"]
            self.groups.append(self.group)
        if tag in ("input", "select", "button"):
            self.controls.append((tag, values))
            if values.get("data-video-key"):
                self.where[values["data-video-key"]] = self.group


def _parsed():
    parser = _Controls()
    parser.feed(HTML.split("<script>")[0])
    return parser


def test_six_groups_in_a_deliberate_order_each_with_a_fold_and_a_jump():
    parsed = _parsed()
    assert parsed.groups == [gid for gid, _, _ in guide.GROUPS] == [
        "videoGroupScreen", "videoGroupInspect", "videoGroupCast", "videoGroupShape", "videoGroupQuality", "videoGroupEngine"]
    for gid, title, blurb in guide.GROUPS:
        assert f'data-video-jump="{gid}"' in HTML and f'data-video-fold="{gid}" aria-expanded="true"' in HTML
        assert title in HTML and html.escape(blurb) in HTML
    assert 'href="#videoGroup' not in HTML        # a hash link would leave the Video tab


def test_every_cast_setting_sits_in_the_group_that_matches_its_job():
    where = _parsed().where
    assert set(where) == set(video.VIDEO_KEYS)
    for key in (*video.ADJUSTMENT_KEYS, *video.AUTO_KEYS, "picture_enhancement"):
        assert where[key] == "videoGroupCast"
    assert where["rotation"] == where["aspect_override"] == "videoGroupShape"
    assert {where[k] for k in ("quality_auto", "quality", "direct", "keep_streaming")} == {"videoGroupQuality"}
    assert {where[k] for k in ("lower_ffmpeg_priority", "cache_cap_mb", "hls_port")} == {"videoGroupEngine"}


def test_every_control_has_a_tooltip_that_says_when_to_use_it():
    missing = [values.get("id") or values.get("data-video-look") for tag, values in _parsed().controls
               if "data-video-jump" not in values and "data-video-fold" not in values
               and "Use it when" not in (values.get("title") or "")]
    assert missing == []
    for _tag, values in _parsed().controls:
        assert len(values.get("title") or "") >= 20     # jump and fold explain themselves too


def test_every_cast_setting_has_a_written_use_case_and_keeps_default_and_timing():
    assert set(guide.CAST_USE) == set(video.VIDEO_KEYS)
    for key in video.VIDEO_KEYS:
        item = settings_catalog.HOST_CONTROLS[key]
        text = video._help(key, item)
        assert "Use it when" in text and "Leave it when" in text
        assert f'Default: {item["default"]}.' in text and item["apply_timing"] in text


def test_the_settings_mirror_script_is_untouched_and_the_tools_only_save_through_the_owner_path():
    import portal_video_scopes
    assert HTML.endswith(video.SCRIPT + tools.SCRIPT + portal_video_scopes.SCRIPT)
    script = tools.SCRIPT
    assert "fetch(" not in script and "post(" not in script and "saveHostSetting" not in script
    assert script.count("window.scSavePictureDefaults(") == 1
    assert "data-video-mirror" not in script        # the tools never touch the mirrored settings


HARNESS = r"""
const assert=require("node:assert/strict");
const nodes={},frames=[],saved=[];
function el(id,extra={}){
 const e={id,disabled:true,hidden:false,value:"",textContent:"",dataset:{},attrs:{},listeners:{},style:{},
  addEventListener(name,fn){(this.listeners[name]||=[]).push(fn)},
  fire(name,event={}){for(const fn of this.listeners[name]||[])fn({key:"",...event})},
  click(){this.fire("click")},
  dispatchEvent(event){this.fire(event.type)},
  setAttribute(k,v){this.attrs[k]=String(v)},getAttribute(k){return k in this.attrs?this.attrs[k]:null},
  removeAttribute(k){delete this.attrs[k]},hasAttribute(k){return k in this.attrs},
  querySelector(){return null},querySelectorAll(){return []}, ...extra};
 nodes[id]=e;return e;
}
const dash=el("dashboard");dash.attrs["data-room-blade"]="videoPanel";
const castLooks=["neutral","vivid"].map(k=>el("videoCastLook-"+k,{dataset:{videoCastLook:k},textContent:k==="vivid"?"Vivid":"Original"}));
const panel=el("videoPanel",{querySelectorAll:s=>s==="[data-video-cast-look]"?castLooks:[]});
const status=el("videoToolsStatus");
const video=el("localPreviewVideo",{disabled:false,videoWidth:1280,videoHeight:720,offsetWidth:800,offsetHeight:450,
 currentTime:0,paused:true,error:null,parentElement:null});
for(const id of ["videoZoom","videoPanX","videoPanY","videoTurn","videoGuides","videoMirror","videoFlip","videoCompare","videoViewReset",
 "videoLoopA","videoLoopB","videoLoopClear","videoSnapshot","videoCopyTime","videoPip","videoFull","videoCastFromScreen","videoScreenFromCast"])el(id);
nodes.videoZoom.value="1";nodes.videoPanX.value="0";nodes.videoPanY.value="0";nodes.videoTurn.value="0";nodes.videoGuides.value="off";
const host=el("hostSettingsControls",{hidden:true});
const keys=["picture_brightness","picture_contrast","picture_saturation","picture_hue"];
for(const [i,k] of keys.entries())el("hostSetting-"+k,{disabled:false,value:["0","1","1","0"][i],dataset:{bound:"1"}});
for(const [name,v] of [["Brightness","0.1"],["Contrast","1.2"],["Saturation","0.8"],["Hue","15"]])el("localPicture"+name,{disabled:false,value:v});
const document={getElementById:id=>nodes[id]||null,createElement:()=>el("made"+Math.random()),pictureInPictureEnabled:false,body:{append(){}}};
const localStorage={getItem:()=>null,setItem(){}};
class MutationObserver{constructor(fn){this.fn=fn}observe(){}}
class Event{constructor(type){this.type=type}}
const requestAnimationFrame=fn=>frames.push(fn);
const flush=()=>{while(frames.length)frames.shift()()};
const addEventListener=()=>{};
const navigator={clipboard:{writeText:async text=>{navigator.copied=text}}};
const window={scSavePictureDefaults:async entries=>{saved.push(entries);return window.saveOk!==false}};
const tick=()=>new Promise(resolve=>setTimeout(resolve,0));
SCRIPT
flush();
"""


def _node(scenario: str) -> str:
    """Run one scenario against the tools script; the script's error output, empty when every check held."""
    if not shutil.which("node"):
        pytest.skip("Node.js is required for the isolated tools test")
    js = tools.SCRIPT.removeprefix("<script>").removesuffix("</script>")
    result = subprocess.run(["node", "-"], input=HARNESS.replace("SCRIPT", js) + "(async()=>{" + scenario + "})().catch(e=>{console.error(e);process.exit(1)});",
                            capture_output=True, text=True, timeout=20)
    return result.stderr if result.returncode else ""


def test_tools_wake_only_with_a_local_picture_and_never_while_the_tab_is_hidden():
    assert _node(r"""
assert.equal(nodes.videoMirror.disabled,false);assert.equal(nodes.videoZoom.disabled,false);
assert.equal(nodes.videoPanX.disabled,true);            // nothing to move until zoomed
assert.equal(nodes.videoLoopB.disabled,true);
dash.attrs["data-room-blade"]="audioPanel";
nodes.videoMirror.click();nodes.videoZoom.value="3";nodes.videoZoom.fire("input");nodes.videoLoopA.click();
assert.equal(video.style.transform,undefined);assert.equal(status.textContent,"");
castLooks[1].click();await tick();assert.equal(saved.length,0);
dash.attrs["data-room-blade"]="videoPanel";video.videoWidth=0;
nodes.videoMirror.click();assert.equal(video.style.transform,undefined);   // no picture yet
""") == ""


def test_zoom_pan_mirror_turn_and_reset_change_only_the_local_picture():
    assert _node(r"""
nodes.videoZoom.value="2";nodes.videoZoom.fire("input");
assert.equal(video.style.transform,"scale(2,2) translate(0.000%,0.000%)");
assert.equal(video.style.clipPath,"inset(25.000% 25.000% 25.000% 25.000%)");   // stays inside its own frame
flush();assert.equal(nodes.videoPanX.disabled,false);
nodes.videoPanX.value="100";nodes.videoPanX.fire("input");
assert.equal(video.style.clipPath,"inset(25.000% 0.000% 25.000% 50.000%)");    // right-hand half
nodes.videoMirror.click();flush();
assert.match(video.style.transform,/^scale\(-2,2\)/);assert.equal(nodes.videoMirror.attrs["aria-pressed"],"true");
nodes.videoTurn.value="90";nodes.videoTurn.fire("change");flush();
assert.equal(video.style.transform,"rotate(90deg) scale(-0.5625,0.5625)");     // fitted, and zoom is off on its side
assert.equal(nodes.videoZoom.disabled,true);
nodes.videoViewReset.click();flush();
assert.equal(video.style.transform,"");assert.equal(video.style.clipPath,"");
assert.equal(nodes.videoZoom.value,"1");assert.equal(nodes.videoMirror.attrs["aria-pressed"],"false");
nodes.videoZoom.value="99";nodes.videoZoom.fire("input");assert.equal(video.style.transform,"");   // out of range is ignored
assert.equal(saved.length,0);
""") == ""


def test_hold_to_compare_restores_exactly_what_was_there():
    assert _node(r"""
video.style.filter="saturate(0)";nodes.videoZoom.value="2";nodes.videoZoom.fire("input");
const before={...video.style};
nodes.videoCompare.fire("pointerdown");
assert.equal(video.style.filter,"");assert.equal(video.style.transform,"");assert.equal(status.textContent,"Showing the original picture.");
nodes.videoCompare.fire("pointerup");
assert.deepEqual({...video.style},before);assert.equal(status.textContent,"");
""") == ""


def test_a_to_b_loop_repeats_until_cleared_and_forgets_itself_when_the_film_changes():
    assert _node(r"""
video.currentTime=10;nodes.videoLoopA.click();flush();
assert.equal(nodes.videoLoopB.disabled,false);
video.currentTime=10.1;nodes.videoLoopB.click();
assert.equal(status.textContent,"The end of a loop must come after its start.");
video.currentTime=14;nodes.videoLoopB.click();
assert.equal(video.currentTime,10);assert.equal(status.textContent,"Repeating 0:10.0 to 0:14.0 on this device.");
video.currentTime=13.9;video.fire("timeupdate");assert.equal(video.currentTime,13.9);
video.currentTime=14.02;video.fire("timeupdate");assert.equal(video.currentTime,10);
nodes.videoLoopClear.click();video.currentTime=20;video.fire("timeupdate");assert.equal(video.currentTime,20);
video.currentTime=1;nodes.videoLoopA.click();video.currentTime=3;nodes.videoLoopB.click();
video.fire("emptied");video.currentTime=5;video.fire("timeupdate");assert.equal(video.currentTime,5);
nodes.videoCopyTime.click();await tick();assert.equal(navigator.copied,"0:05.0");
video.currentTime=3725.4;nodes.videoCopyTime.click();await tick();assert.equal(navigator.copied,"1:02:05.4");
""") == ""


def test_cast_looks_are_for_the_owner_only_and_go_through_the_validated_save_path():
    assert _node(r"""
assert.equal(castLooks[1].disabled,true);                 // a guest: the settings box is hidden
castLooks[1].click();nodes.videoCastFromScreen.click();await tick();assert.equal(saved.length,0);
host.hidden=false;host.fire("change");flush();
assert.equal(castLooks[1].disabled,false);
castLooks[1].click();await tick();await tick();
assert.deepEqual(saved[0],[["picture_brightness","0.05"],["picture_contrast","1.1"],["picture_saturation","1.2"],["picture_hue","0"]]);
assert.equal(status.textContent,"Vivid look set for the Cast.");
nodes.videoCastFromScreen.click();await tick();await tick();
assert.deepEqual(saved[1],[["picture_brightness","0.1"],["picture_contrast","1.2"],["picture_saturation","0.8"],["picture_hue","15"]]);
window.saveOk=false;castLooks[0].click();await tick();await tick();
assert.equal(status.textContent,"The Cast picture could not be changed. Check Settings and try again.");
nodes["hostSetting-picture_hue"].disabled=true;flush();
const count=saved.length;castLooks[1].click();await tick();assert.equal(saved.length,count);   // one unusable value blocks the set
nodes.videoScreenFromCast.click();
assert.equal(nodes.localPictureContrast.value,"1");       // previewing the Cast look writes only local controls
assert.equal(saved.length,count);
""") == ""
