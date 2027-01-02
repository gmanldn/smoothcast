"""A tab left open across an update restart must recover by itself (#8948).

Runs the served page's own functions in Node against a fake clock and a scripted host.
"""

import json
import shutil
import subprocess

import pytest

import guest_messages
import portal
import portal_pool_panel
import portal_survey_panel

PAGE = portal._HTML.split("<script>", 1)[1].split("</script>", 1)[0]


def _fn(name, prefix="function"):
    start = PAGE.index(f"{prefix} {name}(")
    depth, i = 0, PAGE.index("{", start)
    while True:
        depth += PAGE[i] == "{"
        depth -= PAGE[i] == "}"
        i += 1
        if depth == 0:
            return PAGE[start:i] + "\n"


def _line(start):
    at = PAGE.index(start)
    return PAGE[at:PAGE.index("\n", at) + 1]


def _between(start, end):
    at = PAGE.index(start)
    return PAGE[at:PAGE.index(end, at)]


def _check_node(source):
    if not shutil.which("node"):
        pytest.skip("Node.js required to run the page script")
    subprocess.run(["node", "-"], input=source, check=True, text=True, timeout=30)


CLOCK = r"""
const assert=require("node:assert/strict");
let now=0,timerId=0;const timers=new Map();Date.now=()=>now;
global.setTimeout=(fn,ms=0)=>{timers.set(++timerId,{fn,at:now+ms});return timerId};
global.setInterval=(fn,ms)=>{timers.set(++timerId,{fn,at:now+ms,every:ms});return timerId};
global.clearTimeout=global.clearInterval=id=>{timers.delete(id)};
const settle=async()=>{for(let i=0;i<20;i++)await new Promise(r=>setImmediate(r))};
async function advance(ms){
  const end=now+ms;await settle();
  for(;;){
    let next=null;for(const entry of timers)if(entry[1].at<=end&&(!next||entry[1].at<next[1].at))next=entry;
    if(!next)break;
    const [id,t]=next;now=t.at;if(t.every)t.at+=t.every;else timers.delete(id);
    t.fn();await settle();
  }
  now=end;
}
"""

ROOM = r"""
const window=new EventTarget();window.scProjectSessionEnded=()=>{};
const document={hidden:false};
let csrf="old",rejoining=false,stalePage=false,busy=false,roomSnapshotEpoch="aaaa",PIN_REQUIRED=false,rateDelayUntil=0;
const OFFLINE_COPY="offline",localStorage={getItem:()=>"Gill"};
const elements={};const $=id=>elements[id]||(elements[id]={hidden:false});
const server={up:true,epoch:"aaaa",session:"old",revoked:false};
const logins=[];let expired=0,rejoined=0;
window.addEventListener("sc-rejoined",()=>rejoined++);
function restart(){server.up=false;server.epoch="bbbb";server.session=null;for(const es of [...streams])es.onerror?.()}
const reply=(status,data)=>({ok:status<300,status,json:async()=>data});
global.fetch=async()=>{
  if(!server.up)throw new TypeError("offline");
  return csrf===server.session?reply(200,{state:{},stream_epoch:server.epoch}):reply(401,{stream_epoch:server.epoch});
};
async function fetchSession(){
  if(!server.up)throw new TypeError("offline");
  return {response:{ok:false,status:401},data:{stream_epoch:server.epoch,revoked:server.revoked}};
}
async function post(path,body){logins.push(path);server.session="new";return {csrf:"new",participant:{name:body.name}}}
const streams=new Set();
global.EventSource=class{
  constructor(){
    streams.add(this);this.listeners={};
    setTimeout(()=>{
      if(!streams.has(this))return;
      if(!server.up||csrf!==server.session)this.onerror?.();
      else this.listeners.state?.({data:'{"state":{}}'});
    },10);
  }
  addEventListener(name,fn){this.listeners[name]=fn}
  close(){streams.delete(this)}
};
function enterRoom(d){csrf=d.csrf;refresh()}
function matchingBuild(){return true}
function reloadForChangedBuild(){return false}
function retryAfterSeconds(){return 1}
function applyStatus(){statusFailures=0;return true}
function setRoomLive(){}
function reportRoomInterruption(){}
function expireSession(){expired++;csrf="";roomEvents.stop()}
"""


