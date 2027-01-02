"""LAN dashboard HTTP behavior using only a private loopback test listener."""
from __future__ import annotations

from http.client import HTTPConnection
import os
from pathlib import Path
import shutil
import subprocess
import re
from types import MethodType, SimpleNamespace
import sys
import tempfile
import threading
import json
import time
from unittest import mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import error_log
import js_slice
import portal
from gui_source import requires_gui_modules
from portal_url_contract import assert_no_literal_http_destination
import portal_cast_upload


PIN = "234567"

# A hosted runner can abort a loopback connection under load (Windows WinError
# 10053, raised as ConnectionAbortedError, or a reset). Reads and pre-dispatch
# refusals are idempotent, so an opt-in caller may retry once; mutating calls
# stay single-shot because a resent write is not idempotent.
_TRANSIENT_CONNECTION_ERRORS = (ConnectionAbortedError, ConnectionResetError,
                                BrokenPipeError, ConnectionRefusedError, TimeoutError)


def _keep_out_of_the_users_log():
    """Probe and screenshot scripts run this rig in the user's HOME, without conftest (#9809)."""
    if "PYTEST_CURRENT_TEST" not in os.environ and not isinstance(error_log.LOG, _ProbeLog):
        error_log.LOG = _ProbeLog(Path(tempfile.mkdtemp(prefix="smoothcast-probe-")) / error_log.FILENAME)


class _ProbeLog(error_log.ErrorLog):
    pass


class PortalRig:
    def __init__(self, uploads=None, clock=None, queue=None):
        _keep_out_of_the_users_log()
        self.calls = []
        self.queue = list(queue or [])
        self.settings = portal.settings_catalog.host_setting_values({})

        def dispatch(action, payload):
            self.calls.append((action, payload))
            if action == "status":
                return {"title": "sample.mp4", "state": "PLAYING", "queue": self.queue}
            if action == "room_rename":
                self.server.room.set_name(payload["name"])
                return {"name": self.server.room.name}
            if action == "settings_read":
                return dict(self.settings)
            if action == "settings_update":
                if "settings" in payload:
                    for entries in payload["settings"].values():
                        for key, value in entries.items():
                            checked_key, checked = portal.settings_catalog.validate_host_setting(key, value)
                            self.settings[checked_key] = checked
                    return dict(self.settings)
                key, value = portal.settings_catalog.validate_host_setting(
                    payload.get("key"), payload.get("value"))
                self.settings[key] = value
                if key == "color_scheme":
                    self.settings["auto_theme"] = False
                return dict(self.settings)
            return "accepted"

        self.server = portal._PortalHTTPServer(("127.0.0.1", 0), PIN, dispatch,
                                                uploads=uploads, clock=clock or time.monotonic)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever,
                                       kwargs={"poll_interval": 0.02}, daemon=True)
        self.thread.start()

    @property
    def host(self):
        return f"127.0.0.1:{self.port}"

    def request(self, method, path, body=None, *, cookie=None, csrf=None, origin=None, host=None,
                content_type=None, extra_headers=None, retry_transient=False):
        headers = {"Host": host or self.host}
        if origin is not None:
            headers["Origin"] = origin
        if cookie:
            headers["Cookie"] = cookie
        if csrf is not None:
            headers["X-CSRF-Token"] = csrf
        if body is not None:
            if isinstance(body, dict):
                headers["Content-Type"] = "application/json"
                body = json.dumps(body).encode()
            elif content_type:
                headers["Content-Type"] = content_type
        headers.update(extra_headers or {})
        # 30 s: completing an upload hashes and fsyncs, which is slow on loaded Windows runners.
        # ``retry_transient`` retries a transport abort once for an idempotent caller;
        # a second abort still surfaces, so a genuine failure is never hidden.
        attempts = 2 if retry_transient else 1
        last_error: Exception | None = None
        for _attempt in range(attempts):
            conn = HTTPConnection("127.0.0.1", self.port, timeout=30)
            try:
                conn.request(method, path, body=body, headers=headers)
                response = conn.getresponse()
                return response.status, response.read(), dict(response.getheaders())
            except _TRANSIENT_CONNECTION_ERRORS as exc:
                last_error = exc
            finally:
                conn.close()
        assert last_error is not None
        raise last_error

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(3)


@pytest.fixture
def rig():
    value = PortalRig()
    yield value
    value.close()


def test_request_without_retry_surfaces_a_transient_connection_abort(monkeypatch):
    value = PortalRig()
    try:
        class _AlwaysAbort(HTTPConnection):
            def getresponse(self, *_args, **_kwargs):
                raise ConnectionAbortedError(10053, "aborted by the host machine")

        monkeypatch.setitem(globals(), "HTTPConnection", _AlwaysAbort)
        with pytest.raises(ConnectionAbortedError):
            value.request("GET", "/api/status")
    finally:
        value.close()


def test_request_retries_one_transient_connection_abort_then_succeeds(monkeypatch):
    value = PortalRig()
    try:
        aborts: list[int] = []

        class _AbortOnce(HTTPConnection):
            def getresponse(self, *args, **kwargs):
                aborts.append(1)
                if len(aborts) == 1:
                    raise ConnectionAbortedError(10053, "aborted by the host machine")
                return super().getresponse(*args, **kwargs)

        monkeypatch.setitem(globals(), "HTTPConnection", _AbortOnce)
        status, _body, _headers = value.request("GET", "/api/status", retry_transient=True)
        assert isinstance(status, int)
        assert len(aborts) == 2  # the aborted attempt plus exactly one retry
    finally:
        value.close()


def test_request_retries_once_then_surfaces_a_persistent_abort(monkeypatch):
    value = PortalRig()
    try:
        aborts: list[int] = []

        class _AlwaysAbort(HTTPConnection):
            def getresponse(self, *_args, **_kwargs):
                aborts.append(1)
                raise ConnectionAbortedError(10053, "aborted by the host machine")

        monkeypatch.setitem(globals(), "HTTPConnection", _AlwaysAbort)
        with pytest.raises(ConnectionAbortedError):
            value.request("GET", "/api/status", retry_transient=True)
        assert len(aborts) == 2  # one bounded retry, then the real failure surfaces
    finally:
        value.close()


def decode(body):
    import json
    return json.loads(body)


def test_pin_is_six_securely_selected_digits():
    assert len(portal.new_pin()) == portal.PIN_LENGTH
    assert set(portal.new_pin()).issubset(set(portal.PIN_DIGITS))
    choices = iter("123456")
    assert portal.new_pin(choice=lambda _alphabet: next(choices)) == "123456"


def test_friendly_name_is_short_lowercase_and_stable():
    assert portal.friendly_name("Living-Room Laptop") == "smoothcast-living-room-laptop"
    assert portal.friendly_name("smoothcast") == "smoothcast"
    assert portal.friendly_name("  --  ") == "smoothcast"
    assert portal.friendly_name("A" * 80) == "smoothcast-" + "a" * 21
    assert portal.valid_friendly_name("smoothcast-lounge")
    assert not portal.valid_friendly_name("SmoothCast")
    assert not portal.valid_friendly_name("bad name")
    assert not portal.valid_friendly_name("")


def test_portal_rejects_non_rfc1918_addresses():
    for address in ("0.0.0.0", "127.0.0.1", "169.254.1.2", "203.0.113.10", "8.8.8.8"):
        with pytest.raises(portal.PortalError):
            portal.Portal(address, lambda *_args: {})


def test_portal_server_scope_is_cancelled_when_stopped():
    server = portal._PortalHTTPServer(("127.0.0.1", 0), PIN, lambda *_args: {})
    runtime = portal.task_runtime.shared()
    scope = runtime.scope()
    thread = runtime.spawn_daemon(
        "portal-test-server", scope,
        lambda _scope: server.serve_forever(poll_interval=0.01),
    )
    assert thread is not None and thread.is_alive()
    host = object.__new__(portal.Portal)
    host.server = server
    host.thread = thread
    host._server_scope = scope
    host.peers = None
    host._zeroconf = None
    host._service_info = None
    host.stop()
    assert scope.cancelled
    assert not thread.is_alive()


def test_portal_stop_overlaps_the_mdns_goodbye_with_the_server_stop(monkeypatch):
    import threading
    server_stopping = threading.Event()
    seen = {}

    def slow_goodbye(_zeroconf, _info):
        # The goodbye broadcasts take a quarter second; the server stop must not wait behind them.
        seen["overlapped"] = server_stopping.wait(2.0)
        seen["done"] = True

    monkeypatch.setattr(portal.room_presence, "unadvertise", slow_goodbye)

    class Server:
        uploads = None

        def shutdown(self):
            server_stopping.set()

        def server_close(self):
            pass

    class Thread:
        def is_alive(self):
            return False

    host = object.__new__(portal.Portal)
    host.server, host.thread, host.peers = Server(), Thread(), None
    host._server_scope = None
    host._zeroconf, host._service_info = object(), object()
    host.thread.is_alive = lambda: True
    host.thread.join = lambda timeout=None: None
    host.stop()
    assert seen == {"overlapped": True, "done": True}   # and stop() still waited for the goodbye


@pytest.mark.skipif(not shutil.which("node"), reason="requires Node.js")
def test_up_next_render_preserves_focus_and_labels_queue_actions():
    source = portal._HTML.split("<script>", 1)[1].split("</script>", 1)[0]
    script = source[source.index("let queueRenderKey=null,queuePressed="):source.index("let statusRequest=null")]
    script += js_slice.functions(source, "queueTransferFacts", "appendQueueFacts")
    script += js_slice.functions(source, "fileUnits")
    script += js_slice.functions(source, ("clock", "s"))
    harness = r"""
const assert = require("node:assert/strict");
let textWrites=0,attributeWrites=0,replacements=0;
class Element {
  get textContent(){return this._text||""}
  set textContent(value){textWrites++;this._text=value}
  constructor(tag){this.tagName=tag;this.children=[];this.dataset={};this.attributes={};this.listeners={};this.parentElement=null;this.className="";this.textContent="";this.classList={add:name=>{this.className+=(this.className?" ":"")+name},contains:name=>this.className.split(" ").includes(name)}}
  append(...items){for(const item of items){if(item.parentElement){const siblings=item.parentElement.children;const i=siblings.indexOf(item);if(i>=0)siblings.splice(i,1)}item.parentElement=this;this.children.push(item)}}
  replaceChildren(...items){replacements++;this.children=[];this.append(...items)}
  addEventListener(name,handler){const earlier=this.listeners[name];this.listeners[name]=earlier?event=>{earlier(event);handler(event)}:handler} // like the DOM, keep every listener
  setAttribute(name,value){attributeWrites++;this.attributes[name]=String(value)}
  getAttribute(name){return this.attributes[name]??null}
  closest(selector){const field=selector==="[data-queue-id]"?"queueId":selector==="[data-queue-action]"?"queueAction":null;if(!field)return null;for(let node=this;node;node=node.parentElement)if(node.dataset[field])return node;return null}
  contains(node){for(let current=node;current;current=current.parentElement)if(current===this)return true;return false}
  focus(){document.activeElement=this}
}
const queue=new Element("ul");queue.focus=()=>{document.activeElement=queue};
const document={activeElement:null,createElement:tag=>new Element(tag),addEventListener(){}};
const elements={queue,removeSelectedQueue:new Element("button"),queueFeedback:new Element("p")};function $(id){return elements[id]}
let queueRevision=0,queueCommandSeq=0,csrf="session",stalePage=false;
const window={confirm:()=>true};
let serverQueue=[],serverRevision=0;const posts=[];
async function fetch(){return {ok:true,json:async()=>({ok:true,state:{queue:serverQueue,queue_revision:serverRevision}})}}
async function post(_path,body){posts.push(body);const gone=new Set(body.ids||[body.id]);serverQueue=serverQueue.filter(item=>!gone.has(String(item.id)));serverRevision++;return {ok:true,message:"Removed selected items from Up Next."}}
function applyStatus(snapshot){renderQueue(snapshot.state.queue,snapshot.state.queue_revision);return true}
async function refresh(){renderQueue(serverQueue,serverRevision)}
const calls=[];function act(...args){calls.push(args)}
function paintIncoming(){}  // DOM painting lives outside the extracted slice
"""
    scenario = r"""
const initial=[{id:"a",title:"Alpha",votes:2},{id:"b",title:"Beta",voted:true}];
renderQueue(initial);
const originalRow=queue.children[0];
assert.equal(queue.children[0].getAttribute("aria-posinset"),"1");
assert.equal(queue.children[1].getAttribute("aria-setsize"),"2");
const buttons=queue.children[0].children[1].children;
const selectAlpha=queue.children[0].children[0].children[3];
const selectBeta=queue.children[1].children[0].children[3];
assert.equal(selectAlpha.type,"checkbox");
assert.equal(selectAlpha.getAttribute("aria-label"),"Select Alpha for queue management");
queue.listeners.change({target:Object.assign(selectAlpha,{checked:true})});
queue.listeners.change({target:Object.assign(selectBeta,{checked:true})});
assert.equal(elements.removeSelectedQueue.disabled,false);
assert.equal(elements.removeSelectedQueue.textContent,"Remove selected (2)");
assert.deepEqual([...selectedQueueIds], ["a","b"]);
queue.listeners.change({target:Object.assign(selectAlpha,{checked:false})});
assert.equal(elements.removeSelectedQueue.textContent,"Remove selected (1)");
assert.deepEqual(buttons.map(button=>button.getAttribute("aria-label")),[
  "Vote for Alpha","Play Alpha now","Move Alpha earlier in Up Next","Move Alpha later in Up Next","Play Alpha next","Remove Alpha from Up Next"]);
assert.equal(buttons[2].disabled,true,"the first item cannot move earlier");
assert.equal(buttons[3].disabled,false,"the first item can move later");
queue.listeners.click({target:buttons[3]});
assert.deepEqual(calls[0], ["queue_move",undefined,{id:"a",position:1}]);
const betaRow=queue.children[1], betaPlay=betaRow.children[1].children[1];
betaPlay.focus();
renderQueue(initial.map(item=>({...item})));
assert.equal(queue.children[0],originalRow,"unchanged polling must retain the existing DOM row");
renderQueue([initial[1],initial[0]]);
const reorderedBetaPlay=queue.children[0].children[1].children.find(button=>button.dataset.queueAction==="play");
assert.equal(document.activeElement,reorderedBetaPlay,"reordering must restore focus to the same item and action");
assert.equal(reorderedBetaPlay,betaPlay,"reordering must not replace a pressed control");
queue.listeners.pointerdown({target:reorderedBetaPlay});
renderQueue([initial[0]]);
assert.equal(queue.children[0].dataset.queueId,"b","a pressed row stays until click");
queue.listeners.click({target:reorderedBetaPlay});
assert.deepEqual(calls.at(-1),["queue_play",undefined,{id:"b"}],"pressed button acts on original item");
releaseQueuePointer();
assert.equal(queue.children[0].dataset.queueId,"a");
assert.equal(document.activeElement,queue,"when the focused row disappears, focus returns to the queue");
const large=Array.from({length:101},(_,i)=>({id:"item-"+i,title:"Film "+i,votes:0}));
renderQueue(large);
const retained=queue.children.slice(), showMore=queue.children[100];
const focusedButton=queue.children[5].children[1].children[4];
focusedButton.focus();
textWrites=attributeWrites=replacements=0;
renderQueue(large.map((item,i)=>i===42?{...item,votes:1}:item));
assert.equal(textWrites,1,"a single remote vote changes one visible text field");
assert.equal(attributeWrites,0,"unchanged accessibility attributes must not be rewritten");
assert.equal(replacements,0,"metadata changes must not detach any queue row");
assert.deepEqual(queue.children,retained);
assert.equal(queue.children[100],showMore,"pagination control identity is stable");
assert.equal(document.activeElement,focusedButton);
assert.match(queue.children[42].children[0].children[1].textContent,/1 vote/);
// The real production byte formatter must run for a durable completed upload.
renderQueue([{id:"receipt",title:"Uploaded film",duration:90,media_kind:"video",
  transfer_receipt:{stage:"ready",size:2048,received:2048,committed:2048,source:"Upload → room"}}]);
const facts=Object.fromEntries(queue.children[0].children[2].children[0].children.map(
  cell=>[cell.children[0].textContent,cell.children[1].textContent]));
assert.equal(facts.Length,"1:30");
assert.equal(facts.Size,"2.0 KiB");
assert.equal(facts.Progress,"100% · 2.0 KiB");
assert.equal(facts["Durable bytes"],"2.0 KiB");
assert.equal(facts.Status,"Accepted by queue");
// Crawl state is visible in the actual rendered row, not inferred from source strings.
renderQueue([{id:"crawl",title:"Prepared film",crawl:{state:"indexing"}}]);
const crawlRow=queue.children[0];
assert.match(crawlRow.children[0].children[1].textContent,/Indexing/);
assert.equal(crawlRow.dataset.expanded,"false");
renderQueue([{id:"crawl",title:"Prepared film",crawl:{state:"ready"}}]);
assert.equal(queue.children[0],crawlRow);
assert.match(crawlRow.children[0].children[1].textContent,/Ready/);
assert.equal(crawlRow.dataset.expanded,"false");
serverQueue=[{id:"one",title:"First"},{id:"two",title:"Second"}];serverRevision=0;
renderQueue(serverQueue,serverRevision);
for(const row of queue.children){
  const checkbox=row.children[0].children[3];
  queue.listeners.change({target:Object.assign(checkbox,{checked:true})});
}
removeSelectedQueueItems().then(()=>{
  // Bulk removal is one batch request (ids[]) carrying the revision the user saw.
  assert.deepEqual(posts.map(item=>item.queue_revision),[0],"one batch removal uses the rendered authoritative revision");
  assert.deepEqual(posts[0].ids,["one","two"]);
  assert.deepEqual(serverQueue,[]);
  assert.equal(elements.queueFeedback.textContent,"Removed selected items from Up Next.");
}).catch(error=>{console.error(error);process.exitCode=1});
"""
    subprocess.run(["node", "-"], input=harness + script + scenario,
                   text=True, check=True, timeout=30)


