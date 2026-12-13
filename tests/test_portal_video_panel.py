from __future__ import annotations

import html.parser
import shutil
import subprocess

import pytest

import portal
import portal_video_panel as video
import settings_catalog
import ui_tokens


VIDEO_HTML = video.panel_html()


class _Ids(html.parser.HTMLParser):
    def __init__(self):
        super().__init__()
        self.ids: list[str] = []
        self.controls: dict[str, str] = {}

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if "id" in values:
            self.ids.append(values["id"])
        if values.get("data-video-mirror"):
            self.controls[values["data-video-key"]] = values["data-video-mirror"]


def test_video_is_next_to_audio_in_room_navigation_and_page():
    sections = {item["key"]: item for item in ui_tokens.ROOM_SECTIONS}
    assert sections["video"]["web"] == "videoPanel"
    nav = ui_tokens.web_room_nav_html()
    assert '<a href="#audioPanel">' in nav and '<a href="#videoPanel">' in nav
    assert nav.index('href="#audioPanel"') < nav.index('href="#videoPanel"')
    page = portal._page().decode()
    assert page.index('id="audioPanel"') < page.index('id="videoPanel"') < page.index('id="shortcutsHelp"')


def test_video_pane_covers_its_real_settings_once_by_key():
    parser = _Ids()
    parser.feed(VIDEO_HTML)
    assert set(video.VIDEO_KEYS) == {key for key, item in settings_catalog.HOST_CONTROLS.items()
                                    if item['group'] in ('Picture and delivery', 'Colour adjustments')}
    assert set(video.VIDEO_KEYS) == set(parser.controls)
    assert len(parser.ids) == len(set(parser.ids))


def test_adjustments_are_bounded_accessible_and_share_the_host_save_path():
    parser = _Ids()
    parser.feed(VIDEO_HTML)
    for key in video.ADJUSTMENT_KEYS:
        item = settings_catalog.HOST_CONTROLS[key]
        assert all(item.get(field) is not None for field in ("min", "max", "step"))
        assert parser.controls[key] == "hostSetting-" + key
        assert f'id="videoSetting-{key}-help"' in VIDEO_HTML
        assert f'data-default="{item["default"]:g}"' in VIDEO_HTML
    assert 'id="videoReset"' in VIDEO_HTML
    assert 'dispatchEvent(new Event(type,{bubbles:true}))' in VIDEO_HTML


def test_auto_processing_tooltips_explain_usage_and_effect_timing():
    for key in video.AUTO_KEYS:
        item = settings_catalog.HOST_CONTROLS[key]
        assert video.VIDEO_DESCRIPTIONS[key] in VIDEO_HTML
        assert item["apply_timing"] in VIDEO_HTML
        assert f'aria-describedby="videoSetting-{key}-help"' in VIDEO_HTML
    assert "Filters and automatic processing" in VIDEO_HTML

