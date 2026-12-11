"""Audio tab (#5522): one place for every audio control, with no second source of truth.

No browser, receiver or host service: page assembly, catalogue parity and an
isolated Node harness for the mirror script.
"""
from __future__ import annotations

import re
import shutil
import subprocess

import pytest

import portal
import portal_audio_panel as audio
import portal_page_js
import settings_catalog
import ui_tokens

PANEL = audio.panel_html()


def test_audio_is_a_room_section_with_a_nav_link_and_blade_rules():
    section = next(item for item in ui_tokens.ROOM_SECTIONS if item["key"] == "audio")
    assert section["web"] == "audioPanel" and section["label"] == "Audio"
    assert '<a href="#audioPanel">' in ui_tokens.web_room_nav_html()
    assert '#dashboard[data-room-blade="audioPanel"]>:not(nav):not(#errorDash):not(#audioPanel),' in portal._HTML
    assert "#mediaPanel,#audioPanel,#peoplePanel" in portal_page_js.JS
    assert 'selected==="audioPanel"?"audioHeading":' in portal_page_js.JS


def test_served_room_contains_the_panel_once_inside_the_dashboard():
    page = portal._page().decode("utf-8")
    assert page.count('<section id="audioPanel"') == 1
    assert page.index('id="dashboard"') < page.index('<section id="audioPanel"') < page.index('<dialog id="shortcutsHelp"')
    assert '<h2 id="audioHeading" tabindex="-1">Audio</h2>' in page


def test_page_build_changes_with_the_panel(monkeypatch):
    before = portal.page_build.__wrapped__()
    monkeypatch.setattr(audio, "panel_html", lambda: PANEL + "<!--changed-->")
    assert portal.page_build.__wrapped__() != before


def test_every_audio_setting_in_the_catalogue_is_mirrored_exactly_once():
    keys = audio.shaping_keys()
    assert keys and set(keys) == {k for k, v in settings_catalog.HOST_CONTROLS.items() if v["group"] == "Audio"}
    for required in ("audio", "audio_gain", "audio_loudness", "music_autogain"):
        assert required in keys, required
    host = settings_catalog.host_controls_html()
    for key in keys:
        assert PANEL.count(f'id="audioSetting-{key}"') == 1
        assert PANEL.count(f'data-audio-mirror="hostSetting-{key}"') == 1
        assert f'id="hostSetting-{key}"' in host, "a mirror needs a real control behind it"
    assert len(re.findall(r"data-audio-mirror=", PANEL)) == len(keys)


def test_mirrors_offer_the_same_choices_and_bounds_as_settings():
    host = settings_catalog.host_controls_html()

    def control(html, ident):
        return re.search(rf'<(select|input) id="{re.escape(ident)}"[^>]*>(.*?)(?:</select>|(?=<))', html, re.S)

    for key in audio.shaping_keys():
        mine, theirs = control(PANEL, f"audioSetting-{key}"), control(host, f"hostSetting-{key}")
        assert mine and theirs and mine.group(1) == theirs.group(1), key
        if mine.group(1) == "select":
            assert re.findall(r"<option[^>]*>[^<]*", mine.group(0)) == re.findall(r"<option[^>]*>[^<]*", theirs.group(0)), key
        for attr in ("type", "min", "max", "step", "maxlength"):
            pattern = rf'\b{attr}="([^"]*)"'
            assert re.findall(pattern, mine.group(0).split(">")[0]) == re.findall(pattern, theirs.group(0).split(">")[0]), (key, attr)


def test_mirrors_start_disabled_and_say_when_a_change_applies():
    for key in audio.shaping_keys():
        tag = re.search(rf'<(?:select|input) id="audioSetting-{key}"[^>]*>', PANEL).group(0)
        assert " disabled" in tag and f'aria-describedby="audioSetting-{key}-help"' in tag
        hint = re.search(rf'<small id="audioSetting-{key}-help">([^<]*)</small>', PANEL).group(1)
        assert "Applies" in hint, key


def test_live_mirrors_point_at_real_live_controls():
    for real in ("volume", "volumeText", "toggleMute", "audioTrackJump", "masterLevels", "levelsText"):
        assert f'id="{real}"' in portal._HTML, real
        assert f'get("{real}")' in audio.SCRIPT, real
    import portal_host_maintenance
    for pressed in re.findall(r'data-audio-press="(\w+)"', PANEL):
        assert pressed in portal_host_maintenance.__dict__.get("JS", "") + open(portal_host_maintenance.__file__, encoding="utf-8").read()