@pytest.mark.skipif(not shutil.which("node"), reason="requires Node.js")
def test_browser_status_poll_handles_timeout_visibility_and_expired_session():
    script = portal._HTML.split("<script>", 1)[1].split("</script>", 1)[0]
    script = script.replace("__SC_PANES__", "{}")  # the page build injects the pane map
    harness = """
const assert = require("node:assert/strict");
const listeners = new Map(), timers = new Map();
const elements = new Map();
function element(id) {
  if(!elements.has(id)){
    elements.set(id, {files: [], children: [], value: "", options: [], hidden: false, textContent: "", className: "", dataset: {},
                      addEventListener(){}, focus(){this.focused=true},
                      getAttribute(){return null}, setAttribute(){}, removeAttribute(){},
                      contains(){return false}, closest(){return null}, querySelectorAll(){return []},
                      getContext(){return {clearRect(){}, drawImage(){}}},
                      classList: {add(){}, remove(){}, toggle(){}, contains(){return false}},
                      querySelector(){return element("loginButton")}});
  }
  return elements.get(id);
}
const document = {
  hidden: false,
  // Several independent features register visibilitychange handlers: keep all of them.
  addEventListener(name, handler){listeners.set(name, [...(listeners.get(name) || []), handler])},
  getElementById: element,
  querySelectorAll(){return []},
  querySelector(){return null}, // renderRoomIdentity reads #dashboard > nav
};
const fire = name => (listeners.get(name) || []).forEach(handler => handler());
const window = {addEventListener(){}};
const location = {origin:"http://127.0.0.1:4321", hash:"", pathname:"/",
                  search:"", reload(){}}; // Browser globals for room-share and blade controls.
let timerId = 0, requests = 0, respond;
const setTimeout = (callback, delay) => {
  timers.set(++timerId, {callback, delay});
  return timerId;
};
const clearTimeout = id => timers.delete(id);
const setInterval = () => 0; // background pollers must not keep the harness alive
const fetch = (_url, {signal}) => {
  if(_url==="/api/session")return Promise.resolve({status:401,ok:false,
    json:async()=>({ok:false,error:"Session expired",stream_epoch:"current-room-epoch"})});
  if(_url!=="/api/status")return Promise.resolve({status:404,ok:false,json:async()=>({})}); // other features' polls are not under test
  requests++;
  return new Promise((resolve, reject) => {
    respond = resolve;
    signal.addEventListener("abort", () => reject(signal.reason), {once:true});
  });
};
"""
    scenario = """
(async()=>{
  // Page boot starts its own session-restore request (with a 5 s abort deadline timer).
  // Let it settle so the timers counted below are the status poll's own; the poll
  // assertions are unchanged (#3363).
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(timers.size, 0);
  csrf = "paired";
  const first = refresh();
  await refresh();
  assert.equal(requests, 1);
  assert.equal(timers.size, 1);
  const deadline = [...timers.values()][0];
  assert.equal(deadline.delay, 5000);
  deadline.callback();
  await first;
  assert.equal(element("errorDash").textContent, "");
  assert.match(element("recoveryDetail").textContent, /timed out/);
  assert.equal(timers.size, 1);
  const retry = [...timers.values()][0];
  assert.ok(retry.delay >= 4000 && retry.delay <= 4500);
  document.hidden = true;
  fire("visibilitychange");
  assert.equal(timers.size, 0);
  document.hidden = false;
  fire("visibilitychange");
  assert.equal(requests, 2);
  pendingUpload = {path:"/api/uploads/stale"};
  uploading = true;
  activeUploadController = new AbortController();
  document.getElementById("videoFile").value = "stale.wav";
  respond({status:401, ok:false, json:async()=>({error:"Session expired"})});
  // The 401 now reconciles the existing cookie with /api/session before
  // expiring it. Drain that complete promise chain, not a guessed microtask count.
  await new Promise(resolve=>setImmediate(resolve));
  assert.equal(statusRequest,null);
  assert.equal(csrf, "");
  assert.equal(timers.size, 0);
  assert.equal(element("dashboard").hidden, true);
  assert.equal(element("uploadCard").hidden, true);
  assert.equal(element("login").hidden, false);
  assert.equal(element("pin").focused, true);
  assert.match(element("error").textContent, /current PIN/);
  assert.equal(activeUploadController.signal.aborted, true);
  assert.equal(element("loginButton").disabled, true);
  await assert.rejects(uploadRequest("GET", pendingUpload.path), {status:401});
  assert.equal(requests, 2);
  finishUpload();
  assert.equal(element("loginButton").disabled, false);
  assert.equal(pendingUpload, null);
  assert.equal(element("videoFile").value, "");
})().catch(error=>{console.error(error);process.exitCode=1});
"""
    subprocess.run(["node", "-"], input=harness + script + scenario,
                   text=True, check=True, timeout=30)


@pytest.mark.skipif(not shutil.which("node"), reason="requires Node.js")
def test_remote_wake_lock_persists_and_reacquires_only_while_visible():
    start = portal._HTML.index('const keepScreenOn=')
    end = portal._HTML.index('const PIN_REQUIRED=', start)
    script = portal._HTML[start:end]
    harness = """
const assert = require("node:assert/strict");
const storage = new Map([["sc_keep_screen_on", "1"]]);
const localStorage = {getItem:key=>storage.get(key),setItem:(key,value)=>storage.set(key,value)};
const checkbox = {checked:false,addEventListener(_event,handler){this.change=handler}};
const hint = {hidden:true};
const $ = id => id==="keepScreenOn"?checkbox:hint;
const document = {hidden:false};
const navigator = {wakeLock:{request}};
let csrf="",stalePage=false,requests=0,releases=0;
function request(type){
  assert.equal(type,"screen");
  requests++;
  return Promise.resolve({
    released:false,
    addEventListener(event,handler){assert.equal(event,"release");this.onrelease=handler},
    async release(){this.released=true;releases++;this.onrelease?.()},
  });
}
"""
    scenario = """
(async()=>{
  assert.equal(checkbox.checked,true);
  await syncRemoteWakeLock();
  assert.equal(requests,0,"a saved preference does not acquire before authentication");
  csrf="paired";
  await Promise.all([syncRemoteWakeLock(),syncRemoteWakeLock()]);
  assert.equal(requests,1,"only one request is in flight");
  document.hidden=true;
  await syncRemoteWakeLock();
  assert.equal(releases,1);
  document.hidden=false;
  await syncRemoteWakeLock();
  assert.equal(requests,2,"a visible tab reacquires the lock");
  checkbox.checked=false;
  await checkbox.change();
  assert.equal(storage.get("sc_keep_screen_on"),"0");
  assert.equal(releases,2);
  delete navigator.wakeLock;
  checkbox.checked=true;
  await checkbox.change();
  assert.equal(storage.get("sc_keep_screen_on"),"1");
  assert.equal(hint.hidden,false,"unsupported browsers show the dim hint");
  checkbox.checked=false;
  await checkbox.change();
  checkbox.checked=true;
  await checkbox.change();
  assert.equal(hint.hidden,true,"the hint is shown only once");
})().catch(error=>{console.error(error);process.exitCode=1});
"""
    subprocess.run(["node", "-"], input=harness + script + scenario,
                   text=True, check=True, timeout=30)


def _assert_local_http_references(page, svg_ns):
    recovery = 'link.href="http://127.0.0.1"+(location.port?":"+location.port:"")+"/#advancedPanel";'
    assert page.count(recovery) == 1
    assert "http://" not in page.replace(svg_ns, "").replace(recovery, "", 1)


@pytest.mark.parametrize("transform", [
    lambda page: page.replace("127.0.0.1", "example.invalid"),
    lambda page: page + 'fetch("http://example.invalid/")',
    lambda page: page + page,
])
def test_owner_recovery_url_allowlist_refuses_other_http_references(transform):
    page = 'link.href="http://127.0.0.1"+(location.port?":"+location.port:"")+"/#advancedPanel";'
    svg_ns = 'xmlns="http://www.w3.org/2000/svg"'
    _assert_local_http_references(page + svg_ns, svg_ns)
    with pytest.raises(AssertionError):
        _assert_local_http_references(transform(page), svg_ns)


def test_dashboard_html_is_local_and_contains_no_pin_or_status_data(rig):
    status, body, headers = rig.request("GET", "/")
    assert status == 200
    page = body.decode()
    assert "fetch(\"/api/status\"" in page
    # The page may only BUILD one canonical YouTube link to submit to this
    # host's own /api/link-jobs (#593); it must never reference external
    # resources, so that single literal is the whole allow-list.
    submitted = 'url:"https://www.youtube.com/watch?v="+result.id'
    assert page.count(submitted) <= 1
    # Link UX (#587) adds two non-fetched literals: input placeholder text and
    # a user-facing correction message. Allow-list exactly those, once each.
    prose = (
        'placeholder="https://youtu.be/… or magnet:…"',
        "Copy the complete YouTube Share link, including https://.",
    )
    local = page.replace(submitted, "")
    for literal in prose:
        assert local.count(literal) <= 1
        local = local.replace(literal, "")
    # Scripts may build a link at runtime; only visible markup must stay URL-free.
    local = re.sub(r"<script>.*?</script>", "", local, flags=re.S)
    # The inline brand SVG carries the standard SVG XML namespace. It names a
    # namespace, is never fetched, and HTML5 inline SVG does not need it, so
    # strip this one literal before the "no external resource" assertion.
    # #7598 retired the forced loopback redirect in favour of same-origin
    # recovery. The legacy fixture above still checks its exact allowlist;
    # the current page has a stronger contract: no literal HTTP destination.
    assert_no_literal_http_destination(page)
    assert "https://" not in local
    # Nothing may load an external resource, whatever its scheme spelling.
    for pattern in ('src="//', "href=\"//", "@import", "url(http", "url(//",
                    'action="http', "importScripts("):
        assert pattern not in page, pattern
    assert PIN not in page
    assert 'id="keepScreenOn" type="checkbox"' in page
    assert "Keep screen on" in page
    assert "For an iPad on a stand, turn on Guided Access" in page
    assert headers["Cache-Control"] == "no-store"
    assert "frame-ancestors 'none'" in headers["Content-Security-Policy"]
    assert "setTimeout(()=>{timedOut=true;controller.abort();},60000)" in page
    assert 'if(timedOut)error=Object.assign(Error("The SmoothCast computer did not respond within 60 seconds"),{status:408})' in page
    assert "clearTimeout(deadline);clearInterval(tick)" in page
    assert 'if(activeUploadController)activeUploadController.abort()' in page
    assert "Select Resume to retry" in page
    assert "Audio always goes into Up Next" in page
    assert "compatible video may start playing" in page
    from portal_upload_names import AUDIO_SUFFIXES, VIDEO_SUFFIXES
    for field in ("videoFile", "smartUploadFiles"):
        tag = re.search(r'<input\b[^>]*\bid="' + field + r'"[^>]*>', page)
        assert tag is not None
        accepted = re.search(r'\baccept="([^"]+)"', tag.group())
        assert accepted is not None and "multiple" in tag.group()
        # The device picker also takes .torrent files, which become link jobs (#9125).
        extra = {".torrent"} if field == "videoFile" else set()
        assert set(accepted.group(1).split(",")) == AUDIO_SUFFIXES | VIDEO_SUFFIXES | extra
    assert "while(batchIndex<batchFiles.length" in page
    assert "six-digit House PIN" in page
    assert 'inputmode="numeric"' in page
    assert 'pattern="[0-9]{6}"' in page
    assert page.index('div id="dashboard" hidden') < page.index('id="networkActivity"')
    # Queue titles are written as text through the set() helper, never as markup.
    assert 'set(titleNode,"textContent",itemTitle)' in page
    assert 'detail.textContent=' in page
    assert 'id="musicAutogain"' in page
    assert 'id="name"' in page and 'id="people"' in page and 'id="activity"' in page
    assert 'id="peers"' in page and "renderPeers(s.peers" in page
    assert 'id="queue" aria-label="Playback queue" tabindex="-1"' in page
    assert 'id="removeSelectedQueue"' in page and "Remove selected (0)" in page
    assert "function renderQueue(items,revision=queueRevision)" in page and "renderQueue(s.queue,revision)" in page
    assert 'attr(button,"aria-label",labels[i])' in page
    assert ".slice(0,6)" in page
    assert "queue_vote" in page and "queue_play" in page
    assert 'id="clearQueue"' in page and "act(\"queue_clear\")" in page
    assert "queue_revision:queueRevision" in page and "body.queue_command_id=" in page
    assert "Add to Up Next" in page


def test_room_settings_and_local_live_are_persistent(rig):
    status, body, _ = rig.request("GET", "/")
    assert status == 200
    page = body.decode()
    from test_portal_pane_contract import room_nav_links

    assert 'href="#localLivePanel"' in page
    settings = [(attrs, label) for attrs, label, _ in room_nav_links(page)
                if attrs.get("href") == "#advancedPanel"]
    assert len(settings) == 1
    assert settings[0][1] == "Settings"
    assert "hidden" not in settings[0][0]
    assert '<section id="advancedPanel" aria-labelledby="roomSettingsHeading">' in page
    assert '<section id="localLivePanel" aria-labelledby="localLiveHeading">' in page
    for identity in ("nameForm", "lockControls", "musicAutogain", "activity",
                     "peers", "networkActivity", "liveRoomTarget", "liveRoomPlayback"):
        assert page.count(f'id="{identity}"') == 1
    assert 'liveTarget.textContent=target' in page
    assert 'livePlayback.textContent=playing' in page


def test_status_requires_a_pin_and_rejects_host_rebinding(rig):
    status, body, _ = rig.request("GET", "/api/status")
    assert status == 401 and decode(body)["ok"] is False
    status, _, _ = rig.request("GET", "/api/status", host="evil.example")
    assert status == 400
    assert rig.calls == []


def login(rig, pin=PIN, name="Guest"):
    status, body, headers = rig.request("POST", "/api/login", {"pin": pin, "name": name},
                                        origin=f"http://{rig.host}")
    return status, decode(body), headers.get("Set-Cookie", "").split(";", 1)[0]


def test_browser_range_transport_authenticates_owner_and_delivers_exact_bytes(rig):
    from concurrent.futures import ThreadPoolExecutor

    status, data, cookie = login(rig, name="Source")
    assert status == 200
    status, other_data, other_cookie = login(rig, name="Other")
    assert status == 200
    owner = rig.server._session_key(cookie.partition("=")[2])
    session = rig.server.browser_ranges.create(owner, 8)
    base = f"/api/browser-source/{session.id}"
    origin = f"http://{rig.host}"
    assert rig.request("GET", base + "/poll")[0] == 401
    assert rig.request("GET", base + "/poll", cookie=other_cookie)[0] == 404
    assert decode(rig.request("GET", base + "/poll", cookie=cookie)[1])["request"] is None
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(session.source.read, 4, 4, wait=3)
        try:
            deadline = time.monotonic() + 2
            request = None
            while request is None and time.monotonic() < deadline:
                status, body, _ = rig.request("GET", base + "/poll", cookie=cookie)
                assert status == 200
                request = decode(body)["request"]
                if request is None:
                    time.sleep(0.05)
            assert request is not None
            assert (request["offset"], request["length"]) == (0, 8)
            reply_path = base + "/" + request["id"]
            assert rig.request("PUT", reply_path, b"abcdefgh", cookie=cookie,
                               origin=origin)[0] == 403
            assert rig.request("PUT", reply_path, b"abcdefgh", cookie=other_cookie,
                               origin=origin, csrf=other_data["csrf"])[0] == 404
            assert rig.request("PUT", reply_path, b"short", cookie=cookie,
                               origin=origin, csrf=data["csrf"])[0] == 400
            assert rig.request("PUT", reply_path, b"abcdefgh", cookie=cookie,
                               origin=origin, csrf=data["csrf"])[0] == 200
            assert pending.result(timeout=2) == b"efgh"
            assert rig.request("PUT", reply_path, b"abcdefgh", cookie=cookie,
                               origin=origin, csrf=data["csrf"])[0] == 409
        finally:
            rig.server.browser_ranges.remove(session.id)


def test_session_reload_recovers_same_participant_ten_times_and_login_reuses_it(rig):
    status, data, cookie = login(rig, name="Sam")
    assert status == 200
    participant_id = data["participant"]["id"]
    csrf = data["csrf"]
    epoch = data["stream_epoch"]
    assert epoch and epoch == rig.server.room_events.epoch
    for _ in range(10):
        status, body, _ = rig.request("GET", "/api/session", cookie=cookie)
        assert status == 200
        restored = decode(body)
        assert restored["csrf"] == csrf
        assert restored["participant"]["id"] == participant_id
        assert restored["stream_epoch"] == epoch
    status, body, headers = rig.request(
        "POST", "/api/login", {"pin": "", "name": "Sam"}, cookie=cookie,
        origin=f"http://{rig.host}")
    assert status == 200
    assert headers["Set-Cookie"].split(";", 1)[0] == cookie
    assert decode(body)["participant"]["id"] == participant_id
    assert decode(body)["stream_epoch"] == epoch
    assert len(rig.server.room.participants) == 1


def test_session_recovery_rejects_expired_cookie(rig):
    _status, _data, cookie = login(rig, name="Sam")
    token = cookie.partition("=")[2]
    key = rig.server._session_key(token)
    rig.server._sessions[key].expiry = rig.server.clock() - 1
    status, body, _ = rig.request("GET", "/api/session", cookie=cookie)
    assert status == 401
    assert decode(body)["ok"] is False


def test_restarted_room_can_publish_recovered_queue_but_rejects_old_cookie(tmp_path):
    import room_checkpoint

    media = tmp_path / "film.mkv"
    media.write_bytes(b"synthetic movie")
    checkpoint = tmp_path / "room.json"
    original = PortalRig()
    try:
        status, _, old_cookie = login(original, name="Sam")
        assert status == 200
        room_checkpoint.write_checkpoint(checkpoint, [str(media)])
        assert original.request("GET", "/api/session", cookie=old_cookie)[0] == 200
    finally:
        original.close()

    saved = room_checkpoint.load_checkpoint(checkpoint)
    assert saved.items == (str(media),)
    new_room = PortalRig(queue=[{"id": "recovered", "title": Path(saved.items[0]).name}])
    try:
        assert new_room.request("GET", "/api/session", cookie=old_cookie)[0] == 401
        assert not new_room.server.room.participants
        status, _, new_cookie = login(new_room, name="Sam")
        assert status == 200 and new_cookie != old_cookie
        status, body, _ = new_room.request("GET", "/api/status", cookie=new_cookie)
        assert status == 200
        assert decode(body)["state"]["queue"] == [
            {"id": "recovered", "title": "film.mkv", "votes": 0, "voted": False},
        ]
    finally:
        new_room.close()


def test_safe_name_rejects_a_lone_surrogate_with_a_400():
    import portal_uploads

    with pytest.raises(portal_uploads.UploadError) as caught:
        portal_uploads._safe_name("\ud800.mp4")
    assert caught.value.status == 400
    assert "Rename this file" in str(caught.value)


