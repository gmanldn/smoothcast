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
    assert 'href="#audioPanel"' in ui_tokens.web_room_nav_html()
    assert '#dashboard[data-room-blade="audioPanel"]>:not(nav):not(#errorDash):not(#audioPanel),' in portal._HTML
    assert "#mediaPanel,#audioPanel,#videoPanel,#peoplePanel" in portal_page_js.JS
    assert 'selected==="audioPanel"?"audioHeading":' in portal_page_js.JS


def test_served_room_contains_the_panel_once_inside_the_dashboard():
    page = portal._page().decode("utf-8")
    assert page.count('<section id="audioPanel"') == 1
    assert page.index('id="dashboard"') < page.index('<section id="audioPanel"') < page.index('<dialog id="shortcutsHelp"')
    assert '<h2 id="audioHeading" class="pane-title" tabindex="-1">Audio</h2>' in page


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


# Owner-approved reference #6223, not a snapshot of incidental current CSS.
@pytest.mark.unit
def test_audio_cards_share_the_pane_border_and_truncate_on_phones():
    """Retain the historical node ID; the approved contract restores frames and wrapping."""
    css = audio.STYLE
    tail = css[css.index("One console, using room tokens"):]
    card_rule = next(ln for ln in tail.splitlines() if ln.startswith("#audioPanel .audio-console,#audioPanel .audio-card{margin:0"))
    assert "border:1px solid var(--entry-outline)" in card_rule
    assert "box-shadow:0 0 .6rem color-mix(in srgb,var(--entry-outline)" in card_rule
    assert "background:linear-gradient(" in card_rule
    mobile_rule = tail.split("@media(max-width:760px)")[1].split("}")[0]
    assert "overflow-wrap:anywhere" in mobile_rule and "white-space:normal" in mobile_rule
    assert "text-overflow:ellipsis" not in mobile_rule
    assert "border:2px solid CanvasText;box-shadow:none;background:Canvas" in tail


@pytest.mark.unit
def test_audio_reference_module_hierarchy_and_instruments():
    css = audio.STYLE
    assert 'grid-template-areas:"tone master" "voice master" "settings master"' in css
    assert 'grid-template-areas:"tone" "voice" "master" "settings"' in css
    assert "grid-area:master" in css
    assert "grid-area:tone" in css and "grid-area:voice" in css and "grid-area:settings" in css
    for ident in ("audioToneHeading", "audioVoiceHeading", "audioNowHeading",
                  "audioEqPlot", "audioDynNeedle", "audioTrackL", "audioTrackR"):
        assert PANEL.count(f'id="{ident}"') == 1, ident
    assert PANEL.index('id="audioToneHeading"') < PANEL.index('id="audioVoiceHeading"')
    assert PANEL.index('id="audioVoiceHeading"') < PANEL.index('id="audioNowHeading"')
    assert PANEL.index('id="audioNowHeading"') < PANEL.index('class="audio-settings"')


@pytest.mark.unit
def test_channel_eq_reference_toolbar_precedes_primary_graph_and_legacy_tone():
    plot = audio._eq_plot()
    toolbar_ids = ("audioEqZoom", "audioEqFit", "audioEqExpand", "audioEqQMode")
    assert all(plot.count(f'id="{ident}"') == 1 for ident in toolbar_ids)
    plot_start = PANEL.index('id="audioEqPlot"')
    tone_start = PANEL.index('id="audioToneGraph"')
    assert all(PANEL.index(f'id="{ident}"') < plot_start for ident in toolbar_ids)
    assert plot_start < tone_start < PANEL.index('id="audioEqEditor"')
    assert ".audio-channel-eq>.audio-eq-view-controls{grid-column:1/-1;grid-row:1;" in audio.STYLE
    assert ".audio-channel-eq>#audioEqPlot{grid-column:2;grid-row:2}" in audio.STYLE


HARNESS = r"""
const assert=require("node:assert/strict");
class El{
  constructor(id,tag="div"){this.id=id;this.tag=tag;this.dataset={};this.hidden=false;this.disabled=false;this.value="";
    this.checked=false;this.textContent="";this.type="";this.options=[];this.parent=null;this.events=[];this.listeners={};this.clicks=0;
    const vars={};this.style={getPropertyValue:n=>vars[n]||"",setProperty:(n,v)=>{vars[n]=v}};
    const names=new Set();this.classList={contains:n=>names.has(n),toggle:(n,on)=>{on?names.add(n):names.delete(n)},add:n=>names.add(n)};this.kids=[]}
  addEventListener(type,fn){(this.listeners[type]||=[]).push(fn)}
  dispatchEvent(event){this.events.push(event.type);for(const fn of this.listeners[event.type]||[])fn(event);return true}
  emit(type){for(const fn of this.listeners[type]||[])fn({type})}
  click(){this.clicks++;this.emit("click")}
  closest(sel){for(let n=this;n;n=n.parent)if(sel==="[hidden]"&&n.hidden)return n;return null}
  replaceChildren(...nodes){this.options=nodes}
  getAttribute(name){return this.attrs?.[name]??null}
  querySelector(sel){return sel===".live"?(this.kids.find(k=>k.classList.contains("live"))||null):null}
  querySelectorAll(sel){return sel==="[data-audio-mirror]"?mirrors:sel==="[data-audio-press]"?presses:sel==="[data-audio-range]"?ranges:sel==="[data-audio-reset]"?resets:[]}
}
class Event{constructor(type){this.type=type}}
const nodes={};const add=(id,extra={})=>Object.assign(nodes[id]=new El(id),extra);
const mirrors=[],presses=[],ranges=[],resets=[];
const dash=add("dashboard",{attrs:{"data-room-blade":"audioPanel"}}),panel=add("audioPanel");
for(const id of ["audioVolume","audioVolumeText","audioMute","audioTrack","audioTrackMirrorRow","audioSyncRow","audioLevels",
  "audioMeter","audioClip","audioTimingCard","audioMeterL","audioMeterR","audioMeterPeakL","audioMeterPeakR",
  "audioShaping","audioShapingGuest","audioShapingStatus"])add(id);
nodes.audioShaping.hidden=true;nodes.audioTrackMirrorRow.hidden=true;nodes.audioSyncRow.hidden=true;
nodes.audioTimingCard.hidden=true;nodes.audioClip.hidden=true;
const mirror=(key,extra={})=>{const m=add("audioSetting-"+key,{disabled:true,...extra});m.dataset.audioMirror="hostSetting-"+key;mirrors.push(m);return m};
const press=id=>{const b=add("press-"+id,{disabled:true});b.dataset.audioPress=id;presses.push(b);return b};
const profile=mirror("audio"),autogain=mirror("music_autogain",{type:"checkbox"});
const compressor=mirror("compressor_preset");compressor.options=["legacy","broadcast","warm","custom"].map(value=>({value,textContent:value}));
const threshold=mirror("compressor_threshold_db",{type:"number"});
const thresholdRange=add("range-compressor_threshold_db",{disabled:true,value:"0",min:"-60",max:"0",step:"0.1"});
thresholdRange.dataset.audioRange=threshold.id;ranges.push(thresholdRange);
const thresholdKnob=add(threshold.id+"-knob",{setPointerCapture:()=>{}});
const pointer=(type,y,id=1)=>{for(const fn of thresholdKnob.listeners[type]||[])fn({type,clientY:y,pointerId:id,button:0,preventDefault(){}})};
for(const id of ["audioPresetDetails","audioPresetNav","audioPresetPrev","audioPresetNext","audioAbAStore","audioAbALoad",
 "audioAbBStore","audioAbBLoad","audioPreset-broadcast","audioPreset-warm","audioCustomCompressorStatus",
 "audioCompressorCopy","audioCompressorPaste","audioCompressorSnapshotStatus"])add(id);
const compressorDefaults={threshold_db:-30,ratio:3,attack_ms:10,release_ms:120,knee_db:6,mix:1,makeup_db:4.5,output_gain_db:0};
nodes.audioPresetNav.dataset.parameters=JSON.stringify(Object.keys(compressorDefaults));
nodes.audioPresetNav.dataset.presets=JSON.stringify({broadcast:{...compressorDefaults,threshold_db:-24},warm:{...compressorDefaults,ratio:2}});
const fillCompressor=()=>{for(const [key,value] of Object.entries(compressorDefaults)){
  if(!nodes["hostSetting-compressor_"+key])add("hostSetting-compressor_"+key,{value:String(value),type:"number"});
}};
const bass=mirror("strip_bass",{type:"number"}),top=mirror("strip_top",{type:"number"});
const slider=add("range-strip_bass",{disabled:true,value:"0"});slider.dataset.audioRange="audioSetting-strip_bass";ranges.push(slider);
const reset=add("audioToneReset",{disabled:true});reset.dataset.audioReset="audioSetting-strip_bass audioSetting-strip_top";resets.push(reset);
const earlier=press("audioDelayEarlier");
const eqPreset=mirror("eq_preset");eqPreset.options=["flat","speech","warm_vocal","custom"].map(value=>({value}));
const eqBands=mirror("eq_bands"),eqBypass=mirror("eq_bypass",{type:"checkbox"});
const eqEditor=add("audioEqEditor");
const eqGraph=add("audioEqPlot",{getBoundingClientRect:()=>({left:0,top:0,width:600,height:120}),
  setPointerCapture:()=>{},setAttribute(k,v){this.attrs=this.attrs||{};this.attrs[k]=v}});
for(let i=0;i<10;i++){const node=add("audioEqNode"+i,{hidden:true});node.toggleAttribute=(k,v)=>{node.hidden=v};node.setAttribute=(k,v)=>{node.attrs=node.attrs||{};node.attrs[k]=v}}
const eqPointer=(type,x,y,id=1)=>{for(const fn of eqGraph.listeners[type]||[])fn({type,clientX:x,clientY:y,pointerId:id,button:0,preventDefault(){}})};
for(const id of ["audioEqZoom","audioEqFit","audioEqExpand","audioEqQMode"]){
  const el=add(id);el.setAttribute=(k,v)=>{el.attrs=el.attrs||{};el.attrs[k]=v}
}
for(const name of ["full","low","mid","high"]){
  const el=add("audioEqAxis-"+name);el.toggleAttribute=(k,v)=>{el.hidden=v}
}
eqEditor.dataset.presets=JSON.stringify({flat:[["highpass",20,0,0.7,true],["peak",1000,0,1,true]],
  speech:[["highpass",80,0,0.7,true],["peak",2500,3,1.2,true]],warm_vocal:[["peak",250,1.5,1,true]]});
eqEditor.dataset.types=JSON.stringify({highpass:"High-pass",lowpass:"Low-pass",peak:"Bell",lowshelf:"Low shelf",highshelf:"High shelf"});
const eqBounds={freq:[20,20000],gain:[-15,15],q:[0.1,10]};
for(let i=0;i<10;i++){add("audioEqBand"+i,{hidden:true});add("audioEqBand"+i+"-type");add("audioEqBand"+i+"-on",{type:"checkbox"});
  for(const f of ["freq","gain","q"])add("audioEqBand"+i+"-"+f,{type:"number",min:String(eqBounds[f][0]),max:String(eqBounds[f][1])})}
for(const id of ["audioEqPrev","audioEqNext","audioEqStoreA","audioEqLoadA","audioEqStoreB","audioEqLoadB","audioEqCopy","audioEqPaste","audioEqUndo","audioEqRedo","audioEqSnapshotStatus"])add(id,{disabled:true});add("audioEqError",{hidden:true});add("audioEqBandCount");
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


def _check_node(scenario: str) -> None:
    if not shutil.which("node"):
        pytest.skip("node is not installed")
    body = audio.SCRIPT.replace("<script>", "").replace("</script>", "")
    result = subprocess.run(["node", "-"], input=HARNESS.replace("SCRIPT", body) + scenario,
                            capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr


def test_guest_sees_no_shaping_controls_and_dead_live_controls_stay_disabled():
    _check_node(r"""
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
assert.equal(nodes.audioTimingCard.hidden,true,"nothing playing: no This film card");
assert.equal(nodes.audioLevels.textContent,"No level reading yet");
assert.equal(slider.disabled,true);assert.equal(reset.disabled,true);
""")


def test_live_mirrors_follow_and_drive_the_real_controls():
    _check_node(r"""
