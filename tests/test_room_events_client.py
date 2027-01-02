"""Web remote SSE client (#526): stream first, polling fallback, bounded reconnects."""
from __future__ import annotations

from pathlib import Path
import shutil
import subprocess
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import portal


def _factory() -> str:
    start = portal._HTML.index("function makeRoomEvents(env){")
    end = portal._HTML.index("const roomEvents=makeRoomEvents({", start)
    return portal._HTML[start:end]


HARNESS = """
const assert = require("node:assert/strict");
let clock = 0, timerId = 0, fallbacks = 0, applied = [], canRun = true, sources = [];
const timers = new Map(), intervals = new Map();
class FakeSource {
  constructor(url){this.url=url;this.closed=false;this.listeners={};sources.push(this)}
  addEventListener(name, fn){this.listeners[name]=fn}
  close(){this.closed=true}
  emit(data){this.listeners.state({data:typeof data==="string"?data:JSON.stringify(data)})}
}
const env = {
  EventSource: FakeSource, now: () => clock, canRun: () => canRun,
  apply: d => applied.push(d), fallback: () => { fallbacks++; },
  setTimeout: (f, ms) => { timers.set(++timerId, {f, ms}); return timerId; },
  clearTimeout: id => timers.delete(id),
  setInterval: (f, ms) => { intervals.set(++timerId, {f, ms}); return timerId; },
  clearInterval: id => intervals.delete(id),
};
"""


def run(scenario: str) -> None:
    subprocess.run(["node", "-"], input=HARNESS + _factory() + scenario, text=True, check=True, timeout=30)


@pytest.mark.skipif(not shutil.which("node"), reason="requires Node.js")
def test_the_hosts_last_word_before_an_update_is_passed_on_once_and_never_from_a_closed_stream():
    run("""
let told = 0;
const ev = makeRoomEvents({...env, restarting: () => { told++; }});
ev.start();
const first = sources[0];
first.listeners.restarting({data:'{"state":"restarting"}'});
assert.equal(told, 1);
first.onerror();
first.listeners.restarting({data:'{"state":"restarting"}'});
assert.equal(told, 1, "a closed stream says nothing");
""")


@pytest.mark.skipif(not shutil.which("node"), reason="requires Node.js")
def test_stream_renders_events_and_stops_polling():
    run("""
const ev = makeRoomEvents(env);
assert.equal(ev.healthy(), false);
ev.start(); ev.start();
assert.equal(sources.length, 1, "start is idempotent");
assert.equal(sources[0].url, "/api/events");
assert.equal(ev.healthy(), false, "healthy only after the first event");
sources[0].emit({ok:true,state:{title:"A"}});
assert.equal(ev.healthy(), true);
assert.deepEqual(applied, [{ok:true,state:{title:"A"}}]);
sources[0].emit("not json");
assert.equal(applied.length, 1, "malformed events are ignored");
assert.equal(fallbacks, 0);
""")


@pytest.mark.skipif(not shutil.which("node"), reason="requires Node.js")
def test_error_falls_back_to_polling_and_retries_with_capped_backoff():
    run("""
const ev = makeRoomEvents(env);
ev.start(); sources[0].emit({state:{n:1}});
sources[0].onerror();
assert.equal(sources[0].closed, true); assert.equal(ev.healthy(), false);
assert.equal(fallbacks, 1);
const delays = [];
for (let i = 0; i < 7; i++) {
  const [[id, t]] = [...timers.entries()];
  delays.push(t.ms); timers.delete(id); t.f();
  sources[sources.length - 1].onerror();
}
assert.deepEqual(delays, [1000, 2000, 4000, 8000, 15000, 15000, 15000]);
const [[retryId, retryTimer]] = [...timers.entries()];
timers.delete(retryId); retryTimer.f();
sources[sources.length - 1].emit({state:{n:2}});
sources[sources.length - 1].onerror();
assert.equal([...timers.values()][0].ms, 1000, "a healthy event resets the backoff");
""")


@pytest.mark.skipif(not shutil.which("node"), reason="requires Node.js")
def test_silent_stream_is_replaced_by_polling_after_30_seconds():
    run("""
const ev = makeRoomEvents(env);
ev.start(); sources[0].emit({state:{n:1}});
const [watch] = [...intervals.values()];
clock = 29000; watch.f(); assert.equal(ev.healthy(), true);
clock = 31001; watch.f(); assert.equal(ev.healthy(), false);
assert.equal(fallbacks, 1); assert.equal(sources[0].closed, true);
assert.equal(intervals.size, 0, "watchdog is cleared");
""")