@pytest.mark.parametrize("bidi", ["\u202e", "\u202a", "\u202b", "\u202c", "\u202d",
                                  "\u2066", "\u2067", "\u2068", "\u2069", "\u200e", "\u200f", "\u061c"])
def test_safe_name_rejects_bidi_controls_that_could_spoof_the_displayed_name(bidi):
    # "holiday<RLO>4pm.mp3" displays as "holidaymp3.mp4"; peer names already strip these.
    import portal_uploads

    with pytest.raises(portal_uploads.UploadError) as caught:
        portal_uploads._safe_name(f"holiday{bidi}4pm.mp3")
    assert caught.value.status == 400
    assert "Rename this file" in str(caught.value)


def test_safe_name_keeps_joiners_that_real_scripts_need():
    import portal_uploads

    for name in ("\u0645\u06cc\u200c\u062e\u0648\u0627\u0647\u0645.mp3", "family\U0001f468\u200d\U0001f469.mp4"):
        assert portal_uploads._safe_name(name)[0] == name


def test_upload_with_a_lone_surrogate_filename_is_a_400_not_a_500(tmp_path):
    import portal_uploads

    uploads = portal_uploads.UploadManager(tmp_path / "uploads")
    room = PortalRig(uploads=uploads)
    try:
        status, session, cookie = login(room, name="Sam")
        assert status == 200
        status, raw, _ = room.request(
            "POST", "/api/uploads", {"name": "\ud800.mp4", "size": 6},
            cookie=cookie, csrf=session["csrf"], origin=f"http://{room.host}")
        assert status == 400, raw
    finally:
        room.close()


@pytest.mark.parametrize("queue_only", [True, False])
def test_restarted_portal_rebinds_and_resumes_only_the_durable_upload_prefix(
        tmp_path, monkeypatch, queue_only):
    import portal_uploads

    monkeypatch.setattr(portal_uploads, "CHECKPOINT_BYTES", 3)
    upload_root = tmp_path / "uploads"
    first_uploads = portal_uploads.UploadManager(upload_root, clock=lambda: 1000.0)
    first = PortalRig(uploads=first_uploads, clock=lambda: 1000.0)
    old_cookie = ""
    upload_id = ""
    try:
        status, session, old_cookie = login(first, name="Sam")
        assert status == 200
        origin = f"http://{first.host}"
        status, raw, _ = first.request(
            "POST", "/api/uploads", {"name": "film.mkv", "size": 6, "queue": queue_only},
            cookie=old_cookie, csrf=session["csrf"], origin=origin)
        assert status == 201
        upload_id = decode(raw)["id"]
        status, raw, _ = first.request(
            "PUT", f"/api/uploads/{upload_id}", b"abc", cookie=old_cookie,
            csrf=session["csrf"], origin=origin,
            extra_headers={"Content-Range": "bytes 0-2/6"},
            content_type="application/octet-stream")
        assert status == 200
        assert decode(raw)["committed"] == 3
    finally:
        first.close()

    recovered_uploads = portal_uploads.UploadManager(upload_root, clock=lambda: 1001.0)
    recovered = PortalRig(uploads=recovered_uploads, clock=lambda: 1001.0)
    try:
        origin = f"http://{recovered.host}"
        status, raw, headers = recovered.request(
            "POST", "/api/login", {"pin": PIN, "name": "Sam"},
            cookie=old_cookie, origin=origin)
        assert status == 200
        session = decode(raw)
        new_cookie = headers["Set-Cookie"].split(";", 1)[0]
        assert new_cookie != old_cookie

        status, raw, _ = recovered.request(
            "GET", f"/api/uploads/{upload_id}", cookie=new_cookie)
        assert status == 200
        assert (decode(raw)["received"], decode(raw)["committed"]) == (3, 3)
        assert decode(raw)["queue_only"] is True

        status, raw, _ = recovered.request(
            "PUT", f"/api/uploads/{upload_id}", b"def", cookie=new_cookie,
            csrf=session["csrf"], origin=origin,
            extra_headers={"Content-Range": "bytes 3-5/6"},
            content_type="application/octet-stream")
        assert status == 200
        media = SimpleNamespace(
            has_video=True, audio_streams=[], is_audio_only=False, duration=1.0,
        )
        with mock.patch("streamer.ffprobe", return_value=media):
            status, raw, _ = recovered.request(
                "POST", f"/api/uploads/{upload_id}/complete", {}, cookie=new_cookie,
                csrf=session["csrf"], origin=origin)
        assert status == 202
        assert recovered.calls[-1][0] == "queue_add"
        assert Path(recovered.calls[-1][1]["path"]).read_bytes() == b"abcdef"
    finally:
        recovered.close()
        recovered_uploads.close()
        first_uploads.close()


def test_session_recovery_checks_host_and_origin(rig):
    _status, _data, cookie = login(rig, name="Sam")
    assert rig.request("GET", "/api/session", cookie=cookie,
                       host="evil.example")[0] == 400
    assert rig.request("GET", "/api/session", cookie=cookie,
                       origin="http://evil.example")[0] == 400


def test_join_reclaims_offline_room_slot_before_refusing(rig):
    # Presence expiry is monotonic, independent of wall-clock corrections.
    now = rig.server.clock()
    stale = rig.server.room.join("Offline", now=now - portal.portal_room.ONLINE_SECONDS - 1)
    for index in range(portal.portal_room.MAX_PARTICIPANTS - 1):
        rig.server.room.join(f"Guest {index}", now=now)
    assert len(rig.server.room.participants) == portal.portal_room.MAX_PARTICIPANTS
    _token, _csrf, joined = rig.server.create_session("New guest")
    assert joined.id in rig.server.room.participants
    assert stale.id in rig.server.room._dormant


def test_session_capacity_evicts_least_recently_used(monkeypatch, rig):
    monkeypatch.setattr(portal, "MAX_SESSIONS", 3)
    tokens = [rig.server.create_session(f"Guest {index}")[0] for index in range(3)]
    assert rig.server.session_participant(tokens[0]) is not None
    newest = rig.server.create_session("Guest 3")[0]
    assert rig.server.session_participant(tokens[0]) is not None
    assert rig.server.session_participant(tokens[1]) is None
    assert rig.server.session_participant(tokens[2]) is not None
    assert rig.server.session_participant(newest) is not None


def test_revocation_cancels_private_guest_upload_without_touching_playback(tmp_path):
    import portal_uploads
    manager = portal_uploads.UploadManager(tmp_path / "uploads")
    rig = PortalRig(uploads=manager)
    try:
        _, participant, cookie = login(rig, PIN, "Uploader")
        token = cookie.partition("=")[2]
        created = manager.create(token, "example.mp4", 1024)
        upload_id = created["id"]
        path = manager.root / f"{upload_id}.partial"
        assert path.exists()
        assert rig.server.revoke_participant(participant["participant"]["id"]) == 1
        assert not path.exists()
        assert manager.snapshot() == []
        status, _body, _headers = rig.request(
            "POST", "/api/uploads", {"name": "next.mp4", "size": 1024},
            cookie=cookie, csrf=participant["csrf"], origin=f"http://{rig.host}")
        assert status == 403
        assert all(name not in {"stop", "seek", "queue_remove"} for name, _ in rig.calls)
    finally:
        rig.close()
        manager.close()


@requires_gui_modules("cast_ui.py")
def test_desktop_wires_host_only_revoke_and_confirmed_end_access():
    from gui_source import main_window_methods
    methods = main_window_methods()
    assert "portal_guest_dropdown" in methods["_build_portal_card"]
    assert "portal_end_access_button" in methods["_build_portal_card"]
    # The desktop controller delegates to the shared host core, which owns the
    # portal calls (the logic moved out of the GTK methods).
    import inspect
    import portal_host_core
    assert "portal_host_core.revoke_selected_guest" in methods["_portal_revoke_selected"]
    assert "current.revoke_guest(" in inspect.getsource(portal_host_core.revoke_selected_guest)
    assert "Adw.MessageDialog" in methods["_portal_confirm_end_access"]
    assert "portal_host_core.end_guest_access" in methods["_portal_end_guest_access"]
    assert "current.end_guest_access()" in inspect.getsource(portal_host_core.end_guest_access)


def test_host_can_revoke_one_guest_without_stopping_playback_or_others(rig):
    status, first, cookie_a = login(rig, PIN, "Alice")
    assert status == 200
    status, second, cookie_b = login(rig, PIN, "Bob")
    assert status == 200
    participant = first["participant"]["id"]
    assert rig.server.revoke_participant(participant) == 1
    assert rig.server.revoke_participant(participant) == 0
    assert rig.request("GET", "/api/status", cookie=cookie_a)[0] == 401
    assert rig.request("GET", "/api/status", cookie=cookie_b)[0] == 200
    status, _data, _headers = rig.request(
        "POST", "/api/action", {"action": "seek", "value": 30},
        cookie=cookie_a, csrf=first["csrf"], origin=f"http://{rig.host}")
    assert status == 403
    assert all(name not in {"seek", "stop"} for name, _ in rig.calls)
    assert {p["name"] for p in rig.server.room.snapshot()["participants"]} == {"Bob"}
    assert second["participant"]["id"] in rig.server.room.participants


def test_host_rotates_pin_and_signs_out_all_without_touching_receiver(rig):
    _, alice, cookie_a = login(rig, PIN, "Alice")
    _, bob, cookie_b = login(rig, PIN, "Bob")
    old_fence = rig.server.fence.snapshot()
    new_access_pin = rig.server.revoke_all()
    assert new_access_pin.isdigit() and len(new_access_pin) == portal.PIN_LENGTH
    assert new_access_pin != PIN
    assert rig.server.fence.snapshot()[:2] != old_fence[:2]
    assert rig.request("GET", "/api/status", cookie=cookie_a)[0] == 401
    assert rig.request("GET", "/api/status", cookie=cookie_b)[0] == 401
    assert login(rig, PIN, "Old PIN")[0] == 401
    status, guest, cookie_c = login(rig, new_access_pin, "New Guest")
    assert status == 200 and guest["participant"]["name"] == "New Guest"
    assert rig.request("GET", "/api/status", cookie=cookie_c)[0] == 200
    assert len(rig.server.room.snapshot()["participants"]) == 1
    assert all(name not in {"seek", "stop", "next", "previous"} for name, _ in rig.calls)
    assert alice["participant"]["id"] != bob["participant"]["id"]


def test_authorised_guest_payloads_are_fenced_at_gtk_dispatch_boundary(rig):
    _, guest, cookie = login(rig, PIN)
    key = rig.server._session_key(cookie.partition("=")[2])
    assert rig.server.session_key_active(key)
    rig.server.revoke_all()
    assert not rig.server.session_key_active(key)
    status, _body, _headers = rig.request(
        "POST", "/api/action", {"action": "next"},
        cookie=cookie, csrf=guest["csrf"], origin=f"http://{rig.host}")
    assert status == 403
    import cast_portal
    from portal_errors import PortalRequestError
    host = SimpleNamespace(w=SimpleNamespace(
        _closing=False, _portal=SimpleNamespace(server=rig.server)))
    with pytest.raises(PortalRequestError) as rejected:
        cast_portal.PortalController._portal_handle(
            host, "status", {"_portal_auth_key": key})
    assert rejected.value.status == 401


def test_public_http_has_no_guest_revocation_or_pin_rotation_api(rig):
    _status, guest, cookie = login(rig, PIN)
    for path in ("/api/revoke", "/api/rotate-pin", "/api/revoke-all"):
        status, _body, _headers = rig.request(
            "POST", path, {}, cookie=cookie, csrf=guest["csrf"],
            origin=f"http://{rig.host}")
        assert status == 404


def test_login_is_serialised_with_host_rotation(rig, monkeypatch):
    # A concurrent PIN rotation cannot intervene after the PIN check but
    # before the cookie is entered in the session table.
    entered = threading.Event()
    proceed = threading.Event()
    original = rig.server.create_session
    def delayed_create(name, **kwargs):
        entered.set()
        assert proceed.wait(2)
        return original(name, **kwargs)
    monkeypatch.setattr(rig.server, "create_session", delayed_create)
    login_result = {}
    def run_login():
        login_result["value"] = login(rig, PIN, "Alice")
    thread = threading.Thread(target=run_login)
    thread.start()
    assert entered.wait(2)
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(rig.server.revoke_all)
        assert not future.done()
        proceed.set()
        thread.join(3)
        new_access_pin = future.result(timeout=3)
    assert login_result["value"][0] == 200
    _status, _body, old_cookie = login_result["value"]
    assert rig.request("GET", "/api/status", cookie=old_cookie)[0] == 401
    assert login(rig, new_access_pin)[0] == 200


def test_pin_login_sets_http_only_session_and_dashboard_reads_main_state(rig):
    status, raw, headers = rig.request("POST", "/api/login", {"pin": PIN},
                                      origin=f"http://{rig.host}")
    result = decode(raw)
    set_cookie = headers.get("Set-Cookie", "")
    cookie = set_cookie.split(";", 1)[0]
    assert status == 200 and result["ok"]
    assert "HttpOnly" in set_cookie and "SameSite=Strict" in set_cookie
    status, body, headers = rig.request("GET", "/api/status", cookie=cookie)
    assert status == 200 and decode(body)["state"]["title"] == "sample.mp4"
    assert headers["Cache-Control"] == "no-store"
    assert rig.calls == [("status", {})]


def test_authenticated_status_exposes_only_the_peer_directory_snapshot(rig):
    _, _result, cookie = login(rig)
    rig.server.peer_directory = SimpleNamespace(snapshot=lambda: [{
        "id": "a" * 32, "name": "smoothcast-lounge", "version": 1,
        "compatible": True, "capabilities": ["room"],
        "url": "http://192.168.1.25:8765/",
    }])
    status, body, _ = rig.request("GET", "/api/status", cookie=cookie)
    assert status == 200
    state = decode(body)["state"]
    assert state["peer_discovery_available"] is True
    assert state["peers"][0]["name"] == "smoothcast-lounge"
    assert state["peers"][0]["url"] == "http://192.168.1.25:8765/"
    assert state["peers"][0]["compatible"] is True


def test_named_sessions_share_presence_and_votes(rig):
    first_status, first, cookie = login(rig, PIN, "Sam")
    assert first_status == 200 and first["participant"]["name"] == "Sam"
    second_status, second, _ = login(rig, PIN, "Sam")
    assert second_status == 200
    assert second["participant"]["name"] == "Sam (2)"
    status, body, _ = rig.request("GET", "/api/status", cookie=cookie)
    assert status == 200
    room = decode(body)["state"]["room"]
    assert {person["name"] for person in room["participants"]} == {"Sam", "Sam (2)"}
    assert room["me"]["name"] == "Sam"


def test_profile_edit_only_changes_the_authenticated_participant(rig):
    _, first, cookie = login(rig, PIN, "Sam")
    _, second, other_cookie = login(rig, PIN, "Alex")
    origin = f"http://{rig.host}"
    hostile = '<img src=x onerror="alert(1)">'
    status, body, _ = rig.request(
        "POST", "/api/profile",
        {"name": hostile, "participant_id": second["participant"]["id"], "role": "host"},
        cookie=cookie, csrf=first["csrf"], origin=origin,
    )
    assert status == 200 and decode(body)["participant"]["name"] == hostile
    status, body, _ = rig.request("GET", "/api/status", cookie=other_cookie)
    assert status == 200
    people = {person["id"]: person["name"]
              for person in decode(body)["state"]["room"]["participants"]}
    assert people == {first["participant"]["id"]: hostile,
                      second["participant"]["id"]: "Alex"}
    assert "textContent=person.name" in portal._HTML
    # innerHTML is only allowed for fixed markup: every assignment must be a
    # concatenation of single-quoted literals, never a variable or template.
    page = portal._HTML
    assert "outerHTML" not in page and "insertAdjacentHTML" not in page
    static = re.compile(r"""\.innerHTML\s*=\s*'[^'\\$]*'(?:\s*\+\s*'[^'\\$]*')*\s*;""")
    for match in re.finditer(r"innerHTML", page):
        assert static.match(page, match.start() - 1), page[match.start() - 40:match.start() + 80]


def test_room_rename_is_visible_and_available_only_to_host_session(rig):
    host_token, host_csrf, _ = rig.server.login("127.0.0.1", PIN, "Host")
    guest_token, guest_csrf, _ = rig.server.login("127.0.0.2", PIN, "Guest")
    origin = f"http://{rig.host}"
    guest_cookie = f"sc_portal_session={guest_token}"
    host_cookie = f"sc_portal_session={host_token}"

    status, body, _ = rig.request(
        "POST", "/api/room/rename", {"name": "Guest takeover"}, cookie=guest_cookie,
        csrf=guest_csrf, origin=origin)
    assert status == 403 and rig.server.room.name == "Your room"

    status, body, _ = rig.request(
        "POST", "/api/room/rename", {"name": "Studio"}, cookie=host_cookie,
        csrf=host_csrf, origin=origin)
    assert status == 200 and decode(body)["room"]["name"] == "Studio"
    assert decode(body)["room"]["can_rename"] is True

    status, body, _ = rig.request("GET", "/api/status", cookie=guest_cookie)
    assert status == 200 and decode(body)["state"]["room"]["can_rename"] is False
    status, body, _ = rig.request("GET", "/api/status", cookie=host_cookie)
    assert status == 200 and decode(body)["state"]["room"]["can_rename"] is True


def test_host_settings_are_private_allowlisted_csrf_protected_and_validated(rig):
    host_token, host_csrf, _ = rig.server.login("127.0.0.1", PIN, "Host")
    guest_token, guest_csrf, _ = rig.server.login("127.0.0.2", PIN, "Guest")
    host_cookie = f"sc_portal_session={host_token}"
    guest_cookie = f"sc_portal_session={guest_token}"
    origin = f"http://{rig.host}"

    status, body, _ = rig.request("GET", "/api/settings", cookie=guest_cookie)
    assert status == 403 and "settings" not in decode(body)
    assert not any(action == "settings_read" for action, _payload in rig.calls)

    status, body, _ = rig.request("GET", "/api/settings", cookie=host_cookie)
    assert status == 200
    values = decode(body)["settings"]
    assert set(values) == set(portal.settings_catalog.HOST_CONTROLS)

    status, _body, _ = rig.request(
        "POST", "/api/settings", {"key": "accent", "value": "default"},
        cookie=guest_cookie, csrf=guest_csrf, origin=origin)
    assert status == 403
    status, _body, _ = rig.request(
        "POST", "/api/settings", {"key": "accent", "value": "default"},
        cookie=host_cookie, origin=origin)
    assert status == 403  # CSRF is required even for the host
    before = len(rig.calls)
    for payload in ({"key": "config_path", "value": "/etc/passwd"},
                    {"key": "auto_theme", "value": "true"},
                    {"key": "density", "value": "huge"}):
        status, _body, _ = rig.request(
            "POST", "/api/settings", payload, cookie=host_cookie,
            csrf=host_csrf, origin=origin)
        assert status == 400
    assert len(rig.calls) == before

    status, body, _ = rig.request(
        "POST", "/api/settings", {"key": "color_scheme", "value": "force-light"},
        cookie=host_cookie, csrf=host_csrf, origin=origin)
    assert status == 200
    assert decode(body)["settings"]["color_scheme"] == "force-light"
    assert decode(body)["settings"]["auto_theme"] is False
    status, body, _ = rig.request(
        "POST", "/api/settings", {"key": "autonext", "value": True},
        cookie=host_cookie, csrf=host_csrf, origin=origin)
    assert status == 200 and decode(body)["settings"]["autonext"] is True


