"""Splash readiness contract: cold loads, stale recovery, no premature login."""
import js_slice
import runpy
import shutil
import subprocess

from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
HTML = (ROOT / "src/portal.py").read_text(encoding="utf-8")
JS = (ROOT / "src/portal_page_js.py").read_text(encoding="utf-8")
# The standalone gate must exercise the same extracted build/fingerprint code
# as the served page, rather than leave unresolved JavaScript placeholders.
for marker, module in (("PANE_FINGERPRINT_JS", "portal_pane_fingerprint_js"),
                       ("PAGE_BUILD_JS", "portal_page_build_js"),
                       ("RATE_LIMIT_JS", "portal_rate_limit_js")):
    fragment = runpy.run_path(str(ROOT / "src" / (module + ".py")))["SCRIPT"]
    JS = JS.replace(f"@@{marker}@@\n", fragment, 1)
# The update asset is deliberately dependency-free. Load its exported payload,
# not its Python wrapper or the full portal (the standalone gate needs no deps).
UPDATE_JS = runpy.run_path(str(ROOT / "src/portal_page_update_js.py"))["JS"]

HARNESS = r"""
const assert=require("node:assert/strict");
let now=0,next=0,routes=0,reduced=false;
const timers=new Map(),classes=new Set(),fade=new Set();
const nodes={scBoot:{hidden:true,classList:{add:x=>fade.add(x),remove:x=>fade.delete(x)}},
 scBootState:{textContent:""},scBootHint:{hidden:true,textContent:""},scBootRetry:{hidden:true},login:{hidden:true}};
const document={documentElement:{classList:{add:x=>classes.add(x),remove:x=>classes.delete(x)}},getElementById:id=>nodes[id]};
const window={scBootRoute:()=>routes++};
const matchMedia=()=>({matches:reduced});
function setTimeout(fn,ms){const id=++next;timers.set(id,{fn,at:now+ms});return id}
function clearTimeout(id){timers.delete(id)}
function tick(at){while(true){const due=[...timers].filter(([,t])=>t.at<=at).sort((a,b)=>a[1].at-b[1].at)[0];if(!due)break;now=due[1].at;timers.delete(due[0]);due[1].fn()}now=at}
"""


def _run(scenario):
    if not shutil.which("node"):
        raise unittest.SkipTest("requires Node.js")
    script = HTML.split('<script id="scBootInit">', 1)[1].split("</script>", 1)[0]
    subprocess.run(["node", "-"], input=HARNESS + script + scenario,
                   text=True, check=True, timeout=30)


def test_splash_is_immediate_on_all_navigation_and_ready_has_no_minimum():
    _run(r"""
assert(classes.has("sc-boot"));assert(window.scBootPending());assert(!nodes.scBoot.hidden);
tick(20);window.scBootReady();window.scBootReady();
assert(!classes.has("sc-boot"));assert(!window.scBootPending());assert(fade.has("sc-boot-fade"));
assert.equal(routes,1);
tick(169);assert(!nodes.scBoot.hidden);tick(170);assert(nodes.scBoot.hidden);
tick(30001);assert(nodes.scBootHint.hidden);assert(nodes.scBootRetry.hidden);
assert.equal(timers.size,0);
""")


def test_recovery_stays_masked_then_offers_retry_without_exposing_join():
    _run(r"""
tick(2999);assert(nodes.scBootHint.hidden);
tick(3000);assert(!nodes.scBootHint.hidden);assert(nodes.scBootRetry.hidden);
tick(30000);assert(!nodes.scBootRetry.hidden);assert(window.scBootPending());
assert(nodes.login.hidden);assert(classes.has("sc-boot"));assert(!nodes.scBoot.hidden);
window.scBootReady();tick(30150);assert(nodes.scBoot.hidden);
window.scBootShow();assert(window.scBootPending());assert(!nodes.scBoot.hidden);
assert(nodes.scBootHint.hidden);assert(nodes.scBootRetry.hidden);
reduced=true;window.scBootReady();assert(nodes.scBoot.hidden);assert.equal(routes,1);
""")


def test_new_recovery_cancels_previous_fade():
    _run(r"""
window.scBootReady();tick(50);window.scBootShow();tick(150);
assert(!nodes.scBoot.hidden);assert(!fade.has("sc-boot-fade"));assert(window.scBootPending());
""")


def test_optional_mobile_route_failure_cannot_leave_room_hidden():
    _run(r"""
window.scBootRoute=()=>{throw new TypeError("Unsupported scroll behavior")};
window.scBootReady();
assert(!classes.has("sc-boot"));
assert(!window.scBootPending());
tick(150);assert(nodes.scBoot.hidden);
assert.equal(timers.size,0);
window.scBootShow();assert(window.scBootPending());assert(!nodes.scBoot.hidden);
""")