HARNESS = r"""
const assert=require("node:assert/strict");
const nodes={},frames=[],mirrors=[],local=[],looks=[];
function el(id,extra={}){
 const e={id,disabled:false,hidden:false,type:"number",value:"",dataset:{},events:[],listeners:{},
  textContent:"",addEventListener(name,fn){this.listeners[name]=fn},
  dispatchEvent(event){this.events.push(event.type)},
  checkValidity(){return this.valid!==false},
  getAttribute(name){return this.attrs?.[name]||null}, ...extra};
 nodes[id]=e;return e;
}
const dash=el("dashboard",{attrs:{"data-room-blade":"videoPanel"}}),
 panel=el("videoPanel",{querySelectorAll:s=>s==="[data-video-mirror]"?mirrors:s==="[data-video-local]"?local:looks});
const host=el("hostSettingsControls",{hidden:true});
el("hostSettingsStatus",{textContent:"Saved"});
const reset=el("videoReset");el("videoSettingsStatus");el("videoLocalStats");
for(const id of ["videoLocalState","videoLocalPosition","videoLocalDuration","videoLocalBuffer","videoLocalSeekWindow","videoLocalFrameLoss"])el(id);
const video=el("localPreviewVideo",{hidden:true,videoWidth:1920,videoHeight:1080,playbackRate:1,
 getVideoPlaybackQuality:()=>({totalVideoFrames:100,droppedVideoFrames:3})});
const picture=el("localPicture",{hidden:true});
const real=el("hostSetting-picture_brightness",{value:"0",dataset:{bound:"1"}});
const range=el("videoRange-picture_brightness",{type:"range",value:"0",dataset:{videoMirror:real.id,videoKey:"picture_brightness",default:"0"}});
const number=el("videoNumber-picture_brightness",{value:"0",dataset:{...range.dataset}});
mirrors.push(range,number);el("videoValue-picture_brightness");
for(const name of ["Brightness","Contrast","Saturation","Hue"]){
 const src=el("localPicture"+name,{type:"range",value:name==="Contrast"||name==="Saturation"?"1":"0"});
 local.push(el("videoLocal"+name,{type:"range",value:src.value,dataset:{videoLocal:src.id}}));
 el("videoLocal"+name+"Value");
}
const mono=el("mono",{dataset:{videoLook:"mono"}});looks.push(mono);
for(const [mine,src] of [["videoLocalReset","localPictureReset"],["videoLocalBack","localPreviewBack"],
 ["videoLocalFramePrev","localPreviewFramePrev"],["videoLocalFrameNext","localPreviewFrameNext"],["videoLocalForward","localPreviewForward"]]){
 el(mine,{disabled:true});el(src,{click(){this.events.push("click")}});
}
const option=value=>({value,disabled:false,cloneNode(){return {...this}}});
const realRate=el("localPreviewRate",{value:"1",options:["0.5","1","1.5"].map(option)});
const localRate=el("videoLocalRate",{disabled:true,replaceChildren(...options){this.options=options}});
const document={getElementById:id=>nodes[id]||null,activeElement:null};
class MutationObserver{constructor(fn){this.fn=fn}observe(){}}
class Event{constructor(type){this.type=type}}
const requestAnimationFrame=fn=>frames.push(fn);
const flush=()=>{while(frames.length)frames.shift()()};
const window={scSavePictureDefaults:async entries=>{window.resetEntries=entries;return true}};
SCRIPT
flush();
"""


