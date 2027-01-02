"""A build roll is announced only when the pane on screen changed (#6927)."""
import json
import shutil
import subprocess
from http.client import HTTPConnection
from types import SimpleNamespace

import pytest

import portal
import portal_pane_builds
import portal_page_js
from test_portal import PortalRig, login


def test_pane_builds_are_stable_complete_and_ignore_script_and_style(monkeypatch):
    first = portal_pane_builds.pane_builds()
    assert set(first) == {"*", "audioPanel", "videoPanel", "screensPanel", "meshPanel", "mediaPanel"}
    assert all(len(v) == 12 for v in first.values()) and first == portal_pane_builds.pane_builds()
    a = portal_pane_builds._digest("<section id='x'>hi</section><script>1</script><style>a{}</style>")
    b = portal_pane_builds._digest("<section id='x'>hi</section><script>2 + 2</script><style>b{}</style>")
    c = portal_pane_builds._digest("<section id='x'>hello</section>")
    assert a == b and a != c


def test_one_pane_changing_changes_only_that_pane(monkeypatch):
    import portal_audio_panel
    before = portal_pane_builds.pane_builds()
    portal_pane_builds.pane_builds.cache_clear()
    monkeypatch.setattr(portal_audio_panel, "panel_html", lambda: "<section id='audioPanel'>new</section>")
    try:
        after = portal_pane_builds.pane_builds()
    finally:
        monkeypatch.undo()
        portal_pane_builds.pane_builds.cache_clear()
    assert after["audioPanel"] != before["audioPanel"]
    assert {k: v for k, v in after.items() if k != "audioPanel"} == \
        {k: v for k, v in before.items() if k != "audioPanel"}


def test_config_and_page_publish_the_same_fingerprints():
    rig = PortalRig()
    try:
        status, body, _ = rig.request("GET", "/api/config")
        assert status == 200 and json.loads(body)["pane_builds"] == portal_pane_builds.pane_builds()
        status, page, _ = rig.request("GET", "/")
        assert status == 200
        assert "PAGE_PANES=" + json.dumps(portal_pane_builds.pane_builds()) in page.decode()
        assert "__SC_PANES__" not in page.decode()
    finally:
        rig.close()


def test_every_answer_a_page_gets_first_after_a_restart_names_the_changed_panes():
    """A restart ends every session, so a 401 is what tells an open page about the update (#8352)."""
    rig = PortalRig()
    try:
        for path in ("/api/session", "/api/status", "/api/events", "/api/update"):
            status, body, _ = rig.request("GET", path)
            assert status == 401, (path, status)
            assert json.loads(body)["pane_builds"] == portal_pane_builds.pane_builds(), path
        _, _, cookie = login(rig)
        status, body, _ = rig.request("GET", "/api/session", cookie=cookie)
        assert status == 200 and json.loads(body)["pane_builds"] == portal_pane_builds.pane_builds()
    finally:
        rig.close()


@pytest.mark.parametrize("state, told", [("restarting", True), ("current", False), (None, False)])
def test_an_open_page_hears_that_an_update_closes_the_room_and_a_plain_stop_says_nothing(state, told):
    rig = PortalRig()
    connection = HTTPConnection("127.0.0.1", rig.port, timeout=10)
    try:
        _, _, cookie = login(rig)
        rig.server.update_runner = SimpleNamespace(snapshot=lambda: {"state": state}) if state else None
        connection.request("GET", "/api/events", headers={"Host": rig.host, "Cookie": cookie})
        response = connection.getresponse()
        assert response.status == 200
        rig.server.stopping.set()
        text = response.read().decode()
        assert "event: state" in text
        assert ("event: restarting" in text) is told
    finally:
        connection.close()
        rig.close()


HARNESS = r"""
const assert = require("node:assert/strict");
const PAGE_BUILD="old",CLIENT_SCHEMA=1;
const PAGE_PANES={"*":"c1",audioPanel:"a1",videoPanel:"v1"};
let stalePage=false,uploading=false,casting=false,reloads=0,notices=0,saves=0,splashes=0,flag=null;
const timers=[],setTimeout=(fn,ms)=>{timers.push([fn,ms]);return timers.length};
const watches=[],setInterval=fn=>{watches.push(fn);return watches.length},clearInterval=()=>{};
let blade="";
const elements=new Map();
const noticeLine={textContent:""};
const document={getElementById(id){
  if(id==="updateNotice"&&!elements.has(id))elements.set(id,{hidden:true,files:[],focus(){},addEventListener(){},querySelector:()=>noticeLine});
  if(id==="dashboard")return {getAttribute:()=>blade||null};
  if(!elements.has(id))elements.set(id,{hidden:false,dataset:{},files:[],focus(){},addEventListener(){}});
  return elements.get(id);
}};
const location={reload(){reloads++}};
const stored=new Map();
const sessionStorage={setItem:(k,v)=>{flag=k+"="+v;stored.set(k,v)},getItem:()=>null};
const window={scBootReady(){},scBootShow(){splashes++},scSaveDrafts(){saves++},scHasDrafts:()=>false};
const roomEvents={stop(){}};
function stopPlayhead(){}
async function syncRemoteWakeLock(){}
"""


