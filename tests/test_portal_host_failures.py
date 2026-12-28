"""Host-only web notice for unexpected background failures (#3413)."""
from __future__ import annotations

import json
import shutil
import subprocess
import threading
from types import SimpleNamespace

import pytest

import failure_boundary
import portal_host_failures as phf


def _failure(**kw):
    base = dict(title=failure_boundary.TITLE, steps=failure_boundary.STEPS,
                detail="ValueError: /home/me/secret.mkv @ x.py:1 f")
    return failure_boundary.UserFailure(**{**base, **kw})


def test_generic_failure_is_civil_and_points_at_the_web_report_control():
    notices = phf.FailureNotices(clock=lambda: 5.0)
    notices.present(_failure())
    [item] = notices.since(0)
    assert item["seq"] == 1 and item["at"] == 5.0 and item["code"] == "internal.unexpected"
    assert item["message"] == _failure().message
    assert item["steps"] == list(phf.WEB_STEPS) and "Help menu" not in json.dumps(item)
    assert "secret" not in json.dumps(item) and "ValueError" not in json.dumps(item)


def test_catalogued_failure_keeps_its_reviewed_steps():
    notices = phf.FailureNotices()
    notices.present(_failure(title="Disk full. Free space.", steps=("Free space.",), reviewed=True,
                             code="app.store_corrupt_set_aside"))
    assert notices.since(0)[0]["steps"] == ["Free space."]


def test_record_is_bounded_and_since_returns_only_newer():
    notices = phf.FailureNotices(limit=3)
    for _ in range(5):
        notices.present(_failure())
    assert [n["seq"] for n in notices.since(0)] == [3, 4, 5]
    assert [n["seq"] for n in notices.since(4)] == [5]
    notices.since(0)[0]["steps"].append("x")
    assert "x" not in notices.since(0)[0]["steps"], "callers get copies"


def test_uncaught_thread_exception_reaches_the_record_once_rate_limited(monkeypatch):
    notices = phf.FailureNotices()
    monkeypatch.setattr(phf, "_bridge", None)
    previous = (threading.excepthook,)
    import sys
    saved = (sys.excepthook, threading.excepthook, sys.unraisablehook)
    monkeypatch.setattr(threading, "excepthook", lambda args: None)
    try:
        bridge = phf.install(notices)
        assert phf.install(notices) is bridge, "hooks are chained once per process"
        for _ in range(2):
            worker = threading.Thread(target=lambda: (_ for _ in ()).throw(RuntimeError("boom /tmp/x")))
            worker.start()
            worker.join()
        items = notices.since(0)
        assert len(items) == 1, "the Notifier rate-limits a repeating failure"
        assert "boom" not in items[0]["message"]
    finally:
        sys.excepthook, threading.excepthook, sys.unraisablehook = saved
    del previous


class _Handler:
    def __init__(self, host, body=None):
        self.server = SimpleNamespace(session_key_is_host=lambda key: host,
                                      _session_key=lambda token: "k")
        self._body_cache = body or {}
        self.sent, self.errors = [], []

    def _cookie_token(self): return "t"
    def _send(self, status, payload): self.sent.append((status, payload))
    def _error(self, status, message): self.errors.append((status, message))


def test_route_is_host_only_and_honours_since(monkeypatch):
    notices = phf.FailureNotices()
    monkeypatch.setattr(phf, "_SHARED", notices)
    notices.present(_failure())
    notices.present(_failure())
    guest = _Handler(False)
    phf.failures_response(guest)
    assert guest.errors == [(403, "Only the host computer can use this")] and not guest.sent
    host = _Handler(True, {"since": 1})
    phf.failures_response(host)
    status, payload = host.sent[0]
    assert status == 200 and payload["epoch"] == phf.EPOCH
    assert [n["seq"] for n in payload["failures"]] == [2]
    for bad in ("1", -3, True, None):
        h = _Handler(True, {"since": bad})
        phf.failures_response(h)
        assert len(h.sent[0][1]["failures"]) == 2


def test_update_route_dispatches_the_failures_action():
    import portal_host_maintenance as hm
    assert hm.ACTIONS["failures"] == "failures_response"
    assert 'id="hostFailureNotice"' in hm.panel_html()


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js not installed")
def test_banner_shows_newest_counts_earlier_and_dismiss_survives_reload():
    script = phf.PANEL.split('<script type="text/javascript">', 1)[1].rsplit("</script>", 1)[0]
    harness = r"""
const assert=require("node:assert/strict");
const els={};
function el(id){return els[id]||(els[id]={id,hidden:id==="hostFailureNotice",textContent:"",dataset:{},children:[],
  replaceChildren(...c){this.children=c},addEventListener(t,f){this["on"+t]=f},before(){}})}
const store={};
const sessionStorage={getItem:k=>k in store?store[k]:null,setItem:(k,v)=>{store[k]=String(v)}};
let observer=null;
class MutationObserver{constructor(f){observer=f}observe(){}}
const timers=[];const setTimeout=(f,ms)=>{timers.push([f,ms]);return timers.length},clearTimeout=()=>{};
let responses=[],asked=[];
const post=async(path,body)=>{asked.push(body);return responses.shift()};
const document={hidden:false,getElementById:el,createElement:()=>({textContent:""}),addEventListener(t,f){document["on"+t]=f}};
el("hostSettingsControls").hidden=false;el("dashboard");
const flush=()=>new Promise(r=>setImmediate(r));
async function boot(){(new Function("document","sessionStorage","MutationObserver","setTimeout","clearTimeout","post",SCRIPT))(document,sessionStorage,MutationObserver,setTimeout,clearTimeout,post);for(let i=0;i<4;i++)await flush()}
const N=(seq,message)=>({seq,message,code:"internal.unexpected",steps:["Retry the action."]});
(async()=>{
  responses=[{ok:true,epoch:"e1",failures:[N(1,"First"),N(2,"Second")]}];
  await boot();
  assert.equal(asked.length,1,"a fresh page asks once");
  const box=el("hostFailureNotice");
  assert.equal(box.hidden,false);
  assert.equal(el("hostFailureNoticeMessage").textContent,"Second");
  assert.match(el("hostFailureNoticeMore").textContent,/1 earlier problem/);
  assert.equal(timers.at(-1)[1],60000);
  el("hostFailureNoticeDismiss").onclick();
  assert.equal(box.hidden,true);
  assert.equal(store.sc_failure_notice_seen,"e1:2");
  // Reload, same process: nothing new, nothing shown.
  delete els.hostFailureNotice;responses=[{ok:true,epoch:"e1",failures:[]}];asked=[];
  await boot();
  assert.equal(el("hostFailureNotice").hidden,true);
  assert.deepEqual(asked[0],{action:"failures",since:2});
  // The process restarted: its sequence starts again and must not be hidden.
  delete els.hostFailureNotice;responses=[{ok:true,epoch:"e2",failures:[]},{ok:true,epoch:"e2",failures:[N(1,"After restart")]}];asked=[];
  await boot();
  assert.deepEqual(asked[1],{action:"failures",since:0});
  assert.equal(el("hostFailureNoticeMessage").textContent,"After restart");
  assert.equal(el("hostFailureNotice").hidden,false);
})().catch(e=>{console.error(e);process.exitCode=1});
""".replace("SCRIPT", json.dumps(script))
    result = subprocess.run(["node", "-"], input=harness, text=True, capture_output=True, timeout=30)
    assert result.returncode == 0, result.stderr