def test_queue_votes_are_per_person_and_require_a_live_item():
    queue = [{"id": "abc123", "title": "film.mkv", "duration": 90}]
    rig = PortalRig(queue=queue)
    try:
        _, first, cookie = login(rig, PIN)
        origin = f"http://{rig.host}"
        status, body, _ = rig.request("POST", "/api/action",
                                      {"action": "queue_vote", "id": "abc123", "value": True},
                                      cookie=cookie, csrf=first["csrf"], origin=origin)
        assert status == 404  # queue has not been observed yet
        rig.request("GET", "/api/status", cookie=cookie)
        status, body, _ = rig.request("POST", "/api/action",
                                      {"action": "queue_vote", "id": "abc123", "value": True},
                                      cookie=cookie, csrf=first["csrf"], origin=origin)
        assert status == 202
        status, body, _ = rig.request("GET", "/api/status", cookie=cookie)
        item = decode(body)["state"]["queue"][0]
        assert item["votes"] == 1 and item["voted"] is True
        status, _, _ = rig.request("POST", "/api/action",
                                   {"action": "queue_vote", "id": "missing", "value": True},
                                   cookie=cookie, csrf=first["csrf"], origin=origin)
        assert status == 404
    finally:
        rig.close()


def test_queue_actions_are_forwarded_to_the_gui(rig):
    rig.queue = [{"id": "one", "title": "one.mkv", "duration": 0}]
    _, result, cookie = login(rig)
    rig.request("GET", "/api/status", cookie=cookie)
    origin = f"http://{rig.host}"
    for index, (action, extra) in enumerate((
            ("next", {}), ("previous", {}),
            ("queue_play", {"id": "one"}),
            ("queue_remove", {"id": "one"}),
            ("queue_move", {"id": "one", "position": 0}),
            ("queue_clear", {}))):
        payload = {"action": action, **extra}
        if action in {"queue_remove", "queue_move", "queue_clear"}:
            payload.update(queue_command_id=f"test-{index}", queue_revision=0)
        status, body, _ = rig.request("POST", "/api/action", payload, cookie=cookie,
                                      csrf=result["csrf"], origin=origin)
        assert status == 202, (action, body)


def test_queue_command_id_replays_and_rejects_altered_payload(rig):
    _, result, cookie = login(rig)
    origin = f"http://{rig.host}"
    command = {"action": "queue_clear", "queue_revision": 0,
               "queue_command_id": "clear-once"}

    first_status, first_body, _ = rig.request(
        "POST", "/api/action", command, cookie=cookie,
        csrf=result["csrf"], origin=origin)
    replay_status, replay_body, _ = rig.request(
        "POST", "/api/action", command, cookie=cookie,
        csrf=result["csrf"], origin=origin)
    altered_status, _, _ = rig.request(
        "POST", "/api/action", {**command, "queue_revision": 1}, cookie=cookie,
        csrf=result["csrf"], origin=origin)

    assert first_status == replay_status == 202
    assert decode(first_body) == decode(replay_body)
    assert altered_status == 409
    assert [action for action, _ in rig.calls].count("queue_clear") == 1


def test_bad_pin_is_rate_limited_per_client(rig):
    for _ in range(portal.MAX_ATTEMPTS):
        assert login(rig, "Z")[0] == 401
    assert login(rig)[0] == 401


def test_actions_require_same_origin_session_and_csrf(rig):
    _, result, cookie = login(rig)
    origin = f"http://{rig.host}"
    status, _, _ = rig.request("POST", "/api/action", {"action": "stop"},
                               cookie=cookie, origin=origin)
    assert status == 403
    status, _, _ = rig.request("POST", "/api/action", {"action": "stop"},
                               cookie=cookie, csrf=result["csrf"], origin="http://evil.example")
    assert status == 403
    status, body, _ = rig.request("POST", "/api/action", {"action": "stop"},
                                  cookie=cookie, csrf=result["csrf"], origin=origin)
    assert status == 202 and decode(body)["ok"]
    assert rig.calls == [("stop", {"action": "stop"})]


def test_phone_autogain_toggle_is_authenticated_and_requires_a_boolean(rig):
    _, result, cookie = login(rig)
    origin = f"http://{rig.host}"
    status, _, _ = rig.request(
        "POST", "/api/action", {"action": "music_autogain", "value": "true"},
        cookie=cookie, csrf=result["csrf"], origin=origin,
    )
    assert status == 400
    assert rig.calls == []
    status, body, _ = rig.request(
        "POST", "/api/action", {"action": "music_autogain", "value": True},
        cookie=cookie, csrf=result["csrf"], origin=origin,
    )
    assert status == 202 and decode(body)["ok"]
    assert rig.calls == [("music_autogain", {"action": "music_autogain", "value": True})]


@pytest.mark.parametrize("payload", [
    {"action": "cast", "file": "/etc/passwd"},
    {"action": ["stop"]},
    {"action": "seek", "value": float("nan")},
    {"action": "seek", "value": -1},
    {"action": "seek", "value": 10**400},
    {"action": "seek", "value": -(10**400)},
    {"action": "volume", "value": True},
    {"action": "volume", "value": 101},
    {"action": "picture", "key": [], "value": 0},
    {"action": "picture", "key": {}, "value": 0},
])
def test_invalid_actions_are_rejected_before_dispatch(rig, payload):
    _, result, cookie = login(rig)
    status, _, _ = rig.request("POST", "/api/action", payload, cookie=cookie,
                               csrf=result["csrf"], origin=f"http://{rig.host}")
    assert status == 400
    assert rig.calls == []


def _envelope(rig, *, command_id="cmd-1", action="stop", payload=None):
    session_id, revision, _ = rig.server.fence.snapshot()
    return {
        "client_id": "phone-1", "command_id": command_id,
        "expected_session_id": session_id, "expected_revision": revision,
        "action": action, "payload": payload or {},
    }


def test_action_envelope_is_idempotent_and_fenced(rig):
    _, result, cookie = login(rig)
    origin = f"http://{rig.host}"
    envelope = _envelope(rig)
    status, body, _ = rig.request("POST", "/api/action", envelope, cookie=cookie,
                                  csrf=result["csrf"], origin=origin)
    assert status == 202
    receipt = decode(body)
    assert receipt["ok"] and receipt["command_id"] == "cmd-1"
    assert rig.calls == [("stop", {"action": "stop"})]
    status, body, _ = rig.request("POST", "/api/action", envelope, cookie=cookie,
                                  csrf=result["csrf"], origin=origin)
    assert status == 202 and decode(body) == receipt
    assert len(rig.calls) == 1


def test_altered_replay_and_stale_generation_are_rejected(rig):
    _, result, cookie = login(rig)
    origin = f"http://{rig.host}"
    envelope = _envelope(rig, action="seek", payload={"value": 1})
    status, _, _ = rig.request("POST", "/api/action", envelope, cookie=cookie,
                               csrf=result["csrf"], origin=origin)
    assert status == 202
    altered = {**envelope, "payload": {"value": 2}}
    status, body, _ = rig.request("POST", "/api/action", altered, cookie=cookie,
                                  csrf=result["csrf"], origin=origin)
    assert status == 409 and decode(body)["conflict"] is True
    assert "revision" in decode(body)
    stale = {**_envelope(rig, command_id="cmd-2"),
             "expected_session_id": envelope["expected_session_id"],
             "expected_revision": envelope["expected_revision"]}
    status, body, _ = rig.request("POST", "/api/action", stale, cookie=cookie,
                                  csrf=result["csrf"], origin=origin)
    assert status == 409
    assert decode(body)["revision"] == rig.server.fence.snapshot()[1]
    assert len(rig.calls) == 1


@pytest.mark.parametrize("patch", [
    {"command_id": ""},
    {"command_id": "x" * 200},
    {"client_id": "bad id"},
    {"expected_session_id": "not-a-session"},
    {"expected_revision": -1},
    {"expected_revision": True},
    {"action": "cast"},
    {"payload": {"value": 1}},
    {"action": "picture", "payload": {"key": [], "value": 0}},
    {"action": "picture", "payload": {"key": {}, "value": 0}},
])
def test_action_envelope_rejects_invalid_fields_before_dispatch(rig, patch):
    _, result, cookie = login(rig)
    envelope = _envelope(rig)
    envelope.update(patch)
    status, _, _ = rig.request("POST", "/api/action", envelope, cookie=cookie,
                               csrf=result["csrf"], origin=f"http://{rig.host}")
    assert status == 400
    assert rig.calls == []


class _Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


def test_expired_session_is_rejected_before_dispatch():
    clock = _Clock()
    rig = PortalRig(clock=clock)
    try:
        _, result, cookie = login(rig)
        clock.now = portal.SESSION_SECONDS + 1
        status, _, _ = rig.request("POST", "/api/action", _envelope(rig), cookie=cookie,
                                   csrf=result["csrf"], origin=f"http://{rig.host}")
        assert status == 403
        assert rig.calls == []
    finally:
        rig.close()


def test_invalid_origin_and_unknown_paths_fail_closed(rig):
    status, _, _ = rig.request("POST", "/api/login", {"pin": PIN},
                               origin="https://127.0.0.1")
    assert status == 403
    status, _, _ = rig.request("GET", "/private/file")
    assert status == 404


def test_pin_is_not_written_to_request_logs(rig, capsys):
    status, _, _ = rig.request("POST", "/api/login", {"pin": "BADPIN"},
                               origin=f"http://{rig.host}")
    assert status == 401
    output = capsys.readouterr()
    assert "BADPIN" not in output.out + output.err


def test_ephemeral_port_and_clean_shutdown():
    server = portal._PortalHTTPServer(("127.0.0.1", 0), PIN, lambda *_args: {})
    assert server.server_address[1] > 0
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    server.shutdown()
    thread.join(2)
    assert not thread.is_alive()
    server.server_close()


def test_friendly_hostname_is_allowed_when_configured():
    server = portal._PortalHTTPServer(("127.0.0.1", 0), PIN, lambda *_args: {},
                                      hostname="smoothcast-lounge")
    try:
        port = server.server_address[1]
        assert server.host_allowed(f"smoothcast-lounge.local:{port}")
        assert server.host_allowed("smoothcast-lounge.local")
        assert not server.host_allowed("evil.example")
    finally:
        server.server_close()


def test_room_link_uses_only_the_current_listener_url():
    import portal_room_core

    links = []
    for url in ("http://192.168.1.20:8765/", "http://192.168.1.21:8766/"):
        links.append(portal_room_core.join_link(SimpleNamespace(url=url, pin=PIN)))
    assert links == ["http://192.168.1.20:8765/", "http://192.168.1.21:8766/"]
    assert all(PIN not in link for link in links)  # the PIN is never part of the shared link
    # A listener that advertises its own join URL (stable entry name) wins over its bind URL.
    assert portal_room_core.join_link(SimpleNamespace(
        url="http://192.168.1.20:8765/", join_url=lambda: "http://smoothcast-lounge.local:8765/")
    ) == "http://smoothcast-lounge.local:8765/"


@requires_gui_modules("cast_ui.py")
def test_application_wires_portal_into_home_screen_and_closes_it():
    from gui_source import main_window_methods
    methods = main_window_methods()
    assert "_build_portal_card" in methods
    card = methods["_build_portal_card"]
    assert "portal_status_label" in card and "portal_url_label" in card
    assert "portal_pin_label" in card and "portal_activity_label" in card
    assert "portal_peers_box" in card
    assert "local network" in card
    assert "portal_dispatch.dispatch(self.w" in methods["_portal_dispatch"]
    assert "w._refresh_portal()" in methods["_start_window_timers"]
    assert "self._refresh_portal()" not in methods["__init__"]
    # Window close hands the ordered exit to lifecycle_core (#3070, #3121); the
    # portal stop is a step of that plan (behaviour: test_lifecycle_core).
    assert "lifecycle_core.shutdown(w," in methods["_on_close"]
    shutdown_src = (Path(__file__).resolve().parents[1] / "src/lifecycle_core.py").read_text(encoding="utf-8")
    assert 'plan.run("portal", host._stop_portal' in shutdown_src
    assert "_sync_portal_activity_timer" in methods["_refresh_portal"]
    # Room activity is dispatched by ``_refresh_portal_activity`` and rendered
    # by ``_apply_portal_activity``. Assert across both so moving the rendering
    # between the portal-host mixins does not break this wiring check (#1929).
    # The room view itself moved into GTK-free ``portal_host_core`` (#3070), so
    # the same checks now span the dispatching methods and that core.
    activity = "".join(methods.get(name, "") for name in
                       ("_refresh_portal_activity", "_apply_portal_activity"))
    activity += (Path(__file__).resolve().parents[1] / "src/portal_host_core.py").read_text(encoding="utf-8")
    assert "room.snapshot()" in activity
    assert "In room:" in activity
    assert "peer_discovery_available" in activity
    queue_actions = methods["_portal_queue_action"]
    for operation in ("queue_add", "queue_remove", "queue_move", "queue_play",
                      "queue_clear", "next", "previous"):
        assert operation in queue_actions
    assert "w.clear_queue()" in queue_actions
    assert "queue_revision" in queue_actions
    # Cast Now moved into the GTK-free portal_cast_upload service; the window's
    # _portal_handle only delegates to it (#2007), so assert both ends.
    assert "portal_cast_upload.cast_upload(" in methods["_portal_handle"]
    assert "portal_cast_upload.command(" in methods["_portal_handle"]
    cast_upload_src = (Path(__file__).resolve().parents[1] / "src/portal_cast_upload.py").read_text(encoding="utf-8")
    assert "_portal_observe_queue()" in cast_upload_src
    assert "portal_queue_id" in methods["_portal_queue_status"]
    assert "queue_durations" in methods["_portal_queue_status"]


def test_queue_ids_are_stable_without_leaking_paths():
    from cast_portal_queue import portal_queue_id
    first = portal_queue_id("/media/Films/One.mkv")
    assert first == portal_queue_id("/media/Films/One.mkv")
    assert first != portal_queue_id("/media/Films/Two.mkv")
    assert "media" not in first and "/" not in first


def test_upload_http_flow_authenticates_chunks_resumes_and_dispatches_staged_path(tmp_path):
    import portal_uploads

    uploads = portal_uploads.UploadManager(tmp_path / "uploads")
    rig = PortalRig(uploads)
    try:
        status, _, _ = rig.request("POST", "/api/uploads", {"name": "clip.mp4", "size": 6},
                                   origin=f"http://{rig.host}")
        assert status == 403
        _, login_result, cookie = login(rig)
        origin = f"http://{rig.host}"
        status, raw, _ = rig.request("POST", "/api/uploads",
                                     {"name": "../clip.mp4", "size": 5, "queue": False},
                                     cookie=cookie, csrf=login_result["csrf"], origin=origin)
        assert status == 201
        created = decode(raw)
        upload_id = created["id"]
        status, _, _ = rig.request(
            "PUT", f"/api/uploads/{upload_id}", b"ab", cookie=cookie,
            extra_headers={"Content-Range": "bytes 0-1/5"},
            content_type="application/octet-stream")
        assert status == 403  # unauthenticated chunks never reach the store
        status, raw, _ = rig.request(
            "PUT", f"/api/uploads/{upload_id}", b"ab", cookie=cookie,
            csrf=login_result["csrf"], origin=origin,
            extra_headers={"Content-Range": "bytes 0-1/5"},
            content_type="application/octet-stream")
        assert status == 200 and decode(raw)["received"] == 2
        # Reopen the portal with the original cookie, as a reloaded browser does.
        status, raw, _ = rig.request("GET", "/api/session", cookie=cookie)
        assert status == 200
        resumed = decode(raw)
        assert resumed["participant"]["id"] == login_result["participant"]["id"]
        status, raw, _ = rig.request(
            "GET", f"/api/uploads/{upload_id}", cookie=cookie)
        assert status == 200 and decode(raw)["received"] == 2
        status, raw, _ = rig.request(
            "PUT", f"/api/uploads/{upload_id}", b"cde", cookie=cookie,
            csrf=resumed["csrf"], origin=origin,
            extra_headers={"Content-Range": "bytes 2-4/5"},
            content_type="application/octet-stream")
        assert status == 200 and decode(raw)["complete"]
        status, raw, _ = rig.request("POST", f"/api/uploads/{upload_id}/complete", {},
                                     cookie=cookie, csrf=resumed["csrf"], origin=origin)
        assert status == 202 and decode(raw)["ok"]
        action, payload = rig.calls[-1]
        assert action == "cast_upload"
        assert Path(payload["path"]).read_bytes() == b"abcde"
        assert Path(payload["path"]).parent == uploads.root
    finally:
        rig.close()
        uploads.close()