def _run_checked(checks, script=None):
    if not shutil.which("node"):
        pytest.skip("requires Node.js")
    source = portal_page_js.JS
    script = script or source[source.index("function showUpdateNotice(){"):source.index("const clientHeaders=")]
    subprocess.run(["node", "-"], input=HARNESS + script + checks, check=True, text=True, timeout=60)


def test_unchanged_viewed_pane_rolls_silently_without_notice_or_splash():
    _run_checked(r"""
blade="videoPanel";
const data={build:"new",client_schema:1,pane_builds:{"*":"c1",audioPanel:"CHANGED",videoPanel:"v1"}};
assert.equal(reloadForChangedBuild(data),true);
assert.equal(reloads,1);assert.equal(saves,1);assert.equal(flag,"sc_silent_roll=1");
assert.equal(splashes,0);assert.equal(stalePage,false);
assert.equal(document.getElementById("updateNotice").hidden,true);
assert.equal(reloadForChangedBuild(data),true);assert.equal(reloads,1); // once
assert.match(stored.get("sc_same_pane"),/^at:\d+$/); // #8352: the next document does not cover the room
""")


def test_changed_viewed_pane_or_core_keeps_the_notice():
    _run_checked(r"""
blade="audioPanel";
assert.equal(reloadForChangedBuild({build:"new",client_schema:1,pane_builds:{"*":"c1",audioPanel:"CHANGED",videoPanel:"v1"}}),true);
assert.equal(stalePage,true);assert.equal(flag,"sc_silent_roll=1");
assert.equal(stored.has("sc_same_pane"),false); // a changed pane may still need the splash
assert.equal(document.getElementById("updateNotice").hidden,true);
""")
    _run_checked(r"""
blade="videoPanel";
assert.equal(reloadForChangedBuild({build:"new",client_schema:1,pane_builds:{"*":"c2",audioPanel:"a1",videoPanel:"v1"}}),true);
assert.equal(stalePage,true);assert.equal(flag,"sc_silent_roll=1");
""")


def test_a_refused_request_that_is_the_first_news_of_an_update_looks_at_the_pane_too():
    """An open page posts within a second of the restart, often before it polls (#8352)."""
    _run_checked(r"""
blade="videoPanel";
const refusal={code:"client_reload_required",build:"new",client_schema:1,pane_builds:{"*":"c1",audioPanel:"CHANGED",videoPanel:"v1"}};
showUpdateNotice(refusal);
assert.equal(reloads,1);assert.match(stored.get("sc_same_pane"),/^at:\d+$/);assert.equal(stalePage,false);
""")
    _run_checked(r"""
blade="audioPanel";
showUpdateNotice({code:"client_reload_required",build:"new",client_schema:1,pane_builds:{"*":"c1",audioPanel:"CHANGED"}});
assert.equal(reloads,1);assert.equal(stored.has("sc_same_pane"),false);assert.equal(stalePage,true);
""")


PRESS = r"""
const refused=(pane,path)=>{
  stored.clear();stalePage=false;silentRoll=false;blade="videoPanel";
  showUpdateNotice({code:"client_reload_required",build:"new",client_schema:1,
    pane_builds:{"*":"c1",audioPanel:"CHANGED",videoPanel:pane}},path);
  return stored.has("sc_press_lost");
};
"""