def test_boot_recovery_link_and_retry_survive_main_script_failure():
    source = HTML.split('<script id="scBootPaint">', 1)[1].split("</script>", 1)[0]
    harness = r"""
const assert=require("node:assert/strict");
let reloads=0,pending=true,errors;
const nodes={scBoot:{hidden:true},scBootReload:{hidden:true},scBootRetry:{addEventListener(k,fn){this.click=fn}}};
const document={getElementById:id=>nodes[id]};
const location={reload(){reloads++}};
const window={scBootPending:()=>pending,addEventListener(k,fn){if(k==="error")errors=fn}};
"""
    checks = r"""
assert(!nodes.scBoot.hidden);
errors();assert(!nodes.scBootReload.hidden);
nodes.scBootRetry.click();assert.equal(reloads,1);
window.scRetrySession=()=>{};
nodes.scBootRetry.click();assert.equal(reloads,1);
pending=false;nodes.scBootReload.hidden=true;errors();
assert(nodes.scBootReload.hidden);
"""
    subprocess.run(["node", "-"], input=harness + source + checks,
                   text=True, check=True, timeout=10)


def test_status_failure_does_not_claim_joined_or_reveal_splash():
    refresh = JS.split("async function refresh(){", 1)[1].split("function initials", 1)[0]
    assert "showJoinedRoom()" not in refresh
    assert "window.scBootShow?.()" in refresh
    assert "Date.now()-lastRoomStatusAt>15000" not in JS
    assert "window.scRestoreDrafts?.()" in JS


def test_reload_guard_preserves_unsaved_work():
    if not shutil.which("node"):
        raise unittest.SkipTest("requires Node.js")
    source = JS[JS.index("function showUpdateNotice(){"):JS.index("const clientHeaders=")]
    harness = r"""
const assert=require("node:assert/strict");
let stalePage=false,uploading=false,casting=false,reloads=0,saved=0,shows=0,ready=0,dirty=false;
const PAGE_BUILD="old",CLIENT_SCHEMA=1;
const elements={};
const document={getElementById:id=>elements[id]||(elements[id]={hidden:false,files:[],focus(){},addEventListener(){}})};
const location={reload(){reloads++}};
const window={scHasDrafts:()=>dirty,scSaveDrafts:()=>saved++,scBootShow:()=>shows++,scBootReady:()=>ready++};
const roomEvents={stop(){}};
function stopPlayhead(){}
function syncRemoteWakeLock(){}
"""
    checks = r"""
dirty=true;showUpdateNotice();
assert.equal(reloads,0);assert.equal(saved,0);assert.equal(ready,1);
assert(!document.getElementById("dashboard").hidden);
stalePage=false;dirty=false;document.getElementById("videoFile").files=[{}];showUpdateNotice();
assert.equal(reloads,0);assert.equal(ready,2);
stalePage=false;document.getElementById("videoFile").files=[];showUpdateNotice();
assert.equal(reloads,1);assert.equal(saved,1);assert.equal(shows,0);
"""
    subprocess.run(["node", "-"], input=harness + source + checks, text=True, check=True, timeout=30)


def test_session_restore_never_treats_transient_failure_as_expiry():
    if not shutil.which("node"):
        raise unittest.SkipTest("requires Node.js")
    source = js_slice.functions(JS, "restoreSession")
    harness = r"""
const assert=require("node:assert/strict");
const SESSION_RESTORE_RETRY_MS=[500,1000,2000,3000];
let calls=0,lastRestoreEpoch="",replies=[],joined=0;
function setTimeout(fn){fn()}
function reloadForChangedBuild(){return false}
function matchingBuild(){return true}
function enterRoom(){joined++}
async function fetchSession(){
  calls++;
  const reply=replies.shift();
  if(!reply)throw Error("offline");
  return reply;
}
const response=(status,data)=>({response:{status,ok:status===200},data});
"""
    checks = r"""
(async()=>{
  replies=[null,response(503,{}),response(200,{ok:true,csrf:"session",participant:{name:"Member"}})];
  assert.equal(await restoreSession(),true);assert.equal(joined,1);assert.equal(calls,3);
  replies=[response(401,{stream_epoch:"new"})];
  assert.equal(await restoreSession(),false);assert.equal(lastRestoreEpoch,"new");
  calls=0;assert.equal(await restoreSession(),null);assert.equal(calls,5);assert.equal(joined,1);
})().catch(e=>{console.error(e);process.exitCode=1});
"""
    subprocess.run(["node", "-"], input=harness + source + checks, text=True, check=True, timeout=30)