const vol=add("volume",{value:"35"});add("volumeText",{textContent:"35%"});
const mute=add("toggleMute",{textContent:"Unmute"});
const row=add("audioTrackRow"),pick=add("audioTrackJump",{value:"2"});pick.parent=row;
pick.options=[{value:"1",textContent:"English"},{value:"2",textContent:"French"}];
const delay=add("audioDelayEarlier");
const live=add("masterLevels"),bars={};
for(const id of ["levelsL","levelsR","levelsPeakL","levelsPeakR"]){bars[id]=add(id);live.kids.push(bars[id])}
bars.levelsL.style.setProperty("--level","80%");bars.levelsR.style.setProperty("--level","82%");
bars.levelsPeakL.style.setProperty("--peak","90%");bars.levelsL.classList.add("live");
add("levelsClip",{hidden:true});add("levelsText",{textContent:"Left -12 dB, right -11 dB"});
window.scAudioTabSync();flush();
assert.equal(nodes.audioVolume.value,"35");assert.equal(nodes.audioVolume.disabled,false);
assert.equal(nodes.audioVolumeText.textContent,"35%");assert.equal(nodes.audioMute.textContent,"Unmute");
assert.equal(nodes.audioTrackMirrorRow.hidden,false);
assert.deepEqual(nodes.audioTrack.options.map(o=>[o.value,o.textContent]),[["1","English"],["2","French"]]);
assert.equal(nodes.audioTrack.value,"2");
assert.equal(nodes.audioSyncRow.hidden,false);assert.equal(earlier.disabled,false);
assert.equal(nodes.audioTimingCard.hidden,false);
assert.equal(nodes.audioLevels.textContent,"Left -12 dB, right -11 dB");
assert.equal(nodes.audioMeterL.style.getPropertyValue("--level"),"80%");
assert.equal(nodes.audioMeterR.style.getPropertyValue("--level"),"82%");
assert.equal(nodes.audioMeterPeakL.style.getPropertyValue("--peak"),"90%");
assert.equal(nodes.audioMeter.classList.contains("live"),true);assert.equal(nodes.audioClip.hidden,true);
nodes.levelsClip.hidden=false;live.classList.add("clipping");window.scAudioTabSync();flush();
assert.equal(nodes.audioClip.hidden,false);assert.equal(nodes.audioMeter.classList.contains("clipping"),true);
nodes.audioVolume.value="60";nodes.audioVolume.emit("input");nodes.audioVolume.emit("change");
assert.equal(vol.value,"60");assert.deepEqual(vol.events,["input","change"]);
nodes.audioMute.emit("click");assert.equal(mute.clicks,1);
nodes.audioTrack.value="1";nodes.audioTrack.emit("change");
assert.equal(pick.value,"1");assert.deepEqual(pick.events,["change"]);
earlier.emit("click");assert.equal(delay.clicks,1);
row.hidden=true;nodes.levelsText.textContent="";window.scAudioTabSync();flush();
assert.equal(nodes.audioTrackMirrorRow.hidden,true,"no soundtrack choice, no row");
assert.equal(nodes.audioLevels.textContent,"No level reading yet","no reading is never shown as a level");
assert.equal(nodes.audioMeter.classList.contains("live"),false);
assert.equal(nodes.audioMeterL.style.getPropertyValue("--level"),"0%","a stale bar is cleared, not frozen");
assert.equal(nodes.audioClip.hidden,true);
""")


def test_shaping_mirrors_save_through_the_settings_inputs():
    _check_node(r"""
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
    _check_node(r"""
dash.attrs["data-room-blade"]="queuePanel";
add("volume",{value:"80"});add("volumeText",{textContent:"80%"});
window.scAudioTabSync();
assert.equal(frames.length,0);assert.equal(nodes.audioVolume.value,"");
dash.attrs["data-room-blade"]="audioPanel";window.scAudioTabSync();window.scAudioTabSync();
assert.equal(frames.length,1,"bursts coalesce into one frame");flush();
assert.equal(nodes.audioVolume.value,"80");
""")


def test_slider_and_typed_value_are_two_handles_on_one_mirror_and_reset_writes_only_what_changed():
    _check_node(r"""
const realBass=add("hostSetting-strip_bass",{type:"number",value:"3"}),realTop=add("hostSetting-strip_top",{type:"number",value:"0"});
host.hidden=false;window.scAudioTabSync();flush();
assert.equal(bass.value,"3");assert.equal(slider.value,"3");assert.equal(slider.disabled,false);assert.equal(reset.disabled,false);
slider.value="4.5";slider.emit("input");
assert.equal(bass.value,"4.5","dragging previews the number");assert.deepEqual(realBass.events,[],"but saves nothing yet");
slider.emit("change");
assert.equal(realBass.value,"4.5");assert.deepEqual(realBass.events,["change"],"one drag is one write");
bass.value="-2";bass.emit("change");flush();
assert.equal(realBass.value,"-2");assert.equal(slider.value,"-2","typing moves the slider");
reset.emit("click");flush();
assert.equal(realBass.value,"0");assert.deepEqual(realBass.events,["change","change","change"]);
assert.deepEqual(realTop.events,[],"a fader already at 0 is not rewritten");
assert.equal(reset.disabled,true,"nothing left to reset");
realBass.disabled=true;realBass.value="5";window.scAudioTabSync();flush();
assert.equal(slider.disabled,true);slider.value="9";slider.emit("input");slider.emit("change");
assert.equal(realBass.value,"5","a busy setting is never driven");
bass.value="";realBass.disabled=false;realBass.value="";slider.value="0";window.scAudioTabSync();flush();
assert.equal(slider.value,"0","an unloaded setting rests at neutral instead of inventing a value");
""")


def test_number_settings_get_exactly_one_slider_with_the_same_bounds():
    for key in audio.shaping_keys():
        item = settings_catalog.HOST_CONTROLS[key]
        found = re.findall(rf'<input type="range" data-audio-range="audioSetting-{key}"[^>]*>', PANEL)
        if item["kind"] != "number":
            assert not found, key
            continue
        assert len(found) == 1, key
        number = re.search(rf'<input id="audioSetting-{key}"[^>]*>', PANEL).group(0)
        for attr in ("min", "max", "step"):
            pattern = rf'\b{attr}="([^"]*)"'
            assert re.findall(pattern, found[0]) == re.findall(pattern, number), (key, attr)
        assert " disabled" in found[0] and "aria-label=" in found[0] and " id=" not in found[0]


def test_every_setting_sits_in_one_named_card_with_a_takes_effect_badge(monkeypatch):
    keys = audio.shaping_keys()
    carded = [key for _id, _title, _why, wanted in (*audio.CARDS, *audio.ADVANCED) for key in wanted]
    assert len(carded) == len(set(carded)) and set(carded) <= set(keys)
    for heading, title, _why, _wanted in (*audio.CARDS, *audio.ADVANCED):
        assert PANEL.count(f'id="{heading}"') == 1 and f"<span>{title}</span>" in PANEL
    rows = re.findall(r'<div class="audio-row"[^>]*><div class="audio-row-head">.*?</div>', PANEL, re.S)
    assert sum("audio-when" in row for row in rows) >= len(keys)
    for key in keys:
        label, now = audio.when(settings_catalog.HOST_CONTROLS[key])
        assert (label, now) in (("From the next cast", False), ("Straight away", True))
    assert audio.when({"apply_timing": "Applies immediately."}) == ("Straight away", True)
    assert audio.when({"apply_timing": "Applies to the next cast or encoder restart."}) == ("From the next cast", False)
    reset = re.search(r'<button id="audioToneReset"[^>]*>', PANEL).group(0)
    assert re.search(r'data-audio-reset="([^"]*)"', reset).group(1).split() == [
        "audioSetting-" + key for key in audio.TONE_FADERS]
    # A setting the catalogue adds later still appears, in a card of its own.
    extra = {**settings_catalog.HOST_CONTROLS, "future_audio": {
        "group": "Audio", "kind": "boolean", "title": "Future", "description": "d", "default": False,
        "apply_timing": "Applies immediately."}}
    monkeypatch.setattr(settings_catalog, "HOST_CONTROLS", extra)
    later = audio.panel_html()
    assert 'id="audioMoreHeading"' in later and 'id="audioSetting-future_audio"' in later
    assert later.count('id="audioSetting-future_audio"') == 1
    card = later[later.index('id="audioMoreHeading"'):]
    card = card[:card.index("</section>")]
    assert card.count('id="audioSetting-future_audio"') == 1
    assert '<span class="audio-when now">Straight away</span>' in card