def test_a_press_refused_just_before_the_refresh_is_remembered_and_nothing_else_is():
    _run_checked(PRESS + r"""
for(const pane of ["v1","CHANGED"])      // this pane unchanged, and changed: both refresh at once
  for(const path of ["/api/action","/api/settings","/api/settings/tmdb","/api/link-jobs","/api/link-jobs/cancel","/api/room/rename","/api/subtitles/open"])
    assert.equal(refused(pane,path),true,path);
const before=reloads;
for(const path of ["/api/search/youtube","/api/link-jobs/inspect","/api/find/watch","/api/find/playlist","/api/login","/api/transcript",undefined])
  assert.equal(refused("v1",path),false,String(path));
assert.ok(reloads>before);               // those refresh as well, and say nothing
stored.clear();stalePage=true;           // the page's own request was refused first; the refresh is on its way
showUpdateNotice({code:"client_reload_required"},"/api/action");assert.equal(stored.has("sc_press_lost"),true);
window.scHasDrafts=()=>true;
assert.equal(refused("v1","/api/action"),false);               // no refresh now: the error stays readable
window.scHasDrafts=()=>false;
stored.clear();stalePage=false;silentRoll=false;rollSilently();
assert.equal(stored.has("sc_press_lost"),false);               // an ordinary quiet refresh
""")


def test_the_press_counts_from_when_it_was_sent_and_the_pages_own_requests_never_do():
    """Starting a refresh makes the browser forget the press: then the answer came too late (#8352)."""
    import js_slice
    source = portal_page_js.JS
    script = source[source.index("function showUpdateNotice(){"):source.index("const clientHeaders=")]
    script += js_slice.functions(source, "retryAfterSeconds", "waitCopy", "post")
    _run_checked(r"""
const csrf="room",clientHeaders={},STALE_PAGE_COPY="stale",REPEAT_STALE_COPY="again",FAILED_REQUEST_COPY="failed";
const clearTimeout=()=>{};
const active=on=>Object.defineProperty(globalThis,"navigator",{configurable:true,value:{userActivation:{isActive:on}}});
const answer=(async()=>({ok:false,status:409,json:async()=>({code:"client_reload_required",build:"new",client_schema:1,
  pane_builds:{"*":"c1",audioPanel:"CHANGED",videoPanel:"v1"}})}));
const fetch=async()=>{active(false);return answer()}; // the refresh begins while the press is on its way
(async()=>{
  blade="videoPanel";active(true);
  await assert.rejects(post("/api/action",{}));assert.equal(stored.has("sc_press_lost"),true);
  stored.clear();stalePage=false;silentRoll=false;active(false);
  await assert.rejects(post("/api/action",{}));assert.equal(stored.has("sc_press_lost"),false); // no press
  assert.ok(reloads>=2);
})().catch(error=>{console.error(error);process.exitCode=1});
""", script)


def test_a_held_up_refresh_never_lends_its_same_pane_to_a_later_one():
    _run_checked(r"""
sessionStorage.removeItem=key=>stored.delete(key);
blade="videoPanel";rollSilently();       // the browser does not get round to this reload
assert.equal(stored.has("sc_same_pane"),true);
showUpdateNotice();                      // later the pane on screen changes as well
assert.equal(reloads,2);assert.equal(stored.has("sc_same_pane"),false);
// Storage that refuses the first write leaves no half-set pair: the next document is an ordinary one.
stored.clear();stalePage=false;silentRoll=false;
const put=sessionStorage.setItem;
sessionStorage.setItem=(key,value)=>{if(key==="sc_same_pane")throw Error("full");put(key,value)};
rollSilently();assert.equal(reloads,3);assert.equal(stored.size,0);
""")


@pytest.mark.parametrize("silent, pane, expected", [
    ("1", "NOW", True), ("1", "OLD", False), ("1", "yes", False), ("1", None, False), (None, "NOW", False)])
def test_the_next_document_uses_the_same_pane_mark_once_and_only_while_it_is_fresh(silent, pane, expected):
    page = portal._page().decode()
    script = page.split('<script id="scBootInit">', 1)[1].split("</script>", 1)[0]
    setup = f"const silent={json.dumps(silent)},pane={json.dumps(pane)};" + r"""
const assert=require("node:assert/strict"),added=[],stored=new Map();
if(silent)stored.set("sc_silent_roll",silent);
if(pane)stored.set("sc_same_pane",pane==="NOW"?"at:"+Date.now():pane==="OLD"?"at:"+(Date.now()-60000):pane);
const sessionStorage={getItem:k=>stored.get(k)??null,removeItem:k=>stored.delete(k)},localStorage={getItem:()=>null};
const classList={add:name=>added.push(name),remove(){}};
const document={documentElement:{classList,setAttribute(){}},getElementById:()=>null,addEventListener(){}};
const window={addEventListener(){}},setTimeout=()=>0,clearTimeout=()=>{};
"""
    checks = f"\nassert.equal(added.includes('sc-same-pane'),{json.dumps(expected)});assert.equal(stored.size,0);"
    if not shutil.which("node"):
        pytest.skip("requires Node.js")
    subprocess.run(["node", "-"], input=setup + script + checks, check=True, text=True, timeout=60)