def test_login_deadline_releases_stalled_request():
    source = js_slice.functions(JS, "post", "postWhenAllowed", "postMagnetStream")
    harness = r"""
const assert=require("node:assert/strict");
const stalePage=false,csrf="",clientHeaders={};
let expire, delay, cleared=false;
function setTimeout(fn,ms){expire=fn;delay=ms;return 1}
function clearTimeout(id){assert.equal(id,1);cleared=true}
function fetch(path,options){
  assert.equal(path,"/api/login");
  return new Promise((resolve,reject)=>{
    options.signal?.addEventListener("abort",()=>reject(options.signal.reason),{once:true});
  });
}
"""
    checks = r"""
(async()=>{
  const pending=post("/api/login",{pin:"",name:"Guest"});
  assert.equal(delay,5000);
  expire();
  await assert.rejects(pending,/Joining timed out/);
  assert(cleared);
})().catch(e=>{console.error(e);process.exitCode=1});
"""
    subprocess.run(["node", "-"], input=harness + source + checks,
                   text=True, check=True, timeout=10)


def test_build_rollover_rejects_unproven_identity_and_reloads_once():
    source = JS[JS.index("function showUpdateNotice(){"):JS.index("const clientHeaders=")]
    harness = r"""
const assert=require("node:assert/strict");
const PAGE_BUILD="loaded-511",CLIENT_SCHEMA=1;
let stalePage=false,uploading=false,casting=false,reloads=0,stops=0;
const nodes={};
const document={getElementById:id=>nodes[id]||(nodes[id]={hidden:true,files:[],addEventListener(){},focus(){}})};
const location={reload(){reloads++}},window={scSaveDrafts(){},scBootShow(){},scHasDrafts:()=>false};
const roomEvents={stop(){}};
function stopPlayhead(){stops++}
function syncRemoteWakeLock(){}
"""
    checks = r"""
for(const bad of [null,{}, {display_identity:{version:"2.6.529"}}, {build:"new"}, {build:"new",client_schema:"1"}]){
  assert.equal(reloadForChangedBuild(bad),false);
}
assert.equal(reloadForChangedBuild({build:PAGE_BUILD,client_schema:1,display_identity:{version:"2.6.529"}}),false);
assert.equal(reloads,0);
assert.equal(reloadForChangedBuild({build:"loaded-529",client_schema:1}),true);
assert.equal(reloadForChangedBuild({build:"loaded-530",client_schema:1}),true);
assert.equal(reloads,1);assert.equal(stops,1);
"""
    subprocess.run(["node", "-"], input=harness + source + checks, text=True, check=True, timeout=30)


def test_header_update_control_contains_status_without_banner():
    start = UPDATE_JS.index("  function name(text,detail)")
    source = UPDATE_JS[start:UPDATE_JS.index("  async function load(){", start)]
    harness = r"""
const assert=require("node:assert/strict");
const btn={hidden:true,disabled:false,dataset:{},title:"",textContent:"",
 setAttribute(k,v){this[k]=v},removeAttribute(k){delete this[k]}};
const line={hidden:true,dataset:{},textContent:""};
const badge={textContent:"",setAttribute(){}};
const document={getElementById:id=>id==="scVersion"?badge:null};
const window={};
let busy=false,stashFiles=[],timer=0,checkUntil=0,checkShown=0;
let rolling=false,rolloverAttempted=true;
function rollOver(){}
"""
    checks = r"""
show({ok:true,state:"current",can_start:true,home:{state:"current",action:"check",action_label:"Check for updates",headline:"Up to date",tone:"ok"}});
assert.equal(btn.textContent,"Up to date");assert.equal(btn.dataset.statusDetail,undefined);
assert.equal(btn.dataset.updateAction,"check");assert.equal(line.hidden,true);
assert.equal(btn.disabled,false);assert.match(btn["aria-label"],/Press to check for updates/);
const current={ok:true,state:"current",can_start:true,home:{state:"current",action:"check",headline:"Up to date",tone:"ok"},
 install:{available:true,restart_needed:true,tone:"warn",headline:"Obsolete staged update; reboot"}};
show(current);
assert.equal(btn.textContent,"Up to date");assert.equal(btn.dataset.statusDetail,undefined);
assert.equal(btn.dataset.statusTone,"ok");assert.doesNotMatch(btn.title,/restart|reboot/i);
show({...current,runtime:{stale:true,headline:"New code on disk",detail:"Quit and reopen."}});
assert.equal(btn.textContent,"Restart needed");assert.equal(btn.dataset.statusTone,"warn");
assert.equal(btn.dataset.statusDetail,undefined);assert.equal(btn.dataset.updateAction,"check");
assert.match(btn.title,/New code on disk/);assert.doesNotMatch(btn.title,/up to date|reboot/i);
show({...current,can_start:false,home:{...current.home,action:null}});
assert.equal(btn.textContent,"Up to date");assert.equal(btn.disabled,true);
assert.equal(btn.dataset.updateAction,undefined);assert.equal(btn.dataset.statusDetail,undefined);
assert.equal(rolloverAttempted,false);
rolling=true;rolloverAttempted=true;
show({ok:true,state:"deferred",needs_restart:true,auto_restart:true,message:"Restart automatically when safe",target_version:"2.6.553",home:{state:"deferred",headline:"Update ready",tone:"warn"}});
assert.equal(btn.textContent,"Update ready");assert.equal(btn.disabled,true);assert.equal(btn.dataset.statusDetail,"2.6.553");
assert.equal(line.hidden,true);assert.match(btn.title,/automatically when safe/);
assert.equal(rolloverAttempted,true);rolling=false;
show(null);assert.equal(btn.hidden,false);assert.equal(btn.disabled,true);assert.equal(line.hidden,true);
assert.equal(btn.dataset.statusDetail,"Reconnecting");assert.equal(btn.dataset.updateReady,undefined);
assert.equal(rolloverAttempted,true);
"""
    subprocess.run(["node", "-"], input=harness + source + checks, text=True, check=True, timeout=30)


