"""#3932: the room page leaves a private-safe recovery hint and a compact unreachable strip."""
from __future__ import annotations

from pathlib import Path
import shutil
import subprocess
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import portal

HTML = portal._HTML
SCRIPT = HTML.split("<script>", 1)[1].split("</script>", 1)[0]
BLOCK = SCRIPT[SCRIPT.index("const scRecovery="):SCRIPT.index("async function refresh(){")]


def test_strip_markup_is_one_line_plus_a_disclosure_with_both_recovery_actions():
    strip = HTML[HTML.index('<div id="recoveryStrip"'):HTML.index("</details></div>", HTML.index('id="recoveryStrip"'))]
    assert 'role="status"' in strip and "hidden" in strip.split(">", 1)[0]
    assert 'id="recoveryRetry"' in strip and "Try again now" in strip
    assert 'id="recoveryDirect"' in strip and "Open direct address" in strip
    assert strip.count("<details") == 1
    # Initial connection owns the splash; a joined room reuses this same element
    # outside the dashboard's mutually exclusive pane selectors.
    splash = HTML[HTML.index('<div id="scBoot"'):HTML.index("</div>", HTML.index('id="recoveryStrip"'))]
    assert 'id="recoveryStrip"' in splash


HARNESS = r"""
const assert=require("node:assert/strict");
let now=1000000,timers=[],store={};
Date.now=()=>now;
const setTimeout=(fn,ms)=>{timers.push([now+ms,fn]);return timers.length},clearTimeout=()=>{};
const localStorage={setItem:(k,v)=>{store[k]=v}};
const nodes={};const $=id=>nodes[id]||(nodes[id]={id,hidden:true,textContent:"",attrs:{},addEventListener(){},getAttribute(k){return this.attrs[k]},setAttribute(k,v){this.attrs[k]=v}});
const main={insertBefore(n,b){assert.equal(b,$("dashboard"));n.parentNode=this}};
$("dashboard").parentNode=main;
$("scBoot").appendChild=function(n){n.parentNode=this};
$("recoveryStrip").parentNode=$("scBoot");
function setText(n,t){n.textContent=t}
const location={origin:"http://smoothcast.local:8080"};const window={};
const OFFLINE_COPY="Connection lost";
let lastRoomStatusAt=now-125000,csrf="paired";
"""