def test_missing_or_partial_fingerprints_are_treated_as_changed():
    _run_checked(r"""
blade="videoPanel";
for(const bad of [undefined,null,{},{"*":"c1"},{"*":"c1",videoPanel:5}]){
  stalePage=false;flag=null;
  assert.equal(reloadForChangedBuild({build:"new",client_schema:1,pane_builds:bad}),true);
  assert.equal(stalePage,true);assert.equal(flag,"sc_silent_roll=1");
}
""")


def test_pane_without_its_own_fingerprint_follows_the_shared_page():
    _run_checked(r"""
blade="peoplePanel";
assert.equal(reloadForChangedBuild({build:"new",client_schema:1,pane_builds:{"*":"c1"}}),true);
assert.equal(flag,"sc_silent_roll=1");assert.equal(stalePage,false);
""")


def test_silent_roll_waits_for_uploads_and_drafts_without_a_notice():
    _run_checked(r"""
blade="videoPanel";uploading=true;
reloadForChangedBuild({build:"new",client_schema:1,pane_builds:{"*":"c1",videoPanel:"v1"}});
assert.equal(reloads,0);assert.equal(stalePage,false);assert.equal(watches.length,1);
uploading=false;watches[0]();
assert.equal(reloads,1);assert.equal(flag,"sc_silent_roll=1");
""")


def test_blocked_silent_roll_shows_a_reload_prompt_without_freezing_controls():
    _run_checked(r"""
blade="audioPanel";
// Audio pane markup unchanged (only scripts changed) while a cast is running.
casting=true;
reloadForChangedBuild({build:"new",client_schema:1,pane_builds:{"*":"c1",audioPanel:"a1"}});
const notice=document.getElementById("updateNotice");
assert.equal(reloads,0);assert.equal(notice.hidden,true);assert.equal(timers.length,1);
assert.ok(timers[0][1]>=5000&&timers[0][1]<=30000);
timers[0][0]();
assert.equal(notice.hidden,true);
const btn=document.getElementById("updateBtn");
assert.equal(btn.dataset.pageRollPending,"1");
assert.equal(btn.textContent,"Refresh pending");assert.equal(btn.disabled,false);
assert.equal(btn.dataset.statusDetail,"When ready");
assert.equal(stalePage,false); // controls keep working while the prompt is up
""")
    _run_checked(r"""
blade="audioPanel";casting=true;
reloadForChangedBuild({build:"new",client_schema:1,pane_builds:{"*":"c1",audioPanel:"a1"}});
casting=false;watches[0]();assert.equal(reloads,1);
timers[0][0](); // the page is already reloading: no late prompt
assert.equal(document.getElementById("updateNotice").hidden,true);
""")


def test_boot_script_hides_the_splash_for_a_silent_roll_but_not_a_slow_load():
    page = portal._page().decode()
    assert 'sessionStorage.getItem("sc_silent_roll")==="1"' in page
    assert "splash.hidden=quiet" in page and "scBootQuiet" in page
    assert "UPDATE_SPLASH_GRACE_MS=350" in page
    assert "},UPDATE_SPLASH_GRACE_MS)" in page


def test_candidate_fingerprints_announced_ahead_decide_the_not_joined_splash():
    # Before the host flips, the old host may publish the staged build's
    # fingerprints. Not joined = no pane viewed, so only the shared page counts.
    _run_checked(r"""
const ok={schema:1,panes:{"*":"c1",audioPanel:"CHANGED"}};
assert.equal(aheadUnchanged({candidate_panes:ok}),true);
for(const bad of [undefined,{},{candidate_panes:null},{candidate_panes:{schema:2,panes:{"*":"c1"}}},
    {candidate_panes:{schema:1,panes:{"*":"c2"}}},{candidate_panes:{schema:1}},{candidate_panes:{panes:{"*":"c1"}}}])
  assert.equal(aheadUnchanged(bad),false);
blade="audioPanel"; // a viewed, changed pane is never announced away
assert.equal(aheadUnchanged({candidate_panes:ok}),false);
""")


def test_module_entry_prints_schema_and_panes_json():
    import os
    import sys
    from pathlib import Path
    src = str(Path(portal_pane_builds.__file__).parent)
    out = subprocess.run([sys.executable, "-m", "portal_pane_builds"], capture_output=True, text=True,
                         timeout=60, cwd=src, env={**os.environ, "PYTHONPATH": src})
    assert out.returncode == 0
    assert json.loads(out.stdout) == {"schema": portal.CLIENT_SCHEMA, "panes": portal_pane_builds.pane_builds()}