def test_queue_only_upload_dispatches_queue_add_by_default(tmp_path):
    import portal_uploads

    uploads = portal_uploads.UploadManager(tmp_path / "uploads")
    rig = PortalRig(uploads)
    try:
        _, login_result, cookie = login(rig)
        origin = f"http://{rig.host}"
        status, raw, _ = rig.request(
            "POST", "/api/uploads", {"name": "clip.mkv", "size": 6, "queue": True},
            cookie=cookie, csrf=login_result["csrf"], origin=origin)
        assert status == 201
        upload_id = decode(raw)["id"]
        status, _, _ = rig.request(
            "PUT", f"/api/uploads/{upload_id}", b"abcdef", cookie=cookie,
            csrf=login_result["csrf"], origin=origin,
            extra_headers={"Content-Range": "bytes 0-5/6"},
            content_type="application/octet-stream")
        assert status == 200
        valid_video = SimpleNamespace(
            has_video=True, audio_streams=[], is_audio_only=False, duration=1.0,
        )
        with mock.patch("streamer.ffprobe", return_value=valid_video) as probe:
            status, raw, _ = rig.request(
                "POST", f"/api/uploads/{upload_id}/complete", {}, cookie=cookie,
                csrf=login_result["csrf"], origin=origin)
            assert status == 202
            dispatch_count = len(rig.calls)
            status, _, _ = rig.request(
                "POST", f"/api/uploads/{upload_id}/complete", {}, cookie=cookie,
                csrf=login_result["csrf"], origin=origin)
            assert status == 202
            assert len(rig.calls) == dispatch_count
            assert probe.call_count == 1
        assert decode(raw)["message"] == "Added to the shared queue."
        assert rig.calls[-1][0] == "queue_add"
        assert Path(rig.calls[-1][1]["path"]).read_bytes() == b"abcdef"
    finally:
        rig.close()
        uploads.close()


def test_queue_only_upload_rejects_invalid_media_without_dispatch(tmp_path):
    import portal_uploads

    uploads = portal_uploads.UploadManager(tmp_path / "uploads")
    rig = PortalRig(uploads)
    try:
        _, login_result, cookie = login(rig)
        origin = f"http://{rig.host}"
        status, raw, _ = rig.request(
            "POST", "/api/uploads", {"name": "broken.mkv", "size": 6, "queue": True},
            cookie=cookie, csrf=login_result["csrf"], origin=origin,
        )
        assert status == 201
        upload_id = decode(raw)["id"]
        status, _, _ = rig.request(
            "PUT", f"/api/uploads/{upload_id}", b"broken", cookie=cookie,
            csrf=login_result["csrf"], origin=origin,
            extra_headers={"Content-Range": "bytes 0-5/6"},
            content_type="application/octet-stream",
        )
        assert status == 200
        with mock.patch("streamer.ffprobe", side_effect=RuntimeError("bad media")):
            status, body, _ = rig.request(
                "POST", f"/api/uploads/{upload_id}/complete", {}, cookie=cookie,
                csrf=login_result["csrf"], origin=origin,
            )
        assert status == 422
        assert decode(body)["error"] == "The uploaded file is not readable media"
        assert rig.calls == []
        assert not (uploads.root / f"{upload_id}.mkv").exists()
    finally:
        rig.close()
        uploads.close()


@pytest.mark.skipif(not shutil.which("ffmpeg") or not shutil.which("ffprobe"),
                    reason="FFmpeg required")
def test_phone_audio_upload_is_validated_and_forced_into_shared_queue(tmp_path):
    import portal_uploads

    audio = tmp_path / "guest-track.mp3"
    subprocess.run(
        ["ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "lavfi",
         "-i", "sine=frequency=440:duration=0.5", "-c:a", "libmp3lame", "-y", str(audio)],
        check=True, capture_output=True, timeout=20,
    )
    data = audio.read_bytes()
    uploads = portal_uploads.UploadManager(tmp_path / "uploads")
    rig = PortalRig(uploads)
    try:
        _, login_result, cookie = login(rig)
        origin = f"http://{rig.host}"
        csrf = login_result["csrf"]
        status, raw, _ = rig.request(
            "POST", "/api/uploads",
            {"name": audio.name, "size": len(data), "queue": False},
            cookie=cookie, csrf=csrf, origin=origin,
        )
        assert status == 201
        upload_id = decode(raw)["id"]
        status, raw, _ = rig.request(
            "PUT", f"/api/uploads/{upload_id}", data, cookie=cookie,
            csrf=csrf, origin=origin,
            extra_headers={"Content-Range": f"bytes 0-{len(data) - 1}/{len(data)}"},
            content_type="application/octet-stream",
        )
        assert status == 200 and decode(raw)["ready_to_cast"] is False
        status, raw, _ = rig.request(
            "POST", f"/api/uploads/{upload_id}/complete", {"queue": False},
            cookie=cookie, csrf=csrf, origin=origin,
        )
        assert status == 202 and decode(raw)["message"] == "Added to the shared queue."
        action, payload = rig.calls[-1]
        assert action == "queue_add"
        assert Path(payload["path"]).read_bytes() == data
    finally:
        rig.close()
        uploads.close()


@pytest.mark.skipif(not shutil.which("ffmpeg") or not shutil.which("ffprobe"),
                    reason="FFmpeg required")
def test_three_phone_audio_uploads_join_shared_queue_once_each(tmp_path):
    import portal_uploads
    import cast_portal_queue

    uploads = portal_uploads.UploadManager(tmp_path / "uploads")
    rig = PortalRig(uploads)
    queue = []
    host = SimpleNamespace(
        _portal=SimpleNamespace(server=SimpleNamespace(uploads=uploads)),
        busy=False,
        queue=queue,
        queue_durations={},
        now_playing=None,
        session=None,
        selected_index=None,
        _enqueue=lambda paths: queue.extend(paths),
        _remove_queue=lambda index: queue.pop(index),
    )
    # Bind the real queue-authority methods so the fake host exercises the
    # same enqueue/provenance path as CastWindow (#570 provenance).
    for name in ("_portal_upload_path", "_portal_observe_queue",
                 "_portal_check_queue_revision", "_portal_queue_index",
                 "_portal_contributor", "_portal_record_contribution",
                 "_portal_enqueue_contributed", "_portal_note_display_name",
                 "_portal_prune_queue_provenance"):
        setattr(host, name, MethodType(
            getattr(cast_portal_queue.PortalQueueMixin, name), host))
    try:
        _, login_result, cookie = login(rig)
        origin = f"http://{rig.host}"
        csrf = login_result["csrf"]
        finalized = []
        for index, frequency in enumerate((330, 440, 550), start=1):
            audio = tmp_path / f"guest-track-{index}.mp3"
            subprocess.run(
                ["ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "lavfi",
                 "-i", f"sine=frequency={frequency}:duration=0.25", "-c:a",
                 "libmp3lame", "-y", str(audio)],
                check=True, capture_output=True, timeout=20,
            )
            data = audio.read_bytes()
            status, raw, _ = rig.request(
                "POST", "/api/uploads",
                {"name": audio.name, "size": len(data), "queue": False},
                cookie=cookie, csrf=csrf, origin=origin,
            )
            assert status == 201
            upload_id = decode(raw)["id"]
            status, raw, _ = rig.request(
                "PUT", f"/api/uploads/{upload_id}", data, cookie=cookie,
                csrf=csrf, origin=origin,
                extra_headers={"Content-Range": f"bytes 0-{len(data) - 1}/{len(data)}"},
                content_type="application/octet-stream",
            )
            assert status == 200 and decode(raw)["ready_to_cast"] is False
            status, raw, _ = rig.request(
                "POST", f"/api/uploads/{upload_id}/complete", {"queue": False},
                cookie=cookie, csrf=csrf, origin=origin,
            )
            assert status == 202 and decode(raw)["message"] == "Added to the shared queue."
            action, payload = rig.calls[-1]
            assert action == "queue_add"
            assert payload["early"] is False
            cast_portal_queue.PortalQueueMixin._portal_queue_action(
                host, "queue_add", payload,
            )
            finalized.append((upload_id, payload))

            # Retrying completion is accepted but never dispatches the same item again.
            call_count = len(rig.calls)
            status, _, _ = rig.request(
                "POST", f"/api/uploads/{upload_id}/complete", {"queue": False},
                cookie=cookie, csrf=csrf, origin=origin,
            )
            assert status == 202 and len(rig.calls) == call_count

        assert len(queue) == 3
        rows = cast_portal_queue.PortalQueueMixin._portal_queue_status(host)
        assert {row["title"] for row in rows} == {
            f"guest-track-{index}" for index in range(1, 4)
        }  # Up Next shows the cleaned name, as Media does (#3568)
        assert len({upload_id for upload_id, _payload in finalized}) == 3
        assert all(Path(payload["path"]).is_file() for _upload_id, payload in finalized)
        assert all(action != "cast_upload" for action, _payload in rig.calls)
        active_path = queue[0]
        active_session = SimpleNamespace(state=object())
        host.now_playing = active_path
        host.session = active_session
        host.selected_index = 0
        cast_portal_queue.PortalQueueMixin._portal_queue_action(host, "queue_remove", {
            "id": rows[0]["id"], "queue_revision": host._portal_queue_revision,
        })
        assert active_path not in queue
        assert host.now_playing == active_path and host.session is active_session
        assert Path(active_path).is_file()
        cast_portal_queue.PortalQueueMixin._portal_queue_status(host)
        queue.clear()
        assert cast_portal_queue.PortalQueueMixin._portal_queue_status(host) == []
        # The friendly title is retained for the now-playing item after it leaves Up Next.
        assert host._portal_queue_display_names == {active_path: "guest-track-1.mp3"}
    finally:
        rig.close()
        uploads.close()


def test_upload_defaults_to_queue_when_intent_is_omitted(tmp_path):
    import portal_uploads

    uploads = portal_uploads.UploadManager(tmp_path / "uploads", early_cast_min_bytes=1)
    rig = PortalRig(uploads)
    try:
        _, login_result, cookie = login(rig)
        origin = f"http://{rig.host}"
        csrf = login_result["csrf"]
        status, raw, _ = rig.request("POST", "/api/uploads",
                                     {"name": "clip.mkv", "size": 6},
                                     cookie=cookie, csrf=csrf, origin=origin)
        assert status == 201
        upload_id = decode(raw)["id"]
        status, raw, _ = rig.request(
            "PUT", f"/api/uploads/{upload_id}", b"abc", cookie=cookie, csrf=csrf,
            origin=origin, extra_headers={"Content-Range": "bytes 0-2/6"},
            content_type="application/octet-stream")
        body = decode(raw)
        assert status == 200 and body["ready_to_cast"] is False
        assert rig.calls == []
        status, _, _ = rig.request(
            "PUT", f"/api/uploads/{upload_id}", b"def", cookie=cookie, csrf=csrf,
            origin=origin, extra_headers={"Content-Range": "bytes 3-5/6"},
            content_type="application/octet-stream")
        assert status == 200
        valid_video = SimpleNamespace(
            has_video=True, audio_streams=[], is_audio_only=False, duration=1.0,
        )
        with mock.patch("streamer.ffprobe", return_value=valid_video):
            status, _, _ = rig.request(
                "POST", f"/api/uploads/{upload_id}/complete", {}, cookie=cookie,
                csrf=csrf, origin=origin)
        assert status == 202
        assert rig.calls[-1][0] == "queue_add"
        assert Path(rig.calls[-1][1]["path"]).read_bytes() == b"abcdef"
    finally:
        rig.close()
        uploads.close()


def test_streamable_upload_starts_casting_before_it_finishes(tmp_path):
    import portal_uploads

    uploads = portal_uploads.UploadManager(tmp_path / "uploads", early_cast_min_bytes=1)
    rig = PortalRig(uploads)
    try:
        _, login_result, cookie = login(rig)
        origin = f"http://{rig.host}"
        csrf = login_result["csrf"]
        status, raw, _ = rig.request("POST", "/api/uploads",
                                     {"name": "clip.mkv", "size": 6, "queue": False},
                                     cookie=cookie, csrf=csrf, origin=origin)
        assert status == 201
        upload_id = decode(raw)["id"]
        status, raw, _ = rig.request(
            "PUT", f"/api/uploads/{upload_id}", b"abc", cookie=cookie, csrf=csrf,
            origin=origin, extra_headers={"Content-Range": "bytes 0-2/6"},
            content_type="application/octet-stream")
        body = decode(raw)
        assert status == 200 and body["ready_to_cast"] is True
        assert body["early_cast_pending"] is True
        assert rig.server._early_cast_slot.acquire(timeout=2)
        rig.server._early_cast_slot.release()
        assert "cast_path" not in body  # host-only staged path must stay private
        action, payload = rig.calls[-1]
        assert action == "cast_upload" and payload["early"] is True
        assert payload["upload_id"] == upload_id
        assert uploads.by_id(upload_id)["phase"] == "casting"
        # Finalize still dispatches; the GUI dedupes by upload id.
        rig.request("PUT", f"/api/uploads/{upload_id}", b"def", cookie=cookie, csrf=csrf,
                    origin=origin, extra_headers={"Content-Range": "bytes 3-5/6"},
                    content_type="application/octet-stream")
        rig.request("POST", f"/api/uploads/{upload_id}/complete", {},
                    cookie=cookie, csrf=csrf, origin=origin)
        action, payload = rig.calls[-1]
        assert action == "cast_upload" and payload["early"] is False
    finally:
        rig.close()
        uploads.close()


def test_page_build_is_embedded_and_status_session_expose_schema(rig):
    html = portal._page().decode("utf-8")
    assert portal.page_build() in html
    assert "__SC_BUILD__" not in html
    assert "__SC_SCHEMA__" not in html
    assert 'id="updateNotice"' in html
    assert 'id="reloadNow"' in html
    assert '"X-SmoothCast-Client-Build":PAGE_BUILD' in html
    status, session, cookie = login(rig)
    assert status == 200
    assert session["build"] == portal.page_build()
    assert session["client_schema"] == portal.CLIENT_SCHEMA
    status, body, _ = rig.request("GET", "/api/status", cookie=cookie)
    assert status == 200
    assert decode(body)["build"] == portal.page_build()
    status, body, _ = rig.request("GET", "/api/session", cookie=cookie)
    assert status == 200
    assert decode(body)["client_schema"] == portal.CLIENT_SCHEMA


def test_stale_browser_mutations_fail_before_dispatch(rig):
    origin = f"http://{rig.host}"
    stale = {
        "X-SmoothCast-Client-Schema": "0",
        "X-SmoothCast-Client-Build": "old-build",
    }
    status, body, _ = rig.request(
        "POST", "/api/login", {"name": "Sam", "pin": PIN},
        origin=origin, extra_headers=stale,
    )
    assert status == 409
    assert decode(body)["code"] == "client_reload_required"
    assert not rig.server.room.participants
    status, body, _ = rig.request(
        "POST", "/api/login", {"name": "Sam", "pin": PIN},
        origin=origin, extra_headers={"Sec-Fetch-Mode": "cors"},
    )
    assert status == 409
    assert decode(body)["code"] == "client_reload_required"
    status, data, cookie = login(rig)
    assert status == 200
    status, body, _ = rig.request(
        "POST", "/api/action", {"action": "play_pause"},
        cookie=cookie, csrf=data["csrf"], origin=origin, extra_headers=stale,
    )
    assert status == 409
    assert decode(body)["code"] == "client_reload_required"
    assert rig.calls == []
    status, body, _ = rig.request(
        "POST", "/api/action", {"action": "play_pause"},
        cookie=cookie, csrf=data["csrf"], origin=origin,
        extra_headers={
            "X-SmoothCast-Client-Schema": str(portal.CLIENT_SCHEMA),
            "X-SmoothCast-Client-Build": portal.page_build(),
        },
    )
    assert status == 202
    assert len(rig.calls) == 1


@pytest.mark.parametrize("method,delay,expected", [
    ("POST", 1.5, ["drain", "reply"]),
    ("PUT", 1.5, ["drain", "reply"]),
    ("DELETE", 1.5, ["drain", "reply"]),
    ("GET", 1.5, ["reply"]),
    ("POST", 0, []),
])
def test_rate_limit_drains_small_mutation_before_reply(method, delay, expected):
    events = []
    handler = SimpleNamespace(
        command=method,
        server=SimpleNamespace(
            session_participant=lambda token: "guest",
            request_limiter=SimpleNamespace(retry_after=lambda *args: delay)),
        _cookie_token=lambda: "token",
        _discard_denied_body=lambda: events.append("drain"),
        _send=mock.Mock(side_effect=lambda *args, **kwargs: events.append("reply")),
    )
    assert portal._Handler._throttle(handler, "mutation") is bool(delay)
    assert events == expected
    if delay:
        assert handler._send.call_args.args[0] == 429
        assert handler._send.call_args.kwargs["extra_headers"] == {"Retry-After": "2"}
        assert handler._send.call_args.args[1]["code"] == "room.rate_limited"
    else:
        handler._send.assert_not_called()


def test_authenticated_guest_flood_gets_429_and_other_guest_stays_responsive(rig):
    _status, first, first_cookie = login(rig, name="Noisy")
    _status, second, second_cookie = login(rig, name="Quiet")
    origin = f"http://{rig.host}"
    statuses = []
    for _ in range(40):
        status, data, headers = rig.request(
            "POST", "/api/action", {"action": "stop"}, cookie=first_cookie,
            csrf=first["csrf"], origin=origin,
        )
        statuses.append(status)
        if status == 429:
            assert int(headers["Retry-After"]) >= 1
            assert decode(data)["ok"] is False
    assert 202 in statuses and 429 in statuses
    before = len(rig.calls)
    status, data, _ = rig.request(
        "POST", "/api/action", {"action": "stop"}, cookie=second_cookie,
        csrf=second["csrf"], origin=origin,
    )
    assert status == 202 and decode(data)["ok"]
    assert len(rig.calls) == before + 1


def test_authenticated_read_rate_limit_does_not_block_room_recovery():
    # Frozen clock: token buckets never refill, so the 16-read burst is exact
    # and the result cannot depend on how fast the HTTP round trips run.
    rig = PortalRig(clock=lambda: 1000.0)
    try:
        _status, data, cookie = login(rig, name="Reader")
        statuses = [rig.request("GET", "/api/status", cookie=cookie)[0] for _ in range(30)]
        assert statuses == [200] * 16 + [429] * 14
        status, body, headers = rig.request("GET", "/api/status", cookie=cookie)
        assert status == 429
        assert int(headers["Retry-After"]) >= 1
        # Existing cookie and PIN remain valid. Another participant can read.
        _, other, other_cookie = login(rig, name="Other")
        assert rig.request("GET", "/api/status", cookie=other_cookie)[0] == 200
        assert other["csrf"]
    finally:
        rig.close()


