"""#10336: a sound change made by one person shows on every other open page.

The room status names the current sound settings; the page reads them again only when that name
changes, never over a control in someone's hand, and never on an idle page.
"""
import pathlib
import shutil
import subprocess

import pytest

import portal
import portal_host_ops
import settings_catalog
import source_scan

SCRIPT = portal._HTML.split("<script>", 1)[1].split("</script>", 1)[0]

HARNESS = r"""
const assert=require("node:assert/strict");
const nodes={},writes=[],handlers={};
let syncs=0,fetches=0,server={},gate=null,clock=0;
Date.now=()=>clock;
const PANE="#hostSettingsControls";
function add(key,value,type="text"){
  let stored=value;
  const node={type,tagName:type==="select"?"SELECT":"INPUT",disabled:false,dataset:{bound:"1"},
    closest:want=>want==="select"?(type==="select"?node:null):want.includes(PANE)?node:null};
  const prop=type==="checkbox"?"checked":"value";
  Object.defineProperty(node,prop,{get:()=>stored,set:next=>{stored=next;writes.push(key)}});
  nodes["hostSetting-"+key]=node;server[key]=type==="number"?Number(value):value;
  return node;
}
const $=id=>nodes[id]||null;
const document={activeElement:null,addEventListener:(name,fn)=>{(handlers[name]||=[]).push(fn)}};
const window={addEventListener:(name,fn)=>{(handlers["window "+name]||=[]).push(fn)},scAudioTabSync:()=>{syncs++}};
const emit=(name,event={})=>{for(const fn of handlers[name]||[])fn(event)};
let csrf="s1",stalePage=false,clientHeaders={};
let hostSettingsLoaded=true,hostSettingsLoading=false,hostSettingsRenders=0,hostSettingsWrites=0;
let compressorRestorePending=false,eqRestorePending=false,ok=true;
const GUEST_AUDIO_KEY=/^(audio|compressor_|strip_|eq_)/;
let confirmedEq=null;
const eqStateFromSettings=s=>typeof s?.eq_preset==="string"?{preset:s.eq_preset,bands:s.eq_bands,bypass:s.eq_bypass}:null;
const sameEqState=(a,b)=>!!a&&!!b&&a.preset===b.preset&&a.bands===b.bands&&a.bypass===b.bypass;
const fetch=async url=>{
  assert.equal(url,"/api/settings/shared","host and guest read the same guest-safe route");
  fetches++;const answer={...server};if(gate)await gate;
  return {ok,json:async()=>({settings:answer})};
};
const settle=async()=>{for(let i=0;i<20;i++)await null};
const preset=add("compressor_preset","off","select"),bass=add("strip_bass","0","number");
const bands=add("eq_bands","flat");add("eq_preset","custom","select");const bypass=add("eq_bypass",false,"checkbox");
confirmedEq=eqStateFromSettings(server);
SLICE
const status=name=>window.scNoteAudioRevision(name);
(async()=>{
status("r1");await settle();writes.length=0;syncs=0;fetches=0; // the page is open and current
SCENARIO
})().catch(error=>{console.error(error);process.exit(1)});
"""