@pytest.mark.unit
def test_master_a_is_labelled_and_bus_b_is_honestly_unavailable_not_a_copy():
    """One real output stream: there is no Master B, and the meter rises fast, falls slowly, holds peaks."""
    html = PANEL
    assert 'id="audioMeterLabel">Master A<' in html and ">PEAK</span>" in html
    assert "Master B" not in html and "audioMeterB" not in html and "audio-secondary-bus" not in html
    assert "audioMeterB" not in audio.SCRIPT and "audioLevelsB" not in audio.SCRIPT
    assert '.audio-meter-fill[data-motion=fall]{transition:height 420ms' in audio.STYLE
    assert '.audio-meter-peak[data-motion=fall]{transition:inset 700ms linear 1.5s}' in audio.STYLE
    assert 'mine.dataset.motion=after<before?"fall":"rise"' in audio.SCRIPT
    for ident in ("audioVolume", "audioMute", "audioMeter", "audioClip"):
        assert re.search(rf'id="{ident}" title="[^"]+', html) or re.search(rf'id="{ident}"[^>]* title="[^"]+', html), ident


def test_master_a_channels_speak_their_own_decibel_reading():
    """#6223: each L/R role=meter reads its own channel level, not a bare percentage."""
    script = audio.SCRIPT
    assert 'side==="L"?"left ' in script and '"right ' in script
    assert script.count('role="meter"') == 0
    assert PANEL.count('role="meter"') == 2 and 'id="audioTrackL" role="meter"' in PANEL and 'id="audioTrackR" role="meter"' in PANEL


def test_eq_editor_is_a_fixed_numeric_form_with_bounds_matching_the_model():
    import parametric_eq as eq
    html = audio.panel_html()
    assert html.count('id="audioEqEditor"') == 1 and html.count('data-audio-mirror="hostSetting-eq_bands"') == 1
    assert html.count('id="audioEqPrev"') == 1 and html.count('id="audioEqNext"') == 1
    for i in range(eq.MAX_BANDS):
        selector = re.search(rf'<select id="audioEqBand{i}-type"[^>]*>(.*?)</select>', html).group(1)
        assert re.findall(r'<option value="([^"]+)"', selector) == list(eq.TYPES)
        for field, low, high in (("freq", eq.FREQ_MIN, eq.FREQ_MAX), ("gain", -eq.GAIN_MAX_DB, eq.GAIN_MAX_DB),
                                 ("q", eq.Q_MIN, eq.Q_MAX)):
            tag = re.search(rf'<input id="audioEqBand{i}-{field}"[^>]*>', html).group(0)
            assert f'min="{low:g}"' in tag and f'max="{high:g}"' in tag and "disabled" in tag
    assert 'id="audioEqBand%d"' % eq.MAX_BANDS not in html
    badge = re.search(r'id="audioSetting-eq_bands".*?audio-when[^>]*>([^<]*)<', html, re.S)
    assert badge is None or "once the encoder" not in html  # no stale "not applied yet" wording


def test_eq_editor_fills_from_the_preset_and_saves_whole_curve_through_the_mirror():
    _check_node(r"""
const realPreset=add("hostSetting-eq_preset",{value:"speech"}),realBands=add("hostSetting-eq_bands",{value:""});
add("hostSettingsStatus",{textContent:""});host.hidden=false;window.scAudioTabSync();flush();
assert.equal(nodes.audioEqBand0.hidden,false);assert.equal(nodes.audioEqBand2.hidden,true);
assert.equal(nodes["audioEqBand1-freq"].value,"2500");assert.equal(nodes["audioEqBand1-gain"].value,"3");
assert.equal(nodes["audioEqBand0-gain"].disabled,true,"a high-pass has no gain");
assert.equal(nodes["audioEqBand1-type"].value,"peak");assert.equal(nodes.audioEqPrev.disabled,false);
nodes["audioEqBand1-gain"].value="4.5";nodes["audioEqBand1-gain"].emit("change");
assert.equal(eqBands.value,"highpass 80 0 0.7 on | peak 2500 4.5 1.2 on");
assert.deepEqual(realBands.events,["change"],"the existing save path is the only writer");
// Out-of-bounds or blank input is refused here and never reaches the host.
nodes["audioEqBand1-freq"].value="30000";nodes["audioEqBand1-freq"].emit("change");
assert.equal(nodes.audioEqError.hidden,false);assert.match(nodes.audioEqError.textContent,/Band 2 frequency must be from 20 to 20000/);
assert.deepEqual(realBands.events,["change"]);
nodes["audioEqBand1-freq"].value="2500";nodes["audioEqBand1-q"].value="";nodes["audioEqBand1-q"].emit("change");
assert.match(nodes.audioEqError.textContent,/Band 2 Q must be from 0.1 to 10/);assert.deepEqual(realBands.events,["change"]);
nodes["audioEqBand1-q"].value="1.2";nodes["audioEqBand1-on"].checked=false;nodes["audioEqBand1-on"].emit("change");
assert.equal(nodes.audioEqError.hidden,true);assert.equal(eqBands.value,"highpass 80 0 0.7 on | peak 2500 4.5 1.2 off");
// Once the host has saved Custom, the editor shows the saved bands.
realPreset.value="custom";realBands.value="peak 500 -3 2 on | peak 900 1 1 on | lowpass 9000 0 0.7 on";window.scAudioTabSync();flush();
assert.equal(nodes.audioEqBand2.hidden,false);assert.equal(nodes["audioEqBand0-freq"].value,"500");
assert.equal(nodes["audioEqBand0-gain"].value,"-3");assert.equal(nodes["audioEqBand2-gain"].disabled,true);
// Busy host: nothing is editable or written.
realBands.disabled=true;window.scAudioTabSync();flush();
assert.equal(nodes["audioEqBand0-freq"].disabled,true);assert.equal(nodes.audioEqPrev.disabled,true);
""")


def test_eq_previous_next_cycle_presets_without_custom_and_wrap():
    _check_node(r"""
const realPreset=add("hostSetting-eq_preset",{value:"flat"});add("hostSetting-eq_bands",{value:""});
add("hostSettingsStatus",{textContent:""});host.hidden=false;window.scAudioTabSync();flush();
nodes.audioEqNext.click();assert.equal(realPreset.value,"speech");
nodes.audioEqNext.click();assert.equal(realPreset.value,"warm_vocal");
nodes.audioEqNext.click();assert.equal(realPreset.value,"flat","custom is skipped and the cycle wraps");
nodes.audioEqPrev.click();assert.equal(realPreset.value,"warm_vocal");
realPreset.value="custom";window.scAudioTabSync();flush();
nodes.audioEqNext.click();assert.equal(realPreset.value,"speech","a custom curve steps from flat, like the model");
assert.equal(realPreset.events.length,5);
""")


def test_custom_dynamics_are_in_the_compressor_card_with_individual_help():
    import dialogue_compressor

    assert audio.COMPRESSOR_KEYS == tuple(dialogue_compressor.config_key(name) for name in dialogue_compressor.RANGES)
    assert set(audio.COMPRESSOR_KEYS) == set(audio.COMPRESSOR_USAGE)
    card = PANEL.split('aria-labelledby="audioAdvVoiceHeading"', 1)[1].split("</section>", 1)[0]
    assert 'Custom compressor controls' in card
    assert 'id="audioCustomCompressorStatus"' in card
    for key in audio.COMPRESSOR_KEYS:
        assert card.count(f'id="audioSetting-{key}"') == 1
        assert audio.COMPRESSOR_USAGE[key] in card
    assert "Custom parameter snapshots" in card


def test_custom_compressor_status_and_preset_actions_follow_real_authority():
    _check_node(r"""
const realProfile=add("hostSetting-audio",{value:"dialogue"}),realPreset=add("hostSetting-compressor_preset",{value:"broadcast"});
const realThreshold=add("hostSetting-compressor_threshold_db",{value:"-18",type:"number"});
fillCompressor();window.scRestoreCompressorSnapshot=async()=>true;
const status=nodes.audioCustomCompressorStatus;
assert.match(status.textContent,/Waiting/);
nodes.audioPresetNext.click();assert.deepEqual(realPreset.events,[]);
host.hidden=false;window.scAudioTabSync();flush();
assert.match(status.textContent,/select Custom/);
assert.equal(threshold.value,"-18");
threshold.value="-24";threshold.emit("change");flush();
assert.equal(realThreshold.value,"-24");assert.deepEqual(realThreshold.events,["change"]);
assert.deepEqual(realPreset.events,[],"editing saved Custom does not select it");
nodes.audioPresetNext.click();flush();assert.equal(realPreset.value,"warm");
realPreset.value="custom";window.scAudioTabSync();flush();
assert.match(status.textContent,/Custom selected/);
nodes.audioAbAStore.click();flush();
assert.equal(nodes.audioAbALoad.disabled,false);
realProfile.value="night";window.scAudioTabSync();flush();
assert.match(status.textContent,/inactive outside the Dialogue/);
assert.equal(nodes.audioAbALoad.disabled,true);
nodes.audioPresetPrev.click();nodes.audioAbALoad.click();assert.equal(realPreset.value,"custom");
realProfile.value="dialogue";window.scAudioTabSync();flush();
dash.attrs["data-room-blade"]="videoPanel";
nodes.audioPresetPrev.click();assert.equal(realPreset.value,"custom");
host.hidden=true;dash.attrs["data-room-blade"]="audioPanel";window.scAudioTabSync();flush();
assert.match(status.textContent,/Waiting/);
nodes.audioPresetPrev.click();assert.equal(realPreset.value,"custom");
""")


def test_each_custom_compressor_has_one_rotary_and_native_numeric_controls():
    for key in audio.COMPRESSOR_KEYS:
        assert PANEL.count(f'id="audioSetting-{key}-knob"') == 1
        assert PANEL.count(f'data-audio-range="audioSetting-{key}"') == 1
        assert PANEL.count(f'id="audioSetting-{key}"') == 1
    assert 'touch-action:none' in audio.STYLE


def test_compressor_rotary_previews_commits_once_and_cancels_on_authority_loss():
    _check_node(r"""
add("hostSetting-audio",{value:"dialogue"});add("hostSetting-compressor_preset",{value:"custom"});
const real=add("hostSetting-compressor_threshold_db",{value:"-30",type:"number"});
host.hidden=false;window.scAudioTabSync();flush();
assert.equal(thresholdKnob.style.getPropertyValue("--knob-angle"),"0.00deg");
pointer("pointerdown",100);pointer("pointermove",70);
assert.equal(threshold.value,"-20");assert.deepEqual(real.events,[]);
window.scAudioTabSync();flush();assert.equal(threshold.value,"-20","meter refresh must not erase drag preview");
pointer("pointerup",70);assert.equal(real.value,"-20");assert.deepEqual(real.events,["change"]);
pointer("pointerdown",100);pointer("pointermove",130);pointer("pointercancel",130);
assert.equal(threshold.value,"-20");assert.deepEqual(real.events,["change"]);
pointer("pointerdown",100);pointer("pointermove",-200);
assert.equal(threshold.value,"0");real.value="-40";window.scAudioTabSync();flush();
pointer("pointerup",-200);assert.equal(real.value,"-40");assert.equal(threshold.value,"-40");
pointer("pointerdown",100);pointer("pointermove",130);host.hidden=true;pointer("pointerup",130);
assert.equal(real.value,"-40");assert.deepEqual(real.events,["change"]);
host.hidden=false;window.scAudioTabSync();flush();
pointer("pointerdown",100);pointer("pointermove",70);dash.attrs["data-room-blade"]="videoPanel";pointer("pointerup",70);
assert.equal(real.value,"-40");assert.deepEqual(real.events,["change"]);
""")