def test_update_restart_is_explained_with_elapsed_time_and_never_spins_forever():
    _run(r"""
Date.now=()=>now;
window.scBootUpdate();
assert(!nodes.scBootHint.hidden);
assert.equal(nodes.scBootState.textContent,"Applying an update");
assert(/0 s elapsed/.test(nodes.scBootHint.textContent));
tick(3000);assert(/3 s elapsed/.test(nodes.scBootHint.textContent));
tick(30000);assert(/30 s elapsed/.test(nodes.scBootHint.textContent));
assert(!nodes.scBootRetry.hidden);assert(window.scBootPending());
window.scBootUpdate();assert(timers.size>=1);
window.scBootReady();assert(!window.scBootPending());
tick(30500);assert.equal(timers.size,0);
""")


def test_update_asset_is_included_in_the_room_script():
    # The dependency-free check is paired with the assembled-asset regression
    # in test_complexity_budget; do not silently test an unserved fragment.
    assert "from portal_page_update_js import JS as UPDATE_JS" in JS
    assert "JS += UPDATE_JS" in JS


def test_roll_over_marks_the_splash_as_an_update_restart_and_recovers_state():
    roll = UPDATE_JS.split("function rollOver(d){", 1)[1].split("function name", 1)[0]
    assert 'const joined=!!csrf&&document.getElementById("dashboard")?.hidden===false;' in roll
    assert "if(splash){window.scBootShow?.();window.scBootUpdate?.()}" in roll
    assert 'const splash=!joined&&document.getElementById("login")?.hidden!==false' in roll
    assert '&&!(typeof aheadUnchanged==="function"&&aheadUnchanged(d));' in roll
    assert 'showError("errorDash"' not in roll
    assert "scReloadWhenBack(back)" in roll
    assert "rolling=false;busy=false;" in roll
    assert "if(splash)window.scBootReady?.();" in roll
    if not shutil.which("node"):
        raise unittest.SkipTest("requires Node.js; mandatory browser lane also exercises update recovery")
    harness = r"""
const assert=require("node:assert/strict");
let busy=true,rolling=false,callback=null,loads=0,joined=false,splash=true;
const calls=[];
const window={scSaveDrafts(){calls.push("drafts")},scBootShow(){calls.push("show")},
 scBootUpdate(){calls.push("update")},scBootReady(){calls.push("ready")}};
const document={getElementById(){return {hidden:true}}};
const csrf="";
function scReloadWhenBack(back){callback=back}
function load(){loads++}
"""
    body = roll.split("const back=()=>{", 1)[1].split(";\n    if(typeof scReloadWhenBack", 1)[0]
    script = (harness + "rolling=true;\nconst back=()=>{" + body + ";\n" +
              "back();\n" +
              "assert.equal(rolling,false);assert.equal(busy,false);"+
              "assert.equal(loads,1);assert.deepEqual(calls,[\"ready\"]);\n")
    subprocess.run(["node", "-"], input=script, text=True, check=True, timeout=10)


