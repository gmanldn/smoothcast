"""#317: a phone remote that slept or lost Wi-Fi never acts on what it showed before.

The served page's own status, event-stream and control functions run in Node against a fake
clock and a scripted room. No browser, receiver or network.
"""
from __future__ import annotations

import js_slice
from test_portal_restart_recovery_8948 import CLOCK, PAGE, ROOM, _between, _check_node, _fn, _line

REMOTE = r"""
const actions=[],said=[];let hang=null,statusReads=0,tried=0,streamsOpened=0;
const Stream=global.EventSource;global.EventSource=class extends Stream{constructor(){super();streamsOpened++}};
const pendingControls=new Map(),listeners={};let transportRollback=null,queueRevision=1,queueCommandSeq=0;
const roomFetch=global.fetch;global.fetch=(...call)=>{statusReads++;return hang||roomFetch(...call)};
const listen=target=>{target.addEventListener=(name,fn)=>{(listeners[name]??=[]).push(fn)}};listen(document);
window.addEventListener=(name,fn)=>{(listeners[name]??=[]).push(fn)};
const fire=name=>{for(const fn of listeners[name]||[])fn()};
const showError=(id,text)=>said.push(text),waitCopy=n=>n+" s";
function optimisticTransport(){}function rollbackTransport(){}function paintParkedSeek(){}
function syncRemoteWakeLock(){}function stopPlayhead(){}function paintPlayhead(){}function schedulePlayhead(){}
async function checkUnjoinedBuild(){}
const login=post;let answer=null;
post=async(path,body)=>{
  if(path!=="/api/action")return login(path,body);
  tried++;
  if(answer)await answer;
  if(!server.up)throw new TypeError("Failed to fetch");
  actions.push(body.action);return {message:"ok"};
};
const sleep=async ms=>{document.hidden=true;fire("visibilitychange");await advance(ms);document.hidden=false;fire("visibilitychange")};
"""


def _check_remote(scenario: str) -> None:
    page = (_line("let statusRequest=null") + _fn("scheduleRefresh") + _fn("makeRoomEvents")
            + _line("let roomUnconfirmed=") + _between("const roomEvents=makeRoomEvents(", "// Raw markup is also executed")
            + _fn("rejoinName") + _fn("rejoinAfterRestart", "async function") + _fn("refresh", "async function")
            + js_slice.functions(PAGE, ("act", "action,value,extra={}")) + "\n"
            + _between('document.addEventListener("visibilitychange",()=>{\n  void syncRemoteWakeLock();',
                       '$("scBootRetry")?.addEventListener'))
    # The one line of applyStatus that says the room's current state is on screen.
    room = ROOM.replace("function applyStatus(){statusFailures=0;return true}",
                        "function applyStatus(){" + _line("statusFailures=0;lastRoomStatusAt=Date.now();").split(
                            "noteRecovery(")[0] + "return true}")
    assert "lastRoomStatusAt" in room
    _check_node(CLOCK + room + REMOTE + page
                + "(async()=>{refresh();await advance(100);assert.equal(roomEvents.healthy(),true);\n"
                + scenario + "\n})().catch(e=>{console.error(e);process.exit(1)});")


def test_after_ten_minutes_asleep_controls_wait_for_the_rooms_current_state():
    _check_remote(r"""
let release;hang=new Promise(resolve=>{release=resolve});
await sleep(600000);
void act("play_pause");await settle();
assert.deepEqual(actions,[],"a press on the ten-minute-old screen is not sent");
assert.match(said.at(-1),/not sent/);
hang=null;release(await roomFetch());await settle();
await advance(5000);
assert.deepEqual(actions,[],"and it is not sent later either");
await act("play_pause");
assert.deepEqual(actions,["play_pause"],"once the room has answered, controls work");
""")


def test_a_glance_at_another_app_does_not_hold_the_controls():
    _check_remote(r"""
hang=new Promise(()=>{});
await sleep(3000);
await act("play_pause");
assert.deepEqual(actions,["play_pause"]);
""")


def test_nothing_pressed_while_offline_is_sent_when_wifi_returns():
    _check_remote(r"""
let lose;answer=new Promise((_,reject)=>{lose=reject});
void act("seek",40);await settle();       // in flight when the Wi-Fi drops for a moment
void act("stop");void act("next");await settle();
answer=null;lose(new TypeError("Failed to fetch"));await advance(60000);   // the link is already back
assert.equal(tried,1,"controls parked behind the lost one are dropped with it");
assert(said.some(text=>/not sent/.test(text)),said);
server.up=false;for(const es of [...streams])es.onerror?.();await advance(20000);
for(const action of ["play_pause","stop","next"])await act(action);
await act("seek",12);
assert.equal(tried,1,"nothing pressed during the outage is even attempted");
let release;hang=new Promise(resolve=>{release=resolve});await advance(30000);
server.up=true;fire("online");
await act("play_pause");
assert.equal(tried,1,"nor on the old screen in the moment before the room answers");
hang=null;release(await roomFetch());await advance(60000);
assert.deepEqual(actions,[],"and none of them is sent later");
await act("stop");
assert.deepEqual(actions,["stop"]);
""")


def test_an_expired_or_removed_guest_waking_up_must_log_in_again():
    _check_remote(r"""
server.revoked=true;server.session=null;
await sleep(600000);
void act("stop");await advance(2000);
assert.deepEqual(actions,[]);
assert.deepEqual(logins,[],"a removed guest is never let back in silently");
assert.equal(expired,1);assert.equal(csrf,"");
await act("stop");
assert.deepEqual(actions,[],"and holds no control until they log in");
""")


def test_an_outage_and_a_flapping_connection_cause_no_burst_of_requests():
    _check_remote(r"""
server.up=false;for(const es of [...streams])es.onerror?.();
statusReads=streamsOpened=0;await advance(600000);
assert(statusReads>=10&&statusReads<=60,"ten minutes offline made "+statusReads+" status requests");
assert(streamsOpened>=10&&streamsOpened<=60,"and opened "+streamsOpened+" event streams");
let release;hang=new Promise(resolve=>{release=resolve});await advance(30000);
statusReads=0;
for(let i=0;i<50;i++)fire("online");
await settle();
assert(statusReads<=1,"fifty network changes made "+statusReads+" requests at once");
hang=null;server.up=true;release(await roomFetch());await advance(1000);
statusReads=0;await advance(60000);
assert(statusReads<=2,"a recovered room is not polled as well as streamed: "+statusReads);
assert(streams.size===1);
""")