def test_compressor_ab_and_copy_paste_capture_values_not_mutable_references():
    _check_node(r"""
(async()=>{
const realProfile=add("hostSetting-audio",{value:"dialogue"}),realPreset=add("hostSetting-compressor_preset",{value:"custom"});
fillCompressor();const realThreshold=nodes["hostSetting-compressor_threshold_db"];
const calls=[];let complete;
window.scRestoreCompressorSnapshot=snapshot=>{calls.push(snapshot);return new Promise(resolve=>{complete=resolve})};
host.hidden=false;window.scAudioTabSync();flush();
nodes.audioAbAStore.click();flush();
realThreshold.value="-12";window.scAudioTabSync();flush();
nodes.audioAbBStore.click();flush();
nodes.audioAbALoad.click();assert.equal(calls.length,1);
assert.equal(calls[0].parameters.threshold_db,-30);assert.equal(calls[0].expected.parameters.threshold_db,-12);
nodes.audioAbBLoad.click();nodes.audioCompressorPaste.click();assert.equal(calls.length,1,"single restore in flight");
complete(true);await Promise.resolve();flush();
realPreset.value="broadcast";window.scAudioTabSync();flush();
nodes.audioCompressorCopy.click();flush();
realPreset.value="warm";window.scAudioTabSync();flush();
nodes.audioCompressorPaste.click();assert.equal(calls.length,2);
assert.equal(calls[1].parameters.threshold_db,-24);assert.equal(calls[1].expected.preset,"warm");
complete(false);await Promise.resolve();flush();
assert.match(nodes.audioCompressorSnapshotStatus.textContent,/not confirmed/);
realProfile.value="night";window.scAudioTabSync();flush();
nodes.audioCompressorPaste.click();assert.equal(calls.length,2);
})().catch(error=>{throw error})
""")


