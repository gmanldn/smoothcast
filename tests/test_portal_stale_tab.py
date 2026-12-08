"""Stale browser tabs must reload before presenting an obsolete join screen."""
import json
import shutil
import subprocess

import pytest

import portal
from test_portal import PortalRig


def test_unauthenticated_status_and_config_expose_current_build():
    rig = PortalRig()
    try:
        for path, expected in (("/api/status", 401), ("/api/session", 401),
                               ("/api/config", 200)):
            status, body, headers = rig.request("GET", path)
            assert status == expected
            assert headers["Cache-Control"] == "no-store"
            data = json.loads(body)
            assert data["build"] == portal.page_build()
            assert data["client_schema"] == portal.CLIENT_SCHEMA
            assert "csrf" not in data
            assert "participant" not in data
    finally:
        rig.close()


@pytest.mark.skipif(not shutil.which("node"), reason="requires Node.js")
def test_build_change_reloads_once_and_preserves_active_upload():
    source = portal._HTML.split("<script>", 1)[1].split("</script>", 1)[0]
    script = source[source.index("function showUpdateNotice(){"):
                    source.index("const clientHeaders=")]
    harness = r"""
const assert = require("node:assert/strict");
const PAGE_BUILD="old",CLIENT_SCHEMA=1;
let stalePage=false,uploading=false,casting=false,reloads=0,stops=0,ready=0;
const elements=new Map();
const document={getElementById(id){
  if(!elements.has(id))elements.set(id,{hidden:false,files:[],focus(){},addEventListener(){}});
  return elements.get(id);
}};
const location={reload(){reloads++}};
const window={scBootReady(){ready++}};
const roomEvents={stop(){stops++}};
function stopPlayhead(){}
async function syncRemoteWakeLock(){}
"""
    checks = r"""
assert.equal(reloadForChangedBuild({error:"Session expired"}),false);
assert.equal(reloadForChangedBuild({build:"old",client_schema:1}),false);
assert.equal(reloads,0);
assert.equal(reloadForChangedBuild({build:"new",client_schema:1}),true);
assert.equal(document.getElementById("login").hidden,true);
assert.equal(reloads,1);
assert.equal(stalePage,true);
assert.equal(reloadForChangedBuild({build:"new",client_schema:1}),true);
assert.equal(reloads,1);
assert.equal(stops,1);
stalePage=false;uploading=true;
showUpdateNotice();
assert.equal(reloads,1);
assert.equal(ready,1);
assert.equal(document.getElementById("updateNotice").hidden,false);
stalePage=false;uploading=false;
document.getElementById("videoFile").files=[{name:"selected.mp4"}];
showUpdateNotice();
assert.equal(reloads,1);
assert.equal(ready,2);
"""
    subprocess.run(["node", "-"], input=harness + script + checks,
                   text=True, check=True, timeout=30)


@pytest.mark.skipif(not shutil.which("node"), reason="requires Node.js")
def test_acknowledged_settings_and_cleared_link_do_not_block_rollover():
    import portal_page_js
    import portal_page_update_js

    script = portal_page_update_js.JS.split("// Session-local restoration", 1)[1]
    # This module is not the assembled page script: extract its own IIFE,
    # rather than letting the page-slice guard resolve a generic marker there.
    _, marker, body = script.partition("(()=>{")
    assert marker, "missing draft restoration IIFE"
    script = marker + body
    source = portal_page_js.JS
    save = source[source.index("async function saveHostSetting("):
                  source.index("// Settings sub-navigation")]
    reload = source[source.index("function showUpdateNotice(){"):
                    source.index("const clientHeaders=")]
    harness = r"""
const assert=require("node:assert/strict"),elements=new Map(),listeners={};
const PAGE_BUILD="old",CLIENT_SCHEMA=1;
let stalePage=false,uploading=false,casting=false,csrf="paired",reloads=0,fail=false;
function $(id){
  if(!elements.has(id))elements.set(id,{id,value:"",files:[],matches(){return true},focus(){},addEventListener(){}});
  return elements.get(id);
}
const window={},document={getElementById:$,addEventListener:(event,fn)=>listeners[event]=fn};
const location={reload(){reloads++}},roomEvents={stop(){}};
function stopPlayhead(){}
async function syncRemoteWakeLock(){}
function renderHostSettings(){}
async function post(path,{key,value}){if(fail)throw Error("offline");return {settings:{[key]:value}}}
"""
    checks = r"""
(async()=>{
  const edit=id=>{const el=$(id);listeners.input({target:el});return el};
  edit("settingsFilter");edit("settingsGroupSelect");
  assert.equal(window.scHasDrafts(),false);
  const link=edit("linkInput");link.value="https://example.org";
  assert.equal(window.scHasDrafts(),true);
  link.value="";assert.equal(window.scHasDrafts(),false);
  const a=edit("hostSetting-a"),b=edit("hostSetting-b");
  await saveHostSetting("a",a);
  assert.equal(window.scHasDrafts(),true);
  fail=true;await saveHostSetting("b",b);
  assert.equal(window.scHasDrafts(),true);
  reloadForChangedBuild({build:"new",client_schema:1});
  assert.equal(reloads,0);
  stalePage=false;fail=false;await saveHostSetting("b",b);
  assert.equal(window.scHasDrafts(),false);
  reloadForChangedBuild({build:"new",client_schema:1});
  assert.equal(reloads,1);
})().catch(e=>{console.error(e);process.exitCode=1});
"""
    subprocess.run(["node", "-"], input=harness + script + save + reload + checks,
                   text=True, check=True, timeout=30)