def _check_node(scenario: str) -> None:
    if not shutil.which("node"):
        pytest.skip("node is not installed")
    body = SCRIPT.split("// AUDIO_REFRESH_BEGIN", 1)[1].split("// AUDIO_REFRESH_END", 1)[0]
    result = subprocess.run(["node", "-"], input=HARNESS.replace("SLICE", body).replace("SCENARIO", scenario),
                            capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr


def test_another_persons_sound_change_is_read_once_and_only_changed_controls_are_written():
    _check_node(r"""
server.eq_bands="peak 1000 4 1 on";server.compressor_preset="custom";server.eq_bypass=true;
status("r2");await settle();status("r2");await settle();
assert.equal(bands.value,"peak 1000 4 1 on");assert.equal(preset.value,"custom");assert.equal(bypass.checked,true);
assert.deepEqual(writes.sort(),["compressor_preset","eq_bands","eq_bypass"]);
assert.equal(fetches,1);assert.equal(syncs,1);
assert.deepEqual(confirmedEq,{preset:"custom",bands:"peak 1000 4 1 on",bypass:true},"EQ snapshots compare with the new state");
""")


def test_an_idle_page_makes_no_request_and_no_redraw():
    _check_node(r"""
for(let i=0;i<50;i++){status("r1");await settle()}
status(undefined);await settle();
assert.equal(fetches,0);assert.equal(syncs,0);assert.deepEqual(writes,[]);
status("r2");await settle();
assert.equal(fetches,1);assert.equal(syncs,0,"the same values draw nothing");assert.deepEqual(writes,[]);
""")


def test_a_drag_is_left_alone_and_catches_up_on_release():
    _check_node(r"""
emit("pointerdown",{target:bass,pointerId:7});
assert.equal(window.scControlHeld(bass),true);
server.strip_bass=3;status("r2");await settle();
assert.equal(fetches,0);assert.equal(bass.value,"0","a changed saved value would cancel the drag");
emit("pointerup",{target:bass,pointerId:7});await settle();
assert.equal(bass.value,"3");assert.equal(window.scControlHeld(bass),false);
// Released outside the window, or a list whose popup swallows the release: never stuck.
emit("pointerdown",{target:bass,pointerId:8});server.strip_bass=4;status("r3");await settle();
emit("window blur");await settle();assert.equal(bass.value,"4");
emit("pointerdown",{target:preset,pointerId:9});server.strip_bass=5;status("r4");await settle();
assert.equal(bass.value,"5");
""")


def test_a_drag_that_starts_while_the_answer_is_on_its_way_still_wins():
    _check_node(r"""
let open;gate=new Promise(done=>{open=done});
server.strip_bass=3;status("r2");await settle();assert.equal(fetches,1);
emit("pointerdown",{target:bass,pointerId:7});open();await settle();
assert.equal(bass.value,"0");
emit("pointerup",{target:bass,pointerId:7});await settle();assert.equal(bass.value,"3");
""")


def test_half_typed_text_stays_while_the_other_controls_follow():
    _check_node(r"""
document.activeElement=bands;bands.value="half ty";emit("input",{target:bands});writes.length=0;
server.eq_bands="theirs";server.compressor_preset="custom";
status("r2");await settle();status("r2");await settle();
assert.equal(bands.value,"half ty");assert.equal(preset.value,"custom");
assert.equal(fetches,1,"waiting for the typing to end does not poll");
emit("focusout",{target:bands});await settle();
assert.equal(bands.value,"theirs");assert.equal(fetches,2);
// Focus alone is not an edit: a control merely left focused still follows.
server.eq_bands="later";status("r3");await settle();assert.equal(bands.value,"later");
""")


def test_a_focused_list_may_be_open_so_it_catches_up_on_blur():
    _check_node(r"""
document.activeElement=preset;assert.equal(window.scControlHeld(preset),true);
server.compressor_preset="custom";server.strip_bass=3;
status("r2");await settle();status("r2");await settle();
assert.equal(preset.value,"off");assert.equal(bass.value,"3");assert.equal(fetches,1);
emit("focusout",{target:preset});await settle();
assert.equal(preset.value,"off","the window lost focus, not the list");
document.activeElement=null;emit("focusout",{target:preset});await settle();
assert.equal(preset.value,"custom");assert.equal(window.scControlHeld(preset),false);
// A mirror's list elsewhere on the page repaints when it is left.
syncs=0;emit("focusout",{target:preset});await settle();assert.equal(syncs,1);
""")


def test_an_answer_older_than_this_pages_own_save_is_never_shown():
    _check_node(r"""
let open;gate=new Promise(done=>{open=done});
server.strip_bass=3;status("r2");await settle();
hostSettingsRenders++;bass.value="6";server.strip_bass=6;writes.length=0; // our own save answered meanwhile
open();gate=null;await settle();
assert.equal(bass.value,"6");assert.deepEqual(writes,[]);assert.equal(fetches,2,"read again instead");
hostSettingsWrites=1;server.strip_bass=7;status("r3");await settle();
assert.equal(fetches,2,"not during a save");
hostSettingsWrites=0;status();await settle();assert.equal(bass.value,"7");
""")


def test_a_failed_read_waits_before_it_tries_again():
    _check_node(r"""
ok=false;server.strip_bass=3;status("r2");await settle();status("r2");await settle();
assert.equal(fetches,1);assert.equal(bass.value,"0");
ok=true;clock=10001;status("r2");await settle();assert.equal(bass.value,"3");
""")


def test_the_panel_mirror_left_focused_follows_unless_it_is_in_hand():
    from test_portal_audio_panel import _check_node as check_panel
    check_panel(r"""
const real=add("hostSetting-audio",{value:"dialogue"});let held=true;
window.scControlHeld=()=>held;
host.hidden=false;document.activeElement=profile;profile.value="night";window.scAudioTabSync();flush();
assert.equal(profile.value,"night","in hand");
held=false;window.scAudioTabSync();flush();assert.equal(profile.value,"dialogue");
""")


def test_status_notes_the_revision_even_while_a_transport_command_waits():
    note = SCRIPT.index("window.scNoteAudioRevision?.(raw.audio_revision)")
    start = SCRIPT.index("function applyStatus(d)")
    assert start < note < SCRIPT.index("if(busy)return true;", start)


def _another(key: str, now: object) -> object:
    """A valid stored value for *key* that reads back differently from *now*."""
    row = settings_catalog.HOST_CONTROLS[key]
    choices = settings_catalog._choices_for(key, row) if row["kind"] == "choice" else ()
    tries = {"eq_bands": [" | ".join(["peak 1000 4 1 on"] * 6)], "overrides": ["some show: audio=fr"]}.get(row["kind"], [
        not now if isinstance(now, bool) else None, *(value for _label, value in choices),
        *((now + step for step in (1, -1, 0.5, 10, 50)) if isinstance(now, (int, float)) else ()),
        "fr", 50000])
    for value in tries:
        try:
            _key, stored = settings_catalog.validate_host_setting(key, value)
        except ValueError:
            continue
        if settings_catalog.host_setting_values({key: stored, "portal_port_custom": True})[key] != now:
            return stored
    raise AssertionError(f"no other valid value found for {key}")


def test_the_revision_is_made_only_from_what_a_guest_may_read():
    base = settings_catalog.host_setting_values({})
    first = settings_catalog.audio_revision({})
    assert first == settings_catalog.audio_values_revision(base)
    assert settings_catalog.AUDIO_KEYS <= settings_catalog.SHARED_MEDIA_KEYS
    for key in base:
        stored = {key: _another(key, base[key]), "portal_port_custom": True}
        moved = settings_catalog.audio_revision(stored) != first
        assert moved is (key in settings_catalog.AUDIO_KEYS), key
        if moved:  # a guest could work out the same token from their own read
            assert settings_catalog.audio_revision(stored) == settings_catalog.audio_values_revision(
                portal_host_ops.settings_shared_read(stored)), key
    # A stored value the page never shows, or a private key, moves nothing.
    assert settings_catalog.audio_revision({"audio_gain": "private", "portal_pin": "1234"}) == first


def test_the_event_stream_wakes_for_a_new_revision():
    fields = source_scan.function("_event_key").node
    import ast
    assert "audio_revision" in {n.value for n in ast.walk(fields) if isinstance(n, ast.Constant)}
    assert "settings_catalog.audio_revision(host.cfg)" in pathlib.Path(
        portal.__file__).with_name("portal_status_view.py").read_text(encoding="utf-8")