@pytest.mark.skipif(not shutil.which("node"), reason="requires Node.js")
def test_phone_volume_changes_coalesce_and_preserve_pending_edit():
    source = portal._HTML.split("<script>", 1)[1].split("</script>", 1)[0]
    script = source[source.index('for(const id of ["seek","volume"])'):
                    source.index('$("nameForm").addEventListener', source.index('for(const id of ["seek","volume"])'))]
    harness = r"""
const assert = require("node:assert/strict");
const elements=new Map();
function $(id){
  if(!elements.has(id))elements.set(id,{value:0,textContent:"",listeners:{},
    addEventListener(name,fn){this.listeners[name]=fn}});
  return elements.get(id);
}
const document={addEventListener(){}};
const editingControls=new Set(),calls=[],timers=[];
const act=(...args)=>calls.push(args);
let now=1000;
Date.now=()=>now;
const setTimeout=(fn,delay)=>{timers.push({fn,delay});return timers.length};
"""
    scenario = r"""
$("volume").value=33;
$("volume").listeners.pointerdown();
$("volume").listeners.input();
assert.equal(editingControls.has("volume"),true);
$("volume").value=48;
$("volume").listeners.input();
assert.equal(timers.length,1,"rapid drag is one scheduled request");
timers.shift().fn();
assert.deepEqual(calls,[["volume",48]]);
assert.equal($("volumeText").textContent,"48%");
now+=60;
$("volume").value=62;
$("volume").listeners.input();
$("volume").value=64;
$("volume").listeners.change();
assert.equal(editingControls.has("volume"),false);
assert.equal(timers.length,1);
assert.equal(timers[0].delay,90,"last write is sent no sooner than 150 ms");
timers.shift().fn();
assert.deepEqual(calls,[["volume",48],["volume",64]]);
"""
    subprocess.run(["node", "-"], input=harness + script + scenario,
                   text=True, check=True, timeout=30)


@pytest.mark.skipif(not shutil.which("node"), reason="requires Node.js")
def test_phone_inflight_controls_keep_latest_intent_visible():
    source = portal._HTML.split("<script>", 1)[1].split("</script>", 1)[0]
    script = source[source.index("async function act(action,value,extra={})"):
                    source.index('$("clearQueue").addEventListener', source.index("async function act(action,value,extra={})"))]
    harness = r"""
const assert=require("node:assert/strict");
const pendingControls=new Map(),messages=[],requests=[];
const showError=(id,value)=>messages.push(value);
// The served script registers its play-to-device listener and confirms on window.
const window={addEventListener:()=>{},confirm:()=>true};
let busy=false,csrf="session",stalePage=false,rateDelayUntil=0,statusFailures=0,roomUnconfirmed=false,queueRevision=0,queueCommandSeq=0;
let statusRequest=null;
let release=null,refreshes=0;
const refresh=()=>refreshes++;
const optimisticTransport=()=>{},paintParkedSeek=()=>{},rollbackTransport=()=>{};let transportRollback=null;
const post=async (url,body)=>{requests.push(body);return await new Promise(resolve=>{release=resolve})};
"""
    scenario = r"""
(async()=>{
  const first=act("stop");
  await act("seek",10);
  await act("seek",20);
  assert.equal(requests.length,1);
  assert.equal(pendingControls.size,1,"latest seek replaces earlier unsent seek");
  assert.match(messages.at(-1),/waiting/i);
  release({message:"Stopped"});
  await first;
  assert.equal(requests.length,2);
  assert.deepEqual(requests[1],{action:"seek",value:20});
  release({message:"Seeked"});
  for(let i=0;i<5;i++)await Promise.resolve();
  assert.equal(pendingControls.size,0);
  assert.equal(refreshes,1);
})().catch(error=>{console.error(error);process.exitCode=1});
"""
    subprocess.run(["node", "-"], input=harness + script + scenario,
                   text=True, check=True, timeout=30)


def test_status_refresh_does_not_overwrite_an_active_slider():
    source = portal._HTML.split("<script>", 1)[1].split("</script>", 1)[0]
    assert 'if(!editingControls.has("seek")){' in source
    assert 'if(!editingControls.has("volume")){' in source
    assert 'queueElement.addEventListener("click",event=>' in source


@pytest.mark.parametrize(
    ("method", "stage", "expected_status", "expected_text"),
    [
        ("POST", "prepare", 507, "not enough space on the SmoothCast computer"),
        ("PUT", "store", 408, "Select Resume to carry on"),
        ("POST", "finalise", 503, "Host could not finalise"),
    ],
)
def test_upload_storage_failure_is_actionable_and_preserves_resume(
    tmp_path, method, stage, expected_status, expected_text
):
    import errno
    import portal_uploads

    uploads = portal_uploads.UploadManager(tmp_path / "uploads")
    rig = PortalRig(uploads)
    try:
        _, login_result, cookie = login(rig)
        auth = {"cookie": cookie, "csrf": login_result["csrf"], "origin": f"http://{rig.host}"}
        metadata = {"name": "clip.mp4", "size": 3, "queue": False}
        if stage == "prepare":
            with mock.patch.object(uploads, "create", side_effect=OSError(errno.ENOSPC, "private path")):
                status, raw, _ = rig.request(method, "/api/uploads", metadata, **auth)
            assert decode(raw)["code"] == "upload.disk_full"
        else:
            status, raw, _ = rig.request("POST", "/api/uploads", metadata, **auth)
            assert status == 201
            path = "/api/uploads/" + decode(raw)["id"]
            chunk = {"extra_headers": {"Content-Range": "bytes 0-2/3"},
                     "content_type": "application/octet-stream"}
            if stage == "store":
                with mock.patch.object(uploads, "append", side_effect=TimeoutError("slow connection")):
                    status, raw, _ = rig.request(method, path, b"abc", **auth, **chunk)
                assert decode(rig.request("GET", path, cookie=cookie)[1])["received"] == 0
            else:
                assert rig.request("PUT", path, b"abc", **auth, **chunk)[0] == 200
                with mock.patch.object(uploads, "finalize", side_effect=OSError(errno.EIO, "private path")):
                    status, raw, _ = rig.request(method, path + "/complete", {}, **auth)
                assert decode(rig.request("GET", path, cookie=cookie)[1])["received"] == 3
            assert not any(action == "cast_upload" for action, _ in rig.calls)
        assert status == expected_status
        assert expected_text in decode(raw)["error"]
        assert "private path" not in decode(raw)["error"]
    finally:
        rig.close()
        uploads.close()


@requires_gui_modules("cast_portal.py")
def test_cast_upload_submission_failure_can_retry_same_upload_id(tmp_path):
    """A synchronous cast failure must not become an accepted upload."""
    from textwrap import dedent

    from gui_source import main_window_methods

    namespace = {"portal": portal, "time": time, "portal_cast_upload": portal_cast_upload}
    exec(dedent(main_window_methods()["_portal_handle"]), namespace)
    handle = namespace["_portal_handle"]
    path = tmp_path / "clip.mkv"
    path.write_bytes(b"test")
    cast = mock.Mock(side_effect=[RuntimeError("submission failed"), None])
    host = SimpleNamespace(
        _closing=False, busy=False, _portal_queue_action=lambda *_: None,
        _portal_upload_path=lambda _: path, set_selection=mock.Mock(),
        _cast_path=cast, _portal_note_display_name=lambda *_: None,
        queue=[], now_playing=None,
    )
    payload = {"upload_id": "retry-me", "early": True}
    with pytest.raises(RuntimeError, match="submission failed"):
        handle(SimpleNamespace(w=host), "cast_upload", payload)
    assert "retry-me" not in host._portal_accepted_uploads
    assert "retry-me" not in host._portal_cast_uploads
    assert host._portal_early is False

    payload["early"] = False
    handle(SimpleNamespace(w=host), "cast_upload", payload)
    assert "retry-me" in host._portal_accepted_uploads
    handle(SimpleNamespace(w=host), "cast_upload", payload)
    assert cast.call_count == 2


@requires_gui_modules("cast_portal.py")
def test_cast_upload_keeps_the_guest_filename_in_the_queue(tmp_path):
    """A played upload joins the queue under the guest's filename, not the opaque id."""
    from textwrap import dedent

    from gui_source import main_window_methods
    import cast_portal_queue

    namespace = {"portal": portal, "time": time, "portal_cast_upload": portal_cast_upload}
    exec(dedent(main_window_methods()["_portal_handle"]), namespace)
    handle = namespace["_portal_handle"]
    path = tmp_path / ("a" * 32 + ".mp4")     # the stored name is the upload id
    assert path.name != "Holiday 2024.mp4"
    host = SimpleNamespace(
        _closing=False, busy=False, _portal_queue_action=lambda *_: None,
        _portal_upload_path=lambda _: path, set_selection=mock.Mock(),
        _cast_path=lambda *_: None,
        queue=[], now_playing=None,
    )
    host._portal_note_display_name = MethodType(
        cast_portal_queue.PortalQueueMixin._portal_note_display_name, host)
    handle(SimpleNamespace(w=host), "cast_upload", {"upload_id": "u1", "early": False,
                                 "name": "Holiday 2024.mp4"})
    assert host._portal_queue_display_names[str(path)] == "Holiday 2024.mp4"


def test_slow_host_early_cast_succeeds_on_a_later_chunk_over_http(tmp_path):
    import portal_uploads

    now = [1000.0]
    uploads = portal_uploads.UploadManager(tmp_path / "uploads", early_cast_min_bytes=1,
                                           clock=lambda: now[0])
    rig = PortalRig(uploads)
    try:
        _, guest, cookie = login(rig)
        auth = {"cookie": cookie, "csrf": guest["csrf"], "origin": f"http://{rig.host}"}
        status, raw, _ = rig.request("POST", "/api/uploads",
                                     {"name": "clip.mkv", "size": 12, "queue": False}, **auth)
        path = "/api/uploads/" + decode(raw)["id"]
        def put(body, rng):
            return decode(rig.request(
                "PUT", path, body, **auth, extra_headers={"Content-Range": rng},
                content_type="application/octet-stream")[1])
        with mock.patch.object(rig.server, "dispatch",
                               side_effect=portal.PortalRequestError(503, "SmoothCast did not respond in time")):
            first = put(b"abc", "bytes 0-2/12")
            assert rig.server._early_cast_slot.acquire(timeout=2)
            rig.server._early_cast_slot.release()
        assert first["ready_to_cast"] is True and first["early_cast_pending"] is True
        # A fast next chunk must not flood the busy host with another cast.
        fast = put(b"def", "bytes 3-5/12")
        assert fast["ready_to_cast"] is False and fast["received"] == 6
        now[0] += portal_uploads.EARLY_CAST_RETRY_INTERVAL
        second = put(b"ghi", "bytes 6-8/12")
        assert second["ready_to_cast"] is True and second["early_cast_pending"] is True
        assert rig.server._early_cast_slot.acquire(timeout=2)
        rig.server._early_cast_slot.release()
        assert rig.calls[-1][1]["early"] is True
        assert uploads.by_id(second["id"])["phase"] == "casting"
    finally:
        rig.close()


def test_upload_receipt_reports_declined_early_cast_without_leaking_path(tmp_path):
    import portal_uploads

    uploads = portal_uploads.UploadManager(tmp_path / "uploads", early_cast_min_bytes=1)
    rig = PortalRig(uploads)
    try:
        _, guest, cookie = login(rig)
        auth = {"cookie": cookie, "csrf": guest["csrf"], "origin": f"http://{rig.host}"}
        status, raw, _ = rig.request("POST", "/api/uploads",
                                     {"name": "clip.mkv", "size": 6, "queue": False}, **auth)
        assert status == 201
        path = "/api/uploads/" + decode(raw)["id"]
        with mock.patch.object(rig.server, "dispatch", side_effect=portal.PortalRequestError(409, "Busy")):
            status, raw, _ = rig.request(
                "PUT", path, b"abc", **auth,
                extra_headers={"Content-Range": "bytes 0-2/6"},
                content_type="application/octet-stream")
            assert rig.server._early_cast_slot.acquire(timeout=2)
            rig.server._early_cast_slot.release()
        receipt = decode(raw)
        assert status == 200 and receipt["received"] == 3
        assert receipt["early_cast_pending"] is True
        assert "cast_path" not in receipt
        assert uploads.by_id(receipt["id"])["phase"] == "receiving"
        status, raw, _ = rig.request("PUT", path, b"def", **auth,
                                     extra_headers={"Content-Range": "bytes 3-5/6"},
                                     content_type="application/octet-stream")
        assert status == 200 and decode(raw)["received"] == 6
        assert rig.request("POST", path + "/complete", {}, **auth)[0] == 202
        assert rig.calls[-1][0] == "cast_upload"
    finally:
        rig.close()
        uploads.close()


def test_upload_chunks_continue_while_early_cast_dispatch_is_blocked(tmp_path):
    import portal_uploads

    uploads = portal_uploads.UploadManager(tmp_path / "uploads", early_cast_min_bytes=1)
    rig = PortalRig(uploads)
    entered, release = threading.Event(), threading.Event()
    original = rig.server.dispatch

    def dispatch(action, payload):
        if action == "cast_upload" and payload["early"]:
            entered.set()
            if not release.wait(5):
                raise RuntimeError("test did not release early cast")
        return original(action, payload)

    rig.server.dispatch = dispatch
    try:
        _, guest, cookie = login(rig)
        auth = {"cookie": cookie, "csrf": guest["csrf"], "origin": f"http://{rig.host}"}
        status, raw, _ = rig.request("POST", "/api/uploads",
                                     {"name": "clip.mkv", "size": 6, "queue": False}, **auth)
        assert status == 201
        path = "/api/uploads/" + decode(raw)["id"]

        def put(body, rng):
            return rig.request("PUT", path, body, **auth,
                               extra_headers={"Content-Range": rng},
                               content_type="application/octet-stream")

        status, raw, _ = put(b"abc", "bytes 0-2/6")
        assert status == 200 and decode(raw)["early_cast_pending"] is True
        assert entered.wait(2)
        status, raw, _ = put(b"def", "bytes 3-5/6")
        assert status == 200 and decode(raw)["received"] == 6
        assert rig.request("POST", path + "/complete", {}, **auth)[0] == 409
        release.set()
        assert rig.server._early_cast_slot.acquire(timeout=2)
        rig.server._early_cast_slot.release()
        assert rig.request("POST", path + "/complete", {}, **auth)[0] == 202
    finally:
        release.set()
        rig.close()
        uploads.close()


def test_concurrent_upload_completion_never_acknowledges_unaccepted_action(tmp_path):
    import portal_uploads

    uploads = portal_uploads.UploadManager(tmp_path / "uploads")
    rig = PortalRig(uploads)
    entered, release = threading.Event(), threading.Event()
    responses = []
    calls = []
    original = rig.server.dispatch

    def dispatch(action, payload):
        if action != "cast_upload":
            return original(action, payload)
        calls.append(action)
        if len(calls) == 1:
            entered.set()
            if not release.wait(60):
                raise RuntimeError("test did not release dispatch")
            raise portal.PortalRequestError(503, "Receiver is temporarily unavailable")
        return original(action, payload)

    rig.server.dispatch = dispatch
    worker = None
    try:
        _, guest, cookie = login(rig)
        auth = {"cookie": cookie, "csrf": guest["csrf"], "origin": f"http://{rig.host}"}
        status, raw, _ = rig.request("POST", "/api/uploads",
                                     {"name": "clip.mp4", "size": 3, "queue": False}, **auth)
        assert status == 201
        path = "/api/uploads/" + decode(raw)["id"]
        assert rig.request("PUT", path, b"abc", **auth,
                           extra_headers={"Content-Range": "bytes 0-2/3"},
                           content_type="application/octet-stream")[0] == 200

        def complete():
            responses.append(rig.request("POST", path + "/complete", {}, **auth))

        worker = threading.Thread(target=complete, daemon=True)
        worker.start()
        # As PortalRig.request: completing an upload hashes and fsyncs, which is slow on
        # loaded Windows runners. These waits only bound a hang.
        assert entered.wait(30), responses
        status, raw, _ = rig.request("POST", path + "/complete", {}, **auth)
        assert status == 409 and "still processing" in decode(raw)["error"]
        assert decode(rig.request("GET", path, cookie=cookie)[1])["dispatch_state"] == "pending"
        release.set()
        worker.join(30)
        assert responses[0][0] == 503
        assert decode(rig.request("GET", path, cookie=cookie)[1])["dispatch_state"] == "not_submitted"

        for _ in range(2):
            assert rig.request("POST", path + "/complete", {}, **auth)[0] == 202
        assert calls == ["cast_upload", "cast_upload"]
        assert decode(rig.request("GET", path, cookie=cookie)[1])["dispatch_state"] == "accepted"
        assert rig.request("POST", path + "/complete", {"queue": True}, **auth)[0] == 409
    finally:
        release.set()
        if worker is not None:
            worker.join(30)
        rig.close()
        uploads.close()


@pytest.mark.skipif(not shutil.which("node"), reason="requires Node.js")
def test_play_now_timeout_unblocks_controls_and_prioritises_stop():
    source = portal._HTML.split("<script>", 1)[1].split("</script>", 1)[0]
    post_source = source[source.index("async function post(path,body,repeat=false,"):
                         source.index('const keepScreenOn=')]
    act_source = source[source.index("async function act(action,value,extra={})"):
                        source.index("function confirmClearQueue()")]
    harness = r"""
const assert=require("node:assert/strict");
const pendingControls=new Map(),messages=[],requests=[],timers=new Map();
let busy=false,csrf="session",stalePage=false,rateDelayUntil=0,statusFailures=0,roomUnconfirmed=false,queueRevision=0,queueCommandSeq=0;
let statusRequest=null,refreshes=0,sequence=0,respond=null;
const clientHeaders={},showError=(_id,value)=>messages.push(value),$=()=>({textContent:""});
const window={addEventListener:()=>{},confirm:()=>true};
// Explicit device-consent fixture: the action body must carry the confirmed target.
const confirmedTarget="a".repeat(64);
const confirmDeviceTarget=async()=>confirmedTarget;
const refresh=()=>refreshes++;
const optimisticTransport=()=>{},paintParkedSeek=()=>{},rollbackTransport=()=>{};let transportRollback=null;
const setTimeout=(fn,ms)=>{timers.set(++sequence,{fn,ms});return sequence};
const clearTimeout=id=>timers.delete(id);
const fetch=(url,options)=>{
  assert.equal(url,"/api/action");
  requests.push(JSON.parse(options.body));
  return new Promise((resolve,reject)=>{
    respond=resolve;
    options.signal.addEventListener("abort",()=>reject(Error("Aborted")),{once:true});
  });
};
"""
    scenario = r"""
(async()=>{
  const first=act("queue_play",undefined,{id:"first"});
  await act("queue_play",undefined,{id:"second"});
  await act("seek",15);
  await act("stop");
  assert.equal(pendingControls.size,1);
  assert.equal(requests.length,1);
  assert.equal([...timers.values()][0].ms,10000);
  [...timers.values()][0].fn();
  await first;
  assert.ok(messages.some(m=>/timed out.*may have changed/i.test(m)));
  assert.deepEqual(requests,[{action:"queue_play",id:"first",cast_target:confirmedTarget},{action:"stop"}]);
  respond({ok:true,json:async()=>({message:"Stop requested"})});
  for(let i=0;i<12;i++)await Promise.resolve();
  assert.equal(busy,false);
  assert.equal(pendingControls.size,0);
  assert.equal(timers.size,0);
  assert.equal(refreshes,1);
})().catch(error=>{console.error(error);process.exitCode=1});
"""
    subprocess.run(["node", "-"], input=harness + post_source + act_source + scenario,
                   text=True, check=True, timeout=30)