def test_pane_builds_use_the_registered_template_and_refuse_without_one(monkeypatch):
    import pytest
    import portal_page_template
    portal_pane_builds.pane_builds.cache_clear()
    monkeypatch.setattr(portal_page_template, "_source", lambda: "<main>one</main>")
    one = portal_pane_builds.pane_builds()["*"]
    portal_pane_builds.pane_builds.cache_clear()
    monkeypatch.setattr(portal_page_template, "_source", lambda: "<main>two</main>")
    assert portal_pane_builds.pane_builds()["*"] != one
    portal_pane_builds.pane_builds.cache_clear()
    monkeypatch.setattr(portal_page_template, "_source", None)
    with pytest.raises(RuntimeError):
        portal_pane_builds.pane_builds()
    portal_pane_builds.pane_builds.cache_clear()


def test_portal_registers_its_template_at_import():
    import portal_page_template
    assert portal_page_template.page_template() == portal._page_template()


@pytest.mark.parametrize("changed", [False, True], ids=["silent-roll", "incompatible-build"])
def test_retained_private_file_blocks_automatic_roll_until_closed(changed):
    _run_checked(("const changed=" + json.dumps(changed) + ";\n") + r"""
blade="videoPanel";
const root=document.getElementById("openLocal"),video=document.getElementById("openLocalVideo");
let source="blob:private-file";root.hidden=false;
video.getAttribute=name=>name==="src"?source:null;
video.paused=false;video.ended=false;
let resets=0;
window.scLocalPreview={active:()=>false,reset:()=>{resets++}};
const data={build:"new",client_schema:1,pane_builds:{"*":changed?"c2":"c1",videoPanel:"v1"}};
assert.equal(reloadForChangedBuild(data),true);
assert.equal(reloads,0);assert.equal(stalePage,changed);
assert.equal(watches.length,1);
assert.equal(resets,changed?1:0);
assert.equal(retainedLocalFile(),true);
if(changed){assert.match(document.getElementById("updateBtn").title,/Close your local file/);assert.equal(document.getElementById("updateNotice").hidden,true)}
for(const state of [[true,false],[true,true],[false,false]]){
  [video.paused,video.ended]=state;
  watches[0]();assert.equal(reloads,0);
}
assert.equal(source,"blob:private-file");
source="";root.hidden=true;
watches[0]();assert.equal(reloads,1);assert.equal(flag,"sc_silent_roll=1");
""")


def test_only_retained_private_file_or_queued_playback_blocks_local_roll():
    _run_checked(r"""
const root=document.getElementById("openLocal"),video=document.getElementById("openLocalVideo");
let src="";video.getAttribute=()=>src;
root.hidden=false;
assert.equal(localWatching(),false);
src="https://example.invalid/other";assert.equal(localWatching(),false);
src="blob:private";assert.equal(localWatching(),true);
root.hidden=true;assert.equal(localWatching(),false);
window.scLocalPreview={active:()=>true};assert.equal(localWatching(),true);
""")


def test_host_reauthentication_sends_no_login_while_a_private_file_is_retained():
    # Signing in ends in location.reload(), which would discard the private file (#8511).
    if not shutil.which("node"):
        pytest.skip("requires Node.js")
    source = portal_page_js.JS
    start = source.index("// Explicit host reauthentication")
    reauth = source[start:source.index("\n})();", start) + len("\n})();")]
    checks = r"""
const nodes={},$=id=>nodes[id]||(nodes[id]={hidden:false,value:"",textContent:"",disabled:false,
  addEventListener(type,fn){this["on"+type]=fn}});
const posts=[],post=async path=>{posts.push(path);return {room:{can_rename:true}}};
const matchingBuild=()=>true,PIN_REQUIRED=false;
let csrf="token",held=true;
retainedLocalFile=()=>held;
""" + reauth + r"""
window.scSetLocalHostAccess(true);
const submit=()=>nodes.hostAccessLogin.onsubmit({preventDefault(){}});
(async()=>{
  await submit();
  assert.deepEqual(posts,[]);assert.equal(reloads,0);
  assert.match(nodes.hostAccessStatus.textContent,/Close your local file/);
  held=false;await submit();
  assert.deepEqual(posts,["/api/login"]);assert.equal(reloads,1);
})().catch(error=>{console.error(error);process.exit(1)});
"""
    subprocess.run(["node", "-"], input=HARNESS + checks, check=True, text=True, timeout=60)