SCENARIO = r"""
noteRecovery({version:"v2.6.350",build:"abc1234",update:null,target_version:null,service:true});
let saved=JSON.parse(store["sc.recovery"]);
assert.deepEqual(Object.keys(saved).sort(),["at","build","direct_url","service","target_version","update","v","version"]);
assert.equal(saved.v,1);assert.equal(saved.at,now);assert.equal(saved.version,"v2.6.350");assert.equal(saved.service,true);
// Throttled: a change within 5 s is written once, by the trailing timer, not immediately.
now+=1000;noteRecovery({update:"restarting",target_version:"v2.6.351"});noteRecovery();noteRecovery();
assert.equal(JSON.parse(store["sc.recovery"]).update,null);assert.equal(timers.length,1);
now=timers[0][0];timers[0][1]();
saved=JSON.parse(store["sc.recovery"]);assert.equal(saved.update,"restarting");assert.equal(saved.target_version,"v2.6.351");
assert.equal(recoveryUrl("http://192.168.0.200:8080/join?x=1"),"http://192.168.0.200:8080/");
assert.equal(recoveryUrl("javascript:alert(1)"),null);assert.equal(recoveryUrl("http://u:p@h/"),null);
now+=6000;noteRecovery({direct_url:"http://192.168.0.200:8080/room?x=1"});
assert.equal(JSON.parse(store["sc.recovery"]).direct_url,"http://192.168.0.200:8080/");
noteRecovery({direct_url:"javascript:alert(1)"});assert.equal(scRecovery.direct_url,null);
scRecovery.direct_url="http://192.168.0.200:8080/";
renderRecoveryStrip(false,"");
assert.equal($("recoveryStrip").hidden,false);
assert.equal($("recoveryStrip").parentNode,$("scBoot"));
$("dashboard").hidden=false;renderRecoveryStrip(false,"");
assert.equal($("recoveryStrip").parentNode,main);
window.scBootPending=()=>true;renderRecoveryStrip(false,"");
assert.equal($("recoveryStrip").parentNode,$("scBoot"));
window.scBootPending=()=>false;renderRecoveryStrip(false,"");
assert.equal($("recoveryStrip").parentNode,main);
assert.match($("recoveryLine").textContent,/^Restarting for an update to v2\.6\.351 · Last seen \d+ min ago$/);
assert.equal($("recoveryDirect").hidden,false);assert.equal($("recoveryDirect").attrs.href,"http://192.168.0.200:8080/");
// #5499: while an update rollover is being observed the strip stays out of the
// way in both placements, and returns once that bounded observation ends.
function scReloadWhenBack(){}
scReloadWhenBack.pending=Promise.resolve(true);
renderRecoveryStrip(false,"");
assert.equal($("recoveryStrip").hidden,true,"joined room: update owns the status");
$("recoveryStrip").hidden=true;window.scBootPending=()=>true;renderRecoveryStrip(false,"");
assert.equal($("recoveryStrip").hidden,true,"splash: update owns the status");
window.scBootPending=()=>false;
scReloadWhenBack.pending=null;
// The host announces "restarting" as it drops, so the last update read is
// usually an armed or installing one. It counts only while fresh.
for(const d of [{state:"updating"},{state:"restarting"},{state:"deferred",needs_restart:true,auto_restart:true},
                {state:"deferred",restart_armed:true}]){
  window.scUpdateSnapshot={at:now-4000,d};$("recoveryStrip").hidden=false;renderRecoveryStrip(false,"");
  assert.equal($("recoveryStrip").hidden,true,"recent "+d.state+" read: update owns the status");
}
for(const d of [{state:"current"},{state:"available"},{state:"deferred",needs_restart:false,auto_restart:true},{state:"deferred"}]){
  window.scUpdateSnapshot={at:now-4000,d};$("recoveryStrip").hidden=true;renderRecoveryStrip(false,"");
  assert.equal($("recoveryStrip").hidden,false,d.state+" is not a rollover");
}
window.scUpdateSnapshot={at:now-241000,d:{state:"updating"}};$("recoveryStrip").hidden=true;
renderRecoveryStrip(false,"");
assert.equal($("recoveryStrip").hidden,false,"rollover gave up: recovery help returns");
assert.match($("recoveryLine").textContent,/^Restarting for an update to v2\.6\.351/);
scRecovery.update=null;renderRecoveryStrip(false,"");
assert.match($("recoveryLine").textContent,/^Reconnecting to SmoothCast/);
assert.match($("recoveryDetail").textContent,/v2\.6\.350/);
scRecovery.direct_url="http://smoothcast.local:8080/";renderRecoveryStrip(false,"");
assert.equal($("recoveryDirect").hidden,true,"same origin: no direct link");
// Execute the real applyStatus recovery tail: successful status hides the strip and
// persists only the sanitised last visible Live fields.
const s={title:"Film",duration:90,state:"PLAYING",token:"secret",queue:["private"]},position=14;
now+=6000;
__RECOVERY_TAIL__
assert.equal($("recoveryStrip").hidden,true);
const live=JSON.parse(store["sc.live"]);
assert.equal(live.title,"Film");assert.equal(live.position,14);assert.equal(live.duration,90);
assert.ok(!("token" in live)&&!("queue" in live));
const text=JSON.stringify(store);for(const bad of ["pin","csrf","token","session","room"])assert.ok(!text.toLowerCase().includes(bad),bad);
console.log("ok");
"""


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
def test_recovery_hint_is_throttled_private_and_drives_the_strip_in_node():
    start = SCRIPT.index("statusFailures=0;lastRoomStatusAt=Date.now();", SCRIPT.index("function applyStatus(d)"))
    tail = SCRIPT[start:SCRIPT.index("\ntry{if(roomSnapshotEpoch)", start)]
    script = HARNESS + BLOCK + SCENARIO.replace("__RECOVERY_TAIL__", "let statusFailures=1;"+tail)
    result = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0 and result.stdout.strip() == "ok", result.stderr + result.stdout


