"""Stale-runtime notice for the web header (#3394): GTK's restart warning, GUI-free."""
from __future__ import annotations

import json
import shutil
import subprocess

import pytest

import portal_page_js
import update_js_slice
import runtime_staleness

OLD, NEW = "a" * 40, "b" * 40


def _tree(tmp_path, *, ver="3.0.1", head=OLD):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "version.py").write_text(
        "MAJOR = {}\nMINOR = {}\nPATCH = {}\n".format(*ver.split(".")), encoding="utf-8")
    if head is not None:
        (tmp_path / ".git").mkdir()
        (tmp_path / ".git" / "HEAD").write_text(head + "\n", encoding="ascii")
    return tmp_path


def test_matching_version_and_revision_is_not_stale(tmp_path):
    root = _tree(tmp_path)
    assert runtime_staleness.status(root, running_version="3.0.1", running_revision=OLD) == {"stale": False}


def test_newer_version_on_disk_asks_for_a_relaunch(tmp_path):
    root = _tree(tmp_path, ver="3.0.2")
    got = runtime_staleness.status(root, running_version="3.0.1", running_revision=OLD)
    assert got["stale"] and got["kind"] == "version"
    assert (got["running"], got["disk"]) == ("3.0.1", "3.0.2")
    assert "v3.0.2" in got["headline"] and "v3.0.1" in got["headline"]
    assert "quit and reopen" in got["detail"]


def test_same_version_new_commit_reports_short_revisions(tmp_path):
    root = _tree(tmp_path, head=NEW)
    got = runtime_staleness.status(root, running_version="3.0.1", running_revision=OLD)
    assert got["kind"] == "revision" and (got["running"], got["disk"]) == (OLD[:8], NEW[:8])
    assert OLD not in json.dumps(got), "only short revisions reach the page"


@pytest.mark.parametrize("running_revision, head", [(None, NEW), (OLD, None), (OLD, "garbage")])
def test_unknown_identity_is_never_a_guessed_warning(tmp_path, running_revision, head):
    root = _tree(tmp_path, head=head)
    assert runtime_staleness.status(root, running_version="3.0.1",
                                    running_revision=running_revision or "") == {"stale": False}


def test_unreadable_version_file_is_not_stale(tmp_path):
    assert runtime_staleness.status(tmp_path, running_version="3.0.1", running_revision="") == {"stale": False}


def test_update_route_publishes_runtime_status(monkeypatch):
    from types import SimpleNamespace
    import portal_host_maintenance as hm
    import portal_update_http as http
    stale = {"stale": True, "kind": "version", "headline": "h", "detail": "d"}
    monkeypatch.setattr(runtime_staleness, "status", lambda: stale)
    monkeypatch.setattr(hm, "release_notes", lambda: [])
    monkeypatch.setattr(hm, "link_setup_status", lambda: {})
    sent = []
    handler = SimpleNamespace(
        server=SimpleNamespace(update_runner=SimpleNamespace(snapshot=lambda: {"state": "current"})),
        client_address=("192.168.1.9", 1), _authorized=lambda *a, **k: True,
        _throttle=lambda *a, **k: False, _body=lambda: {},
        _send=lambda status, payload: sent.append((status, payload)), _error=sent.append)
    assert http.route(handler, "GET", "/api/update")
    assert sent[0][0] == 200 and sent[0][1]["runtime"] == stale


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js not installed")
@pytest.mark.parametrize("runtime, expect", [
    ({"stale": True, "headline": "Old code loaded.", "detail": "Quit and reopen."},
     "Old code loaded. — Quit and reopen."),
    ({"stale": False}, "Up to date"),
])
@pytest.mark.parametrize("can_start", [True, False])
def test_header_shows_runtime_notice_above_install_status(runtime, expect, can_start):
    js = portal_page_js.JS
    start = js.index('(function(){\n  const btn=document.getElementById("updateBtn")')
    block = update_js_slice.with_rollover(js, js[start:js.index("\n})();", start) + len("\n})();")])
    payload = {"ok": True, "state": "current", "can_start": can_start,
               "home": {"state": "current", "headline": "Up to date", "tone": "ok",
                        "action": "check" if can_start else None},
               "install": {"available": True, "restart_needed": True, "tone": "info",
                           "headline": "Staged update ready"},
               "runtime": runtime}
    harness = """
const assert=require("node:assert/strict");
const btn={hidden:true,disabled:false,dataset:{},addEventListener(){},setAttribute(k,v){this[k]=v},removeAttribute(k){delete this[k]}};
const line={hidden:true,dataset:{}};
const document={hidden:false,getElementById:id=>id==="updateBtn"?btn:line,addEventListener(){}};
const window={addEventListener(){}},clientHeaders={};
let csrf="paired",stalePage=false;
const reloadForChangedBuild=()=>false,post=async()=>({ok:true}),showError=()=>{};
const fetch=async()=>({ok:true,json:async()=>(PAYLOAD)});
const setInterval=()=>1,clearInterval=()=>{};
BLOCK
(async()=>{
  window.updateTick(); await new Promise(setImmediate);
  assert.equal(line.hidden,true);
  assert.equal(btn.hidden,false);
  assert.equal(btn.disabled,!PAYLOAD.can_start);
  assert.equal(btn.dataset.updateAction,PAYLOAD.can_start?"check":undefined);
  assert.ok(btn.title.includes(EXPECT));
  assert.ok(btn["aria-label"].includes(EXPECT));
  if(PAYLOAD.runtime.stale){
    assert.equal(btn.dataset.statusTone,"warn");
    assert.equal(btn.dataset.statusDetail,undefined);
    assert.ok(!btn.title.includes("Staged update ready"));
    assert.doesNotMatch(btn.title,/up to date/i);
    assert.equal(btn.textContent,"Restart needed");
  }else{
    assert.equal(btn.dataset.statusTone,"ok");
    assert.equal(btn.textContent,"Up to date");
    assert.equal(btn.dataset.statusDetail,undefined);
    assert.doesNotMatch(btn.title,/Staged update ready|restart|reboot/i);
  }
})().catch(e=>{console.error(e);process.exitCode=1});
""".replace("PAYLOAD", json.dumps(payload)).replace("EXPECT", json.dumps(expect)).replace("BLOCK", block)
    result = subprocess.run(["node", "-"], input=harness, text=True, capture_output=True, timeout=30)
    assert result.returncode == 0, result.stderr
