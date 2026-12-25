"""The browser shortcut map has one source; keyboard changes are guarded."""
from pathlib import Path
import json
import shutil
import os
import subprocess

import portal
import portal_commands
import shortcut_map


ROOT = Path(__file__).resolve().parents[1]


def test_single_source_maps_all_required_keys_to_the_browser():
    required = {" ", "ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown", "m", "n", "p", "?"}
    entries = json.loads(shortcut_map.browser_json())
    assert {entry["key"] for entry in entries} == required
    assert len({entry["action"] for entry in entries}) == len(entries)
    assert {item[0] for item in shortcut_map.desktop_labels()} == {
        "space", "Left", "Right", "Up", "Down", "m", "n", "p", "question",
    }
    html = portal._page().decode("utf-8")
    assert "__SC_SHORTCUTS__" not in html
    assert '"key":"ArrowLeft"' in html
    assert 'id="shortcutsHelp"' in html
    assert "showShortcutHelp()" in html


def test_web_key_handler_protects_inputs_focus_permissions_and_busy_state():
    html = portal._HTML
    # #2070: Space/Enter on a focused <summary> toggles its disclosure, never play/pause.
    # Both keydown handlers guard it; the room page also guards the local-preview
    # media elements first, so a focused <video>/<audio> never fires a shortcut (#4420).
    assert 'closest("input,textarea,select,button,summary,[contenteditable],[role=textbox],[role=slider]")' in html  # host maintenance
    assert 'closest("input,textarea,select,button,summary,video,audio,[contenteditable],[role=textbox],[role=slider]")' in html  # room page
    for guard in ("event.defaultPrevented", "event.repeat", "event.isComposing",
                  "event.ctrlKey", "event.metaKey", "event.altKey", "stalePage"):
        assert guard in html
    assert "if(!state||state.busy||!state.active)return null;" in html
    assert 'if(!state.can_seek||!Number.isFinite(state.duration)' in html
    assert 'if(state.volume==null||!Number.isFinite(volume))return null;' in html
    assert "event.preventDefault()" in html
    assert 'if(shortcut.action==="help")' in html
    assert "shortcutMap.get(key)" in html
    assert "typeof __SC_SHORTCUTS__" in html
    if shutil.which("node"):
        start = html.index("function shortcutCommand(")
        # Stop before the extra-transport wiring, which runs at page load and
        # needs the page scope; this harness exercises the pure function only.
        end = html.index("const extraTransportClient", start)
        function = html[start:end]
        runner = function + """
const good={active:true,busy:false,can_seek:true,duration:7500,volume:50};
const outputs=[
  shortcutCommand("seek_back",good,4,50),
  shortcutCommand("seek_forward",good,7495,50),
  shortcutCommand("volume_up",good,4,98),
  shortcutCommand("volume_down",good,4,1),
  shortcutCommand("mute",{...good,volume:null},4,50),
  shortcutCommand("seek_back",{...good,can_seek:false},4,50),
  shortcutCommand("next",{...good,busy:true},4,50),
  shortcutCommand("play_pause",good,4,50)
];
console.log(JSON.stringify(outputs));
"""
        x = subprocess.run(["node", "-e", runner], capture_output=True,
                           text=True, check=True, timeout=30)
        assert json.loads(x.stdout) == [
            {"action": "seek", "value": 0},
            {"action": "seek", "value": 7500},
            {"action": "volume", "value": 100},
            {"action": "volume", "value": 0},
            None, None, None, {"action": "play_pause"},
        ]


