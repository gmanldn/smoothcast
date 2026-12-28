"""The update controls reload when the restarted portal answers, not after a guess (#2285)."""
from __future__ import annotations

import shutil
import subprocess

import pytest

import portal_host_maintenance
import portal_update_reload

HARNESS = r"""
const assert=require("node:assert/strict");
let reloads=0,calls=0,steps=[];
const location={reload:()=>{reloads++}};
const realSetTimeout=setTimeout;
global.setTimeout=(f)=>realSetTimeout(f,0);
async function fetch(){const step=steps[calls++];if(step==="down")throw new Error("refused");return {ok:true,json:async()=>step==="new"?{build:"new",client_schema:1}:step==="invalid"?{}:{build:"old",client_schema:1}}}
"""


def _check_scenario(scenario: str, *, matcher: str = "") -> None:
    if not shutil.which("node"):
        pytest.skip("Node.js required to run the page script")
    subprocess.run(["node", "-"], input=HARNESS + matcher + portal_update_reload.SCRIPT + scenario,
                   check=True, text=True, timeout=60)


def test_reloads_once_the_portal_comes_back_after_going_down():
    _check_scenario(r"""
(async()=>{
  steps=["up","down","down","up"];let gaveUp=0;
  await scReloadWhenBack(()=>{gaveUp++});
  assert.equal(reloads,1);assert.equal(gaveUp,0);
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_a_portal_that_never_went_down_is_not_reloaded_and_the_caller_is_told():
    _check_scenario(r"""
(async()=>{
  steps=Array(50).fill("up");let gaveUp=0;
  await scReloadWhenBack(()=>{gaveUp++});
  assert.equal(reloads,0);assert.equal(gaveUp,1);
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_one_shared_definition_serves_the_home_button_and_the_settings_panel():
    import portal
    page = portal._HTML
    assert page.count("async function scReloadWhenBack(") == 1
    assert "__SC_RELOAD_WHEN_BACK__" not in page and "async function reloadWhenBack" not in page
    # The room update button hands one reconcile callback to the shared definition
    # (rollover fencing, #4804): it clears the busy flag and re-reads the build.
    assert "scReloadWhenBack(back)" in page
    back = page[page.index("const back=()=>{"):page.index("scReloadWhenBack(back)")]
    assert "busy=false" in back and "void load()" in back
    panel = portal_host_maintenance.panel_html()
    assert "scReloadWhenBack(()=>{void loadUpdate()})" in panel
    assert "async function scReloadWhenBack" not in panel and "location.reload(),15000" not in panel


def test_settings_panel_shows_the_same_home_headline_as_the_home_screen():
    """The settings text comes from the one /api/update ``home`` block (#2285)."""
    panel = portal_host_maintenance.panel_html()
    assert "d.home" in panel and "h.headline" in panel and "h.detail" in panel
    # the raw runner message is only the fallback for an older host without ``home``
    assert 'words=h?h.headline' in panel and '(d.message||"Not checked yet.")' in panel


def test_fast_restart_detected_without_observed_outage():
    _check_scenario(r"""
function reloadForChangedBuild(data){
  if(data?.build==="new"&&data.client_schema===1){location.reload();return true}
  return false;
}
(async()=>{
  steps=["up","invalid","new"];let gaveUp=0;
  await scReloadWhenBack(()=>{gaveUp++});
  assert.equal(reloads,1);assert.equal(gaveUp,0);assert.equal(calls,3);
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_same_build_or_missing_identity_does_not_trigger_reload():
    _check_scenario(r"""
function reloadForChangedBuild(data){
  if(data?.build==="new"&&data.client_schema===1){location.reload();return true}
  return false;
}
(async()=>{
  steps=Array(50).fill("invalid");let gaveUp=0;
  await scReloadWhenBack(()=>{gaveUp++});
  assert.equal(reloads,0);assert.equal(gaveUp,1);
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_same_build_recovery_after_outage_preserves_existing_page():
    _check_scenario(r"""
function reloadForChangedBuild(data){
  if(data?.build==="new"&&data.client_schema===1){location.reload();return true}
  return false;
}
(async()=>{
  steps=["down","invalid","up"];let recovered=0;
  await scReloadWhenBack(()=>{recovered++});
  assert.equal(reloads,0);assert.equal(recovered,1);assert.equal(calls,3);
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_new_build_after_outage_waits_for_valid_identity():
    _check_scenario(r"""
function reloadForChangedBuild(data){
  if(data?.build==="new"&&data.client_schema===1){location.reload();return true}
  return false;
}
(async()=>{
  steps=["down","invalid","new"];let recovered=0;
  await scReloadWhenBack(()=>{recovered++});
  assert.equal(reloads,1);assert.equal(recovered,0);assert.equal(calls,3);
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_concurrent_observers_reload_once_on_changed_build():
    _check_scenario(r"""
function reloadForChangedBuild(data){
  if(data?.build==="new"&&data.client_schema===1){location.reload();return true}
  return false;
}
(async()=>{
  steps=["down","invalid","new"];let reconciled=0;
  await Promise.all(Array.from({length:20},()=>scReloadWhenBack(()=>{reconciled++})));
  assert.equal(calls,3);assert.equal(reloads,1);assert.equal(reconciled,0);
  assert.equal(scReloadWhenBack.pending,null);
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_concurrent_observers_reconcile_independently_and_release_single_flight():
    _check_scenario(r"""
function reloadForChangedBuild(){return false}
(async()=>{
  steps=["down","up","down","up"];const reconciled=[];
  await Promise.all([scReloadWhenBack(()=>reconciled.push("header")),
                     scReloadWhenBack(()=>reconciled.push("settings"))]);
  assert.equal(calls,2);assert.equal(reloads,0);
  assert.deepEqual(reconciled.sort(),["header","settings"]);
  assert.equal(scReloadWhenBack.pending,null);
  await scReloadWhenBack(()=>reconciled.push("next"));
  assert.equal(calls,4);assert.equal(reconciled.length,3);
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_failed_probes_back_off_and_observation_has_wall_clock_budget():
    _check_scenario(r"""
function reloadForChangedBuild(){return false}
(async()=>{
  let now=100000;const delays=[];Date.now=()=>now;
  global.setTimeout=(f,ms)=>{delays.push(ms);now+=ms;return realSetTimeout(f,0)};
  steps=Array(180).fill("down");let reconciled=0;
  await scReloadWhenBack(()=>{reconciled++});
  assert.deepEqual(delays.slice(0,5),[500,500,1000,2000,2000]);
  assert.equal(calls,47);
  assert.ok(now-100000>=90000&&now-100000<92000);
  assert.equal(reconciled,1);assert.equal(reloads,0);
  assert.equal(scReloadWhenBack.pending,null);
})().catch(e=>{console.error(e);process.exitCode=1});
""")



def test_compatible_release_rolls_reconcile_immediately_without_reload():
    from portal_page_build_js import SCRIPT

    matcher = r"""
const PAGE_BUILD="2.9.1-aaaaaaaaaaaa",CLIENT_SCHEMA=1;
const paneUnchanged=()=>false,rollSilently=()=>{reloads++},showUpdateNotice=()=>{reloads++};
""" + SCRIPT
    _check_scenario(r"""
(async()=>{
  // The document remains v2.9.1; the host was observed at v2.9.2 earlier.
  const b=v=>({build:"2.9."+v+"-aaaaaaaaaaaa",client_schema:1});
  assert.equal(reloadForChangedBuild(b(2)),false);
  const replies=[b(2),{},b(3),b(3),b(4),b(4),b(2)];
  fetch=async()=>({ok:true,json:async()=>replies[calls++]});
  const settled=[];
  await Promise.all([scReloadWhenBack(()=>settled.push("header")),
                     scReloadWhenBack(()=>settled.push("settings"))]);
  assert.equal(calls,3);assert.equal(reloads,0);
  assert.deepEqual(settled.sort(),["header","settings"]);
  assert.equal(lastCompatiblePageBuild,b(3).build);
  await scReloadWhenBack(()=>settled.push("next"));
  assert.equal(calls,5);assert.equal(lastCompatiblePageBuild,b(4).build);
  // A rollback also reconciles: it does not assert successful activation.
  await scReloadWhenBack(()=>settled.push("rollback"));
  assert.equal(calls,7);assert.equal(lastCompatiblePageBuild,b(2).build);
  assert.equal(PAGE_BUILD,b(1).build);assert.equal(reloads,0);
})().catch(e=>{console.error(e);process.exitCode=1});
""", matcher=matcher)


def test_compatible_release_already_observed_is_not_a_new_transition():
    from portal_page_build_js import SCRIPT

    matcher = r"""
const PAGE_BUILD="2.9.1-aaaaaaaaaaaa",CLIENT_SCHEMA=1;
const paneUnchanged=()=>false,rollSilently=()=>{reloads++},showUpdateNotice=()=>{reloads++};
""" + SCRIPT
    _check_scenario(r"""
(async()=>{
  const current={build:"2.9.2-aaaaaaaaaaaa",client_schema:1};
  reloadForChangedBuild(current);
  fetch=async()=>{calls++;return {ok:true,json:async()=>current}};
  let settled=0;
  await scReloadWhenBack(()=>settled++);
  assert.equal(calls,42);assert.equal(settled,1);assert.equal(reloads,0);
})().catch(e=>{console.error(e);process.exitCode=1});
""", matcher=matcher)