@pytest.mark.skipif(not shutil.which("node"), reason="requires Node.js")
def test_joined_room_does_not_retrigger_navigation_on_each_status():
    source = portal._HTML
    script = source[source.index("function showJoinedRoom()"):
                    source.index('const linkForm=')]
    harness = r"""
const assert=require("node:assert/strict");
let writes=0,focuses=0;
const location={hash:""};
const window={};
const elements={};
for(const id of ["dashboard","uploadCard","login"]){
  let hidden=true;
  elements[id]={get hidden(){return hidden},set hidden(v){writes++;hidden=v}};
}
elements.homeHeading={focus(){focuses++}};
const $=id=>elements[id];
"""
    scenario = r"""
showJoinedRoom();showJoinedRoom();showJoinedRoom();
assert.equal(writes,3);assert.equal(focuses,1);
"""
    subprocess.run(["node", "-"], input=harness + script + scenario,
                   text=True, check=True, timeout=30)


@pytest.mark.skipif(not shutil.which("node"), reason="requires Node.js")
def test_room_events_recover_render_failure_and_ignore_closed_source():
    source = portal._HTML
    script = js_slice.functions(source, "makeRoomEvents")
    harness = r"""
const assert=require("node:assert/strict");
const streams=[],timers=new Map(),intervals=new Map();
let serial=0,now=0,fallbacks=0,applied=0,broken=false,running=true;
class Events{
  constructor(){streams.push(this)}
  addEventListener(_name,fn){this.receive=fn}
  close(){this.closed=true}
  emit(data){this.receive({data:JSON.stringify(data)})}
}
const env={
  EventSource:Events,now:()=>now,canRun:()=>running,
  apply:()=>{if(broken)throw Error("Render failed");applied++},
  fallback:()=>fallbacks++,
  setTimeout:(fn,ms)=>{timers.set(++serial,{fn,ms});return serial},
  clearTimeout:id=>timers.delete(id),
  setInterval:fn=>{intervals.set(++serial,fn);return serial},
  clearInterval:id=>intervals.delete(id)
};
"""
    scenario = r"""
const room=makeRoomEvents(env);
room.start();
const first=streams[0];
first.emit({state:{}});
assert.equal(room.healthy(),true);
broken=true;
first.emit({state:{}});
assert.equal(first.closed,true);
assert.equal(room.healthy(),false);
assert.equal(fallbacks,1);
assert.equal(timers.size,1);
broken=false;
room.start(); // Poll success must not bypass the independent SSE backoff.
assert.equal(streams.length,1);
assert.equal(timers.size,1);
const [retryId,retry]=[...timers.entries()][0];
assert.equal(retry.ms,1000);
timers.delete(retryId);retry.fn();
const second=streams[1];
second.emit({state:{}});
assert.equal(room.healthy(),true);
first.onerror();first.emit({state:{}});
assert.equal(second.closed,undefined);
assert.equal(applied,2);
assert.equal(timers.size,0);
assert.equal(intervals.size,1);
room.stop();
second.emit({state:{}});
assert.equal(applied,2);
assert.equal(room.healthy(),false);
"""
    subprocess.run(["node", "-"], input=harness + script + scenario,
                   text=True, check=True, timeout=30)


@pytest.mark.skipif(not shutil.which("node"), reason="requires Node.js")
def test_monitor_text_avoids_identical_dom_mutations():
    source = portal._HTML
    script = source[source.index("function monitorText(id,value)"):
                    source.index("\n", source.index("function monitorText(id,value)"))]
    harness = r"""
const assert=require("node:assert/strict");
let text="",writes=0;
const node={get textContent(){return text},set textContent(v){text=v;writes++}};
const $=()=>node;
"""
    scenario = r"""
monitorText("title","Film");monitorText("title","Film");
monitorText("title","Next film");monitorText("title","Next film");
assert.equal(writes,2);assert.equal(text,"Next film");
"""
    subprocess.run(["node", "-"], input=harness + script + scenario,
                   text=True, check=True, timeout=30)



def test_concurrent_guest_uploads_visible_before_completion_without_private_handles(tmp_path):
    import portal_uploads
    uploads = portal_uploads.UploadManager(tmp_path / "uploads")
    rig = PortalRig(uploads)
    try:
        _, first, a = login(rig, name="Alice")
        _, second, b = login(rig, name="Bob")
        origin = f"http://{rig.host}"
        ids = []
        for auth, cookie, filename in ((first, a, "film.mkv"), (second, b, "music.mp3")):
            status, raw, _ = rig.request("POST", "/api/uploads",
                {"name": filename, "size": 8}, cookie=cookie, csrf=auth["csrf"], origin=origin)
            assert status == 201
            ids.append(decode(raw)["id"])
        status, raw, _ = rig.request("GET", "/api/status", cookie=b)
        assert status == 200
        state = decode(raw)["state"]
        assert state["queue"] == []
        rows = state["room_transfers"]
        assert [(row["title"], row["received"], row["media_kind"]) for row in rows] == [
            ("film.mkv", 0, "video"), ("music.mp3", 0, "audio")]
        assert all(set(row) == {"id", "title", "media_kind", "received", "committed", "size", "intent", "stage"} for row in rows)
        assert [row["committed"] for row in rows] == [0, 0]
        assert all(upload_id not in json.dumps(rows) for upload_id in ids)
        status, _, _ = rig.request("PUT", f"/api/uploads/{ids[0]}", b"abcd",
            cookie=a, csrf=first["csrf"], origin=origin, content_type="application/octet-stream",
            extra_headers={"Content-Range": "bytes 0-3/8"})
        assert status == 200
        status, raw, _ = rig.request("GET", "/api/status", cookie=b)
        assert status == 200
        rows = decode(raw)["state"]["room_transfers"]
        assert [row["received"] for row in rows] == [4, 0]
        assert all(type(row["committed"]) is int and 0 <= row["committed"] <= row["received"] for row in rows)
        assert all(upload_id not in json.dumps(rows) for upload_id in ids)
        status, _, _ = rig.request("GET", f"/api/uploads/{ids[0]}", cookie=b)
        assert status == 404
        status, _, _ = rig.request("DELETE", f"/api/uploads/{ids[0]}",
            cookie=a, csrf=first["csrf"], origin=origin)
        assert status == 200
        _, raw, _ = rig.request("GET", "/api/status", cookie=b)
        assert [row["title"] for row in decode(raw)["state"]["room_transfers"]] == ["music.mp3"]
    finally:
        rig.close()
        uploads.close()


@pytest.mark.skipif(not shutil.which("node"), reason="requires Node.js")
def test_seek_preview_timestamp_survives_playhead_and_room_updates():
    source = portal._HTML.split("<script>", 1)[1].split("</script>", 1)[0]
    paint = js_slice.functions(source, "paintPlayhead", "playheadPosition")
    status = js_slice.functions(source, "applyStatus")
    identity_start = source.index("function renderNowIdentity(")
    identity = source[identity_start:source.index("\n}", identity_start) + 2]
    origin = js_slice.functions(source, "sourceResumeStart", "renderTimelineStart")
    harness = r"""
const nodes=new Map();
const $=id=>{if(!nodes.has(id))nodes.set(id,{value:0,textContent:"",dataset:{},scrollTop:0,clientHeight:0,scrollHeight:0,children:[],replaceChildren(...children){this.children=children}});return nodes.get(id)};
const editingControls=new Set();
const clock=String,performance={now:()=>0};
const projectPosition=s=>s.position;
let playhead={s:{position:10,duration:100},age:0,at:0},paintedAt=-1;
let shortcutState,queueRevision,busy=false,statusFailures=0;
const document={querySelectorAll:()=>[],createElement:tag=>({tagName:tag.toUpperCase(),dataset:{},textContent:""})},window={};
const matchingBuild=()=>true,acceptRoomSnapshot=()=>true;
const noop=()=>{};
const syncScrubPreview=noop;
const applyAccentPreset=noop,renderPlaybackToggle=noop,monitorText=(id,value)=>{$(id).textContent=String(value)},nowPlayingTitle=String,playbackFeedback=noop,
mediaKindLabel=noop,syncMediaSession=noop,trackPlayhead=noop,renderQueueDestination=noop,
renderLevels=noop,
renderQueue=noop,renderHomeQueue=noop,renderRoomTransfers=noop,renderLibraryCopies=noop,
renderLinkJobs=noop,renderRoom=noop,renderPeers=noop,renderNetworkActivity=noop,
showError=noop,showJoinedRoom=noop,renderSharedQueue=noop,renderExtraTransport=noop,renderTakeoverWait=noop,
scRenderMeshRoom=noop,scRenderScreens=noop,renderStreamHealth=noop,upNextStart=()=>null,
liveView=s=>s,renderExternalCast=noop,syncExternalAcquire=noop,noteRecovery=noop,renderRecoveryStrip=noop,clearLiveSnapshotMarker=noop,externalAppPresenceText=()=>"";
"""
    scenario = r"""
const assert=require("node:assert/strict");
editingControls.add("seek");
$("seek").value=65;$("elapsed").textContent="65";
paintPlayhead();
assert.equal($("progress").value,10,"real progress must advance");
assert.equal($("seek").value,65);
assert.equal($("elapsed").textContent,"65","timer overwrote drag preview");
applyStatus({state:{position:12,duration:100,can_seek:true,active:true,title:"Film A",receiver:"Lounge TV",media_kind:"video"}});
assert.equal($("title").textContent,"Film A");
assert.equal($("glanceTitle").textContent,"Film A");
assert.equal($("glanceWhere").textContent,"Lounge TV");
const [lookup]=$("nowLinks").children;
assert.equal($("nowLinks").children.length,1);
assert.equal(lookup.tagName,"A");
assert.equal(lookup.href,"https://www.imdb.com/find/?q=Film%20A&s=tt");
assert.equal(lookup.rel,"noopener noreferrer");
assert.equal($("progress").value,12);
assert.equal($("seek").value,65);
assert.equal($("elapsed").textContent,"65","snapshot overwrote drag preview");
editingControls.delete("seek");
applyStatus({state:{position:14,duration:100,can_seek:true}});
assert.equal($("glanceTitle").textContent,"Nothing playing");
assert.equal($("glanceWhere").textContent,"No TV or speaker yet");
assert.equal($("nowLinks").children.length,0,"idle must clear the previous film lookup");
assert.equal($("nowLinks").hidden,true);
assert.equal($("seek").value,14);
assert.equal($("elapsed").textContent,"14");
playhead.s.position=15;paintPlayhead();
assert.equal($("seek").value,15);
assert.equal($("elapsed").textContent,"15");
"""
    subprocess.run(["node", "-"], input=harness + identity + origin + paint + status + scenario,
                   text=True, check=True, timeout=30)


def test_request_reclaims_stale_uploads_for_a_long_running_host(tmp_path):
    day = 24 * 3600
    now = [time.time()]
    uploads = portal.portal_uploads.UploadManager(tmp_path, clock=lambda: now[0],
                                                  disk_usage=lambda _path: None)
    rig = PortalRig(uploads=uploads)
    try:
        stale = tmp_path / ("Z" * 32 + ".mkv")
        stale.write_bytes(b"x")
        stamp = now[0] - 20 * day
        os.utime(stale, (stamp, stamp))
        assert stale.exists()
        now[0] += portal.portal_uploads.SWEEP_INTERVAL_SECONDS + 1
        status, _body, _headers = rig.request("GET", "/")
        assert status == 200
        assert uploads.wait_for_sweep()
        assert not stale.exists()
    finally:
        rig.close()


def test_request_does_not_wait_for_a_slow_hourly_upload_sweep(tmp_path):
    now = [time.time()]
    uploads = portal.portal_uploads.UploadManager(tmp_path, clock=lambda: now[0],
                                                  disk_usage=lambda _path: None)
    release = threading.Event()
    real = uploads.sweep_stale

    def slow(*args, **kwargs):
        release.wait(5)
        return real(*args, **kwargs)
    uploads.sweep_stale = slow
    rig = PortalRig(uploads=uploads)
    try:
        now[0] += portal.portal_uploads.SWEEP_INTERVAL_SECONDS + 1
        t0 = time.monotonic()
        status, _body, _headers = rig.request("GET", "/")
        assert status == 200
        assert time.monotonic() - t0 < 2.0
    finally:
        release.set()
        uploads.wait_for_sweep()
        rig.close()


def test_magnet_settings_are_host_only_csrf_validated_and_persistent(rig, tmp_path, monkeypatch):
    monkeypatch.setattr(portal.magnet_sources.paths, "state_dir", lambda: tmp_path)
    host_token, host_csrf, _ = rig.server.login("127.0.0.1", PIN, "Host")
    guest_token, guest_csrf, _ = rig.server.login("127.0.0.2", PIN, "Guest")
    host_cookie = f"sc_portal_session={host_token}"
    guest_cookie = f"sc_portal_session={guest_token}"
    origin = f"http://{rig.host}"
    path = "/api/settings/magnets"
    policy = {**portal.magnet_sources.DEFAULT_POLICY, "result_limit": 3,
              "trackers": ["https://tracker.example.org/announce"]}
    status, _, _ = rig.request("GET", path, cookie=guest_cookie)
    assert status == 403
    status, _, _ = rig.request("POST", path, policy, cookie=guest_cookie,
                               csrf=guest_csrf, origin=origin)
    assert status == 403
    status, _, _ = rig.request("POST", path, policy, cookie=host_cookie, origin=origin)
    assert status == 403
    status, body, _ = rig.request("GET", path, cookie=host_cookie)
    assert status == 200 and decode(body)["policy"] == portal.magnet_sources.DEFAULT_POLICY
    status, _, _ = rig.request("POST", path, {**policy, "trackers": ["https://127.0.0.1/announce"]},
                               cookie=host_cookie, csrf=host_csrf, origin=origin)
    assert status == 400
    status, body, _ = rig.request("POST", path, policy, cookie=host_cookie,
                                  csrf=host_csrf, origin=origin)
    assert status == 200 and decode(body)["policy"] == policy
    status, body, _ = rig.request("GET", path, cookie=host_cookie)
    assert status == 200 and decode(body)["policy"] == policy
    assert "health" not in decode(body) and [a["name"] for a in decode(body)["addons"]["addons"]] == ["Cinemeta"]
    # The dedicated host route accepts the entire bounded tracker list, even
    # when its JSON exceeds the generic action body limit.
    many = [f"https://tracker{i}.example.org/" + "a" * 60 for i in range(100)]
    full = {**policy, "trackers": many}
    status, body, _ = rig.request("POST", path, full, cookie=host_cookie,
                                  csrf=host_csrf, origin=origin)
    assert status == 200 and decode(body)["policy"] == full
    assert decode(body)["tracker_limit"] == 100
    status, _, _ = rig.request("POST", path, {**full, "trackers": many + ["https://extra.example.org/announce"]},
                               cookie=host_cookie, csrf=host_csrf, origin=origin)
    assert status == 400
    status, body, _ = rig.request("GET", path, cookie=host_cookie)
    assert status == 200 and decode(body)["policy"] == full


@pytest.mark.parametrize("broken_journal", [False, True])
def test_qualified_discovery_without_download_jobs(rig, tmp_path, monkeypatch, broken_journal):
    class Discovery:
        kinds = {"youtube", "magnet"}
        tools = {}
        probe = None
        launcher = "/qualified"
        def search_available(self):
            return True
        def magnet_search_available(self):
            return True
        def search_magnets(self, query, cancelled):
            assert not cancelled()
            return [{"id": "a" * 40, "title": query}]
        def search_youtube(self, query, cancelled):
            assert not cancelled()
            return [{"id": "abcdefghijk", "title": query}]

    rig.server.link_readiness_provider = Discovery()
    if broken_journal:
        import link_acquisition

        def unavailable(_root):
            raise OSError("fixture journal unavailable")

        monkeypatch.setattr(link_acquisition, "_JobJournal", unavailable)
        rig.server.link_jobs = link_acquisition.LinkJobs(
            tmp_path / "links", rig.server.link_readiness_provider,
            lambda *_: pytest.fail("metadata search must not deliver media"),
            rig.server.session_key_active)
        assert not rig.server.link_jobs.storage_available()
    else:
        assert rig.server.link_jobs is None
    token, csrf, _ = rig.server.login("127.0.0.2", PIN, "Guest")
    cookie = f"sc_portal_session={token}"
    origin = f"http://{rig.host}"
    status, body, _ = rig.request("GET", "/api/status", cookie=cookie)
    state = decode(body)["state"]
    assert status == 200 and state["magnet_search_available"] and state["link_search_available"]
    assert state["link_capabilities"] == {"youtube": False, "magnet": False}
    if broken_journal:
        assert state["link_storage_available"] is False
        status, _, _ = rig.request("POST", "/api/link-jobs",
            {"url": "https://youtu.be/abcdefghijk", "request_id": "blocked"},
            cookie=cookie, csrf=csrf, origin=origin)
        assert status == 503
    for path in ("/api/search/magnets", "/api/search/youtube"):
        status, _, _ = rig.request("POST", path, {"q": "Open film"}, cookie=cookie, origin=origin)
        assert status == 403
        status, body, _ = rig.request("POST", path, {"q": "Open film"},
                                      cookie=cookie, csrf=csrf, origin=origin)
        assert status == 200 and decode(body)["results"][0]["title"] == "Open film"