def _check_room(scenario, page=""):
    _check_node(CLOCK + ROOM + page
          + _line("let statusRequest=null") + _fn("scheduleRefresh") + _fn("makeRoomEvents")
          + _between("const roomEvents=makeRoomEvents(", "// Raw markup is also executed")
          + _fn("rejoinName") + _fn("rejoinAfterRestart", "async function") + _fn("refresh", "async function")
          + "(async()=>{roomEvents.start();await advance(100);assert.equal(roomEvents.healthy(),true);\n"
          + scenario + "\n})().catch(e=>{console.error(e);process.exit(1)});")


def test_long_restart_outage_still_rejoins_instead_of_starving_the_status_poll():
    # Event-stream retries (every 15 s at most) kept re-arming the backed-off (30 s) status
    # poll, so it never fired again and the tab stayed on 401 for good.
    _check_room("""
restart();await advance(180000);server.up=true;await advance(35000);
assert.equal(csrf,"new","the tab rejoined by itself, within one backoff");
assert.equal(statusFailures,0,"no leftover backoff after the rejoin");
assert.deepEqual(logins,["/api/login"],"rejoined exactly once");
assert.equal(rejoined,1,"panes are told to reload once");
assert.equal(expired,0,"no join panel");
""")


def test_poll_dropped_while_another_request_is_probing_is_re_armed():
    # Find rejoins outside the status poll. While its probe holds a blank token, the poll and the
    # event retry both bail out; if the probe then fails, something still has to poll again.
    _check_room("""
const probe=fetchSession;
fetchSession=async()=>{await new Promise(r=>setTimeout(r,40000));throw new TypeError("slow host")};
restart();await advance(100);server.up=true;
const found=rejoinAfterRestart("Gill");
await advance(45000);assert.equal(await found,null);
fetchSession=probe;await advance(60000);
assert.equal(csrf,"new","still recovers after the failed probe");
""")


@pytest.mark.parametrize("setup", ["PIN_REQUIRED=true", "server.epoch='aaaa';server.revoked=true"])
def test_pin_room_and_revoked_guest_are_still_asked_to_log_in(setup):
    _check_room(f"""
restart();await advance(180000);{setup};server.up=true;await advance(60000);
assert.equal(expired,1,"the join panel is shown");
assert.deepEqual(logins,[],"never logged in silently");
assert.equal(rejoined,0);
""")


ANOTHER_TAB = """
const session={ok:true,csrf:"new",participant:{name:"Gill"},stream_epoch:"bbbb"};
let asks=0;const taken=data=>{
  fetchSession=async()=>{
    await new Promise(r=>setTimeout(r,50));
    return asks++?{response:{ok:true,status:200},data:session}:{response:{ok:false,status:401},data};
  };
};
enterRoom=d=>{csrf=d.csrf;roomSnapshotEpoch=d.stream_epoch;refresh()};
server.epoch="bbbb";server.session="new";
"""


def test_a_second_answer_during_the_rejoin_does_not_leave_the_tab_with_its_old_token():
    """Two tabs come back at once (#10860). This one gets the room's stream and a status answer, and
    then the other tab takes the sign-in. It must still read the session again and get its new token."""
    page = ("let roomSnapshotVersion=-1;\n" + _between("globalThis.scHostRestarted=d=>{", "// #8802")
            + _line("function acceptRoomSnapshot(")
            + _between("function applyStatus(d){", "    const raw=d.state") + "statusFailures=0;return true}\n")
    _check_room(ANOTHER_TAB + """
taken({error:"Session expired"});
const answer={state:{snapshot_version:1},stream_epoch:"bbbb"};
global.fetch=async()=>reply(200,answer);
applyStatus(answer);assert.equal(csrf,"","the rejoin has begun");
applyStatus(answer);
for(const es of [...streams])es.onerror();
await advance(20000);
assert.equal(csrf,"new","the tab has the token of its new session");
assert.equal(roomSnapshotEpoch,"bbbb");
assert.equal(expired,0,"no join panel");assert.deepEqual(logins,[]);
""", page)


@pytest.mark.parametrize("pin", ["true", "false"])
def test_a_tab_waits_for_the_cookie_another_tab_was_given(pin):
    """Joining again would take the cookie away from that tab, and a PIN room would ask for the PIN."""
    _check_room(ANOTHER_TAB + f"""
PIN_REQUIRED={pin};taken({{stream_epoch:"bbbb",revoked:false,renewed:true}});
for(const es of [...streams])es.onerror();
await advance(20000);
assert.equal(csrf,"new");assert.equal(rejoined,1);
assert.equal(expired,0,"no join panel");assert.deepEqual(logins,[],"nobody joined a second time");
""")