def test_reconnect_status_is_calm_until_diagnostics_are_needed():
    _run(r"""
assert.equal(nodes.scBootState.textContent,"Connecting to your room");
window.scBootReady();tick(150);window.scBootShow();
assert.equal(nodes.scBootState.textContent,"Reconnecting to your room");
assert(!fade.has("sc-boot-late"));assert(nodes.scBootRetry.hidden);
tick(3150);assert.equal(nodes.scBootHint.textContent,"This page reconnects automatically.");
tick(30150);assert(fade.has("sc-boot-late"));assert(!nodes.scBootRetry.hidden);
assert.equal(nodes.scBootState.textContent,"Taking a little longer");
window.scBootReady();tick(30300);window.scBootShow();
assert(!fade.has("sc-boot-late"));assert(nodes.scBootRetry.hidden);
""")


def _run_with(prelude, scenario):
    """Like ``_run`` but sets up browser state before the boot script runs."""
    if not shutil.which("node"):
        raise unittest.SkipTest("requires Node.js")
    script = HTML.split('<script id="scBootInit">', 1)[1].split("</script>", 1)[0]
    subprocess.run(["node", "-"], input=HARNESS + prelude + script + scenario,
                   text=True, check=True, timeout=30)


def test_update_wait_keeps_its_own_status_and_the_late_timer_only_adds_the_actions():
    _run(r"""
Date.now=()=>now;nodes.scBootReload={hidden:true};
window.scBootUpdate();tick(30000);
assert.equal(nodes.scBootState.textContent,"Applying an update");
assert(/elapsed/.test(nodes.scBootHint.textContent));
assert(fade.has("sc-boot-late"));assert(!nodes.scBootRetry.hidden);assert(!nodes.scBootReload.hidden);
""")


def test_late_splash_offers_a_reload_link_that_a_new_show_hides_again():
    _run(r"""
nodes.scBootReload={hidden:true};
tick(29999);assert(nodes.scBootReload.hidden);
tick(30000);assert(!nodes.scBootReload.hidden);
window.scBootReady();tick(30150);window.scBootShow();assert(nodes.scBootReload.hidden);
""")


def test_a_second_show_while_waiting_does_not_restart_the_recovery_clock():
    _run(r"""
tick(20000);window.scBootShow();tick(30000);
assert(!nodes.scBootRetry.hidden);assert(fade.has("sc-boot-late"));
""")


def test_an_update_wait_can_start_again_after_the_room_returned():
    _run(r"""
Date.now=()=>now;
window.scBootUpdate();tick(5000);window.scBootReady();tick(5150);
window.scBootShow();window.scBootUpdate();
assert.equal(nodes.scBootState.textContent,"Applying an update");
assert(/0 s elapsed/.test(nodes.scBootHint.textContent));
""")


def test_ready_without_a_pending_splash_never_hides_or_fades_it_again():
    _run(r"""
window.scBootReady();tick(150);assert(nodes.scBoot.hidden);
nodes.scBoot.hidden=false;fade.clear();
window.scBootReady();tick(1000);
assert(!nodes.scBoot.hidden);assert(!fade.has("sc-boot-fade"));
""")


def test_quick_update_reload_never_reveals_splash_and_slow_reload_has_bounded_grace():
    prelude = r"""
globalThis.sessionStorage={getItem:()=> "1",removeItem(){}};
"""
    _run_with(prelude, r"""
assert(window.scBootPending());assert(nodes.scBoot.hidden);
tick(349);assert(nodes.scBoot.hidden);
window.scBootReady();assert(nodes.scBoot.hidden);assert(!fade.has("sc-boot-fade"));
tick(30001);assert(nodes.scBoot.hidden);assert.equal(timers.size,0);
""")
    _run_with(prelude, r"""
tick(349);assert(nodes.scBoot.hidden);
tick(350);assert(!nodes.scBoot.hidden);assert(window.scBootPending());
window.scBootReady();tick(500);assert(nodes.scBoot.hidden);assert.equal(timers.size,0);
""")


def test_visible_room_or_login_cannot_be_covered_by_late_boot_requests():
    _run(r"""
window.scBootReady();tick(150);
nodes.dashboard={hidden:false};
window.scBootShow();window.scBootUpdate();tick(40000);
assert(!window.scBootPending());assert(nodes.scBoot.hidden);assert(!classes.has("sc-boot"));
nodes.dashboard.hidden=true;nodes.login.hidden=false;
window.scBootShow();window.scBootUpdate();tick(80000);
assert(!window.scBootPending());assert(nodes.scBoot.hidden);assert.equal(timers.size,0);
nodes.login.hidden=true;window.scBootShow();
assert(window.scBootPending());assert(!nodes.scBoot.hidden);
""")