def test_features_without_a_browser_control_are_named_not_faked():
    assert "Not in the browser yet" in PANEL
    for name, _why in audio.NOT_YET:
        assert name in PANEL
    later = PANEL.split('id="audioLaterHeading"', 1)[1].split("</section>", 1)[0]
    assert "<input" not in later and "<select" not in later and "<button" not in later


def test_script_owns_no_state_requests_or_timers_and_renders_text_only():
    for forbidden in ("fetch(", "post(", "XMLHttpRequest", "setInterval", "setTimeout", "innerHTML",
                      "insertAdjacentHTML", "localStorage", "sessionStorage", "document.write"):
        assert forbidden not in audio.SCRIPT, forbidden
    assert "window.scAudioTabSync?.()" in portal_page_js.JS


def test_styles_use_shared_tokens_and_real_touch_targets():
    css = audio.STYLE
    assert not re.search(r"(?:gap|margin|padding|border-radius):[^;}]*\d+px", css.replace("1px solid", "")), css
    assert not re.search(r"#[0-9a-fA-F]{3,8}\b", css.replace("#audioPanel", "").replace("#dashboard", ""))
    assert "min-height:44px" in css and ":focus-visible" in css and "@media(forced-colors:active)" in css


HARNESS = r"""
const assert=require("node:assert/strict");
class El{
  constructor(id,tag="div"){this.id=id;this.tag=tag;this.dataset={};this.hidden=false;this.disabled=false;this.value="";
    this.checked=false;this.textContent="";this.type="";this.options=[];this.parent=null;this.events=[];this.listeners={};this.clicks=0}
  addEventListener(type,fn){(this.listeners[type]||=[]).push(fn)}
  dispatchEvent(event){this.events.push(event.type);for(const fn of this.listeners[event.type]||[])fn(event);return true}
  emit(type){for(const fn of this.listeners[type]||[])fn({type})}
  click(){this.clicks++;this.emit("click")}
  closest(sel){for(let n=this;n;n=n.parent)if(sel==="[hidden]"&&n.hidden)return n;return null}
  replaceChildren(...nodes){this.options=nodes}
  getAttribute(name){return this.attrs?.[name]??null}
  querySelectorAll(sel){return sel==="[data-audio-mirror]"?mirrors:sel==="[data-audio-press]"?presses:[]}
}
class Event{constructor(type){this.type=type}}
const nodes={};const add=(id,extra={})=>Object.assign(nodes[id]=new El(id),extra);
const mirrors=[],presses=[];
const dash=add("dashboard",{attrs:{"data-room-blade":"audioPanel"}}),panel=add("audioPanel");
for(const id of ["audioVolume","audioVolumeText","audioMute","audioTrack","audioTrackMirrorRow","audioSyncRow","audioLevels",
  "audioLevelsRow","audioShaping","audioShapingGuest","audioShapingStatus"])add(id);
nodes.audioShaping.hidden=true;nodes.audioTrackMirrorRow.hidden=true;nodes.audioSyncRow.hidden=true;nodes.audioLevelsRow.hidden=true;
const mirror=(key,extra={})=>{const m=add("audioSetting-"+key,{disabled:true,...extra});m.dataset.audioMirror="hostSetting-"+key;mirrors.push(m);return m};
const press=id=>{const b=add("press-"+id,{disabled:true});b.dataset.audioPress=id;presses.push(b);return b};
const profile=mirror("audio"),autogain=mirror("music_autogain",{type:"checkbox"});
const earlier=press("audioDelayEarlier");
const playback=add("playback"),host=add("hostSettingsControls",{hidden:true});
const observed=[];
class MutationObserver{constructor(fn){this.fn=fn}observe(node){observed.push(node.id)}}
const frames=[];const requestAnimationFrame=fn=>{frames.push(fn)};
const flush=()=>{while(frames.length)frames.shift()()};
const document={getElementById:id=>nodes[id]||null,createElement:tag=>new El("",tag),activeElement:null};
const window={};
SCRIPT
flush();
"""


