"""Guest-first portal UI semantics; pure source checks, no GUI or receiver."""
from __future__ import annotations

from html.parser import HTMLParser
import re
from types import SimpleNamespace

import portal


class RoomHTML(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.elements = []
        self.ids = []
        self.anchors = []
        self.text = []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        self.elements.append((tag, a))
        if "id" in a:
            self.ids.append(a["id"])
        if tag == "a" and a.get("href", "").startswith("#"):
            self.anchors.append(a["href"][1:])

    def handle_data(self, data):
        if data.strip():
            self.text.append(data.strip())


def room_html():
    parser = RoomHTML()
    parser.feed(portal._page().decode("utf-8"))
    return parser


def test_guest_navigation_has_unique_ids_and_real_targets():
    page = room_html()
    assert len(page.ids) == len(set(page.ids)), "Duplicate IDs break DOM event binding"
    assert set(page.anchors) <= set(page.ids)
    assert {"playback", "findPanel", "uploadCard", "queuePanel", "peoplePanel",
            "advancedPanel", "screensPanel"} <= set(page.anchors)


def test_join_explains_shared_controls_and_optional_house_pin():
    page = room_html()
    visible_text = " ".join(page.text)
    assert "Join the house" in visible_text
    assert "You only need a House PIN if one has been set" in visible_text
    assert "Everyone who joins can control playback" in visible_text
    assert "No app, account or cloud" in visible_text
    fields = {a["id"]: a for tag, a in page.elements if tag == "input" and "id" in a}
    assert fields["name"]["aria-describedby"] == "nameHint"
    assert fields["pin"]["aria-describedby"] == "pinHint"
    assert fields["pin"]["pattern"] == "[0-9]{6}"


def test_room_actions_have_touch_help_and_keep_existing_js_contract():
    page = room_html()
    text = portal._HTML
    assert text.count('class="help"') >= 6
    assert text.count("<summary>") >= 5
    assert "audio always goes into up next" in text.lower()
    assert "without stopping the currently playing item" in text
    assert 'id="uploadQueue" type="checkbox" checked' in text
    assert 'id="seek" type="range"' in text
    assert 'id="volume" type="range"' in text
    assert 'attr(button,"aria-label",labels[i])' in text
    assert 'set(button,"title",tips[i])' in text
    assert "Move this item one position later in the shared queue." in text
    assert "this is not the upload cancellation control." in text
    actions = {a["data-action"] for tag, a in page.elements if "data-action" in a}
    assert {"play_pause", "stop", "previous", "next"} == actions
    for required in ("people", "peers", "networkActivityRows", "activity", "findChips",
                     "findResults", "queue", "uploadButton", "cancelUpload",
                     "shortcutsHelp", "musicAutogain", "lockControls", "keepScreenOn"):
        assert required in page.ids
    assert 'function applyStatus(d)' in text
    assert 'function expireSession()' in text


def test_advanced_settings_are_visible_with_native_help_disclosure():
    page = room_html()
    assert ("section", {"id": "advancedPanel", "aria-labelledby": "roomSettingsHeading"}) in [
        (tag, {k: v for k, v in attrs.items() if k in ("id", "aria-labelledby")})
        for tag, attrs in page.elements if tag == "section" and attrs.get("id") == "advancedPanel"
    ]
    assert not any(tag == "details" and attrs.get("id") == "advancedPanel"
                   for tag, attrs in page.elements)
    text = portal._HTML
    assert text.count('<details class="help"><summary>') >= 5
    assert "@media(min-width:820px)" in text
    assert "@media(max-width:560px)" in text
    assert "[hidden]{display:none!important}" in text
    assert "position:sticky" in text
    assert "prefers-reduced-motion:reduce" in text


def test_portal_stays_local_and_unprivileged():
    page = room_html()
    assert not any(tag == "script" and "src" in attrs for tag, attrs in page.elements)
    assert not any(tag == "link" and attrs.get("rel") in ("stylesheet", "preload")
                   for tag, attrs in page.elements)
    assert 'post("/api/login"' in portal._HTML
    assert 'credentials:"same-origin"' in portal._HTML
    assert '"X-CSRF-Token":csrf' in portal._HTML


def test_upload_picker_has_actionable_disabled_state():
    """The initially disabled upload action has an accessible, useful explanation."""
    page = room_html()
    by_id = {attrs["id"]: (tag, attrs) for tag, attrs in page.elements if "id" in attrs}
    button_tag, button = by_id["uploadButton"]
    hint_tag, hint = by_id["uploadSelectionHint"]
    assert button_tag == "button" and "disabled" in button
    assert hint_tag == "p" and hint.get("class") == "field-hint"
    assert button.get("aria-describedby") == hint["id"]
    assert "Choose files" in " ".join(page.text)


def test_upload_button_state_transitions_in_headless_browser_js():
    """Exercise the actual browser handler without a GUI, network or file reads."""
    import shutil
    import subprocess
    import pytest

    if not shutil.which("node"):
        pytest.skip("Node.js is required for this browser-control regression")
    script = portal._HTML.split("<script>", 1)[1].split("</script>", 1)[0]
    start = script.index("function updateUploadControls(){")
    depth = 0
    for end in range(start, len(script)):
        if script[end] == "{":
            depth += 1
        elif script[end] == "}":
            depth -= 1
            if depth == 0:
                end += 1
                break
    controls = script[start:end]
    harness = r"""
const assert = require("node:assert/strict");
let uploading=false,pendingUpload=null,batchFiles=null,batchIndex=0,cancelUpload=false;
let shortcutState={receiver:"Living room TV"};
const el={
 uploadSelectionSummary:{},transferDestination:{},
 videoFile:{files:[],disabled:false,multiple:true},
 uploadQueue:{checked:true,disabled:false},
 uploadButton:{disabled:false,textContent:""},
 cancelUpload:{hidden:true,disabled:false},pauseUpload:{hidden:true,disabled:false}
};
const $=id=>el[id];
"""
    scenario = r"""
updateUploadControls();
assert.equal(el.uploadButton.disabled,true,"empty picker must disable upload");
el.videoFile.files=[{name:"video.mp4",size:100}];
updateUploadControls();
assert.equal(el.uploadButton.disabled,false);
assert.equal(el.uploadButton.textContent,"Upload and add");
el.uploadQueue.checked=false;
updateUploadControls();
assert.equal(el.uploadButton.textContent,"Upload and cast","video intent must be clear");
el.videoFile.files=[{name:"audio.mp3",size:100}];
updateUploadControls();
assert.equal(el.uploadQueue.checked,true,"audio always goes into Up Next");
assert.equal(el.uploadQueue.disabled,true);
assert.equal(el.uploadButton.textContent,"Upload and add");
el.videoFile.files=[{name:"audio.mp3",size:100},{name:"video.mp4",size:200}];
updateUploadControls();
assert.equal(el.uploadQueue.disabled,false,"mixed media must permit choosing video playback");
el.uploadQueue.checked=false;
updateUploadControls();
assert.equal(el.uploadButton.textContent,"Upload and cast");
batchFiles=el.videoFile.files;
batchIndex=0;
updateUploadControls();
assert.equal(el.uploadQueue.checked,false,"audio item must not overwrite batch intent");
batchFiles=null;
el.videoFile.files=[{name:"video.mp4",size:0}];
updateUploadControls();
assert.equal(el.uploadButton.disabled,true,"empty file must not start upload");
assert.ok(el.uploadSelectionSummary.textContent.includes("empty"));
el.videoFile.files=[{name:"video.mp4",size:100},{name:"notes.pdf",size:200}];
updateUploadControls();
assert.equal(el.uploadButton.disabled,true,"invalid batch must not partially start");
assert.ok(el.uploadSelectionSummary.textContent.includes("notes.pdf"));
el.videoFile.files=[{name:"movie.MKV",size:100}];
el.uploadQueue.checked=false;
updateUploadControls();
assert.equal(el.uploadButton.disabled,false);
assert.ok(el.uploadSelectionSummary.textContent.includes("Living room TV"));
assert.ok(el.uploadSelectionSummary.textContent.includes("movie.MKV"));
assert.equal(el.transferDestination.textContent,"Living room TV (requested)");
uploading=true;
updateUploadControls();
assert.equal(el.uploadButton.disabled,true,"in-flight upload cannot be started twice");
pendingUpload={name:"movie.MKV",received:40,size:100,queueOnly:false};
updateUploadControls();
assert.equal(el.pauseUpload.hidden,false,"pause is reachable during an active transfer");
assert.equal(el.cancelUpload.hidden,false);
assert.equal(el.uploadQueue.disabled,true,"do not change active upload intent");
uploading=false;
updateUploadControls();
assert.equal(el.pauseUpload.hidden,true);
assert.equal(el.cancelUpload.hidden,false,"paused upload can still be cancelled");
assert.equal(el.uploadButton.disabled,false);
assert.equal(el.uploadButton.textContent,"Resume movie.MKV (40%)");
assert.equal(el.videoFile.multiple,false,"resume selects the original file only");
pendingUpload.received=100;
updateUploadControls();
assert.equal(el.uploadButton.textContent,"Retry queue / playback request");
cancelUpload=true;
updateUploadControls();
assert.equal(el.cancelUpload.disabled,true,"a cancellation cannot be submitted twice");
pendingUpload=null;cancelUpload=false;el.videoFile.files=[];
updateUploadControls();
assert.equal(el.cancelUpload.hidden,true);
assert.equal(el.videoFile.multiple,true);
assert.equal(el.uploadButton.disabled,true);
"""
    subprocess.run(["node", "-"], input=harness + controls + scenario,
                   check=True, text=True, timeout=30)


def test_open_room_login_hides_pin_before_session_request():
    """No transient PIN requirement should be shown to a first-time open-room guest."""
    import shutil
    import subprocess
    import pytest

    script = portal._HTML.split("<script>", 1)[1].split("</script>", 1)[0]
    start = script.index("function configureOpenJoin(){")
    end = script.index('$("loginForm").addEventListener("submit",', start)
    setup = script[start:end]
    assert "if(!PIN_REQUIRED)configureOpenJoin();" in setup
    assert start < script.index("restoreSession().then(")
    if not shutil.which("node"):
        pytest.skip("Node.js required for the PIN-free join browser regression")
    harness = r"""
const assert = require("node:assert/strict");
function simulate(pinRequired){
  const PIN_REQUIRED=pinRequired;
  const elements={
    pinRow:{hidden:false},pin:{required:true,value:""},
    loginHint:{textContent:"PIN needed"},loginButton:{textContent:"Join"}
  };
  const $=id=>elements[id],loginButton=elements.loginButton;
"""
    finish = r"""
  return elements;
}
const open=simulate(false),locked=simulate(true);
assert.equal(open.pinRow.hidden,true);
assert.equal(open.pin.required,false);
assert.equal(open.loginButton.textContent,"Join");
assert.equal(locked.pinRow.hidden,false);
assert.equal(locked.pin.required,true);
assert.equal(locked.loginButton.textContent,"Join");
"""
    subprocess.run(["node", "-"], input=harness + setup + finish,
                   check=True, text=True, timeout=30)


def test_room_share_link_never_copies_a_pin_and_recovers_without_clipboard():
    """The guest shares only the local origin, even if URL carries query data."""
    import shutil
    import subprocess
    import pytest

    markup = portal._HTML
    for fragment in ('id="roomLinkText"', 'id="roomLinkCopy"',
                     'id="roomLinkHint"', 'id="roomLinkStatus" role="status"'):
        assert fragment in markup
    script = markup.split("<script>", 1)[1].split("</script>", 1)[0]
    start = script.index('const roomInviteLink=location.origin+"/";')
    end = script.index("async function post(", start)
    share = script[start:end]
    if not shutil.which("node"):
        pytest.skip("Node.js needed to test clipboard fallback")
    harness = r"""
const assert=require("node:assert/strict");
const location={origin:"http://192.168.1.10:4105",search:"?pin=123456",hash:"#secret"};
let copied=[],clicked;
const navigator={clipboard:{writeText:async value=>copied.push(value)}};
const fields={
 roomLinkText:{value:"",focused:false,selected:false,focus(){this.focused=true},select(){this.selected=true}},
 roomLinkCopy:{addEventListener(event,callback){assert.equal(event,"click");clicked=callback}},
 roomLinkStatus:{textContent:""}
};
const $=id=>fields[id];
"""
    checks = r"""
(async()=>{
  assert.equal(fields.roomLinkText.value,"http://192.168.1.10:4105/");
  await clicked();
  assert.deepEqual(copied,["http://192.168.1.10:4105/"]);
  assert.match(fields.roomLinkStatus.textContent,/copied/i);
  fields.roomLinkText.value="http://smoothcast.local/";
  await clicked();
  assert.equal(copied.at(-1),"http://smoothcast.local/");
  navigator.clipboard=null;
  await clicked();
  assert.equal(fields.roomLinkText.focused,true);
  assert.equal(fields.roomLinkText.selected,true);
  assert.match(fields.roomLinkStatus.textContent,/manually/i);
})().catch(error=>{console.error(error);process.exitCode=1});
"""
    subprocess.run(["node", "-"], input=harness + share + checks,
                   check=True, text=True, timeout=30)


def test_joined_room_and_open_expiry_return_focus_to_visible_content():
    """Headless browser focus regression for join/rejoin, not a real desktop."""
    import shutil
    import subprocess
    import pytest

    script = portal._HTML.split("<script>", 1)[1].split("</script>", 1)[0]

    def _fn(name):
        start = script.index(f"function {name}(")
        depth, i = 0, script.index("{", start)
        while True:
            depth += script[i] == "{"
            depth -= script[i] == "}"
            i += 1
            if depth == 0:
                return script[start:i]

    joined = _fn("showJoinedRoom")
    expired = _fn("expireSession")
    close_dialog = _fn("closeQueueAddDialog")
    profile_reset = _fn("resetProfileEdit")
    room_reset = _fn("resetRoomNameEdit")
    recovery = _fn("renderRecoveryStrip") + _fn("cancelRecoveryNotice")
    smart_reset = _fn("resetSmartUpload") + _fn("syncSmartUpload")
    assert 'id="queuePanel" aria-labelledby="queueHeading"' in portal._HTML
    assert 'class="room-heading"><h2 id="queueHeading" class="pane-title" tabindex="-1" title="' in portal._HTML
    assert 'id="queueHeading" tabindex="-1" class="sr-only"' not in portal._HTML
    assert portal._HTML.index('id="queueHeading"') < portal._HTML.index('id="queueAddToolbar"')
    assert portal._HTML.index('id="queueAddToolbar"') < portal._HTML.index('id="queueCount"') < portal._HTML.index('id="queueContribution"')
    assert '">Queue</h2>' in portal._HTML
    assert portal._HTML.index('id="queue"') < portal._HTML.index('id="selectVisibleQueue"')
    assert 'id="homeHeading" class="pane-title" tabindex="-1"' in portal._HTML
    if not shutil.which("node"):
        pytest.skip("Node.js required to test focus transitions")
    harness = r"""
const assert=require("node:assert/strict");
const elements={dashboard:{hidden:true},uploadCard:{hidden:true},saveRoomName:{disabled:true},
 saveDisplayName:{disabled:true},profileStatus:{textContent:"Saving"},
 roomNameStatus:{textContent:"Saving"},roomRenameLink:{hidden:false},roomNameForm:{hidden:false},
 homeHeading:{focusCount:0,focus(){this.focusCount++}},
 login:{hidden:true},loginButton:{disabled:false},
 pin:{focusCount:0,focus(){this.focusCount++}},
 name:{focusCount:0,focus(){this.focusCount++}},
 errorDash:{textContent:""},error:{textContent:""},recoveryStrip:{hidden:false},
 queueAddDialog:{open:true,closes:0,close(){this.open=false;this.closes++}}};
const $=id=>elements[id];
const location={hash:""};
const window={};
const loginButton=elements.loginButton;
let csrf="paired",shortcutState={},statusFailures=3,uploading=false,activeUploadController=null,roomRenameEdit={session:"paired"};
let playhead=null,playheadTimer=null,transportRollback={},forgotLive=0;
let recoveryNoticeTimer=setTimeout(()=>{throw Error("expired recovery callback")},1000),
    recoveryNoticeEpoch=0,recoveryNoticeReason="busy",recoveryNoticeError="retrying";
function stopPlayhead(){}
function forgetLiveSnapshot(){forgotLive++}
const pendingControls={clear(){}};const roomEvents={stop(){}};
function syncRemoteWakeLock(){}
function resetUploadBatch(){}
function showError(id,msg){$(id).textContent=msg}
let smartTransfer={id:"previous-upload"},smartPaused=false,smartShareMode=false,smartRunning=false;
Object.assign(elements,{smartUploadFiles:{value:"file",files:[]},smartUploadProgress:{value:60},
 smartUploadStatus:{textContent:"Uploading"},smartUploadStart:{disabled:false,textContent:"Resume"},
 smartUploadPause:{hidden:false},smartUploadForget:{hidden:false}});
"""
    scenario = r"""
showJoinedRoom();
assert.equal(elements.homeHeading.focusCount,1);
assert.equal(elements.dashboard.hidden,false);
showJoinedRoom();
assert.equal(elements.homeHeading.focusCount,1,"polls must not steal focus");
const PIN_REQUIRED=false;
expireSession();
assert.equal(elements.queueAddDialog.open,false);
assert.equal(elements.queueAddDialog.closes,1);
assert.equal(elements.name.focusCount,1);
assert.equal(elements.pin.focusCount,0);
assert.match(elements.error.textContent,/name to rejoin/);
assert.equal(elements.login.hidden,false);
assert.equal(elements.dashboard.hidden,true);
assert.equal(forgotLive,1,"an expired session forgets the cached Live card");
assert.equal(transportRollback,null);
assert.equal(elements.recoveryStrip.hidden,true);
assert.equal(recoveryNoticeTimer,null);
assert.equal(recoveryNoticeEpoch,1);
assert.equal(recoveryNoticeReason,"");
assert.equal(recoveryNoticeError,"");
assert.equal(smartTransfer,null);
assert.equal(smartPaused,true);
assert.equal(elements.smartUploadFiles.value,"");
assert.equal(elements.smartUploadProgress.value,0);
assert.equal(elements.smartUploadStart.disabled,true);
assert.equal(elements.smartUploadForget.hidden,true);
"""
    subprocess.run(["node", "-"], input=harness + joined + expired + close_dialog + profile_reset + room_reset + recovery + smart_reset + scenario,
                   check=True, text=True, timeout=30)


def test_stale_tab_rejoins_silently_after_a_server_restart_but_not_after_an_expiry():
    """An update restarts the portal and drops sessions; a joined tab must not ask again (#2279)."""
    import shutil
    import subprocess
    import pytest

    script = portal._HTML.split("<script>", 1)[1].split("</script>", 1)[0]

    def _fn(name, prefix="function"):
        start = script.index(f"{prefix} {name}(")
        depth, i = 0, script.index("{", start)
        while True:
            depth += script[i] == "{"
            depth -= script[i] == "}"
            i += 1
            if depth == 0:
                return script[start:i]

    if not shutil.which("node"):
        pytest.skip("Node.js required to run the page script")
    harness = r"""
const assert=require("node:assert/strict");
let projectSessionEnded=0;const window={scProjectSessionEnded(){projectSessionEnded++}};
let csrf="old",rejoining=false,roomSnapshotEpoch="aaaa",PIN_REQUIRED=false,storage={sc_name:"Gill"};
const localStorage={getItem:k=>storage[k]??null,setItem:(k,v)=>{storage[k]=v}};
const elements={};const $=id=>elements[id]||(elements[id]={hidden:true,value:"",textContent:""});
const entered=[];let probeEpoch="bbbb",probeOk=false,loginBody=null,probeStatus=401,probeFailure=false;
function enterRoom(d){csrf=d.csrf;entered.push(d.participant.name)}
function matchingBuild(){return true}
async function post(path,body){loginBody=[path,body];return {csrf:"new",participant:{name:body.name}}}
function reloadForChangedBuild(){return false}
async function fetchSession(){
  if(probeFailure)throw Error("offline");
  return {response:{ok:probeOk,status:probeOk?200:probeStatus},data:probeOk?
    {ok:true,csrf:"retained",participant:{name:"Gill"},stream_epoch:probeEpoch}:{stream_epoch:probeEpoch}};
}
"""
    scenario = r"""
(async()=>{
  assert.equal(rejoinName(),"Gill");
  assert.equal(await rejoinAfterRestart("Gill"),true,"a new server epoch is a restart");
  assert.equal(projectSessionEnded,1,"a room session ending clears the saved project state");
  assert.deepEqual(entered,["Gill"]);
  assert.deepEqual(loginBody,["/api/login",{pin:"",name:"Gill"}]);
  assert.equal(csrf,"new");
  csrf="old";probeEpoch="aaaa";entered.length=0;
  assert.equal(await rejoinAfterRestart("Gill"),false,"same epoch is an expiry or revoke: ask again");
  assert.equal(csrf,"old");assert.deepEqual(entered,[]);
  probeEpoch="bbbb";PIN_REQUIRED=true;
  assert.equal(rejoinName(),"","a PIN room never rejoins silently");
  loginBody=null;entered.length=0;probeOk=true;
  assert.equal(await rejoinAfterRestart(""),true,"PIN room can resume an existing valid cookie");
  assert.equal(csrf,"retained");assert.deepEqual(entered,["Gill"]);assert.equal(loginBody,null);
  probeOk=false;csrf="old";entered.length=0;
  assert.equal(await rejoinAfterRestart("Gill"),false,"PIN room never silently logs in again");
  assert.equal(loginBody,null);assert.equal(csrf,"old");
  probeStatus=503;
  assert.equal(await rejoinAfterRestart(""),null,"transient server failure is not an expiry");
  assert.equal(csrf,"old");
  probeFailure=true;
  assert.equal(await rejoinAfterRestart(""),null,"transport failure is not an expiry");
  assert.equal(csrf,"old");assert.equal(rejoining,false);
  probeFailure=false;probeStatus=401;
  PIN_REQUIRED=false;probeEpoch="";
  assert.equal(await rejoinAfterRestart("Gill"),null,"missing epoch is not proof of restart");
  probeEpoch="bbbb";storage.sc_name="";
  assert.equal(rejoinName(),"","no saved name: nothing to rejoin with");
  assert.equal(await rejoinAfterRestart(""),false);
  assert.equal(loginBody,null);
})().catch(error=>{console.error(error);process.exitCode=1});
"""
    subprocess.run(["node", "-"], input=harness + _fn("rejoinName") + _fn("rejoinAfterRestart", "async function") + scenario,
                   check=True, text=True, timeout=30)



def test_fresh_load_retries_a_restarting_server_behind_the_splash_then_gives_up():
    """A transient outage must not be interpreted as expired membership (#3155)."""
    import re
    import shutil
    import subprocess
    import pytest

    script = portal._HTML.split("<script>", 1)[1].split("</script>", 1)[0]
    start = script.index("async function restoreSession(")
    depth, i = 0, script.index("{", start)
    while True:
        depth += script[i] == "{"
        depth -= script[i] == "}"
        i += 1
        if depth == 0:
            break
    restore = script[start:i]
    delays = re.search(r"const SESSION_RESTORE_RETRY_MS=(\[[^\]]*\]);", script).group(1)
    if not shutil.which("node"):
        pytest.skip("Node.js required to run the page script")
    harness = "const SESSION_RESTORE_RETRY_MS=" + delays + ";\n" + r"""
const assert=require("node:assert/strict");
let replies=[],calls=0,lastRestoreEpoch="";const waited=[],entered=[];
function setTimeout(fn,ms){waited.push(ms);fn()}
function reloadForChangedBuild(){return false}
function matchingBuild(){return true}
function enterRoom(d){entered.push(d.participant)}
async function fetchSession(){calls++;const r=replies.shift();if(r==="down")throw new TypeError("Failed to fetch");return {response:r,data:await r.json()}}
const reply=(status,body)=>({status,ok:status>=200&&status<300,json:async()=>body});
"""
    scenario = r"""
(async()=>{
  replies=["down",reply(502,null),reply(200,{ok:true,csrf:"c",participant:"Gill"})];
  assert.equal(await restoreSession(),true,"the session survives a restart that ends within the budget");
  assert.deepEqual(entered,["Gill"]);assert.deepEqual(waited,[500,1000]);
  calls=0;waited.length=0;replies=[reply(401,{ok:false})];
  assert.equal(await restoreSession(),false,"a real 401 shows the panel at once");
  assert.equal(calls,1);assert.deepEqual(waited,[]);
  calls=0;replies=Array(20).fill("down");
  assert.equal(await restoreSession(),null,"a server that stays down is not a membership denial");
  assert.equal(calls,5,"bounded: no request storm");
  assert.ok(waited.reduce((a,b)=>a+b,0)<8000,"bounded backoff per retry cycle");
  calls=0;replies=Array(5).fill({status:200,ok:true,json:async()=>{throw new SyntaxError("bad")}});
  assert.equal(await restoreSession(),null,"malformed answers never prove loss of room access");
  assert.equal(calls,5);
})().catch(error=>{console.error(error);process.exitCode=1});
"""
    subprocess.run(["node", "-"], input=harness + restore + scenario, check=True, text=True, timeout=30)

def test_update_notice_focuses_recovery_action():
    """A stale remote offers recovery in the existing version control, not a popup."""
    text = portal._HTML
    start = text.index("function showUpdateNotice(){")
    end = text.index("function matchingBuild(", start)
    notice = text[start:end]
    assert 'notice.hidden=true' in notice
    assert 'btn.dataset.pageRollPending="1"' in notice
    assert 'if(chooserWasOpen)document.getElementById("updateBtn")?.focus?.({preventScroll:true})' in notice
    assert 'document.getElementById("updateNotice").hidden=false' not in notice


def test_mesh_panel_uses_shared_semantic_theme_instead_of_dark_literals():
    """Network-status badges remain legible in light/dark/high-contrast themes."""
    import re
    import portal_mesh_panel

    panel = portal_mesh_panel.panel_html()
    css = panel.split("<style>", 1)[1].split("</style>", 1)[0]
    assert not re.search(r"#[0-9a-fA-F]{3,8}\b", css)
    for token in ("--line", "--accent", "--focus", "--muted",
                  "--danger", "--border", "--dim"):
        assert f"var({token})" in css
    assert 'id="meshConn" class="conn" role="status" aria-live="polite"' in panel
    assert 'id="meshTargets" aria-label="Playback targets"' in panel


def test_screen_panel_is_reachable_and_uses_guest_safe_explanations():
    """Assembled room markup includes the screen panel, not only the base HTML."""
    from portal_screen_page import panel_html

    page = room_html()
    assert "screensPanel" in page.ids
    assert "screensPanel" in page.anchors
    assert '#dashboard>#screensPanel' not in portal._HTML
    assert '#dashboard>#meshPanel' in portal._HTML
    assert '#dashboard>#castEntry' in portal._HTML

    panel = panel_html()
    assert 'aria-labelledby="screensPanelHeading"' in panel
    assert "House PIN only if one has been set" in panel
    assert "Stop this screen without stopping the host TV" in panel
    assert "command received; checking its state." in panel
    assert 'play.setAttribute("aria-label","Play selected queue item on "+sc.name)' in panel
    assert 'toggle.setAttribute("aria-label",(sc.state==="paused"?"Resume":"Pause")+" playback on "+sc.name)' in panel
    assert 'stop.setAttribute("aria-label","Stop playback on "+sc.name)' in panel


def test_play_pause_button_explains_actual_state_without_replacing_dom():
    """Headless browser test: shared playback action is always unambiguous."""
    import shutil
    import subprocess
    import pytest

    script = portal._HTML.split("<script>", 1)[1].split("</script>", 1)[0]
    start = script.index("function playbackToggleCopy(state){")
    end = script.index("function showJoinedRoom(){", start)
    controls = script[start:end]
    assert 'renderPlaybackToggle(s.state)' in script
    if not shutil.which("node"):
        pytest.skip("Node.js required for playback button regression")
    harness = r"""
const assert=require("node:assert/strict");
let labels=[];
const button={
  textContent:"Play / pause",title:"",
  getAttribute(key){assert.equal(key,"aria-label");return this.ariaLabel},
  setAttribute(key,value){assert.equal(key,"aria-label");this.ariaLabel=value;labels.push(value)}
};
const document={querySelector(selector){
  assert.equal(selector,'[data-action="play_pause"]');
  return button;
}};
"""
    checks = r"""
renderPlaybackToggle("PLAYING");
assert.equal(button.textContent,"Pause");
assert.match(button.ariaLabel,/Pause playback.*for everyone/);
renderPlaybackToggle("BUFFERING");
assert.equal(button.textContent,"Pause");
renderPlaybackToggle("PAUSED");
assert.equal(button.textContent,"Resume");
assert.match(button.title,/Resume playback.*for everyone/);
renderPlaybackToggle("IDLE");
assert.equal(button.textContent,"Play / pause");
assert.match(button.ariaLabel,/Toggle playback/);
assert.equal(labels.length,3,"buffering and playing share the same label; do not rewrite it");
"""
    subprocess.run(["node", "-"], input=harness + controls + checks,
                   check=True, text=True, timeout=30)


def test_clear_up_next_requires_confirmation_before_shared_mutation():
    """No destructive queue command on a stray tap or cancelled confirmation."""
    import shutil
    import subprocess
    import pytest

    script = portal._HTML.split("<script>", 1)[1].split("</script>", 1)[0]
    start = script.index("function confirmClearQueue(){")
    end = script.index('document.querySelectorAll("[data-action]")', start)
    actions = script[start:end]
    assert 'void act("queue_clear")' in actions
    if not shutil.which("node"):
        pytest.skip("Node.js is required to test the shared queue confirmation")
    harness = r"""
const assert=require("node:assert/strict");
let queueState=[],calls=[],prompts=[],allow=false,click;
const window={confirm(message){prompts.push(message);return allow}};
const $=id=>({
  addEventListener(name,handler){
    assert.equal(id,"clearQueue");
    assert.equal(name,"click");
    click=handler;
  }
});
function act(action){calls.push(action)}
"""
    scenarios = r"""
click();
assert.equal(calls.length,0);
assert.equal(prompts.length,0,"empty queue must never prompt");
queueState=[{id:"one"},{id:"two"}];
click();
assert.equal(calls.length,0,"cancelled dialog must never send a command");
assert.match(prompts.at(-1),/2 waiting items.*for everyone/);
assert.match(prompts.at(-1),/does not stop what is currently playing/);
allow=true;
click();
assert.deepEqual(calls,["queue_clear"]);
"""
    subprocess.run(["node", "-"], input=harness + actions + scenarios,
                   check=True, text=True, timeout=30)


def test_browser_screen_help_and_available_controls_for_touch_guests():
    """Disclose screen-only effects and disable commands with no available target."""
    import shutil
    import subprocess
    import pytest
    from portal_screen_page import panel_html

    panel = panel_html()
    assert "How to use and control browser screens" in panel
    assert "<details class=\"help\"><summary>" in panel
    assert "not the main room TV" in panel
    assert "until it reconnects" in panel
    assert 'toggle.disabled=!sc.item||!sc.ready' in panel
    assert 'stop.disabled=!sc.item||!sc.ready' in panel
    assert 'choice[key]=pick.value;' in panel
    assert 'updateScreenPlayButton(play,pick,!!screenById.get(key)?.ready)' in panel
    assert 'function makeScreenRow(sc)' in panel
    assert 'function updateScreenRow(li,sc)' in panel

    script = panel.split("<script>", 1)[1].split("</script>", 1)[0]
    start = script.index("function updateScreenPlayButton(")
    end = script.index("const label=", start)
    fn = script[start:end]
    if not shutil.which("node"):
        pytest.skip("Node.js is required to test browser screen selection")
    harness = r"""
const assert=require("node:assert/strict");
const play={disabled:false},pick={value:""};
updateScreenPlayButton(play,pick,true);
assert.equal(play.disabled,true,"no item selected");
pick.value="queue-1";
updateScreenPlayButton(play,pick,true);
assert.equal(play.disabled,false,"reachable screen with a selected item");
updateScreenPlayButton(play,pick,false);
assert.equal(play.disabled,true,"unreachable screen cannot play");
pick.value="";
updateScreenPlayButton(play,pick,true);
assert.equal(play.disabled,true,"cleared selection cannot play");
"""
    subprocess.run(["node", "-"], input=fn + harness, check=True, text=True, timeout=30)


def test_mesh_network_help_defines_target_states_without_cast_permissions():
    """The read-only mesh panel explains node/receiver meaning on touch and keyboard."""
    from portal_mesh_panel import panel_html

    panel = panel_html()
    assert '<details class="help"><summary>What do the network devices and target states mean?</summary>' in panel
    assert "Devices</strong> are SmoothCast computers" in panel
    assert "Primary</strong> is the node coordinating the mesh" in panel
    assert "Reported ready</strong> means" in panel
    assert "Reported in use</strong> means" in panel
    assert "Can't be reached</strong> means" in panel
    assert "It does not cast, claim receivers or upload files" in panel
    assert 'id="meshConn" class="conn" role="status" aria-live="polite"' in panel


def test_network_navigation_is_available_even_without_remote_mesh():
    """Local activity remains accessible while remote target links are gated."""
    import shutil
    import subprocess
    import pytest
    from portal_mesh_panel import panel_html

    page = room_html()
    assert "meshNavLink" in page.ids and "meshPanel" in page.ids
    assert "meshPanel" in page.anchors
    from test_portal_pane_contract import room_nav_links

    mesh = [(attrs, label) for attrs, label, _ in room_nav_links(portal._HTML)
            if attrs.get("href") == "#meshPanel"]
    assert len(mesh) == 1
    assert mesh[0][0].get("id") == "meshNavLink"
    assert mesh[0][1] == "Mesh"
    assert "hidden" not in mesh[0][0]
    panel = panel_html()
    assert 'panel.hidden=false;showNetworkNavigation(true)' in panel
    assert 'panel.hidden=true;showNetworkNavigation(false)' in panel
    script = panel.split("<script>", 1)[1].split("</script>", 1)[0]
    start = script.index("function showNetworkNavigation(visible){")
    end = script.index("const $=id=>", start)
    fn = script[start:end]
    if not shutil.which("node"):
        pytest.skip("Node.js required for conditional navigation test")
    harness = r"""
const assert=require("node:assert/strict");
const queueLink={hidden:true};
const document={getElementById(id){assert.equal(id,"queueMeshLink");return queueLink}};
let navLink={hidden:true};
showNetworkNavigation(true);
assert.equal(navLink.hidden,false);
assert.equal(queueLink.hidden,false);
showNetworkNavigation(false);
assert.equal(navLink.hidden,false);
assert.equal(queueLink.hidden,true);
navLink=null;
assert.doesNotThrow(()=>showNetworkNavigation(true));
"""
    subprocess.run(["node", "-"], input=fn + harness, check=True, text=True, timeout=30)


def test_optional_panels_are_dashboard_children_and_not_login_siblings():
    """The actual served page must place dynamic sections inside the room grid."""
    from html.parser import HTMLParser

    class Parents(HTMLParser):
        void = {"area", "base", "br", "col", "embed", "hr", "img", "input",
                "link", "meta", "param", "source", "track", "wbr"}

        def __init__(self):
            super().__init__()
            self.stack = []
            self.parents = {}

        def handle_starttag(self, tag, attrs):
            attrs = dict(attrs)
            element_id = attrs.get("id")
            if element_id:
                self.parents[element_id] = self.stack[-1][1] if self.stack else None
            if tag not in self.void:
                self.stack.append((tag, element_id))

        def handle_endtag(self, tag):
            for index in range(len(self.stack) - 1, -1, -1):
                if self.stack[index][0] == tag:
                    del self.stack[index:]
                    break

    document = Parents()
    document.feed(portal._page().decode("utf-8"))
    assert document.parents["screensPanel"] == "meshPanel"
    assert document.parents["meshPanel"] == "dashboard"
    assert document.parents["meshDetails"] == "meshPanel"
    assert document.parents["localLivePanel"] == "meshPanel"
    assert document.parents["shortcutsHelp"] is None
    # The contribution workspace is a visual grouping, never a separate room pane.
    assert document.parents["queuePanel"] == "dashboard"
    assert document.parents["queueManagement"] == "queuePanel"
    assert document.parents["queueContribution"] == "queuePanel"
    assert document.parents["uploadCard"] == "queueContribution"
    assert document.parents["linkAcquisition"] == "queueContribution"
    assert document.parents["videoFile"] == "uploadCard"
    assert document.parents["queueTransferDiagnostics"] == "uploadCard"
    assert document.parents["transferJourney"] == "queueTransferDiagnostics"
    assert document.parents["linkForm"] == "linkAcquisition"
    assert document.parents["login"] is None  # main has no id; login is outside dashboard
    assert '#dashboard>#screensPanel' not in portal._HTML
    assert '#dashboard>#meshPanel' in portal._HTML


def test_mesh_retry_timer_is_cancelled_on_room_exit_and_tab_resume():
    """A hidden room must not retain an old 30s backoff for the next guest."""
    import shutil
    import subprocess
    import pytest
    from portal_mesh_panel import panel_html

    panel = panel_html()
    assert "cancelMeshRetry();backoff=3000;close();started=false" in panel
    assert "else{clearTimeout(hiddenTimer);if(!es){cancelMeshRetry();boot()}else{syncHeartbeat();syncProfiles()}}" in panel
    script = panel.split("<script>", 1)[1].split("</script>", 1)[0]
    start = script.index("function cancelMeshRetry(){")
    end = script.index("async function boot(){", start)
    functions = script[start:end]
    if not shutil.which("node"):
        pytest.skip("Node.js required for timer lifecycle regression")
    harness = r"""
const assert = require("node:assert/strict");
let retry = null,backoff=3000,tid=0;
const meshRandom=()=>0;
const document={hidden:false};
const scheduled=new Map(),cancellations=[];
function setTimeout(callback,ms){const id=++tid;scheduled.set(id,{callback,ms});return id}
function clearTimeout(id){cancellations.push(id);scheduled.delete(id)}
function boot(){}
schedule();
const first=retry;
assert.equal(scheduled.get(first).ms,3000);
schedule();
const second=retry;
assert.equal(scheduled.has(first),false);
assert.equal(scheduled.get(second).ms,6000);
cancelMeshRetry();
assert.equal(retry,null);
assert.equal(scheduled.size,0);
assert.equal(cancellations.includes(second),true);
cancelMeshRetry();
assert.equal(scheduled.size,0,"cancelling twice must be harmless");
backoff=3000;
schedule();
assert.equal(scheduled.get(retry).ms,3000,"rejoining starts with short retry delay");
document.hidden=true;
schedule();
assert.equal(retry,null,"a hidden tab never keeps a retry timer");
assert.equal(scheduled.size,0);
"""
    subprocess.run(["node", "-"], input=functions + harness,
                   check=True, text=True, timeout=30)


def test_open_join_shows_authoritative_identity_and_change_name_link():
    """Joined identity comes from server responses, never unsaved name input."""
    import shutil
    import subprocess
    import pytest

    page = room_html()
    assert "joinedAs" in page.ids
    assert "nameForm" in page.ids and "nameForm" in page.anchors
    assert '<a href="#nameForm">Change my display name</a>' in portal._HTML
    script = portal._HTML.split("<script>", 1)[1].split("</script>", 1)[0]
    # Login, session resume and the post-restart rejoin all enter through enterRoom (#2279).
    assert 'showJoinedName(d.participant.name);' in script
    assert script.count("enterRoom(") >= 4
    assert 'feedback.textContent="Display name updated."' in script
    start = script.index("function showJoinedName(value){")
    end = script.index("function configureOpenJoin(){", start)
    helper = script[start:end]
    if not shutil.which("node"):
        pytest.skip("Node.js required to verify the joined-name rendering")
    harness = r"""
const assert=require("node:assert/strict");
const joinedAs={textContent:"",set innerHTML(_){throw Error("must not inject markup")}};
const $=id=>{assert.equal(id,"joinedAs");return joinedAs};
"""
    scenarios = r"""
showJoinedName("Sam");
assert.equal(joinedAs.textContent,"Joined as Sam");
showJoinedName("  Alice  ");
assert.equal(joinedAs.textContent,"Joined as Alice");
showJoinedName("");
assert.equal(joinedAs.textContent,"Joined as Guest");
showJoinedName("<img src=x onerror=alert(1)>");
assert.equal(joinedAs.textContent,"Joined as <img src=x onerror=alert(1)>");
"""
    subprocess.run(["node", "-"], input=harness + helper + scenarios,
                   check=True, text=True, timeout=30)


def test_invite_and_home_logo_are_outside_login_and_dashboard():
    """#592: the invite (QR + link) and the S home logo are usable before and after joining."""
    from html.parser import HTMLParser

    class Parents(HTMLParser):
        void = {"meta", "input", "img", "br", "link", "source", "path"}

        def __init__(self):
            super().__init__()
            self.stack, self.ancestors, self.attrs = [], {}, {}

        def handle_starttag(self, tag, attrs):
            attrs = dict(attrs)
            if attrs.get("id"):
                self.ancestors[attrs["id"]] = [i for _, i in self.stack if i]
                self.attrs[attrs["id"]] = attrs
            if tag not in self.void:
                self.stack.append((tag, attrs.get("id")))

        def handle_endtag(self, tag):
            for index in range(len(self.stack) - 1, -1, -1):
                if self.stack[index][0] == tag:
                    del self.stack[index:]
                    break

    html = portal._page().decode("utf-8")
    page = Parents()
    page.feed(html)
    for element in ("roomInvite", "inviteQr", "roomLinkText", "roomLinkCopy", "homeLogo"):
        assert html.count(f'id="{element}"') == 1
        assert "login" not in page.ancestors[element]
        assert "dashboard" not in page.ancestors[element]
    assert "roomInvite" in page.ancestors["roomLinkText"]
    assert {"homePanel", "playback"} <= set(page.ancestors["homeInviteSlot"])
    assert html.index('id="homeHeading"') < html.index('id="homeInviteSlot"')
    logo = page.attrs["homeLogo"]
    assert logo["href"] == "#roomTop" and logo["aria-label"] == "SmoothCast home"
    assert 'id="roomTop" tabindex="-1"' in html
    assert page.attrs["inviteQr"]["alt"] and "hidden" in page.attrs["inviteQr"]
    assert "src" not in page.attrs["inviteQr"]  # assigned by script after handlers
    assert "same Wi-Fi" in html[html.index('id="inviteHow"'):][:200]


def test_invite_qr_registers_handlers_before_loading_and_falls_back_to_the_link():
    import shutil
    import subprocess
    import pytest

    if not shutil.which("node"):
        pytest.skip("node required")
    script = portal._HTML.split("<script>", 1)[1].split("</script>", 1)[0]
    start = script.index("// Ticket 592")
    block = script[start:script.index("})();", start) + 5]
    harness = r"""
const assert=require("node:assert/strict");
const log=[],handlers={};
const img={hidden:true,addEventListener(n,f){log.push("on:"+n);handlers[n]=f},
  removeAttribute(n){delete this._src},
  set src(v){log.push("src");this._src=v},get src(){return this._src}};
const fallback={hidden:true},link={value:""},copy={},hint={};
const $=id=>({inviteQr:img,inviteQrFallback:fallback,roomLinkText:link,roomLinkCopy:copy,roomLinkHint:hint})[id];
let poll,requests=0,reply={url:"http://smoothcast.local/",direct_url:"http://192.168.1.5:8080/"};
const document={hidden:false,addEventListener(){}},window={addEventListener(){}};
const setInterval=f=>{poll=f};
const fetch=async(path,opts)=>{requests++;assert.equal(path,"/join-info.json");assert.equal(opts.cache,"no-store");
  return {ok:!!reply,json:async()=>reply}};
(async()=>{
  eval(BLOCK);
  await new Promise(setImmediate);
  assert.deepEqual(log.slice(0,3),["on:load","on:error","src"]);
  assert.equal(link.value,reply.url);assert.equal(copy.disabled,false);
  assert.equal(img.src,"/join-qr.png?url="+encodeURIComponent(reply.url));
  assert.match(hint.textContent,/192\.168\.1\.5:8080/);
  handlers.load();assert.equal(img.hidden,false);
  await poll();assert.equal(log.filter(x=>x==="src").length,1);
  reply={url:"http://192.168.1.5:8081/",direct_url:"http://192.168.1.5:8081/"};
  await poll();assert.equal(link.value,reply.url);assert.equal(img.hidden,true);
  assert.equal(img.src,"/join-qr.png?url="+encodeURIComponent(reply.url));
  handlers.error();assert.equal(fallback.hidden,false);assert.equal(img.src,undefined);
  await poll();handlers.load();assert.equal(img.hidden,false);
  document.hidden=true;const before=requests;await poll();assert.equal(requests,before);
  document.hidden=false;const confirmed=link.value,qr=img.src;
  reply=null;await poll();
  assert.equal(link.value,confirmed);assert.equal(copy.disabled,true);assert.equal(img.hidden,false);
  assert.equal(img.src,qr);assert.match(hint.textContent,/Last confirmed/);
  reply={url:confirmed,direct_url:confirmed};await poll();
  assert.equal(copy.disabled,false);assert.equal(img.src,qr);assert.equal(img.hidden,false);
  reply={url:null,direct_url:null};await poll();assert.match(hint.textContent,/No LAN/);
  assert.equal(link.value,"");assert.equal(copy.disabled,true);assert.equal(img.hidden,true);
})().catch(error=>{console.error(error);process.exitCode=1});
"""
    run = subprocess.run(["node", "-"], input=harness.replace("BLOCK", repr(block)),
                         capture_output=True, text=True, timeout=30)
    assert run.returncode == 0, run.stderr


def test_guest_visible_text_uses_plain_words():
    """#599: everyday guest text says 'TV or speaker', 'SmoothCast computer' and
    'download'. Precise diagnostic terms live only behind Technical details,
    More and the mesh/network panels."""
    import re
    from html.parser import HTMLParser

    exempt = {"transferTech", "advancedPanel", "meshPanel", "audioPanel", "networkActivity", "shortcutsHelp"}

    class Visible(HTMLParser):
        void = {"meta", "input", "img", "br", "link", "source", "path", "hr"}

        def __init__(self):
            super().__init__()
            self.stack, self.text, self.skip = [], [], 0

        def handle_starttag(self, tag, attrs):
            attrs = dict(attrs)
            skip = attrs.get("id") in exempt or tag in ("script", "style")
            if not self.skip and not skip:
                self.text += [attrs[k] for k in ("title", "aria-label", "placeholder", "alt")
                              if attrs.get(k) and attrs.get("id") != "scVersion"]
            if tag not in self.void:
                self.stack.append(skip)
                self.skip += skip

        def handle_endtag(self, tag):
            if self.stack:
                self.skip -= self.stack.pop()

        def handle_data(self, data):
            if not self.skip and data.strip():
                self.text.append(data.strip())

    page = Visible()
    page.feed(portal._page().decode("utf-8"))
    jargon = re.compile(r"\b(receivers?|hosts?|acquisitions?|acquire|worker|chunk|offset|advertised)\b", re.I)
    offenders = [text for text in page.text if jargon.search(text)]
    assert offenders == []
    html = portal._page().decode("utf-8")
    # Assert the disclosure semantics, not the order or exact set of attributes.
    details = [attrs for tag, attrs in room_html().elements
               if tag == "details" and attrs.get("id") == "transferTech"]
    assert len(details) == 1
    assert "tech-details" in details[0].get("class", "").split()
    assert "open" not in details[0]  # collapsed by default, regardless of attribute order
    assert re.search(r'<details\b[^>]*\bid="transferTech"[^>]*>\s*'
                     r'<summary(?:\s[^>]*)?>\s*Technical details\s*</summary>', html)


def test_mesh_stream_rows_show_total_runtime_even_without_a_position():
    import portal_mesh_panel

    html = portal_mesh_panel.panel_html()
    assert '"Total runtime "+timing(item.duration)' in html
    assert "h?h+" in html  # long films show hours rather than 125:30


def test_mesh_stream_rows_advance_a_playing_position_between_receiver_polls():
    import portal_mesh_panel

    html = portal_mesh_panel.panel_html()
    assert "item.observed_age_ms" in html or "observed_age_ms" in html
    assert 'if(item.state==="PLAYING")' in html and "setInterval" in html


def test_select_controls_meet_the_touch_target_size_used_by_buttons_and_inputs():
    """#558: the activity filter was an 18px sliver; every select now has a 44px target."""
    html = portal._HTML
    assert "select{font:inherit;min-height:44px;" in html
    assert 'id="activityFilter"' in html and html.count("<select") == html.count("</select>")


def test_tiny_buttons_keep_a_44px_touch_target():
    """#709/#319: queue toolbar, find and library buttons were 32px on phones."""
    assert ".tiny{min-height:44px;" in portal._HTML
    assert ".tiny{min-height:32px" not in portal._HTML


def test_front_page_contribution_links_reuse_existing_controls():
    page = room_html()
    by_id = {a["id"]: (tag, a) for tag, a in page.elements if "id" in a}
    assert by_id["openUploadEntry"][0] == "button"
    assert by_id["openUploadEntry"][1]["aria-controls"] == "queueAddDialog"
    for entry, target in (("queueAddNext", "uploadCard"),
                          ("openLinkAcquisition", "linkAcquisition"),
                          ("openFindEntry", "findPanel")):
        assert by_id[entry][0] == "a"
        assert by_id[entry][1]["href"] == "#" + target
    assert page.ids.count("videoFile") == 1
    assert page.ids.count("linkInput") == 1
    assert page.ids.count("findInput") == 1
    assert 'aria-labelledby="contributeHeading"' in portal._HTML


def test_incoming_transfer_updates_reuse_rows_and_remove_only_finished_items():
    import shutil
    import subprocess
    import pytest
    if not shutil.which("node"):
        pytest.skip("Node is needed for the browser contract")
    source = portal._HTML
    start = source.index("let queueLinkJobs=[]")
    end = source.index("function playbackFeedback", start)
    harness = r"""
const assert=require("node:assert/strict");
let made=0, moves=0;
class Node{
  constructor(){this.children=[];this.dataset={};this.textContent="";this.hidden=false;this.max=1;this.value=0;this.className=""}
  get firstChild(){return this.children[0]||null}
  append(...nodes){for(const n of nodes){n.parent=this;this.children.push(n)}}
  replaceChildren(...nodes){this.children=[];this.append(...nodes)}
  setAttribute(){}
  addEventListener(){}
  getAttribute(){return null}
  hasAttribute(name){return name==="value"&&this.value!==undefined}
  removeAttribute(name){if(name==="value")this.value=undefined}
  querySelectorAll(){return this.children.filter(n=>n.className.includes("pinned"))}
  querySelector(){return null}
  insertBefore(n,b){moves++;if(n.parent)n.remove();n.parent=this;this.children.splice(b?this.children.indexOf(b):this.children.length,0,n)}
  remove(){const p=this.parent;if(p){p.children.splice(p.children.indexOf(this),1);this.parent=null}}
}
const queueElement=new Node(),document={createElement(){made++;return new Node()}};
// Model the new persistent header as well as the existing queue DOM.
// The badge counts attribute writes: an unchanged repaint must write nothing (MutationObserver loop class, #4041).
let badgeWrites=0;
class Badge extends Node{
  get hidden(){return this._hidden}set hidden(v){badgeWrites++;this._hidden=v}
  get title(){return this._title||""}set title(v){badgeWrites++;this._title=v}
}
const header=new Map(["barTransfers","barTransferCount","barTransferProgress"].map(id=>[id,id==="barTransfers"?new Badge():new Node()]));
const $=id=>header.get(id)||null;
const monitorText=(id,text)=>{const node=$(id);if(node)node.textContent=String(text)};
const requestAnimationFrame=f=>{f();return 0};
const mediaKindLabel=x=>x||"",fileUnits=x=>String(x);
const meterTransfer=()=>({rate:null,elapsed:0}),transferLine=()=>"",clock=x=>String(x),performance={now:()=>0};
let cancelUpload=false,batchTotal=0;
"""
    scenario = r"""
const a={id:"a",title:"Film",intent:"cast",stage:"receiving",received:0,size:100};
const b={...a,id:"b",title:"Second",intent:"queue"};
const q=queueElement;
renderRoomTransfers({room_transfers:[a,b]});
const first=q.children[0],second=q.children[1],count=made,initialMoves=moves;
const facts=first.children[3].children[0],progressCell=facts.children[1];
assert.equal(first.children[1].firstChild.textContent,"Uploading 0%");
assert.equal($("barTransfers").hidden,false);
assert.equal($("barTransferCount").textContent,"2 ↑");
assert.equal($("barTransferProgress").textContent,"0%");
const writes=badgeWrites;
renderRoomTransfers({room_transfers:[a,b]});
assert.equal(badgeWrites,writes,"an unchanged repaint must not rewrite the header badge");
renderRoomTransfers({room_transfers:[{...a,received:60,stage:"receiving"},b]});
assert.equal(made,count);assert.equal(moves,initialMoves);
assert.equal(q.children[0],first);assert.equal(first.children[2].value,60);
assert.equal(first.children[3].children[0],facts);
assert.equal(facts.children[1],progressCell);
assert.match(progressCell.children[1].textContent,/60%/);
assert.equal(first.children[1].firstChild.textContent,"Uploading 60%");
assert.equal($("barTransferProgress").textContent,"30%");
renderRoomTransfers({room_transfers:[b]});
assert.equal(q.children[0],second);assert.equal(q.children.length,1);assert.equal(made,count);
// An optimistic local row shows at once and is replaced by the server row with the same public transfer id (#1812).
const cid="c".repeat(24);
setLocalUploads([{name:"Local.mp4",size:50}]);
assert.equal(q.children.length,2);assert.equal(q.children[1].children[1].firstChild.textContent,"Waiting");
localUploadProgress("transfer",25,50,"",cid);
assert.equal(q.children[1].children[1].firstChild.textContent,"Uploading 50%");
renderRoomTransfers({room_transfers:[b,{...a,id:cid,title:"Local.mp4",size:50,received:30}]});
assert.equal(q.children.length,2);
// A same-named server row with a different id is another upload: both rows stay.
renderRoomTransfers({room_transfers:[b,{...a,id:"d".repeat(24),title:"Local.mp4",size:50,received:30}]});
assert.equal(q.children.length,3);
// Now-playing row is pinned first with its own chip.
renderRoomTransfers({room_transfers:[],active:true,title:"Playing film",state:"BUFFERING",receiver:"TV"});
assert.equal(q.children[0].children[1].firstChild.textContent,"Buffering");
renderRoomTransfers({room_transfers:[]});localUploadProgress("choose",0,0,"");
assert.equal(q.children.length,0);
assert.equal($("barTransfers").hidden,true);
"""
    subprocess.run(["node", "-"], input=harness + source[start:end] + scenario,
                   text=True, check=True, timeout=30)


def test_upload_sender_progress_is_throttled_but_final_progress_is_immediate():
    import shutil
    import subprocess
    import pytest
    if not shutil.which("node"):
        pytest.skip("Node is needed for the browser contract")
    source = portal._HTML
    start = source.index("function uploadTransport(")
    end = source.index("async function uploadRequest(", start)
    harness = r"""
const assert=require("node:assert/strict");
let now=0,xhr,paints=[];
const performance={now:()=>now},monitorText=(id,text)=>paints.push([id,text]),fileUnits=String;
class XMLHttpRequest{
  constructor(){xhr=this;this.upload={};this.status=200;this.responseText="{}"}
  open(){}setRequestHeader(){}send(){}getResponseHeader(){return null}
}
"""
    scenario = r"""
(async()=>{
  const pending=uploadTransport("/chunk",{method:"PUT",headers:{},body:{size:1000},signal:new AbortController().signal});
  for(let n=0;n<100;n++){now=n;xhr.upload.onprogress({loaded:n,total:1000,lengthComputable:true})}
  assert.equal(paints.length,1);
  now=100;xhr.upload.onprogress({loaded:500,total:1000,lengthComputable:true});
  assert.equal(paints.length,2);
  now=101;xhr.upload.onprogress({loaded:1000,total:1000,lengthComputable:true});
  assert.equal(paints.length,4);
  assert.match(paints[2][1],/not yet confirmed/);assert.match(paints[3][1],/waiting for host storage/);
  xhr.onload();assert.equal((await pending).ok,true);
})().catch(error=>{console.error(error);process.exitCode=1});
"""
    subprocess.run(["node", "-"], input=harness + source[start:end] + scenario,
                   text=True, check=True, timeout=30)


def test_home_is_media_first_without_duplicate_receiver_card():
    """Home combines playback and casting; secondary blades keep their controls."""
    page = room_html()
    assert "homeTarget" not in page.ids
    assert "homeNowPlaying" not in page.ids
    assert "quickQueueUpload" not in page.ids
    assert "Add to Up Next" in page.text
    assert ("button", {"id": "homeAddToggle", "aria-controls": "homeActions"}) in [
        (tag, {k: v for k, v in attrs.items() if k in ("id", "aria-controls")})
        for tag, attrs in page.elements if attrs.get("id") == "homeAddToggle"
    ]
    for name in ("homePanel", "playback", "uploadCastNow", "homeAddToggle", "identifyExternal",
                 "queue", "queueCount", "homePeople", "roomInvite",
                 "advancedPanel", "localLivePanel", "homeYoutube", "homeMagnet"):
        assert name in page.ids
    assert ("details", {"id": "castEntry", "class": "home-card help"}) in page.elements
    assert any(tag == "details" and attrs.get("class") == "home-card"
               for tag, attrs in page.elements)


def test_home_uses_only_one_queue_and_transfer_projection():
    source = portal._HTML
    assert "function renderHomeQueue(" not in source
    assert 'id="homeQueue"' not in source
    assert 'id="homeIncomingRows"' not in source
    assert source.count('id="queue"') == 1
    assert source.count('id="queueIncomingRows"') == 1


def test_web_fine_transport_buttons_use_authoritative_fences():
    page = room_html()
    for ident in ("seekBackTen", "seekForwardTen", "toggleMute"):
        assert any(tag == "button" and attrs.get("id") == ident and "disabled" in attrs
                   for tag, attrs in page.elements)
    text = portal._HTML
    # The fine transport renders from the same authoritative status the render just stored:
    # nothing between storing it and rendering may replace either (other renders may sit there).
    stored = text.split("shortcutState=s;", 1)
    assert len(stored) == 2 and "renderExtraTransport(s)" in stored[1]
    between = stored[1].split("renderExtraTransport(s)", 1)[0]
    assert len(between) < 200, between
    assert not re.search(r"(?<![=!<>])\b(?:s|shortcutState)\s*=(?!=)", between), between
    assert "expected_session_id:state.session_id,expected_revision:state.revision" in text
    assert "void act(transportAction,undefined,envelope)" in text


def test_web_chapter_jump_uses_the_fenced_seek_envelope():
    page = room_html()
    assert any(tag == "select" and attrs.get("id") == "chapterJump" and "disabled" in attrs
               for tag, attrs in page.elements)
    text = portal._HTML
    assert "renderChapters(state)" in text
    assert 'void act("seek",undefined,{client_id:extraTransportClient' in text
    assert "expected_session_id:state.session_id,expected_revision:state.revision,payload:{value:start}" in text


def test_web_current_media_details_include_receiver_reported_size():
    text = portal._HTML
    assert 'typeof s.media_size==="string"&&s.media_size' in text
    assert 'parts.join(" · ")' in text
    state = {"queue": []}
    handler = SimpleNamespace(server=SimpleNamespace(
        status_peek=lambda: (None, state), uploads=None, link_jobs=None,
        mesh_acquisition_activity=None, room=SimpleNamespace(seq=1),
    ))
    baseline = portal._Handler._event_key(handler)
    for field, value in (("length_label", "01:23"),
                         ("media_size", "512 MB"),
                         ("media_details", "1920 × 1080 · H.264")):
        state[field] = value
        assert portal._Handler._event_key(handler) != baseline, field
        state.pop(field)


def test_extra_transport_envelope_bounds_and_capabilities():
    import shutil
    import subprocess
    import pytest

    if not shutil.which("node"):
        pytest.skip("Node.js unavailable")
    script = portal._HTML
    start = script.index("function shortcutCommand(")
    end = script.index("const extraTransportControls=", start)
    source = script[start:end]
    checks = r"""
const assert=require("node:assert/strict");
const state={session_id:"a".repeat(32),revision:7,active:true,busy:false,can_seek:true,duration:120,volume:40};
let command=extraTransportEnvelope("seek_back",state,3,40);
assert.equal(command.payload.value,0);
assert.equal(command.expected_revision,7);
assert.equal(command.expected_session_id,state.session_id);
assert.equal(extraTransportEnvelope("seek_forward",state,115,40).payload.value,120);
assert.deepEqual(extraTransportEnvelope("mute",state,0,40).payload,{});
assert.equal(extraTransportEnvelope("seek_forward",{...state,can_seek:false},10,40),null);
assert.equal(extraTransportEnvelope("mute",{...state,volume:null},0,0),null);
assert.equal(extraTransportEnvelope("seek_back",{...state,busy:true},10,40),null);
assert.equal(extraTransportEnvelope("seek_back",{...state,session_id:"bad"},10,40),null);
assert.equal(extraTransportEnvelope("seek_back",state,NaN,40),null);
assert.equal(extraTransportEnvelope("seek_back30",state,50,40).payload.value,20);
assert.equal(extraTransportEnvelope("seek_back30",state,10,40).payload.value,0);
assert.equal(extraTransportEnvelope("seek_forward30",state,50,40).payload.value,80);
assert.equal(extraTransportEnvelope("seek_forward30",state,100,40).payload.value,120);
assert.equal(extraTransportEnvelope("seek_forward30",state,50,40).action,"seek");
assert.equal(extraTransportEnvelope("seek_forward30",{...state,can_seek:false},10,40),null);
assert.equal(extraTransportEnvelope("seek_back30",{...state,busy:true},50,40),null);
assert.equal(extraTransportEnvelope("seek_back30",{...state,session_id:"bad"},50,40),null);
"""
    result = subprocess.run(["node", "-e", source + checks], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_web_skip_thirty_buttons_are_wired_to_fenced_seek():
    text = portal._HTML
    for ident, action in (("seekBackThirty", "seek_back30"), ("seekForwardThirty", "seek_forward30")):
        assert f'["{ident}","{action}"]' in text
        assert f'make("{ident}"' in text
    assert "Seek back 30 seconds" in text and "Seek forward 30 seconds" in text
    from actions import BY_ID
    assert BY_ID["seek"].web == ("seek",)  # buttons reuse the fenced seek command


def test_empty_states_tell_new_guests_what_to_do_next():
    source = portal._page().decode("utf-8")
    up_next = "Queue is empty. Add media above."
    # The static markup and the JS renderer must agree so the text never flickers.
    assert source.count(up_next) == 2
    assert "Nothing in Up Next yet" not in source
    assert 'id="idleHint"' in source
    # The idle hint must not say "choose something" while the receiver is unusable.
    hide_rule = source.split('$("idleHint");if(h)h.hidden=', 1)[1].split("}", 1)[0]
    for state in ("OFFLINE", "ERROR", "UNKNOWN", "EXTERNAL"):
        assert f'"{state}"' in hide_rule
    assert "No other SmoothCast computers found on this network yet." in source
    assert "Nearby-computer discovery is unavailable on this network. This room still works." in source



def test_home_workspace_preserves_all_media_actions_and_queue():
    """One responsive workspace, no duplicated media controllers."""
    page = room_html()
    classes = {attrs.get("class") for _, attrs in page.elements}
    assert {"home-workspace", "home-player-column"} <= classes
    assert {"uploadCastNow", "homeChooseScreen", "homeAddToggle", "identifyExternal", "subtitlesOpen",
            "homeUpload", "homeYoutube", "homeMagnet", "homeFind", "queuePanel",
            "linkAcquisition", "uploadCard", "queueIncomingPanel", "playback"} <= set(page.ids)
    assert len(page.ids) == len(set(page.ids))
    assert set(page.anchors) <= set(page.ids)


def test_glance_queue_uses_authoritative_total_and_skips_unchanged_writes():
    import shutil
    import subprocess
    import pytest

    if not shutil.which("node"):
        pytest.skip("Node.js required for glance regression")
    script = portal._HTML.split("<script>", 1)[1].split("</script>", 1)[0]
    start = script.index("function renderGlanceQueue(")
    depth, end = 0, script.index("{", start)
    for end in range(end, len(script)):  # slice exactly the function, whatever follows it
        depth += (script[end] == "{") - (script[end] == "}")
        if depth == 0:
            end += 1
            break
    harness = r"""
const assert=require("node:assert/strict");
let text="",label="",writes=0;
const link={
  get textContent(){return text},
  set textContent(v){text=v;writes++},
  getAttribute(k){assert.equal(k,"aria-label");return label},
  setAttribute(k,v){assert.equal(k,"aria-label");label=v;writes++}
};
const $=id=>id==="glanceQueue"?link:null;
"""
    checks = r"""
renderGlanceQueue([{title:"Film A"},{title:"Film B"}],101);
assert.equal(text,"Film A · +100 more");
assert.match(label,/100 more waiting/);
assert.equal(writes,2);
renderGlanceQueue([{title:"Film A"},{title:"Film B"}],101);
assert.equal(writes,2,"unchanged snapshot must not cause DOM writes");
renderGlanceQueue([{title:"Film B"}],1);
assert.equal(text,"Film B");assert.equal(writes,4);
renderGlanceQueue([],0);
assert.equal(text,"Nothing waiting");assert.equal(writes,6);
"""
    subprocess.run(["node", "-"], input=harness + script[start:end] + checks,
                   check=True, text=True, timeout=30)


def test_network_activity_updates_only_changed_visible_fields():
    """Read-only receiver rows need no private network identifiers or DOM rebuild."""
    import shutil
    import subprocess
    import pytest

    if not shutil.which("node"):
        pytest.skip("Node.js required for network activity regression")
    source = portal._HTML
    start = source.index("let networkActivityKey=null;")
    end = source.index("function renderSharedQueue(s)", start)
    harness = r"""
const assert=require("node:assert/strict");
let writes=0,created=0,structural=0;
class Element {
  constructor(tag){this.tagName=tag;this.children=[];this.parent=null;this._text="";created++}
  get textContent(){return this._text}
  set textContent(value){this._text=value;writes++}
  get lastElementChild(){return this.children.at(-1)}
  append(...nodes){for(const node of nodes){node.parent=this;this.children.push(node);structural++}}
  replaceChildren(...nodes){this.children=[];structural++;this.append(...nodes)}
  replaceWith(node){const parent=this.parent;parent.children[parent.children.indexOf(this)]=node;node.parent=parent;structural++}
  remove(){this.parent.children.splice(this.parent.children.indexOf(this),1);structural++}
}
const list=new Element("ul"),summary=new Element("p");
const $=id=>id==="networkActivityRows"?list:summary;
const document={createElement:tag=>new Element(tag)};
const clock=x=>String(Math.floor(x));
"""
    scenario = r"""
const streams=Array.from({length:32},(_,i)=>({title:"Film "+i,receiver:"Screen "+i,
  protocol:"Google Cast",state:"PLAYING",position:10.1,duration:100,is_local:i===0}));
renderNetworkActivity(streams);
assert.equal(list.children.length,32);
assert.equal(summary.textContent,"32 active streams on reachable receivers");
const original=list.children.slice();
writes=created=structural=0;
renderNetworkActivity(streams.map(s=>({...s,position:10.9})));
assert.equal(writes,0);assert.equal(created,0);assert.equal(structural,0);
renderNetworkActivity(streams.map((s,i)=>i===12?{...s,position:11.2}:s));
assert.equal(writes,1);assert.equal(created,0);assert.equal(structural,0);
assert.equal(list.children[12].children[2].textContent,"Screen 12 · Google Cast · PLAYING · 11 / 100");
assert.deepEqual(list.children,original);
renderNetworkActivity([streams[1],{...streams[0],state:"PAUSED",position:null}]);
assert.equal(list.children.length,2);
assert.equal(list.children[0].children[0].textContent,"Film 1");
assert.equal(list.children[1].children[2].textContent,"Screen 0 · Google Cast · PAUSED · This SmoothCast");
renderNetworkActivity([]);
assert.equal(list.children.length,1);
assert.match(list.children[0].textContent,/Unreachable receivers are omitted/);
renderNetworkActivity([streams[0]]);
assert.equal(list.children.length,1);
assert.equal(list.children[0].children[0].textContent,"Film 0");
assert.equal(summary.textContent,"1 active stream on reachable receivers");
"""
    subprocess.run(["node", "-"], input=harness + source[start:end] + scenario,
                   check=True, text=True, timeout=30)


def test_room_activity_does_not_rewrite_unchanged_timestamps():
    import shutil
    import subprocess
    import pytest

    if not shutil.which("node"):
        pytest.skip("Node.js required for room activity regression")
    source = portal._HTML
    start = source.index("function renderRoom(room){")
    end = source.index('$("activityFilter").addEventListener', start)
    harness = r"""
const assert=require("node:assert/strict");
let writes=0,relative="just now",lastRoom=null,participantRenderKey=null;
const activityLines=new Map(),window={};
class Node {
  constructor(){this.children=[];this.dataset={};this._text="";this._title=""}
  get textContent(){return this._text}
  set textContent(v){writes++;this._text=v}
  get title(){return this._title}
  set title(v){writes++;this._title=v}
  get firstChild(){return this.children[0]}
  append(...nodes){this.children.push(...nodes)}
  replaceChildren(){this.children=[]}
  insertBefore(node,before){this.children.splice(before?this.children.indexOf(before):this.children.length,0,node)}
}
const nodes={people:new Node(),activity:new Node(),activityFilter:{value:"all"},activityEmpty:{}};
const $=id=>nodes[id];
const document={createElement:()=>new Node()};
const renderRoomIdentity=()=>{},renderGlance=()=>{},renderHomePeople=()=>{},renderRoomPanel=()=>{};
const activityMatches=()=>true,describe=()=>"Guest joined",ago=()=>relative;
"""
    scenario = r"""
const room={participants:[],activity:[{seq:1,at:1000}]};
renderRoom(room);
const line=nodes.activity.children[0],time=line.firstChild;
assert.equal(time.textContent,"just now");
writes=0;
renderRoom(room);
assert.equal(writes,0);
relative="1 min ago";
renderRoom(room);
assert.equal(writes,1);assert.equal(time.textContent,"1 min ago");
assert.equal(nodes.activity.children[0],line);
"""
    subprocess.run(["node", "-"], input=harness + source[start:end] + scenario,
                   check=True, text=True, timeout=30)


def test_focused_chapter_picker_rejects_stale_session_choices():
    import shutil
    import subprocess
    import pytest

    if not shutil.which("node"):
        pytest.skip("Node.js required for chapter regression")
    source = portal._HTML
    start = source.index("function renderChapters(state){")
    end = source.index("for(const [id,action] of extraTransportControls)", start)
    harness = r"""
const assert=require("node:assert/strict");
let writes=0,created=0,handler,shortcutState,busy=false,stalePage=false,csrf="token";
const extraTransportClient="client";let extraTransportSequence=0;
const calls=[],act=(...args)=>calls.push(args);
const document={activeElement:null,createElement:()=>{created++;return {}}};
const row={hidden:true};
const pick={dataset:{},options:[],disabled:true,selectedIndex:-1,
  set textContent(v){this.options=[];writes++},
  append(o){this.options.push(o)},
  get value(){return this.options[this.selectedIndex]?.value??""},
  addEventListener(type,fn){handler=fn}};
// Only chapter controls exist in this fixture. Audio-track registration must
// not replace the chapter change listener on the simulated select element.
const $=id=>id==="chapterRow"?row:id==="chapterJump"?pick:null;
const clock=String,shortcutCommand=(action,state)=>state.active&&state.can_seek&&!state.busy;
"""
    scenario = r"""
const a={active:true,can_seek:true,session_id:"a".repeat(32),revision:1,position:10,
 chapters:[{start:0,title:"Intro"},{start:20,title:"Part two"}]};
shortcutState=a;renderChapters(a);
assert.equal(created,2);assert.equal(pick.selectedIndex,0);assert.equal(pick.disabled,false);
document.activeElement=pick;pick.selectedIndex=1;
created=writes=0;renderChapters({...a,position:2});
assert.equal(pick.selectedIndex,1);assert.equal(created,0);assert.equal(writes,0);
handler();assert.equal(calls.length,1);assert.equal(calls[0][2].payload.value,20);
const b={...a,session_id:"b".repeat(32),revision:2,chapters:[{start:0,title:"New intro"},{start:90,title:"New part"}]};
shortcutState=b;handler();assert.equal(calls.length,1,"stale selection must not seek the new session");
renderChapters(b);
assert.equal(pick.options[1].value,"90");assert.equal(pick.selectedIndex,0);
pick.selectedIndex=1;handler();assert.equal(calls.length,2);assert.equal(calls[1][2].payload.value,90);
assert.equal(calls[1][2].expected_session_id,b.session_id);
shortcutState={...b,busy:true};renderChapters(shortcutState);assert.equal(pick.disabled,true);
handler();assert.equal(calls.length,2);
shortcutState={...b,active:false};renderChapters(shortcutState);
assert.equal(row.hidden,true);assert.equal(pick.options.length,0);handler();assert.equal(calls.length,2);
"""
    subprocess.run(["node", "-"], input=harness + source[start:end] + scenario,
                   check=True, text=True, timeout=30)


def test_peer_discovery_ignores_heartbeat_only_changes():
    import shutil
    import subprocess
    import pytest

    if not shutil.which("node"):
        pytest.skip("Node.js required for peer discovery regression")
    source = portal._HTML
    start = source.index("let peerRenderKey=null;")
    end = source.index("function activityMatches(", start)
    harness = r"""
const assert=require("node:assert/strict");
let writes=0,reads=0,allocations=0;
const document={activeElement:null,createElement:tag=>new Node(tag),
  createTextNode:text=>({textContent:text,tagName:"#text"})};
class Node {
  constructor(tag){this.tagName=tag;this._children=[];this._text="";this.parent=null;this.href="";
    this.dataset=new Proxy({}, {set(target,k,v){writes++;target[k]=v;return true}});allocations++}
  get children(){reads++;return this._children.filter(n=>n.tagName!=="#text")}
  get firstElementChild(){return this.children[0]||null}
  get textContent(){return this._text+this._children.map(n=>n.textContent).join("")}
  set textContent(v){writes++;this._text=v;this._children=[]}
  getAttribute(k){return this[k]||null}
  replaceChildren(...nodes){writes++;this._text="";this._children=nodes;for(const n of nodes)n.parent=this}
  insertBefore(node,before){writes++;if(node.parent)node.remove();const i=before?this._children.indexOf(before):this._children.length;this._children.splice(i,0,node);node.parent=this}
  remove(){writes++;this.parent._children.splice(this.parent._children.indexOf(this),1);this.parent=null}
  contains(node){return this===node||this._children.some(n=>n===node||n.contains?.(node))}
  focus(){document.activeElement=this}
}
const list=new Node("ul"),$=()=>list;
"""
    scenario = r"""
const peers=Array.from({length:32},(_,i)=>({id:"peer-"+String(i).padStart(3,"0"),name:"Node "+i,
  compatible:true,url:"http://node"+i+".local/",age:0}));
renderPeers(peers,true);
assert.equal(list.children.length,32);
const link=list.children[3].firstElementChild;document.activeElement=link;
reads=writes=allocations=0;
for(let i=1;i<=20;i++)renderPeers(peers.map(p=>({...p,age:i})),true);
assert.equal(reads,0);assert.equal(writes,0);assert.equal(allocations,0);
assert.equal(document.activeElement,link);
const changed=peers.map((p,i)=>i===3?{...p,url:"http://new.local/"}:p);
renderPeers(changed,true);
assert.equal(list.children[3].firstElementChild,link);assert.equal(link.href,"http://new.local/");
renderPeers(changed.map((p,i)=>i===3?{...p,compatible:false}:p),true);
assert.equal(list.children[3].firstElementChild,null);
assert.match(list.children[3].textContent,/incompatible version/);
renderPeers(changed,true);
assert.equal(list.children[3].firstElementChild.href,"http://new.local/");
renderPeers([changed[1],{...changed[0],name:changed[1].name}],true);
assert.equal(list.children.length,2);
assert.match(list.children[0].firstElementChild.textContent,/Node 1 · /);
renderPeers([],false);
assert.match(list.firstElementChild.textContent,/discovery is unavailable/);
renderPeers([],true);
assert.match(list.firstElementChild.textContent,/No other SmoothCast computers/);
"""
    subprocess.run(["node", "-"], input=harness + source[start:end] + scenario,
                   check=True, text=True, timeout=30)


def test_invite_moves_below_room_title_without_recreating_qr_or_link():
    """Joined and pre-join screens share one invitation element."""
    import shutil
    import subprocess

    import pytest

    if not shutil.which("node"):
        pytest.skip("node required")
    script = portal._HTML.split("<script>", 1)[1].split("</script>", 1)[0]
    start = script.index("// Move, never clone, the invite")
    block = script[start:script.index("})();", start) + 5]
    harness = r"""
const assert = require("node:assert/strict");
let observer, moves = 0;
const original = {copyHandler:()=>{}, qr:{src:"/join-qr.png"}};
const dash = {hidden:true,before(node){
  moves++;node.parentNode=null;node.nextElementSibling=this;
}};
const slot = {appendChild(node){
  moves++;node.parentNode=this;node.nextElementSibling=null;
}};
original.nextElementSibling=dash;
const $=id=>({dashboard:dash,roomInvite:original,homeInviteSlot:slot})[id];
class MutationObserver {
  constructor(callback){observer=callback}
  observe(node,options){assert.equal(node,dash);assert.deepEqual(options.attributeFilter,["hidden"])}
}
"""
    checks = r"""
assert.equal(moves,0);
dash.hidden=false;observer();
assert.equal(original.parentNode,slot);
assert.equal(original.qr.src,"/join-qr.png");
observer();assert.equal(moves,1);
dash.hidden=true;observer();
assert.equal(original.nextElementSibling,dash);
assert.equal(moves,2);
dash.hidden=false;observer();
assert.equal(original.parentNode,slot);
assert.equal(moves,3);
"""
    subprocess.run(["node", "-"], input=harness + block + checks,
                   check=True, text=True, timeout=30)


def test_home_shows_update_status_and_reloads_only_after_the_portal_returns():
    """The update status is always visible; the page waits for the restart, not a guess (#2285)."""
    import shutil
    import subprocess
    import pytest

    script = portal._HTML.split("<script>", 1)[1].split("</script>", 1)[0]
    assert 'id="updateStatus"' in portal._HTML
    assert "setTimeout(()=>location.reload(),15000)" not in script
    if not shutil.which("node"):
        pytest.skip("Node.js required to run the page script")
    import portal_update_reload
    fn = portal_update_reload.SCRIPT
    harness = r"""
const assert=require("node:assert/strict");
let busy=true,loads=0,reloads=0,calls=0,script=[];
const load=()=>{loads++};
const location={reload:()=>{reloads++}};
const realSetTimeout=setTimeout;
global.setTimeout=(f)=>realSetTimeout(f,0);
async function fetch(){const step=script[calls++];if(step==="down")throw new Error("refused");return {ok:true}}
"""
    scenario = r"""
(async()=>{
  script=["up","up","down","down","up"];
  await scReloadWhenBack(()=>{busy=false;load()});
  assert.equal(reloads,1,"reloads once the portal answers again after being down");
  assert.equal(loads,0);
  calls=0;reloads=0;script=Array(30).fill("up");
  await scReloadWhenBack(()=>{busy=false;load()});
  assert.equal(reloads,0,"a portal that never went down is not reloaded");
  assert.equal(busy,false);assert.equal(loads,1);
})().catch(error=>{console.error(error);process.exitCode=1});
"""
    subprocess.run(["node", "-"], input=harness + fn + scenario, check=True, text=True, timeout=30)


def test_rejoin_probe_defers_to_a_changed_build_and_never_enters_a_mismatched_login():
    """A page from an older build must reload, not enter a room or log in on its own (#5088)."""
    import shutil
    import subprocess
    import pytest

    if not shutil.which("node"):
        pytest.skip("Node.js required to run the page script")
    script = portal._HTML.split("<script>", 1)[1].split("</script>", 1)[0]
    start = script.index("async function rejoinAfterRestart(")
    depth, i = 0, script.index("{", start)
    while True:
        depth += script[i] == "{"
        depth -= script[i] == "}"
        i += 1
        if depth == 0:
            break
    harness = r"""
const assert=require("node:assert/strict");
const window={scProjectSessionEnded(){}};
let csrf="old",rejoining=false,roomSnapshotEpoch="aaaa",PIN_REQUIRED=false;
let changedBuild=false,loginBuildMatches=true,logins=0;const entered=[];
function enterRoom(d){entered.push(d.participant.name)}
function matchingBuild(){return loginBuildMatches}
async function post(){logins++;return {csrf:"new",participant:{name:"Gill"}}}
function reloadForChangedBuild(){return changedBuild}
async function fetchSession(){
  return {response:{ok:true,status:200},data:{ok:true,csrf:"retained",participant:{name:"Gill"},stream_epoch:"bbbb"}};
}
"""
    scenario = r"""
(async()=>{
  // The session probe reports a different build: the page reloads, it does not enter the room.
  changedBuild=true;
  assert.equal(await rejoinAfterRestart("Gill"),true);
  assert.deepEqual(entered,[]);assert.equal(logins,0);
})().catch(error=>{console.error(error);process.exitCode=1});
"""
    login_scenario = r"""
(async()=>{
  loginBuildMatches=false;
  assert.equal(await rejoinAfterRestart("Gill"),true);
  assert.equal(logins,1);assert.deepEqual(entered,[]);
})().catch(error=>{console.error(error);process.exitCode=1});
"""
    fn = script[start:i]
    subprocess.run(["node", "-"], input=harness + fn + scenario, check=True, text=True, timeout=30)
    # Restart detected on a 401, then the login reply comes from a mismatched build.
    harness401 = harness.replace(
        "return {response:{ok:true,status:200},data:{ok:true,csrf:\"retained\",participant:{name:\"Gill\"},stream_epoch:\"bbbb\"}};",
        "return {response:{ok:false,status:401},data:{stream_epoch:\"bbbb\"}};")
    subprocess.run(["node", "-"], input=harness401 + fn + login_scenario, check=True, text=True, timeout=30)


def test_guest_visible_script_copy_avoids_receiver_jargon():
    """#599: copy built by the page script (not just the static HTML) is plain too."""
    import portal_page_js

    script = portal_page_js.JS
    for literal in ('feedback.textContent=d.message||"Playback requested; waiting for the ',
                    'chip.title=upload?'):
        line = next(line for line in script.splitlines() if literal in line)
        shown = line[line.index(literal):]
        assert "receiver" not in shown.replace('"Current transfer stage', ""), literal