def test_browser_js_has_no_syntax_errors_when_node_is_available():
    if not shutil.which("node"):
        return
    html = portal._page().decode("utf-8")
    source = html.rsplit("<script>", 1)[1].split("</script>", 1)[0]
    import tempfile
    with tempfile.TemporaryDirectory() as directory:
        page = os.path.join(directory, "page.js")
        with open(page, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(source)
        # A file argument, not stdin: piping stdin to node hangs on Windows runners.
        result = subprocess.run(["node", "--check", page], capture_output=True, text=True,
                                timeout=30, stdin=subprocess.DEVNULL)
        assert result.returncode == 0, result.stderr


def test_mute_is_authorized_and_rejected_when_receiver_offline():
    from types import SimpleNamespace
    fence = portal_commands.CommandFence()
    session, revision, _ = fence.snapshot()
    call = []
    controller = SimpleNamespace(
        _closing=False, busy=False, device_state="PLAYING",
        _volume_control_available=lambda: True,
        _device=lambda: "", toggle_mute=lambda: call.append("mute"),
    )
    command = portal_commands.MutationEnvelope(
        client_id="guest", command_id="mute-1",
        expected_session_id=session, expected_revision=revision,
        action="mute", payload={},
    )
    result = portal_commands.run_mutation(controller, fence, command)
    assert result.command_id == "mute-1"
    assert call == ["mute"]
    controller.device_state = "OFFLINE"
    try:
        portal_commands.run_mutation(controller, fence, command)
    except portal_commands.CommandError as error:
        assert error.status == 409
    else:
        raise AssertionError("Offline receiver accepted mute")
    assert call == ["mute"]
    assert "mute" in portal_commands.ACTIONS


def test_configurable_jump_intervals_preserve_bounds_and_fixed_long_jumps():
    if not shutil.which("node"):
        return
    html = portal._HTML
    start = html.index("function shortcutCommand(")
    end = html.index("const extraTransportControls=", start)
    checks = r"""
const assert=require("node:assert/strict");
const state={active:true,busy:false,can_seek:true,duration:100,session_id:"a".repeat(32),revision:4};
const steps={back:5,forward:60};
assert.equal(shortcutCommand("seek_back",state,50,0,steps).value,45);
assert.equal(shortcutCommand("seek_forward",state,50,0,steps).value,100);
assert.equal(shortcutCommand("seek_back30",state,50,0,steps).value,20);
assert.equal(shortcutCommand("seek_forward30",state,50,0,steps).value,80);
assert.equal(shortcutCommand("seek_back",state,50,0,{back:-8}).value,40);
assert.equal(shortcutCommand("seek_forward",state,50,0,{forward:"60"}).value,60);
assert.equal(shortcutCommand("seek_forward",{...state,can_seek:false},50,0,steps),null);
// #9539: level and mute work with nothing playing; transport does not.
const idle={...state,active:false,volume:35};
assert.equal(shortcutCommand("mute",idle,0,35).action,"mute");
assert.equal(shortcutCommand("volume_up",idle,0,35).value,40);
assert.equal(shortcutCommand("mute",{...idle,volume:null},0,35),null);
assert.equal(shortcutCommand("play_pause",idle,0,35),null);
const command=extraTransportEnvelope("seek_back",state,50,0,steps);
assert.deepEqual(command.payload,{value:45});
assert.equal(command.expected_revision,4);
assert.equal(extraTransportEnvelope("seek_back",{...state,session_id:"bad"},50,0,steps),null);
"""
    result = subprocess.run(["node", "-e", html[start:end] + checks],
                            capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr


def test_browser_jump_settings_are_compact_named_and_explained():
    html = portal._HTML
    for ident in ("browserJumpBack", "browserJumpForward"):
        row = html.split(f'<label class="host-setting" for="{ident}">', 1)[1].split("</label>", 1)[0]
        assert f'aria-describedby="{ident}Help"' in row
        assert 'role="tooltip"' in row and "Why use it:" in row and "Default: 10 seconds" in row
        for step in (5, 10, 15, 20, 30, 60):
            assert f'<option value="{step}"' in row


def test_jump_preference_editor_updates_buttons_and_handles_storage_errors():
    if not shutil.which("node"):
        return
    html = portal._HTML
    start = html.index("function browserJumpSeconds(")
    helpers = html[start:html.index("const mediaActions=", start)]
    start = html.index('(()=>{\n  const status=$("browserJumpStatus");')
    editor = html[start:html.index('(()=>{\n  const box=$("lockControls");', start)]
    harness = r"""
const assert=require("node:assert/strict"),store={},nodes={},events={};
let blocked=false;
const $=id=>nodes[id]??=( {value:"",textContent:"",attrs:{},listeners:{},
  setAttribute(k,v){this.attrs[k]=v},addEventListener(k,f){this.listeners[k]=f}} );
const localStorage={getItem:k=>{if(blocked)throw Error("denied");return store[k]??null},
  setItem:(k,v)=>{if(blocked)throw Error("denied");store[k]=v}};
const window={addEventListener:(n,f)=>{events[n]=f}};
"""
    checks = r"""
assert.equal($("browserJumpBack").value,"10");
$("browserJumpBack").value="5";$("browserJumpBack").listeners.change();
$("browserJumpForward").value="20";$("browserJumpForward").listeners.change();
assert.equal(store.sc_jump_back,"5");
assert.equal($("seekForwardTen").attrs["aria-label"],"Seek forward 20 seconds");
store.sc_jump_back="15";events.storage({key:"sc_jump_back"});
assert.equal($("browserJumpBack").value,"15");
assert.equal($("seekBackTen").textContent,"\u221215 s");
store.sc_jump_back="invalid";events.storage({key:null});
assert.equal($("browserJumpBack").value,"10");
blocked=true;$("browserJumpForward").value="60";$("browserJumpForward").listeners.change();
assert.equal($("browserJumpForward").value,"10");
assert.match($("browserJumpStatus").textContent,/could not be saved/);
"""
    result = subprocess.run(["node", "-e", harness + helpers + editor + checks],
                            capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