def test_tab_return_never_masks_a_joined_room_even_after_a_long_sleep():
    start = JS.index('document.addEventListener("visibilitychange",()=>{\n  void syncRemoteWakeLock();')
    source = JS[start:JS.index('window.addEventListener("online"', start)]
    harness = r"""
const assert=require("node:assert/strict");
let csrf="paired",stalePage=false,statusFailures=3,statusTimer=null,statusRequest=null;
let lastRoomStatusAt=1,shows=0,reads=0,paints=0,stops=0,starts=0,listener;
Date.now=()=>100000;
const document={hidden:false,addEventListener(name,fn){listener=fn}};
const roomEvents={stop(){stops++}};
const window={scBootShow(){shows++}};
function syncRemoteWakeLock(){}
function stopPlayhead(){}
function paintPlayhead(){paints++}
function schedulePlayhead(){starts++}
function refresh(){reads++}
"""
    checks = r"""
listener();assert.equal(shows,0);assert.equal(reads,1);assert.equal(paints,1);
assert.equal(starts,1);assert.equal(statusFailures,0);
document.hidden=true;listener();assert.equal(stops,1);
document.hidden=false;lastRoomStatusAt=0;listener();
assert.equal(shows,0);assert.equal(reads,2);
"""
    subprocess.run(["node", "-"], input=harness + source + checks,
                   text=True, check=True, timeout=10)


def test_a_saved_reduce_motion_choice_hides_the_splash_without_a_fade():
    prelude = r"""
const saved={sc_reduce_motion:"1"};
globalThis.localStorage={getItem:key=>saved[key]??null};
const attributes=new Set();
document.documentElement.setAttribute=(name)=>attributes.add(name);
document.documentElement.hasAttribute=(name)=>attributes.has(name);
"""
    _run_with(prelude, r"""
assert(window.scBootPending());window.scBootReady();
assert(nodes.scBoot.hidden);assert(!fade.has("sc-boot-fade"));
""")
    _run_with(prelude.replace('"1"', '"0"'), r"""
window.scBootReady();
assert(!nodes.scBoot.hidden);assert(fade.has("sc-boot-fade"));tick(150);assert(nodes.scBoot.hidden);
""")


if __name__ == "__main__":
    # Fast dependency-free release gate; missing Node is a hard error here.
    if not shutil.which("node"):
        raise SystemExit("Node.js is required for mandatory splash qualification")
    tests = [value for name, value in globals().items() if name.startswith("test_") and callable(value)]
    for test in tests:
        test()
    print(f"Splash readiness: {len(tests)} regression checks passed")



def test_saved_open_room_retries_transient_autojoin_without_revealing_join():
    start = JS.index("let lastRestoreEpoch=")
    end = JS.index("// An update restarts the portal", start)
    source = JS[start:end]
    harness = r"""
const assert=require("node:assert/strict");
let csrf="",stalePage=false,PIN_REQUIRED=false,rateDelayUntil=0,attempts=0,ready=0;
let timer=null,probe=401,epoch="new",failure=503;
const SESSION_RESTORE_RETRY_MS=[];
const localStorage={getItem:()=>"George"},sessionStorage={getItem:()=>"old"};
const document={hidden:false},login={hidden:true};
const $=()=>login,window={scBootReady(){ready++}};
function clearTimeout(){}
function setTimeout(fn,ms){timer=fn;return 1}
function AbortController(){this.signal={}}
function matchingBuild(){return true}
function reloadForChangedBuild(){return false}
function enterRoom(d){csrf=d.csrf}
function showError(){}
async function fetch(path){
  return {status:probe,ok:probe===200,json:async()=>probe===200?
    {ok:true,csrf:"resumed",participant:{name:"George"}}:{stream_epoch:epoch}};
}
async function post(){attempts++;throw Object.assign(Error("join failed"),{status:failure})}
"""
    checks = r"""
(async()=>{
  await new Promise(setImmediate);
  assert.equal(attempts,1);assert(login.hidden);assert.equal(ready,0);
  probe=200;window.scRetrySession();await new Promise(setImmediate);
  assert.equal(csrf,"resumed");assert.equal(attempts,1);assert(login.hidden);
  csrf="";probe=401;failure=403;
  window.scRetrySession();await new Promise(setImmediate);
  assert.equal(attempts,2);assert.equal(login.hidden,false);assert.equal(ready,1);
  login.hidden=true;epoch="old";failure=503;
  window.scRetrySession();await new Promise(setImmediate);
  assert.equal(attempts,2,"same-epoch revocation cannot autojoin");assert(!login.hidden);
})().catch(e=>{console.error(e);process.exitCode=1});
"""
    subprocess.run(["node", "-"], input=harness + source + checks,
                   text=True, check=True, timeout=10)


