"""#7349: each Media row button that asks the room for something reports all four results.

Success, a refusal, a lost connection and a second press before the answer, on the panel's
own row builder and handlers under Node. ``test_portal_pool_panel_coverage.py`` covers the
row buttons that only open the file chooser.
"""
from __future__ import annotations

import json
import shutil
import subprocess

import pytest

import portal_pool_panel

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="Node.js required")

FILM = {"id": "m1", "title": "Sintel", "from": "Ann", "kind": "video"}
# Button -> (row, request, text once accepted).
ROWS = {
    "Add an upload": ({**FILM, "source": "shared", "state": "ready"}, ["/api/pool", "play"], "Added"),
    "Add a stored share": ({**FILM, "source": "shared", "state": "ready", "storage_only": True}, ["/api/pool", "play"], "Added"),
    "Add a library file": ({**FILM, "source": "library", "state": "ready"}, ["/api/action", "queue_add_key"], "Requested"),
    "Ask for it again": ({**FILM, "source": "shared", "state": "gone"}, ["/api/pool", "ask"], "Ask Ann again"),
    "Request when back": ({**FILM, "source": "library", "state": "away"}, ["/api/pool", "want"], "Request when back"),
    "Cancel a request": ({**FILM, "source": "library", "state": "away", "wanted_by": "Bo"}, ["/api/pool", "unwant"], "Requested · cancel"),
}

SCRIPT = r"""
const assert=require("node:assert/strict");
const posts=[];let reply=async()=>({message:"Accepted by the room"}),said="",reloads=0;
const post=(path,body)=>{posts.push([path,body.action]);return reply()};
let csrf="paired",queueRevision=3,queueCommandSeq=0;
const say=text=>{said=text},load=()=>{reloads++};
const el=()=>({textContent:"",disabled:false,setAttribute(){},addEventListener(name,fn){this.press=fn},
  click(){if(!this.disabled)return this.press()}});
const settle=async()=>{for(let i=0;i<6;i++)await new Promise(resolve=>setImmediate(resolve))};
//PANEL
(async()=>{
  const button=action(ROW),first=button.textContent,out={};
  const failures={rejected:"The room refused this",network:"Failed to fetch"};
  if(OUTCOME in failures)reply=async()=>{throw Error(failures[OUTCOME])};
  if(OUTCOME==="duplicate"){
    let answer;reply=()=>new Promise(resolve=>{answer=resolve});
    button.click();button.click();await settle();out.busy=button.disabled;button.click();
    answer({message:"Accepted by the room"});
  }else button.click();
  await settle();
  Object.assign(out,{first,posts:posts.slice(),text:button.textContent,disabled:button.disabled,said});
  if(OUTCOME in failures){
    reply=async()=>({message:"Accepted by the room"});button.click();await settle();
    out.retried=[posts.length,said];
  }
  process.stdout.write(JSON.stringify(out));
})().catch(error=>{console.error(error);process.exitCode=1});
"""


def _press(name, outcome):
    html = portal_pool_panel.panel_html()
    start = html.index("  async function act(button,body,done){")
    program = (f"const ROW={json.dumps(ROWS[name][0])},OUTCOME={json.dumps(outcome)};"
               + SCRIPT.replace("//PANEL", html[start:html.index("  function cell(", start)]))
    done = subprocess.run(["node", "-"], input=program, text=True, capture_output=True, timeout=30)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


@pytest.mark.parametrize("name", ROWS)
def test_an_accepted_press_sends_one_request_and_shows_the_rooms_answer(name):
    done = _press(name, "success")
    assert done["posts"] == [ROWS[name][1]]
    assert (done["said"], done["text"], done["disabled"]) == ("Accepted by the room", ROWS[name][2], True)


@pytest.mark.parametrize(("outcome", "message"), [("rejected", "The room refused this"), ("network", "Failed to fetch")])
@pytest.mark.parametrize("name", ROWS)
def test_a_failed_press_says_why_and_can_be_tried_again(name, outcome, message):
    done = _press(name, outcome)
    assert len(done["posts"]) == 1
    assert (done["said"], done["text"], done["disabled"]) == (message, done["first"], False)
    assert done["retried"] == [2, "Accepted by the room"]


@pytest.mark.parametrize("name", ROWS)
def test_a_second_press_before_the_answer_sends_nothing(name):
    done = _press(name, "duplicate")
    assert done["busy"] and done["posts"] == [ROWS[name][1]]