@pytest.mark.skipif(not shutil.which("node"), reason="requires Node.js")
def test_hidden_tab_or_expired_session_closes_the_stream_and_blocks_restart():
    run("""
const ev = makeRoomEvents(env);
ev.start(); sources[0].emit({state:{n:1}});
ev.stop();
assert.equal(sources[0].closed, true); assert.equal(ev.healthy(), false);
assert.equal(timers.size, 0); assert.equal(intervals.size, 0);
canRun = false; ev.start();
assert.equal(sources.length, 1, "no stream while hidden or signed out");
ev.start && (canRun = true, ev.start());
assert.equal(sources.length, 2);
sources[1].emit({state:{n:3}}); canRun = false; sources[1].onerror();
assert.equal(fallbacks, 0, "no polling fallback when the page may not run");
assert.equal(timers.size, 0);
""")


@pytest.mark.skipif(not shutil.which("node"), reason="requires Node.js")
def test_without_event_source_support_nothing_starts():
    run("""
const ev = makeRoomEvents({...env, EventSource: null});
ev.start();
assert.equal(sources.length, 0); assert.equal(ev.healthy(), false);
""")


def test_page_wires_the_stream_into_the_existing_poll_and_lifecycle():
    html = portal._HTML
    assert "function applyStatus(d){" in html and "if(applyStatus(d)===false)return;" in html
    assert "roomEvents.healthy())return;" in html  # polling pauses while the stream is healthy
    assert 'statusRequest?.abort("superseded");roomEvents.stop();return}' in html
    assert "function expireSession(){" in html
    expired = html.split("function expireSession(){", 1)[1].split("function clock(s){", 1)[0]
    assert 'csrf="";' in expired and "roomEvents.stop();" in expired
    assert "apply:d=>applyStatus(d)" in html


@pytest.mark.skipif(not shutil.which("node"), reason="requires Node.js")
def test_pending_transport_does_not_hide_committed_queue_or_transfer_updates():
    html = portal._HTML
    start = html.index("function renderSharedQueue(s){")
    end = html.index("    applyAccentPreset(s.accent);shortcutState=s;", start)
    functions = html[start:end] + "throw Error(\"transport rendering must remain deferred\"); }"
    harness = r"""
const assert = require("node:assert/strict");
let busy=true, last=-1, queues=[], progress=[], observed=[], acquisitions=[], fields={queueCount:{},clearQueue:{}};
let queuePlayingId=null,queueTotal=0,queueLimit=100;
const queueElement={dataset:{}};
const $=id=>fields[id], matchingBuild=()=>true;
function acceptRoomSnapshot(d){if(d.state.snapshot_version<last)return false;last=d.state.snapshot_version;return true}
function renderQueue(q,r){queues.push([q,r])}
function renderHomeQueue(q){assert.equal(q.length,1)}
function renderGlanceQueue(q){}
function renderRoomTransfers(s){progress.push(s.snapshot_version)}
function renderLibraryCopies(s){}
function renderLinkJobs(s){observed.push(["links",s.link_jobs])}
function renderRoom(r){observed.push(["room",r])}
function renderPeers(p,a){observed.push(["peers",p,a])}
const window={scRenderMeshRoom:s=>observed.push(["mesh",s.mesh_link_activity])};
function renderNetworkActivity(n){observed.push(["streams",n])}
function syncScrubPreview(s){}
function renderStreamHealth(s){}
function renderExternalCast(s){}
function syncExternalAcquire(raw){acquisitions.push(raw.snapshot_version)}
function monitorText(){}
function liveView(s){return s}
"""
    scenario = r"""
assert.equal(applyStatus({state:{snapshot_version:4,queue_revision:8,queue_playing_id:"new",state:"PLAYING",queue:[{id:"new"}],link_jobs:[{kind:"youtube"},{kind:"magnet"}],room:{participants:[]},peers:[],peer_discovery_available:true,mesh_link_activity:{nodes:[{name:"pnode"}]},network_activity:[{title:"Local video"}]}}),true);
assert.deepEqual(queues,[[[{id:"new"}],8]]);
assert.deepEqual(progress,[4]);
assert.deepEqual(acquisitions,[4],"accepted raw acquisition state remains live during transport");
assert.deepEqual(observed,[["links",[{kind:"youtube"},{kind:"magnet"}]],["room",{participants:[]}],["peers",[],true],["mesh",{nodes:[{name:"pnode"}]}],["streams",[{title:"Local video"}]]]);
assert.equal(fields.queueCount.textContent,"Nothing waiting");
assert.equal(fields.clearQueue.disabled,false);
assert.equal(queuePlayingId,"new");
assert.equal(queueElement.dataset.playbackState,"PLAYING");
assert.equal(queueTotal,1);
applyStatus({state:{snapshot_version:3,queue_revision:7,queue:[]}});
assert.equal(queues.length,1,"stale snapshots cannot roll back the queue");
assert.equal(queuePlayingId,"new");
assert.equal(queueElement.dataset.playbackState,"PLAYING");
assert.equal(observed.length,5,"stale snapshots cannot roll back live mesh activity");
assert.deepEqual(acquisitions,[4],"stale snapshots cannot roll back acquisition identity");
"""
    subprocess.run(["node", "-"], input=harness + functions + scenario, text=True, check=True, timeout=30)