def _node(scenario):
    if not shutil.which("node"):
        pytest.skip("Node.js is required for the isolated mirror test")
    js = video.SCRIPT.removeprefix("<script>").removesuffix("</script>")
    result = subprocess.run(["node", "-"], input=HARNESS.replace("SCRIPT", js) + scenario,
                            capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stderr


def test_guest_cannot_write_host_settings_even_with_synthetic_events():
    _node(r"""
assert.equal(range.disabled,true);
range.value="0.25";range.listeners.change();
assert.deepEqual(real.events,[]);
host.hidden=false;delete real.dataset.bound;window.scVideoTabSync();flush();
assert.equal(range.disabled,true);range.listeners.change();assert.deepEqual(real.events,[]);
""")


def test_drag_only_previews_and_invalid_values_never_save():
    _node(r"""
host.hidden=false;window.scVideoTabSync();flush();assert.equal(range.disabled,false);
range.value="0.25";range.listeners.input();assert.equal(number.value,"0.25");assert.equal(real.value,"0");
range.listeners.change();flush();assert.equal(real.value,"0.25");assert.deepEqual(real.events,["change"]);
number.valid=false;number.value="99";number.listeners.change();assert.equal(real.value,"0.25");
""")


def test_local_filter_presets_never_modify_cast_and_diagnostics_are_measured():
    _node(r"""
assert.equal(mono.disabled,true);mono.listeners.click();assert.deepEqual(real.events,[]);
video.hidden=false;picture.hidden=false;window.scVideoTabSync();flush();
assert.equal(mono.disabled,false);assert.match(nodes.videoLocalStats.textContent,/1920 × 1080.*3 dropped \/ 100/);
mono.listeners.click();flush();assert.equal(nodes.localPictureSaturation.value,"0");
assert.deepEqual(nodes.localPictureSaturation.events,["input"]);assert.deepEqual(real.events,[]);
picture.hidden=true;window.scVideoTabSync();flush();assert.equal(mono.disabled,true);
""")


def test_host_reset_delegates_one_neutral_value_per_setting():
    _node(r"""
host.hidden=false;window.scVideoTabSync();flush();
reset.listeners.click().then(()=>{flush();assert.deepEqual(window.resetEntries,[["picture_brightness","0"]])});
""")


def test_audio_tooltips_explain_default_usage_and_timing():
    import portal_audio_panel as audio
    import re

    for key in audio.shaping_keys():
        row = audio._mirror(key)
        tag = re.search(rf'<(?:input|select) id="audioSetting-{key}"[^>]*>', row).group(0)
        assert 'title="' in tag and 'Default:' in tag
        assert settings_catalog.HOST_CONTROLS[key]["apply_timing"] in html.unescape(row)

def test_picture_reset_stops_at_first_rejected_or_unavailable_setting():
    import portal_page_js

    script = portal_page_js.JS
    start = script.index("window.scSavePictureDefaults=async")
    end = script.index("\n};", start) + len("\n};")
    harness = r"""
const assert=require("node:assert/strict");
let hostSettingsLoaded=true,stalePage=false,csrf="test";
const host={hidden:false},calls=[];
const inputs={hostSettingsControls:host};
for(const key of ["picture_brightness","picture_contrast","picture_saturation"]){
  inputs["hostSetting-"+key]={disabled:false,dataset:{bound:"1"},value:"0.5"};
}
const $=id=>inputs[id],window={};
const saveHostSetting=async(key,input)=>{calls.push([key,input.value]);return key!=="picture_contrast"};
"""
    checks = r"""
(async()=>{
 const entries=[["picture_brightness","0"],["picture_contrast","1"],["picture_saturation","1"]];
 assert.equal(await window.scSavePictureDefaults(entries),false);
 assert.deepEqual(calls,[["picture_brightness","0"],["picture_contrast","1"]]);
 host.hidden=true;assert.equal(await window.scSavePictureDefaults(entries),false);
 assert.equal(calls.length,2);
})().catch(error=>{console.error(error);process.exitCode=1});
"""
    if not shutil.which("node"):
        pytest.skip("Node.js required for the asynchronous reset check")
    result = subprocess.run(["node", "-"], input=harness + script[start:end] + checks,
                            capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stderr

def test_video_guest_copy_uses_plain_words():
    """Protect the guest vocabulary before the full served-page suite runs."""
    import re

    class Visible(html.parser.HTMLParser):
        def __init__(self):
            super().__init__()
            self.in_code = False
            self.text = []

        def handle_starttag(self, tag, attrs):
            if tag in ("style", "script"):
                self.in_code = True
            if not self.in_code:
                self.text.extend(value for key, value in attrs
                                 if key in ("title", "aria-label", "placeholder", "alt") and value)

        def handle_endtag(self, tag):
            if tag in ("style", "script"):
                self.in_code = False

        def handle_data(self, data):
            if not self.in_code:
                self.text.append(data)

    parser = Visible()
    parser.feed(VIDEO_HTML)
    jargon = re.compile(r"\b(receivers?|hosts?|acquisitions?|acquire|worker|chunk|offset|advertised)\b", re.I)
    assert [text for text in parser.text if jargon.search(text)] == []

def test_local_signal_reports_contiguous_buffer_and_resets_on_unload():
    _node(r"""
video.hidden=false;picture.hidden=false;video.currentTime=12;video.duration=90;
video.readyState=4;video.paused=false;
video.buffered={length:2,start:i=>[0,30][i],end:i=>[20,80][i]};
window.scVideoTabSync();flush();
assert.equal(nodes.videoLocalState.textContent,"Playing");
assert.equal(nodes.videoLocalPosition.textContent,"12.0 s");
assert.equal(nodes.videoLocalDuration.textContent,"90.0 s");
assert.equal(nodes.videoLocalBuffer.textContent,"8.0 s");
video.currentTime=25;video.readyState=2;video.listeners.waiting();flush();
assert.equal(nodes.videoLocalBuffer.textContent,"0.0 s");
assert.equal(nodes.videoLocalState.textContent,"Waiting for data");
video.duration=Infinity;video.paused=true;video.listeners.pause();flush();
assert.equal(nodes.videoLocalDuration.textContent,"Indefinite");
assert.equal(nodes.videoLocalState.textContent,"Paused");
video.hidden=true;picture.hidden=true;video.listeners.emptied();flush();
for(const key of ["State","Position","Duration","Buffer"])assert.equal(nodes["videoLocal"+key].textContent,"Unavailable");
assert.deepEqual(real.events,[]);
""")


def test_local_signal_never_reads_buffer_when_video_pane_is_hidden():
    _node(r"""
video.hidden=false;picture.hidden=false;dash.attrs["data-room-blade"]="audioPanel";
Object.defineProperty(video,"buffered",{get(){throw Error("hidden pane read")}});
video.listeners.progress();video.listeners.timeupdate();flush();
assert.equal(frames.length,0);
""")


def test_local_diagnostics_distinguish_loading_error_and_unload():
    _node(r"""
video.hidden=false;picture.hidden=true;video.readyState=0;
video.listeners.loadstart();flush();
assert.equal(nodes.videoLocalState.textContent,"Loading metadata");
assert.equal(nodes.videoLocalDuration.textContent,"Unavailable");
video.error={code:4};video.listeners.error();flush();
assert.equal(nodes.videoLocalState.textContent,"Playback error");
assert.equal(nodes.videoLocalStats.textContent,"Local playback error.");
assert.equal(nodes.videoLocalFrameLoss.textContent,"Unavailable");
video.hidden=true;video.listeners.emptied();flush();
assert.equal(nodes.videoLocalState.textContent,"Unavailable");
assert.deepEqual(real.events,[]);
""")


def test_local_diagnostics_measure_seek_window_and_frame_loss_without_guessing():
    _node(r"""
video.hidden=false;picture.hidden=false;video.readyState=4;video.currentTime=35;
video.seekable={length:2,start:i=>[0,30][i],end:i=>[20,80][i]};
window.scVideoTabSync();flush();
assert.equal(nodes.videoLocalSeekWindow.textContent,"30.0 s – 80.0 s");
assert.equal(nodes.videoLocalFrameLoss.textContent,"3.0%");
video.currentTime=25;video.listeners.timeupdate();flush();
assert.equal(nodes.videoLocalSeekWindow.textContent,"Unavailable");
for(const counts of [[0,0],[3,2],[-1,20],[1.5,20],[1,Infinity]]){
 video.getVideoPlaybackQuality=()=>({droppedVideoFrames:counts[0],totalVideoFrames:counts[1]});
 video.listeners.timeupdate();flush();
 assert.equal(nodes.videoLocalFrameLoss.textContent,"Unavailable");
}
video.getVideoPlaybackQuality=undefined;video.listeners.timeupdate();flush();
assert.equal(nodes.videoLocalFrameLoss.textContent,"Unavailable");
assert.deepEqual(real.events,[]);
""")


def test_local_diagnostics_optional_api_errors_do_not_block_controls_or_other_measurements():
    _node(r"""
video.hidden=false;picture.hidden=false;video.readyState=4;video.currentTime=10;video.duration=90;
video.getVideoPlaybackQuality=()=>{throw Error("unsupported")};
video.buffered={length:1,start(){throw Error("range changed")},end(){return 20}};
video.seekable={length:1,start:()=>0,end:()=>90};
window.scVideoTabSync();flush();
assert.equal(nodes.videoLocalFrameLoss.textContent,"Unavailable");
assert.equal(nodes.videoLocalBuffer.textContent,"Unavailable");
assert.equal(nodes.videoLocalPosition.textContent,"10.0 s");
assert.equal(nodes.videoLocalSeekWindow.textContent,"0.0 s – 90.0 s");
assert.equal(mono.disabled,false);
mono.listeners.click();flush();
assert.equal(nodes.localPictureSaturation.value,"0");
assert.deepEqual(real.events,[]);
""")


def test_hidden_video_pane_never_reads_optional_diagnostic_apis():
    _node(r"""
video.hidden=false;picture.hidden=false;video.readyState=4;
dash.attrs["data-room-blade"]="audioPanel";
for(const key of ["buffered","seekable","getVideoPlaybackQuality"]){
 Object.defineProperty(video,key,{get(){throw Error("hidden pane read")}});
}
video.listeners.progress();video.listeners.timeupdate();video.listeners.stalled();flush();
assert.equal(frames.length,0);
""")


def test_local_tools_delegate_to_existing_player_without_cast_writes():
    _node(r"""
const pairs=[["videoLocalReset","localPictureReset"],["videoLocalBack","localPreviewBack"],
 ["videoLocalFramePrev","localPreviewFramePrev"],["videoLocalFrameNext","localPreviewFrameNext"],["videoLocalForward","localPreviewForward"]];
for(const [mine,src] of pairs){
 assert.equal(nodes[mine].disabled,true);nodes[mine].listeners.click();assert.deepEqual(nodes[src].events,[]);
}
video.hidden=false;picture.hidden=false;window.scVideoTabSync();flush();
for(const [mine,src] of pairs){
 assert.equal(nodes[mine].disabled,false);nodes[mine].listeners.click();flush();
 assert.deepEqual(nodes[src].events,["click"]);
}
nodes.localPreviewFrameNext.disabled=true;nodes.videoLocalFrameNext.listeners.click();
assert.deepEqual(nodes.localPreviewFrameNext.events,["click"]);
window.scVideoTabSync();flush();assert.equal(nodes.videoLocalFrameNext.disabled,true);
video.error={code:4};nodes.videoLocalReset.listeners.click();
assert.deepEqual(nodes.localPictureReset.events,["click"]);
assert.deepEqual(real.events,[]);
""")


def test_local_speed_uses_live_options_and_rejects_invalid_or_hidden_actions():
    _node(r"""
assert.deepEqual(localRate.options.map(o=>o.value),["0.5","1","1.5"]);
localRate.value="0.5";localRate.listeners.change();assert.deepEqual(realRate.events,[]);
video.hidden=false;picture.hidden=false;window.scVideoTabSync();flush();
assert.equal(localRate.disabled,false);assert.equal(localRate.value,"1");
localRate.value="1.5";localRate.listeners.change();flush();
assert.equal(realRate.value,"1.5");assert.deepEqual(realRate.events,["change"]);
localRate.value="7";localRate.listeners.change();assert.equal(realRate.value,"1.5");
realRate.value="0.5";video.listeners.ratechange();flush();assert.equal(localRate.value,"0.5");
dash.attrs["data-room-blade"]="audioPanel";
localRate.value="1";localRate.listeners.change();nodes.videoLocalBack.listeners.click();
assert.equal(realRate.value,"0.5");assert.deepEqual(nodes.localPreviewBack.events,[]);
assert.deepEqual(real.events,[]);
""")


def test_local_colour_preset_targets_named_controls_not_dom_order():
    _node(r"""
video.hidden=false;picture.hidden=false;local.reverse();
const extra=el("videoLocalFuture",{type:"range",value:"2",dataset:{videoLocal:"localPictureFuture"}});
const future=el("localPictureFuture",{value:"2"});local.push(extra);
window.scVideoTabSync();flush();mono.listeners.click();flush();
assert.equal(nodes.localPictureSaturation.value,"0");
assert.equal(nodes.localPictureContrast.value,"1");
assert.equal(nodes.localPictureBrightness.value,"0");
assert.equal(nodes.localPictureHue.value,"0");
assert.equal(future.value,"2");assert.deepEqual(future.events,[]);
assert.deepEqual(real.events,[]);
""")


def test_a_typed_picture_value_is_echoed_by_the_write_path_itself():
    """The displayed value follows the typed number at once, not at the next sync (#7204)."""
    script = video.SCRIPT
    write = script[script.index("function write(mine)"):script.index("mirrors.forEach")]
    assert 'get("videoValue-"+mine.dataset.videoKey)' in write