def test_compressor_snapshot_host_helper_serializes_and_confirms_one_transaction():
    if not shutil.which("node"):
        pytest.skip("node is not installed")
    from portal_page_js import JS

    start = JS.index("window.scRestoreCompressorSnapshot=async")
    end = JS.index("\n};", start) + len("\n};")
    scenario = r"""
const assert=require("node:assert/strict");
const values={threshold_db:-30,ratio:3,attack_ms:10,release_ms:120,knee_db:6,mix:1,makeup_db:4.5,output_gain_db:0};
const nodes={hostSettingsControls:{hidden:false},hostSettingsStatus:{textContent:""}};
const add=(k,v)=>nodes["hostSetting-"+k]={value:String(v),disabled:false,dataset:{bound:"1"}};
add("audio","dialogue");add("compressor_preset","custom");
for(const [k,v] of Object.entries(values))add("compressor_"+k,v);
const $=id=>nodes[id],window={};
let csrf="host",stalePage=false,hostSettingsLoaded=true,hostSettingsLoading=false,hostSettingsWrites=0,compressorRestorePending=false,eqRestorePending=false;
let calls=[],resolvePost,rejectPost,reloads=0;
const post=(url,body)=>{calls.push({url,body});return new Promise((resolve,reject)=>{resolvePost=resolve;rejectPost=reject})};
const renderHostSettings=settings=>{for(const [k,v] of Object.entries(settings)){const n=$("hostSetting-"+k);if(n){n.value=String(v);n.disabled=false}}};
const loadHostSettings=async()=>{reloads++;hostSettingsLoaded=true};
HELPER
(async()=>{
const request={parameters:{...values,threshold_db:-18},expected:{preset:"custom",parameters:{...values}}};
hostSettingsWrites=1;assert.equal(await window.scRestoreCompressorSnapshot(request),false);hostSettingsWrites=0;
nodes.hostSettingsControls.hidden=true;assert.equal(await window.scRestoreCompressorSnapshot(request),false);nodes.hostSettingsControls.hidden=false;
assert.equal(await window.scRestoreCompressorSnapshot({...request,expected:{...request.expected,parameters:{...values,ratio:9}}}),false);
assert.equal(calls.length,0);
const pending=window.scRestoreCompressorSnapshot(request);
assert.equal(calls.length,1);assert.equal(calls[0].url,"/api/settings");assert.deepEqual(calls[0].body,{key:"compressor_preset",value:request});
assert.equal(nodes["hostSetting-compressor_ratio"].disabled,true);
assert.equal(await window.scRestoreCompressorSnapshot(request),false);
const saved={compressor_preset:"custom",...Object.fromEntries(Object.entries(request.parameters).map(([k,v])=>["compressor_"+k,v]))};
resolvePost({settings:saved});assert.equal(await pending,true);assert.equal(nodes["hostSetting-compressor_threshold_db"].value,"-18");assert.equal(nodes["hostSetting-compressor_ratio"].disabled,false);
const next={parameters:values,expected:{preset:"custom",parameters:request.parameters}};
const failure=window.scRestoreCompressorSnapshot(next);rejectPost(Error("Conflict"));assert.equal(await failure,false);assert.equal(reloads,1);assert.equal(nodes.hostSettingsStatus.textContent,"Conflict");
const missing=window.scRestoreCompressorSnapshot(next);resolvePost({settings:{compressor_preset:"custom"}});assert.equal(await missing,false);assert.equal(reloads,2);
})().catch(error=>{throw error})
"""
    result = subprocess.run(["node", "-"], input=scenario.replace("HELPER", JS[start:end]),
                            capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr


def test_eq_filter_type_changes_normalize_pass_gain_and_respect_authority():
    _check_node(r"""
const realPreset=add("hostSetting-eq_preset",{value:"speech"}),realBands=add("hostSetting-eq_bands",{value:""});
const type=nodes["audioEqBand1-type"],gain=nodes["audioEqBand1-gain"];
host.hidden=false;window.scAudioTabSync();flush();
assert.equal(nodes.audioEqBandCount.textContent,"2 bands · 2 enabled");
assert.equal(type.disabled,false);assert.equal(type.value,"peak");
type.value="lowpass";type.emit("change");
assert.equal(realBands.value,"highpass 80 0 0.7 on | lowpass 2500 0 1.2 on");
assert.equal(gain.value,"0");assert.equal(gain.disabled,true);
type.value="highshelf";type.emit("change");
assert.equal(gain.disabled,false);
gain.value="2";gain.emit("change");
assert.equal(realBands.value,"highpass 80 0 0.7 on | highshelf 2500 2 1.2 on");
type.value="unsupported";type.emit("change");
assert.match(nodes.audioEqError.textContent,/supported filter type/);
assert.equal(realBands.events.length,3);
type.value="peak";realBands.disabled=true;type.emit("change");
nodes.audioEqNext.click();assert.equal(realBands.events.length,3);assert.deepEqual(realPreset.events,[]);
realBands.disabled=false;dash.attrs["data-room-blade"]="videoPanel";
type.emit("change");nodes.audioEqNext.click();assert.equal(realBands.events.length,3);assert.deepEqual(realPreset.events,[]);
dash.attrs["data-room-blade"]="audioPanel";host.hidden=true;
type.emit("change");assert.equal(realBands.events.length,3);
""")


def test_eq_log_axis_matches_the_preset_response_sampling():
    plot = audio._eq_plot()
    for x, label in (("0.0", "20"), ("139.8", "100"), ("339.8", "1k"),
                     ("539.8", "10k"), ("600.0", "20k")):
        assert re.search(rf'<text x="{x}"[^>]*>{label}</text>', plot)
    assert 'id="audioEqCustomCurve"' in plot
    assert 'id="audioEqBypassCurve"' in plot
    assert "48 kHz model" in plot


def test_custom_eq_model_matches_python_at_all_filter_types_and_stacked_boosts():
    import json
    import parametric_eq as eq

    if not shutil.which("node"):
        pytest.skip("node is not installed")
    script = audio.SCRIPT.split("// EQ_RESPONSE_BEGIN", 1)[1].split("// EQ_RESPONSE_END", 1)[0]
    freqs = [20, 40, 80, 100, 250, 999, 1000, 1020, 2500, 8000, 12000, 18000, 20000]
    cases = [eq.flat(), *(eq.bands_for(name) for name in eq.PRESETS)]
    for kind in eq.TYPES:
        for q in (0.1, 0.707, 10.0):
            for gain in (-15.0, 0.0, 15.0):
                cases.append([eq.band(kind, 1000, gain, q)] + [eq.band(on=False)] * 5)
    cases.extend([
        [eq.band("peak", 1000, 15, 10)] * 10,
        [eq.band("lowshelf", 80, 15, 10), eq.band("highshelf", 8000, 15, 10)] + [eq.band(on=False)] * 4,
        [eq.band("highpass", 80, 0, 10), eq.band("lowpass", 8000, 0, 10)] + [eq.band(on=False)] * 4,
        [eq.band("peak", 1000, 0.25, 1)] + [eq.band(on=False)] * 5,
        *([eq.band("peak", 1000, gain, 1)] * 10 for gain in (0.06, 0.14, 0.16, 0.25)),
        [eq.band("peak", 1000.049, 3.249, 9.9994), eq.band("highpass", 71.249, 0, 0.70749)]
        + [eq.band(on=False)] * 4,
    ])
    rows = [[[b["type"], b["freq"], b["gain"], b["q"], b["on"]] for b in bands] for bands in cases]
    payload = json.dumps({"rows": rows, "freqs": freqs})
    runner = script + "\nconst p=JSON.parse(require('fs').readFileSync(0,'utf8'));console.log(JSON.stringify(p.rows.map(r=>eqResponse(r,p.freqs))));"
    result = subprocess.run(["node", "-e", runner], input=payload, capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    outputs = json.loads(result.stdout)
    assert len(outputs) == len(cases)
    for bands, actual in zip(cases, outputs):
        assert actual["preamp"] == pytest.approx(eq.headroom_db("custom", bands), abs=0.11), bands
        assert actual["db"] == pytest.approx(eq.response_db(freqs, "custom", bands), abs=0.11), bands


def test_custom_eq_curve_repaints_only_when_parameters_change_and_bypass_is_flat():
    _check_node(r"""
const realPreset=add("hostSetting-eq_preset",{value:"custom"});
const realBands=add("hostSetting-eq_bands",{value:"peak 1000 15 1 on | peak 1000 0 1 off | peak 2000 0 1 off | peak 3000 0 1 off | peak 4000 0 1 off | peak 5000 0 1 off"});
const realBypass=add("hostSetting-eq_bypass",{type:"checkbox",checked:false});
const curve=(id,extra={})=>{const el=add(id,extra);el.writes=0;el.setAttribute=(k,v)=>{el.attrs=el.attrs||{};el.attrs[k]=v;el.writes++};el.toggleAttribute=(k,v)=>{el.hidden=v};return el};
const custom=curve("audioEqCustomCurve"),flat=curve("audioEqBypassCurve"),factory=curve("factory",{dataset:{eqPreset:"speech"}});
add("audioEqCurves",{children:[factory,custom,flat]});const readout=add("audioEqReadout");
host.hidden=false;window.scAudioTabSync();flush();
assert.equal(custom.hidden,false,"custom shown");assert.equal(flat.hidden,true);assert.equal(factory.hidden,true);
assert.match(readout.textContent,/Custom · preamp -3.0 dB/);
assert.match(custom.getAttribute("d"),/^M0.0 /);assert.equal(custom.writes,1);
window.scAudioTabSync();flush();assert.equal(custom.writes,1);
realBands.value=realBands.value.replace("1000 15","1000 -15");window.scAudioTabSync();flush();
assert.equal(custom.writes,2);assert.match(readout.textContent,/preamp 0.0 dB/);
realBypass.checked=true;window.scAudioTabSync();flush();
assert.equal(flat.hidden,false,"bypass shown");assert.equal(custom.hidden,true);
assert.equal(readout.textContent,"Bypassed (0 dB)");assert.equal(custom.writes,2);
realBypass.checked=false;realPreset.value="speech";window.scAudioTabSync();flush();
assert.equal(factory.hidden,false,"factory shown");assert.equal(custom.hidden,true);
host.hidden=true;window.scAudioTabSync();flush();assert.equal(factory.hidden,true);
assert.match(readout.textContent,/Waiting/);
""")


def test_eq_pointer_handles_preview_then_save_one_curve_and_fence_cancellation():
    _check_node(r"""
const realPreset=add("hostSetting-eq_preset",{value:"custom"}),realBypass=add("hostSetting-eq_bypass",{type:"checkbox",checked:false});
const saved="peak 1000 0 1 on | highpass 100 0 0.7 on | peak 2000 0 1 off | peak 3000 0 1 off | peak 4000 0 1 off | peak 5000 0 1 off";
const realBands=add("hostSetting-eq_bands",{value:saved});
const curve=(id)=>{const el=add(id);el.setAttribute=(k,v)=>{el.attrs=el.attrs||{};el.attrs[k]=v};el.toggleAttribute=(k,v)=>{el.hidden=v};return el};
const custom=curve("audioEqCustomCurve"),flat=curve("audioEqBypassCurve");
add("audioEqCurves",{children:[custom,flat]});add("audioEqReadout");
host.hidden=false;window.scAudioTabSync();flush();
const x=600*Math.log10(1000/20)/3;
assert.equal(nodes.audioEqNode0.hidden,false);assert.equal(nodes.audioEqNode2.hidden,true);
eqPointer("pointerdown",x,60);eqPointer("pointermove",x+60,36);flush();
assert.match(nodes.audioEqReadout.textContent,/Preview · band 1 · 1995.3 Hz · 6 dB/);
assert.equal(realBands.events.length,0);assert.equal(realBands.value,saved);
eqPointer("pointerup",x+60,36);flush();
assert.equal(realBands.events.length,1);assert.match(realBands.value,/^peak 1995.3 6 1 on/);
realBands.value=saved;window.scAudioTabSync();flush();
eqPointer("pointerdown",x,60);eqPointer("pointermove",x+10,30);eqPointer("pointercancel",x+10,30);flush();
assert.equal(realBands.events.length,1);assert.equal(realBands.value,saved);
eqPointer("pointerdown",x,60);realBands.value=saved.replace("1000 0","1000 3");
eqPointer("pointerup",x+60,36);flush();assert.equal(realBands.events.length,1);
realBands.value=saved;window.scAudioTabSync();flush();
eqPointer("pointerdown",x,60);host.hidden=true;eqPointer("pointerup",x+60,36);flush();assert.equal(realBands.events.length,1);
host.hidden=false;window.scAudioTabSync();flush();
eqPointer("pointerdown",x,60);dash.attrs["data-room-blade"]="videoPanel";eqPointer("pointerup",x+60,36);assert.equal(realBands.events.length,1);
dash.attrs["data-room-blade"]="audioPanel";window.scAudioTabSync();flush();
eqPointer("pointerdown",x,60);eqPointer("pointerup",x,60);flush();assert.equal(realBands.events.length,1);
const hp=600*Math.log10(100/20)/3;
eqPointer("pointerdown",hp,60);eqPointer("pointerup",hp+100,0);flush();
assert.equal(realBands.events.length,2);assert.match(realBands.value,/highpass 316.2 0 0.7 on/);
realBypass.checked=true;window.scAudioTabSync();flush();
assert.equal(nodes.audioEqNode0.hidden,true);eqPointer("pointerdown",x,60);eqPointer("pointerup",x+60,36);assert.equal(realBands.events.length,2);
""")


def test_eq_graph_has_one_numbered_handle_per_band_and_keyboard_guidance():
    import parametric_eq as eq

    plot = audio._eq_plot()
    assert len(re.findall(r'id="audioEqNode\d+"', plot)) == eq.MAX_BANDS
    assert "keyboard entry or Q" in plot


def test_eq_comparison_copy_and_history_use_confirmed_immutable_states():
    _check_node(r"""
(async()=>{
const realPreset=add("hostSetting-eq_preset",{value:"speech"}),realBands=add("hostSetting-eq_bands",{value:""});
const realBypass=add("hostSetting-eq_bypass",{type:"checkbox",checked:false});
let state={preset:"speech",bands:"",bypass:false},calls=[],complete;
const apply=s=>{state={...s};realPreset.value=s.preset;realBands.value=s.bands;realBypass.checked=s.bypass};
window.scReadEqSnapshot=()=>({...state});
window.scRestoreEqSnapshot=s=>{calls.push(s);return new Promise(resolve=>{complete=ok=>{if(ok)apply(s.state);resolve(ok)}})};
host.hidden=false;window.scAudioTabSync();flush();
nodes.audioEqStoreA.click();nodes.audioEqCopy.click();flush();
const before={...state},edited={preset:"custom",bands:"peak 1000 3 1 on",bypass:true};
apply(edited);window.scAudioEqSaved(before,edited);flush();
assert.equal(nodes.audioEqUndo.disabled,false);assert.equal(nodes.audioEqRedo.disabled,true);
nodes.audioEqStoreB.click();nodes.audioEqLoadA.click();flush();
assert.deepEqual(calls[0],{state:before,expected:edited});assert.equal(nodes.audioEqUndo.disabled,true);
nodes.audioEqLoadB.click();assert.equal(calls.length,1);
complete(true);await Promise.resolve();flush();
assert.equal(state.preset,"speech");nodes.audioEqUndo.click();
assert.deepEqual(calls[1].state,edited);complete(true);await Promise.resolve();flush();
nodes.audioEqRedo.click();assert.deepEqual(calls[2].state,before);complete(true);await Promise.resolve();flush();
nodes.audioEqLoadB.click();complete(true);await Promise.resolve();flush();
nodes.audioEqPaste.click();assert.deepEqual(calls[4].state,before);complete(false);await Promise.resolve();flush();
assert.equal(nodes.audioEqUndo.disabled,true);assert.equal(nodes.audioEqRedo.disabled,true);
const external={preset:"warm_vocal",bands:"",bypass:false};apply(external);window.scAudioTabSync();flush();
nodes.audioEqLoadA.click();assert.deepEqual(calls[5].expected,external);complete(true);await Promise.resolve();flush();
apply(edited);window.scAudioTabSync();flush();assert.equal(nodes.audioEqUndo.disabled,true);
host.hidden=true;window.scAudioTabSync();flush();nodes.audioEqLoadB.click();assert.equal(calls.length,6);
})().catch(error=>{throw error})
""")


def test_eq_snapshot_host_helper_locks_all_bound_controls_and_checks_readback():
    if not shutil.which("node"):
        pytest.skip("node is not installed")
    from portal_page_js import JS

    start = JS.index("window.scReadEqSnapshot=()=>")
    end = JS.index("// EQ_RESTORE_END", start)
    scenario = r"""
const assert=require("node:assert/strict");
let confirmedEq={preset:"speech",bands:"",bypass:false};
const eqStateFromSettings=s=>typeof s?.eq_preset==="string"&&typeof s.eq_bands==="string"&&typeof s.eq_bypass==="boolean"?
  {preset:s.eq_preset,bands:s.eq_bands,bypass:s.eq_bypass}:null;
const sameEqState=(a,b)=>!!a&&!!b&&a.preset===b.preset&&a.bands===b.bands&&a.bypass===b.bypass;
const nodes={hostSettingsStatus:{textContent:""}};
const add=(k,v)=>nodes["hostSetting-"+k]={value:String(v),disabled:false,dataset:{bound:"1"}};
add("eq_preset","speech");add("eq_bands","");const off=add("eq_bypass",false);off.checked=false;
const other=add("quality","high");
nodes.hostSettingsControls={hidden:false,querySelectorAll:()=>Object.keys(nodes).filter(k=>k.startsWith("hostSetting-")).map(k=>nodes[k])};
const $=id=>nodes[id],window={};
let csrf="host",stalePage=false,hostSettingsLoaded=true,hostSettingsLoading=false,hostSettingsWrites=0,compressorRestorePending=false,eqRestorePending=false;
let calls=[],resolvePost,rejectPost,reloads=0;
const post=(url,body)=>{calls.push({url,body});return new Promise((resolve,reject)=>{resolvePost=resolve;rejectPost=reject})};
const renderHostSettings=s=>{confirmedEq=eqStateFromSettings(s);nodes["hostSetting-eq_preset"].value=s.eq_preset;
  nodes["hostSetting-eq_bands"].value=s.eq_bands;off.checked=s.eq_bypass;for(const input of nodes.hostSettingsControls.querySelectorAll())input.disabled=false};
const loadHostSettings=async()=>{reloads++;hostSettingsLoaded=true;renderHostSettings({eq_preset:"speech",eq_bands:"",eq_bypass:false})};
HELPER
(async()=>{
const before={...confirmedEq},target={preset:"custom",bands:"peak 1000 3 1 on",bypass:true};
const request={state:target,expected:before};
hostSettingsWrites=1;assert.equal(await window.scRestoreEqSnapshot(request),false);hostSettingsWrites=0;
nodes["hostSetting-eq_bands"].value="dirty";assert.equal(window.scReadEqSnapshot(),null);
nodes["hostSetting-eq_bands"].value="";
assert.equal(await window.scRestoreEqSnapshot({...request,expected:target}),false);
const pending=window.scRestoreEqSnapshot(request);
assert.equal(calls.length,1);assert.equal(other.disabled,true);assert.equal(window.scReadEqSnapshot(),null);
assert.equal(await window.scRestoreEqSnapshot(request),false);
resolvePost({settings:{eq_preset:target.preset,eq_bands:target.bands,eq_bypass:true}});
assert.equal(await pending,true);assert.deepEqual(window.scReadEqSnapshot(),target);assert.equal(other.disabled,false);
const failure=window.scRestoreEqSnapshot({state:before,expected:target});
rejectPost(Error("Conflict"));assert.equal(await failure,false);assert.equal(reloads,1);
const missing=window.scRestoreEqSnapshot(request);resolvePost({settings:{eq_preset:"custom"}});
assert.equal(await missing,false);assert.equal(reloads,2);assert.deepEqual(window.scReadEqSnapshot(),before);
})().catch(error=>{throw error})
"""
    result = subprocess.run(["node", "-"], input=scenario.replace("HELPER", JS[start:end]),
                            capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr


def test_eq_zoom_fit_expand_and_q_drag_use_correct_coordinates_without_extra_writes():
    _check_node(r"""
const realPreset=add("hostSetting-eq_preset",{value:"custom"}),realBypass=add("hostSetting-eq_bypass",{type:"checkbox",checked:false});
const saved="peak 1000 3 1 on | highpass 100 0 0.7 on | peak 2000 0 1 off | peak 3000 0 1 off | peak 4000 0 1 off | peak 5000 0 1 off";
const realBands=add("hostSetting-eq_bands",{value:saved});
const curve=id=>{const el=add(id);el.setAttribute=(k,v)=>{el.attrs=el.attrs||{};el.attrs[k]=v};el.toggleAttribute=(k,v)=>{el.hidden=v};return el};
const custom=curve("audioEqCustomCurve"),flat=curve("audioEqBypassCurve");add("audioEqCurves",{children:[custom,flat]});add("audioEqReadout");
host.hidden=false;window.scAudioTabSync();flush();
const full=custom.getAttribute("d"),zoom=nodes.audioEqZoom;
zoom.value="mid";zoom.emit("change");flush();
assert.equal(nodes["audioEqAxis-mid"].hidden,false);assert.equal(nodes["audioEqAxis-full"].hidden,true);
assert.equal(nodes.audioEqNode1.hidden,true);assert.equal(nodes.audioEqNode0.hidden,false);
assert.notEqual(custom.getAttribute("d"),full);assert.equal(realBands.events.length,0);
const x=600*Math.log10(1000/200),y=48;
nodes.audioEqQMode.click();flush();assert.equal(nodes.audioEqQMode.getAttribute("aria-pressed"),"true");
eqPointer("pointerdown",x,y);eqPointer("pointermove",x,y-60);flush();
assert.match(nodes.audioEqReadout.textContent,/Q 3.16/);assert.equal(realBands.events.length,0);
eqPointer("pointerup",x,y-60);flush();
assert.match(realBands.value,/^peak 1000 3 3.16 on/);assert.equal(realBands.events.length,1);
nodes.audioEqQMode.click();flush();eqPointer("pointerdown",x,y);eqPointer("pointerup",x+60,y);flush();
assert.match(realBands.value,/^peak 1258.9 3 3.16 on/);assert.equal(realBands.events.length,2);
nodes.audioEqExpand.click();flush();assert.equal(eqGraph.classList.contains("eq-expanded"),true);
nodes.audioEqExpand.click();flush();assert.equal(eqGraph.classList.contains("eq-expanded"),false);
nodes.audioEqFit.click();flush();assert.equal(zoom.value,"full");assert.equal(nodes.audioEqNode1.hidden,false);
assert.equal(nodes["audioEqAxis-mid"].hidden,true);assert.equal(realBands.events.length,2);
const xx=600*Math.log10(1258.9/20)/3;eqPointer("pointerdown",xx,y);eqPointer("pointermove",xx+20,y);
zoom.value="high";zoom.emit("change");flush();eqPointer("pointerup",xx+20,y);assert.equal(realBands.events.length,2);
realBypass.checked=true;window.scAudioTabSync();flush();assert.equal(nodes.audioEqQMode.disabled,true);
""")


def test_eq_graph_view_controls_have_keyboard_labels_and_all_decade_axes():
    plot = audio._eq_plot()
    assert 'for="audioEqZoom"' in plot
    for name in ("full", "low", "mid", "high"):
        assert f'id="audioEqAxis-{name}"' in plot
    for ident in ("audioEqFit", "audioEqExpand", "audioEqQMode"):
        assert f'id="{ident}" type="button"' in plot


def test_custom_eq_model_uses_quantised_gain_in_stacked_bands():
    _check_node(r"""
const realPreset=add("hostSetting-eq_preset",{value:"custom"});
const realBands=add("hostSetting-eq_bands",{value:Array(10).fill("peak 1000 1.26 1 on").join(" | ")});
add("hostSetting-eq_bypass",{type:"checkbox",checked:false});
const curve=id=>{const el=add(id);el.setAttribute=(k,v)=>{el.attrs=el.attrs||{};el.attrs[k]=v};el.toggleAttribute=(k,v)=>{el.hidden=v};return el};
const custom=curve("audioEqCustomCurve"),flat=curve("audioEqBypassCurve");
add("audioEqCurves",{children:[custom,flat]});add("audioEqReadout");
host.hidden=false;window.scAudioTabSync();flush();
assert.match(nodes.audioEqReadout.textContent,/preamp -1.0 dB/);
realBands.value=Array(10).fill("peak 1000 1.36 1 on").join(" | ");window.scAudioTabSync();flush();
assert.match(nodes.audioEqReadout.textContent,/preamp -2.0 dB/);
assert.equal(realBands.events.length,0);
""")


def test_meter_distinguishes_unavailable_silent_and_live_states():
    """A finite floor reading cannot prove silence. Preserve channel, source and clipping information."""
    meter = portal_page_js.JS.split("function meterPercent", 1)[1].split("// The status feed", 1)[0]
    paint = portal_page_js.JS.split("function paintLevels", 1)[1].split("// App presence", 1)[0]
    _check_node("function meterPercent" + meter + "function paintLevels" + paint + r"""
const $=id=>nodes[id];
const monitorText=(id,value)=>{nodes[id].textContent=value};
const live=add("masterLevels");
const left=add("levelsL"),right=add("levelsR");
live.kids=[left,right];
const reading=add("levelsText");
add("levelsClip");
const audioLeft=add("audioTrackL",{
  setAttribute(k,v){(this.attrs??={})[k]=v},
  removeAttribute(k){delete this.attrs?.[k]},
});
paintLevels({floor:-60,l:-60,r:-30,provenance:"sender_estimate"},true);
window.scAudioTabSync();flush();
assert.equal(reading.textContent,"Estimated source level · Left ≤ −60 dBFS, right -30 dB");
assert.equal(nodes.audioLevels.textContent,reading.textContent);
assert.equal(audioLeft.attrs["aria-valuetext"],"Left ≤ −60 dBFS");
assert.equal(right.style.getPropertyValue("--level"),"50%");
paintLevels({floor:-60,l:-90,r:-60,provenance:"output_sent",clip:true},true);
window.scAudioTabSync();flush();
assert.equal(nodes.audioLevels.textContent,"Output sent to the TV · Left ≤ −60 dBFS, right ≤ −60 dBFS · clipping");
assert.equal(nodes.audioMeter.dataset.state,"live");
assert.equal(nodes.audioClip.hidden,false);
paintLevels(null,true,"This source cannot be metered");
window.scAudioTabSync();flush();
assert.equal(nodes.audioLevels.textContent,"This source cannot be metered");
assert.equal(nodes.audioMeter.dataset.state,"unavailable");
assert.equal(audioLeft.attrs["aria-valuetext"],"No level reading");
assert.equal(nodes.audioClip.hidden,true);
""")


def test_meter_scale_is_calibrated_to_the_monitor_floor_with_no_positive_headroom():
    """#6226: ticks run 0 dBFS down to the monitor floor at even steps; no invented headroom."""
    import re

    import audio_monitor
    scale = PANEL.split('class="audio-meter-scale"', 1)[1].split("</div>", 1)[0]
    ticks = [int(t.replace("−", "-")) for t in re.findall(r"<span>([−-]?\d+)</span>", scale)]
    assert ticks[0] == 0 and all(t <= 0 for t in ticks), "scale must start at 0 dBFS, never above"
    assert ticks[-1] == int(audio_monitor.FLOOR_DB), "scale must end at the metering floor"
    steps = {a - b for a, b in zip(ticks, ticks[1:])}
    assert len(steps) == 1, f"uneven tick spacing {ticks}: bars map dB to height linearly"


def test_dynamics_meters_for_a_only_silence_overload_and_disconnected_fixtures():
    """#6226: one source of truth maps each fixture to honest bars, never a fake reading."""
    _check_node(r"""
for(const id of ["InL","InR","OutL","OutR"])add("audioDyn"+id);
for(const id of ["audioDynNeedle","audioDynReductionNeedle","audioDynReduction","audioDynGain","audioDynStatus"])add(id);
nodes.audioDynNeedle.toggleAttribute=(k,v)=>{nodes.audioDynNeedle.hidden=v};
nodes.audioDynReductionNeedle.toggleAttribute=(k,v)=>{nodes.audioDynReductionNeedle.hidden=v};
nodes.audioDynNeedle.setAttribute=(k,v)=>{nodes.audioDynNeedle.attrs={...nodes.audioDynNeedle.attrs,[k]:v}};
nodes.audioDynReductionNeedle.setAttribute=(k,v)=>{nodes.audioDynReductionNeedle.attrs={...nodes.audioDynReductionNeedle.attrs,[k]:v}};
const lvl=id=>nodes["audioDyn"+id].style.getPropertyValue("--level");
const paint=sample=>{window.scAudioDynamics(sample,-60);flush()};
const base={in_l:-60,in_r:-60,out_l:-60,out_r:-60,net_gain_db:0};
paint({...base,in_l:-30,out_l:-30});                                   // A only: right side silent
assert.equal(lvl("InL"),"50%");assert.equal(lvl("InR"),"0%");assert.equal(lvl("OutL"),"50%");assert.equal(lvl("OutR"),"0%");
paint({...base,in_l:-45,in_r:-15,out_l:-45,out_r:-15});                 // asymmetric
assert.equal(lvl("InL"),"25%");assert.equal(lvl("InR"),"75%");
paint(base);                                                            // silence: floor, not stuck or negative
for(const id of ["InL","InR","OutL","OutR"])assert.equal(lvl(id),"0%");
paint({...base,in_l:6,in_r:6,out_l:9,out_r:9});                         // overload clamps to the scale
for(const id of ["InL","InR","OutL","OutR"])assert.equal(lvl(id),"100%");
paint({...base,in_l:-30,out_l:-30});
assert.equal(nodes.audioDynNeedle.hidden,false);
paint(null);                                                            // disconnected: needle and bars honest
assert.equal(nodes.audioDynNeedle.hidden,true);assert.equal(nodes.audioDynGain.textContent,"Unavailable");
for(const id of ["InL","InR","OutL","OutR"])assert.equal(lvl(id),"0%");
paint({...base,in_l:NaN});                                              // a bad field is unavailable, not a number
assert.equal(nodes.audioDynNeedle.hidden,true);
""")


@pytest.mark.unit
def test_audio_frames_outrank_the_pane_border_rule():
    """The pane rule (2,0,2) beat the (1,1,0) frame rule and made the frames translucent (#7614)."""
    assert ("#dashboard #audioPanel .audio-console,#dashboard #audioPanel .audio-card"
            "{border-color:var(--entry-outline)}") in audio.STYLE


@pytest.mark.unit
def test_master_rail_and_legacy_tone_disclosures_are_compact_by_default():
    assert 'class="audio-legacy-tone"><summary>Precision master tone &amp; trim (also on Live)</summary>' in PANEL
    assert "justify-content:flex-start;gap:var(--sc-space-md);align-self:start" in audio.STYLE
    assert "position:sticky;top:calc(var(--bar-h,64px) + var(--sc-space-md))" in audio.STYLE
    assert "settings master" in audio.STYLE


@pytest.mark.unit
def test_eq_power_drives_the_real_bypass_and_dynamics_meters_share_ballistics():
    """#8014: the EQ power button toggles the real eq_bypass mirror; no fake compressor switch."""
    assert 'id="audioEqPower"' in PANEL and 'aria-pressed="false" disabled' in PANEL
    assert 'get("audioSetting-eq_bypass")' in audio.SCRIPT and 'fire(box,"change")' in audio.SCRIPT
    assert "audioCompressorPower" not in PANEL
    assert 'audio-dynamics-track span[data-motion=fall]{transition:height 420ms' in audio.STYLE
    assert 'node.dataset.motion=value<' in audio.SCRIPT


@pytest.mark.unit
def test_every_audio_control_has_a_tooltip_and_disabled_reason_hook():
    """#8010: each control explains itself; the script appends why it is unavailable when disabled."""
    import re
    html = PANEL.split("<script>")[0]
    untitled = [m.group(0)[:60] for m in re.finditer(r"<(?:input|select|button)\b[^>]*>", html)
                if 'title="' not in m.group(0) and 'id="audioVolume"' not in m.group(0)
                and 'id="audioMute"' not in m.group(0)]
    assert untitled == []
    assert 'id="audioEqBand0-gain"' in html and "Boost or cut at this band" in html
    assert "Unavailable now:" in audio.SCRIPT


def test_double_click_resets_every_slider_and_knob_to_the_catalogue_default():
    """#8066: each range carries its catalogue default; double-click writes it through the real mirror."""
    html = PANEL.split("<script>")[0]
    ranges = re.findall(r'<input type="range" data-audio-range="([^"]+)"[^>]*>', html)
    assert ranges
    for match in re.finditer(r'<input type="range" data-audio-range="([^"]+)"[^>]*>', html):
        tag = match.group(0)
        key = match.group(1).replace("audioSetting-", "")
        default = settings_catalog.CATALOG[key]["default"] if hasattr(settings_catalog, "CATALOG") else None
        assert re.search(r'data-default="-?[0-9.]+"', tag), tag
        if default is not None:
            assert f'data-default="{float(default):g}"' in tag
    assert "double-click to reset" in html
    script = PANEL.split("<script>")[1]
    assert 'range.addEventListener("dblclick",resetToDefault)' in script
    assert 'knob?.addEventListener("dblclick",resetToDefault)' in script
    assert 'fire(b,"change")' in script.split("resetToDefault=()=>")[1].split("};")[0]


@pytest.mark.unit
def test_every_audio_setting_tooltip_says_what_it_does_and_why_you_would_use_it():
    """#8362: every Audio setting row and its control carries a tooltip with a "Why use it" sentence."""
    for key in audio.shaping_keys():
        assert audio.why(key).startswith("Why use it: "), key
        row = re.search(rf'<div class="audio-row" title="([^"]*)">(?:(?!<div class="audio-row").)*?id="audioSetting-{key}"',
                        PANEL, re.S)
        assert row and "Why use it:" in row.group(1) and settings_catalog.HOST_CONTROLS[key]["description"][:20] in row.group(1), key


@pytest.mark.unit
def test_artisan_controls_sit_behind_one_advanced_disclosure_and_nothing_is_lost():
    """#8362: the closed pane stays short; every setting keeps its id inside Advanced or the visible cards."""
    advanced = PANEL.split('id="audioAdvanced"', 1)[1]
    assert 'id="audioShapingAdvanced" hidden' in advanced
    assert '<section id="audioAdvanced" class="audio-advanced" aria-labelledby="audioAdvancedHeading" hidden>' in PANEL
    assert re.search(r'id="audioMute"[^>]*>Mute</button><button id="audioAdvancedToggle"[^>]*class="secondary"[^>]*aria-expanded="false"[^>]*>Advanced\.\.\.</button>', PANEL)
    visible = PANEL.split('id="audioAdvanced"', 1)[0]
    shown = {key for _id, _title, _why, wanted in audio.CARDS for key in wanted}
    tucked = {key for _id, _title, _why, wanted in audio.ADVANCED for key in wanted}
    assert not shown & tucked and shown | tucked == set(audio.shaping_keys())
    for key in shown:
        assert f'id="audioSetting-{key}"' in visible
    for key in tucked:
        assert f'id="audioSetting-{key}"' in advanced and f'id="audioSetting-{key}"' not in visible
    assert 'class="audio-help"' not in PANEL and "Not in the browser yet" in advanced
    assert 'get("audioShapingAdvanced")' in audio.SCRIPT


def test_style_comments_name_issues_without_a_hash():
    # "#9073" in a comment reads as a hex colour to the token check above (issue 9163).
    assert not re.findall(r"/\*(?:(?!\*/).)*?#\d{4,6}", audio.STYLE, re.S)


def test_advanced_console_disclosure_help_and_editor_state_do_not_write_settings():
    if not shutil.which("node"):
        pytest.skip("node is not installed")
    start = audio.SCRIPT.index("  function wireAdvanced(get){")
    end = audio.SCRIPT.index("  wireAdvanced(get);", start)
    harness = r"""
const assert=require("node:assert/strict");
class Node {
  constructor(){this.hidden=false;this.open=false;this.attrs={};this.dataset={};this.events={};this.focuses=0;this.scrolls=0}
  addEventListener(name,fn){this.events[name]=fn}
  setAttribute(k,v){this.attrs[k]=v}
  getAttribute(k){return this.attrs[k]??null}
  focus(){this.focuses++}
  scrollIntoView(){this.scrolls++}
  click(){this.events.click()}
}
const ids=["audioAdvanced","audioAdvancedToggle","audioAdvancedClose","audioAdvancedHelp","audioAdvancedEditors","audioAdvancedHeading"];
const nodes=Object.fromEntries(ids.map(id=>[id,new Node()]));
const get=id=>nodes[id],region=get(ids[0]),toggle=get(ids[1]),close=get(ids[2]),help=get(ids[3]),editors=get(ids[4]),heading=get(ids[5]);
const nested=[new Node(),new Node()];region.querySelectorAll=()=>nested;
region.hidden=true;toggle.setAttribute("aria-expanded","false");help.setAttribute("aria-pressed","false");
"""
    checks = r"""
wireAdvanced(get);
assert.equal(region.hidden,true);
assert.equal(editors.textContent,"Expand editors");
toggle.click();assert.equal(region.hidden,false);assert.equal(toggle.getAttribute("aria-expanded"),"true");
assert.equal(heading.focuses,1);assert.equal(region.scrolls,1);
help.click();assert.equal(region.dataset.showHelp,"true");assert.equal(help.getAttribute("aria-pressed"),"true");
assert.equal(help.textContent,"Hide parameter help");
editors.click();assert(nested.every(n=>n.open));assert.equal(editors.textContent,"Collapse editors");
nested[0].open=false;nested[0].events.toggle();assert.equal(editors.textContent,"Expand editors");
editors.click();assert(nested.every(n=>n.open));editors.click();assert(nested.every(n=>!n.open));
help.click();assert.equal(region.dataset.showHelp,"false");
close.click();assert.equal(region.hidden,true);assert.equal(toggle.getAttribute("aria-expanded"),"false");
assert.equal(toggle.focuses,1);
toggle.click();toggle.click();assert.equal(region.hidden,true);assert.equal(toggle.focuses,2);
"""
    subprocess.run(["node", "-"], input=harness + audio.SCRIPT[start:end] + checks,
                   text=True, check=True, timeout=30)


def test_advanced_numeric_tooltips_include_bounds_and_all_groups_are_distinct():
    for key in audio.shaping_keys():
        if settings_catalog.HOST_CONTROLS[key]["kind"] == "number":
            tag = re.search(rf'<input id="audioSetting-{key}"[^>]*>', PANEL).group(0)
            assert "Range:" in tag and "step " in tag and "Default:" in tag and "Why use it:" in tag
    assert len(audio.ADVANCED) == 4
    assert "data-show-help=true" in audio.STYLE


@pytest.mark.unit
def test_live_master_tone_preserves_single_host_authority_and_catalogue_bounds():
    html = audio.live_tone_html()
    assert html.count('id="liveToneStrip"') == 1 and 'id="liveToneStrip" hidden' in html
    for key in ("strip_bass", "strip_mid", "strip_top", "strip_trim"):
        assert html.count(f'data-tone-knob="{key}"') == 1
        assert html.count(f'data-tone-input="{key}"') == 1
        tag = re.search(rf'<input id="liveTone-{key}"[^>]*>', html).group(0)
        assert 'type="range"' in tag and 'min="-12" max="12" step="0.5"' in tag
        assert 'disabled' in tag and "Why use it:" in tag
        assert settings_catalog.HOST_CONTROLS[key]["min"] == -12
        assert settings_catalog.HOST_CONTROLS[key]["max"] == 12
        assert settings_catalog.HOST_CONTROLS[key]["step"] == 0.5
        assert PANEL.count(f'data-audio-mirror="hostSetting-{key}"') == 1
    assert PANEL.count('id="audioMasterTrim"') == 1
    assert PANEL.count('id="audioTone-strip_trim"') == 1
    assert 'Trim · next cast' in PANEL
    assert "Next cast / restart" in html and "Autogain bypasses manual tone" in html
    assert "touch-action:none" in audio.LIVE_TONE_STYLE
    assert "min-height:44px" in audio.LIVE_TONE_STYLE
    assert "fetch(" not in audio.LIVE_TONE_SCRIPT


@pytest.mark.unit
def test_live_rotary_controller_commits_once_and_fences_revocation():
    if not shutil.which("node"):
        pytest.skip("node is not installed")
    harness = r"""
const eq=(a,b)=>{if(JSON.stringify(a)!==JSON.stringify(b))throw Error(JSON.stringify({actual:a,expected:b}))};
class Node{
  constructor(value=""){this.value=value;this.hidden=false;this.disabled=false;this.dataset={};this.attrs={};this.listeners={};this.textContent="";this.style={setProperty:(k,v)=>{this.style[k]=v}}}
  addEventListener(name,fn){(this.listeners[name]??=[]).push(fn)}
  dispatchEvent(e){for(const fn of this.listeners[e.type]||[])fn(e)}
  getAttribute(k){return this.attrs[k]??null}
  setAttribute(k,v){this.attrs[k]=v}
  focus(){}
  setPointerCapture(){}
  click(){this.dispatchEvent({type:"click"})}
}
const keys=["strip_bass","strip_mid","strip_top","strip_trim"], nodes={}, saves=[], frames=[];
for(const id of ["liveToneStrip","audioMasterTrim","dashboard","hostSettingsControls","liveToneMode","liveToneStatus","liveToneAdvanced","hostSettingsStatus"])nodes[id]=new Node();
nodes.dashboard.attrs["data-room-blade"]="homePanel";
nodes["hostSetting-strip_mode"]=new Node("manual");
const bands=keys.map((key,i)=>{
  const input=new Node("0");input.dataset.toneInput=key;
  const real=new Node(["3","0","-1.5","0"][i]),knob=new Node(),out=new Node();
  nodes["hostSetting-"+key]=real;
  real.addEventListener("change",()=>saves.push([key,real.value]));
  return {key,input,real,knob,out};
});
nodes["hostSetting-strip_mode"].addEventListener("change",()=>saves.push(["strip_mode",nodes["hostSetting-strip_mode"].value]));
const root=nodes.liveToneStrip;
root.querySelectorAll=()=>bands.map(b=>b.input);
root.querySelector=sel=>{const key=sel.split('"')[1],b=bands.find(b=>b.key===key);return sel.includes("knob")?b.knob:b.out};
const rail=nodes.audioMasterTrim, railTrim={key:"strip_trim",input:new Node("0"),knob:new Node(),out:new Node(),real:bands[3].real};
railTrim.input.dataset.toneInput="strip_trim";
rail.querySelectorAll=()=>[railTrim.input];
rail.querySelector=sel=>sel.includes("knob")?railTrim.knob:railTrim.out;
const document={getElementById:id=>nodes[id],querySelector:()=>({click(){}})};
const window={};
class Event{constructor(type){this.type=type}}
class MutationObserver{constructor(fn){}observe(){}}
const requestAnimationFrame=fn=>frames.push(fn);
const flush=()=>{while(frames.length)frames.shift()()};
const change=(node,value)=>{node.value=value;node.dispatchEvent(new Event("change"))};
const pointer=(node,type,y,id=1)=>node.dispatchEvent({type,clientY:y,pointerId:id,button:0,preventDefault(){}});
"""
    checks = r"""
flush();
const [bass,mid,top]=bands;
eq(root.hidden,false);eq(bass.input.value,"3");eq(bass.out.textContent,"+3.0 dB");
eq(top.out.textContent,"-1.5 dB");eq(bass.knob.style["--tone-angle"],"33.75deg");
eq(bass.input.disabled,false);
bass.input.value="3.5";bass.input.dispatchEvent(new Event("input"));
eq(saves,[]);eq(bass.out.textContent,"+3.5 dB");
change(bass.input,"3.5");eq(saves,[["strip_bass","3.5"]]);
pointer(bass.knob,"pointerdown",100);pointer(bass.knob,"pointermove",55);
eq(bass.input.value,"9.5");eq(saves.length,1);
pointer(bass.knob,"pointerup",55);eq(saves.at(-1),["strip_bass","9.5"]);eq(saves.length,2);
bass.knob.dispatchEvent(new Event("dblclick"));eq(saves.at(-1),["strip_bass","0"]);eq(saves.length,3);
pointer(mid.knob,"pointerdown",100);pointer(mid.knob,"pointermove",-1000);eq(mid.input.value,"12");
pointer(mid.knob,"pointercancel",-1000);eq(mid.input.value,"0");eq(saves.length,3);
pointer(top.knob,"pointerdown",100);pointer(top.knob,"pointermove",0);
top.real.value="-2";pointer(top.knob,"pointerup",0);eq(top.input.value,"-2");eq(saves.length,3);
pointer(bass.knob,"pointerdown",100);pointer(bass.knob,"pointermove",55);
nodes.hostSettingsControls.hidden=true;pointer(bass.knob,"pointerup",55);
eq(saves.length,3);eq(root.hidden,true);eq(bass.input.disabled,true);
nodes.hostSettingsControls.hidden=false;window.scAudioTabSync();flush();
change(nodes.liveToneMode,"autogain");eq(saves.at(-1),["strip_mode","autogain"]);eq(bass.input.disabled,false);
if(!nodes.liveToneStatus.textContent.includes("switch to Manual"))throw Error(nodes.liveToneStatus.textContent);
eq(saves.length,4);
change(nodes.liveToneMode,"manual");eq(bass.input.disabled,false);
mid.real.disabled=true;window.scAudioTabSync();flush();eq(bass.input.disabled,true);
mid.real.disabled=false;window.scAudioTabSync();flush();eq(bass.input.disabled,false);
pointer(bass.knob,"pointerdown",100);pointer(bass.knob,"pointermove",0);
nodes.dashboard.attrs["data-room-blade"]="audioPanel";window.scAudioTabSync();flush();
pointer(bass.knob,"pointerup",0);eq(saves.length,5);
nodes.dashboard.attrs["data-room-blade"]="homePanel";window.scAudioTabSync();flush();eq(bass.input.value,"0");
const liveTrim=bands[3];
eq(liveTrim.input.disabled,false);eq(railTrim.input.disabled,true);
change(liveTrim.input,"-2");eq(saves.at(-1),["strip_trim","-2"]);eq(saves.length,6);
nodes.dashboard.attrs["data-room-blade"]="audioPanel";window.scAudioTabSync();flush();
eq(railTrim.input.value,"-2");eq(railTrim.out.textContent,"-2.0 dB");eq(liveTrim.input.disabled,true);
pointer(railTrim.knob,"pointerdown",100);pointer(railTrim.knob,"pointermove",70);
eq(railTrim.input.value,"2");eq(saves.length,6);
pointer(railTrim.knob,"pointerup",70);eq(saves.at(-1),["strip_trim","2"]);eq(saves.length,7);
nodes.dashboard.attrs["data-room-blade"]="homePanel";window.scAudioTabSync();flush();
eq(liveTrim.input.value,"2");eq(liveTrim.out.textContent,"+2.0 dB");
pointer(liveTrim.knob,"pointerdown",100);pointer(liveTrim.knob,"pointermove",55);
nodes.dashboard.attrs["data-room-blade"]="audioPanel";window.scAudioTabSync();flush();
pointer(liveTrim.knob,"pointerup",55);eq(saves.length,7);eq(railTrim.input.value,"2");
railTrim.knob.dispatchEvent(new Event("dblclick"));eq(saves.at(-1),["strip_trim","0"]);
eq(railTrim.input.value,"0");eq(saves.length,8);
nodes.hostSettingsControls.hidden=true;window.scAudioTabSync();flush();
eq(rail.hidden,true);eq(railTrim.input.disabled,true);
nodes.hostSettingsControls.hidden=false;window.scAudioTabSync();flush();eq(rail.hidden,false);
nodes["hostSetting-strip_mode"].value="autogain";window.scAudioTabSync();flush();
eq(railTrim.input.disabled,false);eq(saves.length,8);
nodes["hostSetting-strip_mode"].value="manual";window.scAudioTabSync();flush();
nodes.dashboard.attrs["data-room-blade"]="homePanel";
change(railTrim.input,"5");eq(saves.length,8);eq(railTrim.real.value,"0");
// A guest's settings gate stays hidden and is flagged for shared sound controls.
nodes.hostSettingsControls.hidden=true;nodes.hostSettingsControls.dataset.guestAudio="1";window.scAudioTabSync();flush();
eq(root.hidden,false);eq(bass.input.disabled,false);eq(nodes.liveToneMode.disabled,false);
change(bass.input,"4");eq(saves.at(-1),["strip_bass","4"]);
nodes.dashboard.attrs["data-room-blade"]="audioPanel";window.scAudioTabSync();flush();
eq(rail.hidden,false);eq(railTrim.input.disabled,false);
change(railTrim.input,"-3");eq(saves.at(-1),["strip_trim","-3"]);
nodes.hostSettingsControls.dataset.guestAudio="";window.scAudioTabSync();flush();
eq(root.hidden,true);eq(rail.hidden,true);eq(railTrim.input.disabled,true);
flush();
"""
    script = audio.LIVE_TONE_SCRIPT.replace("<script>", "").replace("</script>", "")
    result = subprocess.run(["node", "-e", harness + script + checks],
                            capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