@pytest.mark.skipif(not shutil.which("node"), reason="requires Node.js")
def test_fallback_polls_do_not_cancel_or_accelerate_the_sse_retry():
    run(r"""
const ev=makeRoomEvents(env);
ev.start();sources[0].emit({state:{n:1}});sources[0].onerror();
for(let attempt=0;attempt<4;attempt++){
  const [[id,timer]]=[...timers.entries()];
  const count=sources.length;
  // Both successful and failed HTTP fallback polls request start, not stop.
  for(let poll=0;poll<20;poll++)ev.start();
  assert.equal(sources.length,count);
  assert.equal(timers.size,1);
  assert.equal(timers.get(id),timer);
  assert.equal(timer.ms,[1000,2000,4000,8000][attempt]);
  timers.delete(id);timer.f();
  assert.equal(sources.length,count+1);
  sources.at(-1).onerror();
}
const [[id,timer]]=[...timers.entries()];
timers.delete(id);timer.f();
sources.at(-1).emit({state:{n:2}});
assert.equal(ev.healthy(),true);
const count=sources.length;
for(let poll=0;poll<20;poll++)ev.start();
assert.equal(sources.length,count);
assert.equal(timers.size,0);
""")


@pytest.mark.skipif(not shutil.which("node"), reason="requires Node.js")
def test_cancelled_sse_retry_cannot_reopen_after_session_or_tab_transition():
    run(r"""
const ev=makeRoomEvents(env);
ev.start();sources[0].onerror();
const old=[...timers.values()][0].f;
ev.stop();assert.equal(timers.size,0);
ev.start();sources.at(-1).onerror();
const [[id,current]]=[...timers.entries()];
old();
assert.equal(sources.length,2);
assert.equal(timers.size,1);
assert.equal(timers.get(id),current);
timers.delete(id);current.f();
assert.equal(sources.length,3);
sources.at(-1).emit({state:{n:3}});
assert.equal(ev.healthy(),true);
""")


def test_failed_status_poll_preserves_sse_but_auth_failure_still_stops_it():
    js=portal._HTML.split("async function refresh(){",1)[1].split("function initials",1)[0]
    failure=js.split("}catch(err){",1)[1].split("}finally{",1)[0]
    assert "roomEvents.start()" in failure
    assert "roomEvents.stop()" not in failure
    assert "roomEvents.stop();" in js.split("if(r.status===401){",1)[1].split("if(r.status===429)",1)[0]


@pytest.mark.skipif(not shutil.which("node"), reason="requires Node.js")
def test_late_callbacks_from_a_replaced_connection_cannot_touch_its_replacement():
    run(r"""
const ev=makeRoomEvents(env);
ev.start();sources[0].emit({state:{n:1}});
const old=sources[0];
old.onerror();
const [[id,timer]]=[...timers.entries()];
timers.delete(id);timer.f();
const live=sources.at(-1);
live.emit({state:{n:2}});
assert.equal(ev.healthy(),true);
const seen=applied.length,falls=fallbacks;
// The closed connection reports an error and delivers a stale frame after replacement.
old.onerror();
old.emit({state:{n:99}});
assert.equal(live.closed,false);
assert.equal(ev.healthy(),true);
assert.equal(timers.size,0);
assert.equal(fallbacks,falls);
assert.equal(applied.length,seen);
assert.equal(sources.length,2);
""")