def _node(scenario: str) -> None:
    if not shutil.which("node"):
        pytest.skip("node is not installed")
    body = audio.SCRIPT.replace("<script>", "").replace("</script>", "")
    result = subprocess.run(["node", "-"], input=HARNESS.replace("SCRIPT", body) + scenario,
                            capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr


def test_guest_sees_no_shaping_controls_and_dead_live_controls_stay_disabled():
    _node(r"""
assert.equal(nodes.audioShaping.hidden,true);assert.equal(nodes.audioShapingGuest.hidden,false);
assert.equal(profile.disabled,true);
const vol=add("volume",{disabled:true,value:"0"});add("volumeText",{textContent:"Volume unavailable"});
const mute=add("toggleMute",{disabled:true,textContent:"Mute"});
window.scAudioTabSync();flush();
assert.equal(nodes.audioVolume.disabled,true);assert.equal(nodes.audioMute.disabled,true);
assert.equal(nodes.audioVolumeText.textContent,"Volume unavailable");
nodes.audioVolume.value="40";nodes.audioVolume.emit("input");nodes.audioMute.emit("click");
assert.deepEqual(vol.events,[],"a disabled real control is never driven");assert.equal(mute.clicks,0);
assert.deepEqual(observed.sort(),["dashboard","hostSettingsControls","playback"]);
""")


def test_live_mirrors_follow_and_drive_the_real_controls():
    _node(r"""
const vol=add("volume",{value:"35"});add("volumeText",{textContent:"35%"});
const mute=add("toggleMute",{textContent:"Unmute"});
const row=add("audioTrackRow"),pick=add("audioTrackJump",{value:"2"});pick.parent=row;
pick.options=[{value:"1",textContent:"English"},{value:"2",textContent:"French"}];
const delay=add("audioDelayEarlier");
add("masterLevels");add("levelsText",{textContent:"Left -12 dB, right -11 dB"});
window.scAudioTabSync();flush();
assert.equal(nodes.audioVolume.value,"35");assert.equal(nodes.audioVolume.disabled,false);
assert.equal(nodes.audioVolumeText.textContent,"35%");assert.equal(nodes.audioMute.textContent,"Unmute");
assert.equal(nodes.audioTrackMirrorRow.hidden,false);
assert.deepEqual(nodes.audioTrack.options.map(o=>[o.value,o.textContent]),[["1","English"],["2","French"]]);
assert.equal(nodes.audioTrack.value,"2");
assert.equal(nodes.audioSyncRow.hidden,false);assert.equal(earlier.disabled,false);
assert.equal(nodes.audioLevelsRow.hidden,false);assert.equal(nodes.audioLevels.textContent,"Left -12 dB, right -11 dB");
nodes.audioVolume.value="60";nodes.audioVolume.emit("input");nodes.audioVolume.emit("change");
assert.equal(vol.value,"60");assert.deepEqual(vol.events,["input","change"]);
nodes.audioMute.emit("click");assert.equal(mute.clicks,1);
nodes.audioTrack.value="1";nodes.audioTrack.emit("change");
assert.equal(pick.value,"1");assert.deepEqual(pick.events,["change"]);
earlier.emit("click");assert.equal(delay.clicks,1);
row.hidden=true;nodes.levelsText.textContent="";window.scAudioTabSync();flush();
assert.equal(nodes.audioTrackMirrorRow.hidden,true,"no soundtrack choice, no row");
assert.equal(nodes.audioLevelsRow.hidden,true,"no reading is never shown as a level");
""")


def test_shaping_mirrors_save_through_the_settings_inputs():
    _node(r"""
const real=add("hostSetting-audio",{value:"dialogue"}),gain=add("hostSetting-music_autogain",{type:"checkbox",checked:true});
add("hostSettingsStatus",{textContent:"Saved on this computer."});
host.hidden=false;window.scAudioTabSync();flush();
assert.equal(nodes.audioShaping.hidden,false);assert.equal(nodes.audioShapingGuest.hidden,true);
assert.equal(profile.value,"dialogue");assert.equal(profile.disabled,false);assert.equal(autogain.checked,true);
assert.equal(nodes.audioShapingStatus.textContent,"Saved on this computer.");
profile.value="night";profile.emit("change");
assert.equal(real.value,"night");assert.deepEqual(real.events,["change"],"the existing save path is the only writer");
autogain.checked=false;autogain.emit("change");assert.equal(gain.checked,false);
real.disabled=true;window.scAudioTabSync();flush();
assert.equal(profile.disabled,true,"saving in Settings disables the mirror too");
profile.value="original";profile.emit("change");
assert.deepEqual(real.events,["change"],"no second write while the real input is busy");
document.activeElement=profile;real.disabled=false;real.value="dialogue";window.scAudioTabSync();flush();
assert.equal(profile.value,"original","a focused mirror is not overwritten mid-edit");
""")


def test_nothing_repaints_while_another_tab_is_shown():
    _node(r"""
dash.attrs["data-room-blade"]="queuePanel";
add("volume",{value:"80"});add("volumeText",{textContent:"80%"});
window.scAudioTabSync();
assert.equal(frames.length,0);assert.equal(nodes.audioVolume.value,"");
dash.attrs["data-room-blade"]="audioPanel";window.scAudioTabSync();window.scAudioTabSync();
assert.equal(frames.length,1,"bursts coalesce into one frame");flush();
assert.equal(nodes.audioVolume.value,"80");
""")