def test_early_cast_receipt_opens_owner_bound_index_source_and_completion_closes_it(tmp_path):
    # #2303: the uploading page serves far-ahead decoder reads (container index)
    # through the owner-bound browser-source rendezvous while the upload runs.
    import portal_uploads

    uploads = portal_uploads.UploadManager(tmp_path / "uploads", early_cast_min_bytes=1)
    rig = PortalRig(uploads)
    try:
        _, guest, cookie = login(rig)
        auth = {"cookie": cookie, "csrf": guest["csrf"], "origin": f"http://{rig.host}"}
        status, raw, _ = rig.request("POST", "/api/uploads",
                                     {"name": "film.mkv", "size": 9, "queue": False}, **auth)
        upload_id = decode(raw)["id"]
        path = "/api/uploads/" + upload_id

        def put(body, rng):
            return decode(rig.request(
                "PUT", path, body, **auth, extra_headers={"Content-Range": rng},
                content_type="application/octet-stream")[1])

        first = put(b"abc", "bytes 0-2/9")
        assert first["ready_to_cast"] is True
        source_id = first["index_source"]
        owner = rig.server._session_key(cookie.split("=", 1)[1].split(";", 1)[0])
        session = rig.server.browser_ranges.get(owner, source_id)
        assert session is not None
        assert uploads._uploads[upload_id].early_source.index is session
        # The first PUT receipt may be lost. A GET must recover the same
        # owner-bound source, not create another decoder or cast command.
        status, raw, _ = rig.request("GET", path, **auth)
        assert status == 200 and decode(raw)["index_source"] == source_id
        _, other, other_cookie = login(rig, name="Other")
        assert rig.request("GET", path, cookie=other_cookie, csrf=other["csrf"],
                           origin=auth["origin"])[0] == 404
        status, raw, _ = rig.request("GET", f"/api/browser-source/{source_id}/poll", **auth)
        assert status == 200 and decode(raw)["request"] is None and session.serving()
        middle = put(b"def", "bytes 3-5/9")
        assert middle["ready_to_cast"] is False and middle["index_source"] == source_id
        last = put(b"ghi", "bytes 6-8/9")
        assert last["complete"] is True and "index_source" not in last
        assert rig.server.browser_ranges.get(owner, source_id) is None
        status, raw, _ = rig.request("GET", path, **auth)
        assert status == 200 and "index_source" not in decode(raw)
    finally:
        rig.close()


def test_export_is_host_only_and_plain_files(rig, monkeypatch):
    monkeypatch.setattr(portal.exporters, "local_bundle", lambda: {"queue.m3u8": "#EXTM3U\n"})
    host_token, _csrf, _ = rig.server.login("127.0.0.1", PIN, "Host")
    guest_token, _csrf2, _ = rig.server.login("127.0.0.2", PIN, "Guest")
    status, body, _ = rig.request("GET", "/api/export", cookie=f"sc_portal_session={guest_token}")
    assert status == 403 and "files" not in decode(body)
    status, body, _ = rig.request("GET", "/api/export", cookie=f"sc_portal_session={host_token}")
    assert status == 200 and decode(body)["files"] == {"queue.m3u8": "#EXTM3U\n"}


def test_state_import_is_host_only_dry_run_by_default(rig, monkeypatch):
    import base64
    calls = []

    def fake(source, payload, *, apply_changes=False, **_kw):
        calls.append((source, payload, apply_changes))
        return {"matched": 1, "ambiguous": 0, "unmatched": 0, "exported": 1,
                "applied": apply_changes, "changed": int(apply_changes)}
    monkeypatch.setattr("importers.run_upload", fake)
    host_token, host_csrf, _ = rig.server.login("127.0.0.1", PIN, "Host")
    guest_token, guest_csrf, _ = rig.server.login("127.0.0.2", PIN, "Guest")
    body = {"source": "jellyfin", "data": base64.b64encode(b'{"Items": []}').decode()}
    origin = f"http://{rig.host}"
    status, _, _ = rig.request("POST", "/api/import", body, cookie=f"sc_portal_session={guest_token}",
                               csrf=guest_csrf, origin=origin)
    assert status == 403 and not calls
    status, raw, _ = rig.request("POST", "/api/import", body, cookie=f"sc_portal_session={host_token}",
                                 csrf=host_csrf, origin=origin)
    assert status == 200 and decode(raw)["applied"] is False and calls == [("jellyfin", b'{"Items": []}', False)]
    bad = {"source": "nope", "data": "AAAA"}
    status, _, _ = rig.request("POST", "/api/import", bad, cookie=f"sc_portal_session={host_token}",
                               csrf=host_csrf, origin=origin)
    assert status == 400
    bad = {"source": "plex", "data": "!!not base64!!"}
    status, _, _ = rig.request("POST", "/api/import", bad, cookie=f"sc_portal_session={host_token}",
                               csrf=host_csrf, origin=origin)
    assert status == 400


def test_run_upload_matches_without_writing_unless_applied(tmp_path):
    import importers
    media = tmp_path / "Film (2001).mkv"
    media.write_bytes(b"x")
    cfg = tmp_path / "config.json"
    cfg.write_text("{}", encoding="utf-8")
    payload = ('{"Items": [{"Type": "Movie", "Name": "Film", "ProductionYear": 2001, '
               '"Path": "/elsewhere/Film (2001).mkv", "UserData": {"Played": true}}]}').encode()
    result = importers.run_upload("jellyfin", payload, config_file=cfg, folders=[tmp_path])
    assert result["matched"] == 1 and result["applied"] is False
    assert cfg.read_text(encoding="utf-8") == "{}"
    with pytest.raises(importers.ImportError_):
        importers.run_upload("jellyfin", payload, config_file=cfg, folders=[])


def test_explicit_local_login_reauthenticates_guest_without_promoting_old_cookie(rig):
    guest, _, _ = rig.server.login("127.0.0.2", PIN, "Visitor")
    cookie = "sc_portal_session=" + guest
    origin = f"http://{rig.host}"
    assert decode(rig.request("GET", "/api/session", cookie=cookie)[1])["room"]["can_rename"] is False
    status, _, _ = rig.request("POST", "/api/login", {"pin": "wrong", "name": "Owner"},
                               cookie=cookie, origin=origin)
    assert status == 401
    status, body, headers = rig.request("POST", "/api/login", {"pin": PIN, "name": "Owner"},
                                       cookie=cookie, origin=origin)
    assert status == 200 and decode(body)["room"]["can_rename"] is True
    replacement = headers["Set-Cookie"].split(";", 1)[0]
    assert replacement != cookie
    assert not rig.server.session_is_host(guest)
    assert rig.server.session_is_host(replacement.partition("=")[2])


def test_remote_login_never_upgrades_existing_guest(rig, monkeypatch):
    guest, _, _ = rig.server.login("127.0.0.2", PIN, "Visitor")
    cookie = "sc_portal_session=" + guest
    monkeypatch.setattr(rig.server, "is_host_client", lambda _client: False)
    status, body, headers = rig.request("POST", "/api/login", {"pin": PIN, "name": "Owner"},
                                       cookie=cookie, origin=f"http://{rig.host}")
    assert status == 200 and decode(body)["room"]["can_rename"] is False
    assert headers["Set-Cookie"].split(";", 1)[0] == cookie


def test_room_rename_requires_persistence_confirmation(rig, monkeypatch):
    status, data, cookie = login(rig, name="Owner")
    assert status == 200
    seen = []
    monkeypatch.setattr(rig.server, "confirm_room_name", lambda name: seen.append(name) or False)
    status, body, _ = rig.request("POST", "/api/room/rename", {"name": "Widget"},
                                 cookie=cookie, csrf=data["csrf"], origin=f"http://{rig.host}")
    assert status == 503 and seen == ["Widget"]
    assert decode(body).get("ok") is not True
    monkeypatch.setattr(rig.server, "confirm_room_name", lambda name: name == "Widget")
    status, body, _ = rig.request("POST", "/api/room/rename", {"name": "Widget"},
                                 cookie=cookie, csrf=data["csrf"], origin=f"http://{rig.host}")
    assert status == 200 and decode(body)["room"]["name"] == "Widget"


def test_room_rename_releases_its_save_lock_before_replying(rig, monkeypatch):
    """The client sees a reply the instant it is sent: an immediate retry must not meet a held lock."""
    status, data, cookie = login(rig, name="Owner")
    assert status == 200
    held_at_reply = []
    real_error, real_send = portal._Handler._error, portal._Handler._send

    def error(self, *args, **kwargs):
        held_at_reply.append(rig.server._room_rename_lock.locked())
        return real_error(self, *args, **kwargs)

    def send(self, *args, **kwargs):
        held_at_reply.append(rig.server._room_rename_lock.locked())
        return real_send(self, *args, **kwargs)

    monkeypatch.setattr(portal._Handler, "_error", error)
    monkeypatch.setattr(portal._Handler, "_send", send)
    for confirms, expected in ((False, 503), (True, 200)):
        held_at_reply.clear()
        monkeypatch.setattr(rig.server, "confirm_room_name", lambda name, ok=confirms: ok)
        status, _, _ = rig.request("POST", "/api/room/rename", {"name": "Widget"},
                                   cookie=cookie, csrf=data["csrf"], origin=f"http://{rig.host}")
        assert status == expected
        assert held_at_reply and not any(held_at_reply), (expected, held_at_reply)


def test_room_rename_refuses_concurrent_save_without_dispatch(rig):
    status, data, cookie = login(rig, name="Owner")
    assert status == 200
    rig.server._room_rename_lock.acquire()
    try:
        before = list(rig.calls)
        status, _, _ = rig.request("POST", "/api/room/rename", {"name": "Widget"},
                                   cookie=cookie, csrf=data["csrf"], origin=f"http://{rig.host}")
        assert status == 409 and rig.calls == before
    finally:
        rig.server._room_rename_lock.release()


def test_session_401_says_revoked_only_for_cookies_the_host_ended(tmp_path):
    rig = PortalRig()
    try:
        _, guest, cookie = login(rig, PIN, "Guest")
        assert rig.server.revoke_participant(guest["participant"]["id"]) == 1
        status, body, _ = rig.request("GET", "/api/session", cookie=cookie)
        assert status == 401 and json.loads(body)["revoked"] is True
        status, body, _ = rig.request("GET", "/api/session", cookie="sc_session=" + "0" * 32)
        assert status == 401 and json.loads(body)["revoked"] is False
    finally:
        rig.close()

def test_release_only_client_build_keeps_authenticated_mutations_live(rig):
    origin = f"http://{rig.host}"
    status, data, cookie = login(rig)
    assert status == 200
    suffix = portal.page_build().rsplit("-", 1)[1]
    different = ("0" if suffix[0] != "0" else "1") + suffix[1:]
    for build, schema, expected in [
        ("0.0.1-" + suffix, str(portal.CLIENT_SCHEMA), 202),
        ("0.0.1-" + different, str(portal.CLIENT_SCHEMA), 409),
        ("0.0.1-" + suffix, "0", 409),
        ("invalid-" + suffix, str(portal.CLIENT_SCHEMA), 409),
    ]:
        status, body, _ = rig.request(
            "POST", "/api/action", {"action": "play_pause"},
            cookie=cookie, csrf=data["csrf"], origin=origin,
            extra_headers={"X-SmoothCast-Client-Schema": schema,
                           "X-SmoothCast-Client-Build": build})
        assert status == expected
        if expected == 409:
            assert decode(body)["code"] == "client_reload_required"
    assert len(rig.calls) == 1


def test_page_fingerprint_covers_static_injected_client_assets(monkeypatch):
    before = portal.page_build.__wrapped__()
    monkeypatch.setattr(portal.portal_pwa, "REGISTER_HEAD", portal.portal_pwa.REGISTER_HEAD + "<!--changed-->")
    assert portal.page_build.__wrapped__() != before



@pytest.mark.parametrize("stream", [False, True])
def test_find_metadata_survives_missing_magnet_adapter(rig, monkeypatch, stream):
    rig.server.link_jobs = None
    rig.server.link_readiness_provider = None
    rig.server.find_lookup = lambda name: [{"kind": "film", "title": name, "year": 1996}]
    token, csrf, _ = rig.server.login("127.0.0.2", PIN, "Guest")
    cookie, origin = f"sc_portal_session={token}", f"http://{rig.host}"
    path = "/api/search/magnets" + ("/stream" if stream else "")
    denied, _, _ = rig.request("POST", path, {"q": "Open film"}, cookie=cookie, origin=origin)
    assert denied == 403
    status, body, _ = rig.request("POST", path, {"q": "Open film"},
                                  cookie=cookie, csrf=csrf, origin=origin)
    assert status == 200
    if stream:
        events = body.decode("utf-8").split("\n\n")
        final = next(event for event in events if event.startswith("event: final\n"))
        payload = json.loads(final.split("\ndata: ", 1)[1])
        assert any(event.startswith("event: done") for event in events)
    else:
        payload = decode(body)
    assert payload["results"] == [] and payload["discovery_error"]
    assert payload["works"][0]["title"] == "Open film"
    assert payload["works"][0]["kind"] == "film"
    assert payload["metadata_coverage"]["film"] == "not_searched"


def test_progressive_magnet_search_streams_sources_and_final_metadata(rig):
    class Discovery:
        def magnet_search_available(self):
            return True

        def search_magnets(self, query, cancelled, on_source=None):
            row = {"id": "a" * 40, "title": query}
            on_source("retained", [row])
            return [row]

    rig.server.link_readiness_provider = Discovery()
    token, csrf, _ = rig.server.login("127.0.0.2", PIN, "Guest")
    cookie = f"sc_portal_session={token}"
    origin = f"http://{rig.host}"
    status, body, headers = rig.request(
        "POST", "/api/search/magnets/stream", {"q": "Open film"},
        cookie=cookie, csrf=csrf, origin=origin,
    )

    assert status == 200, body
    assert headers.get("Content-Type", "").startswith("text/event-stream")
    text = body.decode("utf-8")
    assert "event: source\n" in text and '"source":"retained"' in text
    assert "event: final\n" in text and "Open film" in text
    assert "event: done\n" in text


def test_progressive_magnet_stream_reports_failure_after_successful_source(rig):
    class Discovery:
        def magnet_search_available(self):
            return True

        def search_magnets(self, query, cancelled, on_source=None):
            on_source("addons", [{"id": "a" * 40, "title": query}])
            raise portal.link_acquisition.LinkError(502, "Your addons did not answer. Try again shortly.")

    rig.server.link_readiness_provider = Discovery()
    token, csrf, _ = rig.server.login("127.0.0.2", PIN, "Guest")
    status, body, headers = rig.request(
        "POST", "/api/search/magnets/stream", {"q": "Open film"},
        cookie=f"sc_portal_session={token}", csrf=csrf,
        origin=f"http://{rig.host}",
    )

    text = body.decode("utf-8")
    assert status == 200
    assert headers.get("Content-Type", "").startswith("text/event-stream")
    assert "event: source\n" in text and '"source":"addons"' in text
    assert "event: final\n" in text and '"discovery_error":"Your addons did not answer. Try again shortly."' in text
    assert "event: done\n" in text


def test_guest_may_write_audio_controls_over_http_and_nothing_else(rig, monkeypatch):
    """#9361: the route's room:host capability must not refuse a guest's audio edit."""
    status, data, cookie = login(rig)
    assert status == 200
    monkeypatch.setattr(rig.server, "session_is_host", lambda _token: False)
    seen = []
    monkeypatch.setattr(rig.server, "dispatch",
                        lambda action, payload: seen.append((action, payload.get("key"))) or {})
    for key, value, expected in (("eq_bypass", True, 200), ("autonext", True, 403)):
        status, _body, _ = rig.request("POST", "/api/settings", {"key": key, "value": value},
                                       cookie=cookie, csrf=data["csrf"], origin=f"http://{rig.host}")
        assert status == expected, key
    assert seen == [("settings_update", "eq_bypass")]


def test_a_saved_sound_setting_names_its_author_in_the_activity_list(rig):
    """#10302: sound only, and only once it was saved."""
    status, data, cookie = login(rig)
    assert status == 200
    before = len(rig.server.room.events)
    for key, value, expected in (("strip_bass", 2, 200), ("strip_bass", 99, 400), ("accent", "default", 200)):
        status, _body, _ = rig.request("POST", "/api/settings", {"key": key, "value": value},
                                       cookie=cookie, csrf=data["csrf"], origin=f"http://{rig.host}")
        assert status == expected, key
    events = list(rig.server.room.events)[before:]
    assert [(e["type"], e["data"]["setting"], e["data"]["value"]) for e in events] == [("sound", "Bass", "+2 dB")]
    assert events[0]["data"]["name"] == rig.server.room.participants[events[0]["actor"]].name


def test_language_overrides_dict_is_refused_over_http_and_text_still_reaches_the_owner(rig, monkeypatch):
    """#9361: a dict can name a series the text form cannot round-trip, so only text is taken."""
    import portal_host_ops

    status, data, cookie = login(rig)
    assert status == 200
    seen = []
    monkeypatch.setattr(rig.server, "dispatch",
                        lambda action, payload: seen.append(payload["value"]) or {})
    for value, expected in (({"a|b": {"audio": ["fr"]}}, 400), ("show: audio=fr", 200)):
        status, _body, _ = rig.request("POST", "/api/settings", {"key": "language_overrides", "value": value},
                                       cookie=cookie, csrf=data["csrf"], origin=f"http://{rig.host}")
        assert status == expected, str(value)[:40]
    assert seen == [{"show": {"audio": ["fra"]}}]
    cfg = {}
    portal_host_ops.settings_update(cfg, {"key": "language_overrides", "value": seen[0]}, save=lambda _c: None)
    assert cfg["language_overrides"] == seen[0]  # the owner accepts the normalised form


def test_guest_audio_write_needs_a_live_session(rig):
    """#9361: a key that is merely not the host's (expired, revoked, unknown) writes nothing."""
    import portal_host_ops

    token, _csrf, _ = rig.server.create_session("Guest", is_host=False)
    payload = {"key": "eq_bypass", "value": True}
    live = rig.server._session_key(token)
    assert portal_host_ops.authorise_settings(rig.server, live, "settings_update", payload)
    with pytest.raises(portal_host_ops.PortalRequestError) as refused:
        portal_host_ops.authorise_settings(rig.server, "a" * 64, "settings_update", payload)
    assert refused.value.status == 403


@pytest.mark.parametrize("requested", [100, 0])
def test_guest_volume_reaches_the_owner_exactly_as_requested(rig, monkeypatch, requested):
    """Owner 2026-12-25 (#9668, replacing #9361): guests are capped at 60%, decided by the owner side."""
    monkeypatch.setattr(rig.server, "is_host_client", lambda _client: False)  # before joining
    status, data, cookie = login(rig)
    assert status == 200
    monkeypatch.setattr(rig.server, "status_peek", lambda: (1, {"volume": 20}))
    seen = []
    execute = rig.server.commands.execute
    monkeypatch.setattr(rig.server.commands, "execute",
                        lambda envelope, **kw: seen.append(envelope.payload) or execute(envelope, **kw))
    rig.request("POST", "/api/action", {"action": "volume", "value": requested},
                cookie=cookie, csrf=data["csrf"], origin=f"http://{rig.host}")
    assert seen == [{"value": requested, "guest": True}]