NOTICE_SCENARIO = r"""
let stalePage=false,statusFailures=1;
const errors=[];
function showError(id,message){errors.push([id,message])}
$("dashboard").hidden=false;
window.scBootPending=()=>false;
// Short loss must not raise a global notice or replace the room.
reportRoomInterruption("","temporary");
assert.equal($("recoveryStrip").hidden,true);
assert.deepEqual(errors,[]);
const first=timers.at(-1);
assert.equal(first[0],now+6000);
now+=4000;
reportRoomInterruption("busy","retrying");
assert.equal(timers.at(-1),first,"repeat failure must not extend the grace period");
statusFailures=0;
renderRecoveryStrip(true);
now=first[0];first[1]();
assert.equal($("recoveryStrip").hidden,true);
assert.deepEqual(errors,[]);
// A real outage escalates at the deadline with the latest known reason.
statusFailures=1;
reportRoomInterruption("","unreachable");
const second=timers.at(-1);
now+=4000;reportRoomInterruption("busy","host busy");
now=second[0];second[1]();
assert.equal($("recoveryStrip").hidden,false);
assert.match($("recoveryLine").textContent,/^Updates are busy/);
assert.deepEqual(errors,[],"one recovery surface, no duplicate dashboard error");
renderRecoveryStrip(true);
// A delayed callback must never publish into another authenticated room.
reportRoomInterruption("","old session");
const old=timers.at(-1);csrf="replacement";
now=old[0];old[1]();
assert.equal($("recoveryStrip").hidden,true);
assert.equal(errors.length,0);
// A stale-page reload fence is not bypassed by a pending notification.
reportRoomInterruption("","old build");
const build=timers.at(-1);stalePage=true;
now=build[0];build[1]();
assert.equal($("recoveryStrip").hidden,true);
assert.equal(errors.length,0);
stalePage=false;
// Initial connection still shows recovery help immediately.
$("dashboard").hidden=true;
reportRoomInterruption("","initial connection");
assert.equal($("recoveryStrip").hidden,false);
assert.equal($("recoveryStrip").parentNode,$("scBoot"));
assert.deepEqual(errors,[]);
assert.match($("recoveryDetail").textContent,/initial connection/);
console.log("ok");
"""


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
def test_short_mesh_handoff_is_silent_but_sustained_failure_is_visible():
    result = subprocess.run(["node", "-e", HARNESS + BLOCK + NOTICE_SCENARIO],
                            capture_output=True, text=True, timeout=30)
    assert result.returncode == 0 and result.stdout.strip() == "ok", result.stderr + result.stdout


GRACE_FENCE_SCENARIO = r"""
let stalePage=false,statusFailures=1;
const errors=[];
function showError(id,message){errors.push([id,message])}
$("dashboard").hidden=false;
window.scBootPending=()=>false;
// A callback whose notice was cancelled while failures continue must stay silent.
reportRoomInterruption("","cancelled");
const cancelled=timers.at(-1);
cancelRecoveryNotice();
now=cancelled[0];cancelled[1]();
assert.equal($("recoveryStrip").hidden,true,"cancelled notice");
assert.deepEqual(errors,[]);
// A room that recovered inside the grace interval never shows the notice.
reportRoomInterruption("","recovered");
const recovered=timers.at(-1);
statusFailures=0;
now=recovered[0];recovered[1]();
assert.equal($("recoveryStrip").hidden,true,"recovered room");
assert.deepEqual(errors,[]);
// A hidden dashboard (left or expired room) is never alarmed by a late callback.
statusFailures=1;
cancelRecoveryNotice();
reportRoomInterruption("","left");
const left=timers.at(-1);
$("dashboard").hidden=true;
now=left[0];left[1]();
assert.equal($("recoveryStrip").hidden,true,"hidden dashboard");
assert.deepEqual(errors,[]);
console.log("ok");
"""


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
def test_a_late_grace_callback_stays_silent_when_cancelled_recovered_or_left():
    result = subprocess.run(["node", "-e", HARNESS + BLOCK + GRACE_FENCE_SCENARIO],
                            capture_output=True, text=True, timeout=30)
    assert result.returncode == 0 and result.stdout.strip() == "ok", result.stderr + result.stdout
