"""Run the served phone and TV polling code against controllable Wi-Fi delays."""
import json
import shutil
import subprocess
import unittest

from superquiz_page_script_c import PART as PHONE
from superquiz_tv_script import PART as TV


def run_js(source):
    """The JSON the harness prints last. A harness that dies early reports nothing and fails."""
    done = subprocess.run(["node", "-e", 'const assert=require("node:assert/strict");\n' + source],
                          check=True, timeout=10, capture_output=True, text=True)
    return json.loads(done.stdout)


@unittest.skipUnless(shutil.which("node"), "Node required")
class RoomRecovery(unittest.TestCase):
    def test_qr_reload_resumes_before_join_or_download(self):
        boot = PHONE[PHONE.index("(async () => {", PHONE.index("// ---- boot")):PHONE.index("</script>")]
        actions = run_js("""
const saved={code:"ABCDEF",playerId:"seat",hostToken:"host"};
const location={search:"?room=abcdef"},store={get:()=>saved};
const actions=[],enterRoom=s=>actions.push(s),home=()=>{},needName=f=>f(),joinRoom=c=>actions.push(c);
const loadSources=()=>assert.fail("room recovery must not wait for sources");
async function boot(){
""" + boot + """
}
(async()=>{
  await boot(); location.search="?room=GHIJKL"; await boot();
  location.search=""; await boot();
  console.log(JSON.stringify(actions));
})().catch(e=>{console.error(e);process.exitCode=1});
""")
        seat = {"code": "ABCDEF", "playerId": "seat", "hostToken": "host"}
        self.assertEqual(actions, [seat, "GHIJKL", seat])

    def test_leaving_by_the_logo_never_strands_the_room(self):
        leave = PHONE[PHONE.index("  const leaveLocal = "):PHONE.index("  const act = async")]
        sent = run_js("""
let stopped,timer,party,snap;
const window={},store={drop:()=>{}},seen=[];
const post=async action=>{seen.push(action);throw new Error("offline")};
const path="/rooms/ABCDEF",headers={};let reply=null;
const api=async()=>{if(!reply)throw new Error("offline");return reply};
const go=async(is_host,state,auto_advance,timer_seconds,early)=>{
  const room=state?{is_host,state,auto_advance,timer_seconds}:null;
  snap=early?null:room;reply=early?room:null;seen.length=0;
""" + leave + """
  window.sqBusy=true;const told=window.sqLeave();
  assert.equal(stopped,true);assert.equal(window.sqBusy,false);assert.equal(window.sqLeave,null);
  await told;
  return seen.join();
};
(async()=>{
  const sent=[];
  for(const room of [[true,"waiting",true,20],[true,"playing",false,20],[true,"playing",true,0],
    [true,"playing",true,20],[true,"finished",false,0],
    [false,"waiting",true,20],[false,"playing",false,0],[true,""],
    [true,"waiting",true,20,"early"],[true,"playing",true,20,"early"],[false,"waiting",true,20,"early"]])
    sent.push(await go(...room));
  console.log(JSON.stringify(sent));
})().catch(e=>{console.error(e);process.exitCode=1});
""")
        # A hands-free game with a clock finishes without its host, and results stay open to read.
        self.assertEqual(sent, ["close", "close", "close", "", "", "leave", "", "",
                                # Tapped before the first update: the room is asked once, then the same rules apply.
                                "close", "", "leave"])

    def test_slow_requests_never_rewind_a_question(self):
        phone = PHONE[PHONE.index("  let activePoll = null;"):PHONE.index("  timer = setInterval(poll")]
        tv = "let activePoll = null;\n" + TV[TV.index("function lostContact()"):TV.index("const gone =")]
        for script in (phone, tv):
            seen = run_js("""
let offline=false, stopped=false, snap=null, failures=0, held="", busy=false;
const path="/rooms/ABCDEF",headers={},code="ABCDEF",prefs={autoNext:true};
const requests=[], timers=[], renders=[], errors=[];
const api=()=>new Promise((resolve,reject)=>requests.push({resolve,reject}));
const setTimeout=fn=>{timers.push(fn);return timers.length},clearTimeout=()=>{};
const note={},toast=()=>{},react=()=>{},render=()=>renders.push(snap.question_index);
const ended=()=>errors.push("ended"),gone=ended,act=()=>errors.push("unexpected host action");
const frame=question_index=>({players:[],state:"playing",is_host:true,all_answered:true,question_index});
""" + script + """
(async()=>{
 const old=poll();await poll();assert.equal(requests.length,1);
 timers[0]();
 const current=poll();requests[1].resolve(frame(4));await current;
 requests[0].resolve(frame(3));await old;
 const broken=poll();requests[2].resolve({});await broken;
 const late=poll();timers[3]();
 const next=poll();requests[4].resolve(frame(5));await next;
 requests[3].reject({status:404});await late;
 console.log(JSON.stringify({renders,errors}));
})().catch(e=>{console.error(e);process.exitCode=1});
""")
            self.assertEqual(seen, {"renders": [4, 5], "errors": []})