@pytest.mark.parametrize("status,error", [(403, guest_messages.SESSION_ENDED), (401, "Session expired")])
def test_action_refused_for_a_lost_session_is_sent_once_and_starts_recovery(status, error):
    _check_node(CLOCK + r"""
let stalePage=false,csrf="old",rateDelayUntil=0,refreshes=0,sent=0;const clientHeaders={};
const FAILED_REQUEST_COPY="failed";function refresh(){refreshes++}
let status=%d,error=%s;
global.fetch=async()=>{sent++;return {ok:false,status,json:async()=>({error})}};
""" % (status, json.dumps(error)) + _fn("post", "async function") + r"""
(async()=>{
  await assert.rejects(post("/api/action",{action:"play_key"}),e=>e.status===status&&/Reconnecting/.test(e.message));
  await advance(10);
  assert.equal(sent,1,"a cast is never replayed");
  assert.equal(refreshes,1,"recovery starts at once");
  await assert.rejects(post("/api/login",{pin:"0"}));
  status=403;error="Only the host can do that.";
  await assert.rejects(post("/api/action",{}),/Only the host/);
  await advance(10);
  assert.equal(refreshes,1,"neither a refused login nor a permission refusal is a lost session");
})().catch(e=>{console.error(e);process.exit(1)});
""")


DOM = r"""
class El{
  constructor(){this.children=[];this.attrs={};this.dataset={};this._text="";this.hidden=false;this.value="";this.offsetParent={};this.classList={toggle(){}}}
  append(...n){this.children.push(...n)}
  replaceChildren(...n){this.children=n;this._text=""}
  get textContent(){return this._text+this.children.map(c=>c.textContent??String(c)).join("")}
  set textContent(t){this._text=String(t);this.children=[]}
  setAttribute(k,v){this.attrs[k]=String(v)} getAttribute(k){return this.attrs[k]??null} removeAttribute(k){delete this.attrs[k]}
  addEventListener(){} querySelectorAll(){return []} closest(){return null}
}
const byId={};
const window=new EventTarget();
const document={hidden:false,addEventListener(){},getElementById:id=>byId[id]||(byId[id]=new El()),
  createElement:()=>new El(),createDocumentFragment:()=>new El()};
global.MutationObserver=class{observe(){}};
let csrf="old",live=false,answer;
global.fetch=async()=>live?{ok:true,status:200,json:async()=>answer}:
  {ok:false,status:401,headers:{get:()=>null},json:async()=>({error:"Session expired"})};
const rejoin=()=>{csrf="new";live=true;window.dispatchEvent(new Event("sc-rejoined"))};
"""


def _check_panel(html, scenario):
    script = html.split("<script>", 1)[1].split("</script>", 1)[0]
    _check_node(CLOCK + DOM + scenario[0] + script
          + "\n(async()=>{await advance(10);\n" + scenario[1]
          + "\n})().catch(e=>{console.error(e);process.exit(1)});")


def test_media_pane_reloads_as_soon_as_the_room_is_rejoined():
    _check_panel(portal_pool_panel.panel_html(), (
        """document.getElementById("dashboard").setAttribute("data-room-blade","mediaPanel");
answer={counts:{video:3},items:[],nodes:[],asks:[],next:null};""",
        """const status=document.getElementById("mediaStatus");
assert.equal(status.textContent,"Session expired");
rejoin();await advance(10);
assert.equal(document.getElementById("mediaCountVideo").textContent,"3");
assert.notEqual(status.textContent,"Session expired");"""))


def test_room_survey_reloads_without_waiting_out_its_backoff():
    _check_panel(portal_survey_panel.panel_html(), (
        """answer={role:"guest",groups:[],notices:["Fresh survey"]};""",
        """const slot=document.getElementById("roomSurvey");
assert.match(slot.textContent,/could not be loaded/);
rejoin();await advance(10);
assert.match(slot.textContent,/Fresh survey/);
assert.doesNotMatch(slot.textContent,/could not be loaded/);"""))


def test_open_folder_list_that_failed_is_reloaded_after_rejoin():
    block = _between("  let libLoaded=false", '  input.addEventListener("input"')
    _check_node(CLOCK + DOM + r"""
const $=id=>document.getElementById(id),lib={open:true,addEventListener(){}},body=new El();
const FAILED_REQUEST_COPY="failed";answer={origins:[]};
""" + block + r"""
(async()=>{
  await showAll();assert.equal($("libStatus").textContent,"Session expired");
  rejoin();await advance(10);
  assert.equal($("libStatus").textContent,"");
  assert.match(body.textContent,/No computers are sharing/);
})().catch(e=>{console.error(e);process.exit(1)});
""")
