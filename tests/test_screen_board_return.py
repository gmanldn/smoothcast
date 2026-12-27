"""#9816: a screen survives the SuperQuiz board and takes one after its video ended."""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import portal_screen_page
import portal_screens
from test_portal_screens_http import Rig


@pytest.mark.parametrize("state", ["ended", "error", "idle"])
def test_finished_video_is_stopped_before_the_board(state):
    registry = portal_screens.ScreenRegistry()
    screen = registry.register("owner", "person", "TV", ["video/mp4"])
    play = registry.command(screen.id, "play", item="film", suffix=".mp4")
    registry.report(screen.id, "owner", {"state": state, "play_seq": play["seq"]})
    receipt = registry.command(screen.id, "board", value="AB12CD", command_id="c" * 16)
    assert registry.command(screen.id, "board", value="AB12CD", command_id="c" * 16) == receipt
    orders = registry.poll(screen.id, "owner", play["seq"])["orders"]
    assert [o["kind"] for o in orders] == ["stop", "board"]
    assert orders[-1]["seq"] == receipt["seq"]
    row, = registry.snapshot()
    assert (row["item"], row["state"]) == ("", "idle")


@pytest.mark.parametrize("state", ["loading", "playing", "paused", "buffering"])
def test_busy_screen_still_refuses_the_board(state):
    registry = portal_screens.ScreenRegistry()
    screen = registry.register("owner", "person", "TV", ["video/mp4"])
    play = registry.command(screen.id, "play", item="film", suffix=".mp4")
    registry.report(screen.id, "owner", {"state": state, "play_seq": play["seq"]})
    with pytest.raises(portal_screens.ScreenError) as busy:
        registry.command(screen.id, "board", value="AB12CD")
    assert busy.value.status == 409 and registry.snapshot()[0]["item"] == "film"


def _boot(marker: str | None, session: tuple[int, dict]) -> dict:
    """Run the served page's own script as the document that loads after the board."""
    script = portal_screen_page.screen_page().decode().split("<script>", 1)[1].split("</script>", 1)[0]
    harness = r"""
const nodes={},listeners={},requests=[],stored=new Map(),local=new Map();
const node=id=>({id,hidden:false,value:"",textContent:"",disabled:false,className:"",style:{},files:[],
  classList:{add(){},remove(){},toggle(){},contains:()=>false},addEventListener(){},append(){},focus(){},
  play(){return Promise.resolve()},pause(){},load(){},removeAttribute(){},canPlayType:()=>"probably"});
const document={getElementById:id=>nodes[id]||(nodes[id]=node(id)),createElement:node,addEventListener(){},
  querySelectorAll:()=>[],hidden:false,documentElement:{},activeElement:null};
const window={addEventListener:(name,fn)=>{listeners[name]=fn}};
const location={host:"room.local",assign(url){this.assigned=url}},navigator={};
const storage=map=>({getItem:k=>map.has(k)?map.get(k):null,setItem:(k,v)=>map.set(k,String(v)),removeItem:k=>map.delete(k)});
const sessionStorage=storage(stored),localStorage=storage(local);
const realTimeout=setTimeout;globalThis.setInterval=()=>0;globalThis.setTimeout=()=>0;
const marker=__MARKER__,[status,body]=__SESSION__;
if(marker!==null)stored.set("sc_board_resume",marker);
const fetch=(path,options={})=>{
  requests.push([options.method||"GET",path,options.headers&&options.headers["X-CSRF-Token"]]);
  const reply=(code,data)=>Promise.resolve({ok:code<300,status:code,json:async()=>data});
  if(path==="/api/session")return reply(status,body);
  if(path==="/api/screens")return reply(200,{ok:true,screen:{id:"abcd1234",seq:0,play_seq:0,name:"Lounge TV"}});
  return new Promise(()=>{});
};
""".replace("__MARKER__", json.dumps(marker)).replace("__SESSION__", json.dumps(session))
    tail = r"""
;realTimeout(()=>{
  const shown=["loginView","startView","slate","player"].filter(id=>!document.getElementById(id).hidden);
  const boot=requests.slice(),consumed=!stored.has("sc_board_resume");
  apply({kind:"board",seq:7,url:"/superquiz/tv?room=AB12CD&from=screen"});
  console.log(JSON.stringify({shown,boot,consumed,marker:stored.get("sc_board_resume")??null}));
},50);
"""
    result = subprocess.run(["node", "-e", harness + script + tail], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


@pytest.fixture
def session_replies(tmp_path):
    rig = Rig(tmp_path)
    try:
        cookie, _csrf = rig.login("Lounge TV")
        yield (rig.json("GET", "/api/session", cookie=cookie),
               rig.json("GET", "/api/session"))
    finally:
        rig.close()


@pytest.mark.skipif(not shutil.which("node"), reason="requires Node.js")
def test_return_from_the_board_resumes_the_screen_without_the_join_form(session_replies):
    live, _expired = session_replies
    got = _boot("Lounge TV", live)
    assert got["shown"] == ["slate"]
    assert ["POST", "/api/screens", live[1]["csrf"]] in got["boot"]
    assert not any(path == "/api/login" for _method, path, _csrf in got["boot"])


@pytest.mark.skipif(not shutil.which("node"), reason="requires Node.js")
def test_leaving_for_the_board_marks_the_return(session_replies):
    live, _expired = session_replies
    got = _boot("Lounge TV", live)
    assert got["consumed"] and got["marker"] == "Lounge TV"


@pytest.mark.skipif(not shutil.which("node"), reason="requires Node.js")
@pytest.mark.parametrize("ended_session", [False, True])
def test_join_form_stays_without_a_board_return_or_a_live_session(session_replies, ended_session):
    live, expired = session_replies
    assert expired[0] == 401
    got = _boot("Lounge TV" if ended_session else None, expired if ended_session else live)
    assert got["shown"] == ["loginView"]
    assert not any(method == "POST" for method, _path, _csrf in got["boot"])