def test_invite_reserves_qr_footprint_at_all_breakpoints():
    css = (ROOT / "src/portal_page_css.py").read_text(encoding="utf-8")
    for expected in (
        "width:144px;height:144px;min-width:0",
        ".invite-qr{width:112px;height:112px}",
        "#homeInviteSlot #inviteQrZoom{grid-area:qr;width:64px;height:64px}",
    ):
        assert expected in css


def test_join_records_authoritative_epoch_before_first_status_snapshot():
    enter = JS.split("function enterRoom(d){", 1)[1].split('$("loginForm")', 1)[0]
    assert 'sessionStorage.setItem("sc_room_epoch",d.stream_epoch)' in enter
    assert enter.index("roomSnapshotEpoch=d.stream_epoch") < enter.index("refresh();")
    assert "roomSnapshotVersion=-1" in enter


def test_same_run_idle_expiry_rejoins_an_open_room_but_host_revocation_does_not():
    start = JS.index("let lastRestoreEpoch=")
    end = JS.index("// An update restarts the portal", start)
    source = JS[start:end]
    harness = r"""
const assert=require("node:assert/strict");
let csrf="",stalePage=false,PIN_REQUIRED=false,rateDelayUntil=0,attempts=0,revoked=false;
const SESSION_RESTORE_RETRY_MS=[];
const localStorage={getItem:()=>"George"},sessionStorage={getItem:()=>"same"};
const document={hidden:false},login={hidden:true};
const $=()=>login,window={scBootReady(){}};
function clearTimeout(){}
function setTimeout(){return 1}
function AbortController(){this.signal={}}
function matchingBuild(){return true}
function reloadForChangedBuild(){return false}
function enterRoom(d){csrf=d.csrf}
function showError(){}
async function fetch(){return {status:401,ok:false,json:async()=>({stream_epoch:"same",revoked})}}
async function post(){attempts++;return {csrf:"fresh"}}
"""
    checks = r"""
(async()=>{
  await new Promise(setImmediate);
  assert.equal(attempts,1,"idle expiry on the same run rejoins silently");assert(login.hidden);
  csrf="";revoked=true;window.scRetrySession();await new Promise(setImmediate);
  assert.equal(attempts,1,"host revocation never autojoins");assert(!login.hidden);
})().catch(e=>{console.error(e);process.exitCode=1});
"""
    subprocess.run(["node", "-"], input=harness + source + checks,
                   text=True, check=True, timeout=10)


def test_release_only_build_changes_never_reload_or_stop_room_controls():
    source = JS[JS.index("function showUpdateNotice(){"):JS.index("const clientHeaders=")]
    harness = r"""
const assert=require("node:assert/strict");
const PAGE_BUILD="2.8.170-0123456789ab",CLIENT_SCHEMA=1,PAGE_PANES={"*":"c1",audioPanel:"a1"};
let stalePage=false,uploading=true,casting=true,reloads=0,saves=0,splashes=0,stops=0;
const nodes={};
const document={getElementById:id=>nodes[id]||(nodes[id]={hidden:true,files:[],addEventListener(){},focus(){}})};
const location={reload(){reloads++}},window={scSaveDrafts(){saves++},scBootShow(){splashes++},scHasDrafts:()=>true,scBootReady(){}};
const roomEvents={stop(){stops++}};
const setInterval=()=>0;
function stopPlayhead(){stops++}
function syncRemoteWakeLock(){}
"""
    checks = r"""
for(const version of ["2.8.171","2.8.200","2.9.0"]){
  const data={build:version+"-0123456789ab",client_schema:1};
  assert.equal(reloadForChangedBuild(data),false);
  assert.equal(matchingBuild(data),true);
}
assert.equal(reloads+saves+splashes+stops,0);
assert.equal(stalePage,false);
for(const data of [
  {build:"2.8.171-0123456789ac",client_schema:1},
  {build:"2.8.171-0123456789ab",client_schema:2},
  {build:"bad-0123456789ab",client_schema:1},
  {build:"2.8.171-0123456789ab-extra",client_schema:1},
]){
  assert.equal(samePageBuild(data),false);
}
assert.equal(matchingBuild({build:"2.8.171-0123456789ac",client_schema:1}),false);
assert.equal(stalePage,true);
assert.equal(reloads,0); // preserve active upload/draft even for changed code
"""
    subprocess.run(["node", "-"], input=harness + source + checks,
                   text=True, check=True, timeout=30)


def test_launcher_refresh_reuses_shared_reload_fences_and_grace():
    """A launcher heartbeat cannot discard a local file or mask a live room."""
    if not shutil.which("node"):
        raise unittest.SkipTest("requires Node.js")
    guard = js_slice.functions(JS, "retainedLocalFile", "localWatching", "reloadBlocked", "reloadWithGrace")
    launcher = runpy.run_path(str(ROOT / "src/portal_launcher_tab.py"))["SCRIPT"]
    harness = r"""
const assert=require("node:assert/strict");
let uploading=false,casting=false,draft=false,preview=false,retained=false;
let reloads=0,saves=0,splashes=0,request="request-1";
const token="a".repeat(32),store=new Map([["sc_launcher_tab",token]]);
const file={files:[]},dialog={open:false},nodes={videoFile:file,queueAddDialog:dialog,
  openLocal:{get hidden(){return !retained}},
  openLocalVideo:{getAttribute(){return retained?"blob:local-film":null}}};
const document={getElementById:id=>nodes[id],addEventListener(){},hidden:false};
const sessionStorage={getItem:k=>store.get(k)||null,setItem:(k,v)=>store.set(k,v)};
const history={},location={hash:"",reload(){reloads++}};
const window={addEventListener(){},scHasDrafts:()=>draft,scSaveDrafts:()=>saves++,
  scBootShow:()=>splashes++,scLocalPreview:{active:()=>preview}};
let pulse;
function setInterval(fn){pulse=fn}
async function fetch(){return {ok:true,json:async()=>({launch_refresh:request})}}
"""
    checks = r"""
(async()=>{
  retained=true;
  // The immediate heartbeat has yielded at fetch; local media now owns the page.
  await new Promise(setImmediate);
  assert.equal(reloads,0);assert.equal(store.has("sc_launcher_refresh"),false);
  for(const set of [
    v=>{retained=v},v=>{preview=v},v=>{uploading=v},v=>{casting=v},
    v=>{draft=v},v=>{dialog.open=v},v=>{file.files=v?[{}]:[]}
  ]){
    retained=false;set(true);await pulse();set(false);
    assert.equal(reloads,0);assert.equal(store.has("sc_launcher_refresh"),false);
  }
  await pulse();
  assert.equal(reloads,1);assert.equal(saves,1);assert.equal(splashes,0);
  assert.equal(store.get("sc_launcher_refresh"),request);
  assert.equal(store.get("sc_silent_roll"),"1");
  await pulse();assert.equal(reloads,1);
})().catch(e=>{console.error(e);process.exitCode=1});
"""
    subprocess.run(["node", "-"], input=harness + guard + launcher + checks,
                   text=True, check=True, timeout=10)



def test_stale_find_restores_only_requested_read_sources_once():
    source = UPDATE_JS[UPDATE_JS.index("// Session-local restoration of harmless navigation state."):]
    harness = r"""
const assert=require("node:assert/strict");
const store=new Map(),events=[],listeners=new Map();
let csrf="paired",stalePage=true,off=new Set();
const location={hash:"#findPanel"},window={scrollY:0,findSourceOff:s=>off.has(s)};
const sessionStorage={setItem:(k,v)=>store.set(k,v),getItem:k=>store.get(k),removeItem:k=>store.delete(k)};
const find={value:"Big Buck Bunny",addEventListener(n,f){listeners.set(n,f)},
  dispatchEvent(e){events.push(e.type);listeners.get(e.type)?.(e)}};
const $=id=>id==="findInput"?find:null,document={addEventListener(){}};
"""
    checks = r"""
window.scDeferFindSearch("magnet","Other title");
window.scDeferFindSearch("magnet","Big Buck Bunny");
window.scDeferFindSearch("youtube","Big Buck Bunny");
window.scDeferFindSearch("queue","Big Buck Bunny");
window.scSaveDrafts();
const value=JSON.parse(store.get("sc_reload_draft_v1"));
assert.deepEqual(value.retry,["magnet","youtube"]);
window.scResumeFindSearch();assert.deepEqual(events,[]);
find.value="";csrf="";stalePage=false;window.scRestoreDrafts();
assert.equal(find.value,"Big Buck Bunny");
window.scResumeFindSearch();assert.deepEqual(events,["input"]);
csrf="fresh";off.add("youtube");window.scResumeFindSearch();window.scResumeFindSearch();
assert.deepEqual(events,["input","sc-find-resume-magnet"]);
window.scDeferFindSearch("magnet","Big Buck Bunny");window.scSaveDrafts();
assert.deepEqual(JSON.parse(store.get("sc_reload_draft_v1")).retry,[]);
find.value="New title";find.dispatchEvent(new Event("input"));
window.scDeferFindSearch("magnet","Big Buck Bunny");window.scSaveDrafts();
assert.deepEqual(JSON.parse(store.get("sc_reload_draft_v1")).retry,[]);
"""
    subprocess.run(["node", "-"], input=harness + source + checks,
                   text=True, check=True, timeout=10)
