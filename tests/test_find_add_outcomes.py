"""#7349: each Add button on a Find result row reports success, rejection, network failure and a duplicate press.

The page's own row builders and handlers run under Node with a scripted server. The list of
buttons is read off the rows they build, so a new one without cases here fails. Controls in
the page markup have the same gate in ``test_control_group_coverage.py``. Library rows have
their four results in ``test_add_queue_find_controls.py``.
"""
from __future__ import annotations

import json
import shutil
import subprocess

import pytest

import find_extras_view
from portal_page_js import JS
from test_find_clear_empties_results import HARNESS

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="Node.js required")

YOUTUBE_URL = "https://www.youtube.com/watch?v=abcdefghijk"
MAGNET_URL = "magnet:?xt=urn:btih:" + "a" * 40
# (rows, button) -> the link it submits, and its text once accepted and after a failure.
ADDS = {
    ("youtube", "Add to queue"): (YOUTUBE_URL, "Download requested", "Retry add to Up Next"),
    ("magnet", "Add to queue"): (MAGNET_URL, "Download requested", "Retry download"),
    ("magnet", "Cast now"): (MAGNET_URL, "Cast now", "Cast now"),
    ("list", "Add top YouTube result"): (YOUTUBE_URL, "Add top YouTube result", "Add top YouTube result"),
}
# Row buttons that submit nothing, and the test that presses each.
OTHERS = {
    ("magnet", "Copy magnet"): "test_magnet_copy_button_never_leaves_the_user_without_the_link",
    ("list", "Open in Find"): "test_list_search_rows_drive_find_one_title_at_a_time",
}

SETUP = r"""
const press=El.prototype.click;El.prototype.click=function(){if(!this.disabled)press.call(this)};  // as a browser does
const posts=[];let reply=async()=>({message:"Accepted by the room"});
const post=async(path,body)=>{
  if(path.startsWith("/api/search/youtube"))return {results:[{id:"abcdefghijk",title:"Sintel clip"}]};
  posts.push([path,body]);return reply();
};
const confirmDeviceTarget=async()=>"f".repeat(64),lastRoom={can_rename:true};
const settle=async()=>{for(let i=0;i<6;i++)await tick()};
const buttons=node=>node.children.flatMap(c=>c instanceof El?(c.tagName==="button"?[c]:buttons(c)):[]);
const input=$("findInput");
const open={
  youtube:async()=>{input.value="Sintel";$("youtubeSearch").click();await settle();
    return [$("youtubeResults"),$("youtubeSearchStatus")]},
  magnet:async()=>{input.value="Sintel";$("magnetSearch").click();await settle();
    return [$("magnetResults").querySelectorAll(".queue-item")[0],$("magnetSearchStatus")]},
  list:async()=>{$("findListRows").replaceChildren();const state=findListRow("Sintel");
    return [$("findListRows"),state]},
};
const run=main=>main().then(value=>process.stdout.write(JSON.stringify(value)))
  .catch(error=>{console.error(error);process.exitCode=1});
"""

PRESS = r"""
run(async()=>{
  const [rows,label,outcome]=CASE,[row,status]=await open[rows]();
  const button=buttons(row).find(b=>b.textContent===label);
  const result={};
  if(outcome==="rejected")reply=async()=>{throw Object.assign(Error("The room refused this download"),{status:409})};
  if(outcome==="network")reply=async()=>{throw TypeError("Failed to fetch")};
  if(outcome==="duplicate"){
    let answer;reply=()=>new Promise(resolve=>{answer=resolve});
    button.click();button.click();await settle();button.click();await settle();
    result.pending=posts.length;result.busy=button.disabled;
    answer({message:"Accepted by the room"});
  }else button.click();
  await settle();
  Object.assign(result,{posts:posts.slice(),text:button.textContent,disabled:button.disabled,status:status.textContent});
  if(result.posts.length&&["rejected","network"].includes(outcome)){
    reply=async()=>({message:"Accepted by the room"});button.click();await settle();
    result.retried={posts:posts.length,status:status.textContent};
  }
  return result;
});
"""


def _panel(opening: str, following: str) -> str:
    start = JS.index(opening)
    return JS[start:JS.index(following, start)]


def _node(script: str, **values):
    harness = HARNESS.replace('const post=async()=>({results:[{id:"abcdefghijk",title:"Sintel clip"}]});', "")
    assert harness != HARNESS
    results = _panel('(()=>{\n  const input=$("findInput"),search=$("youtubeSearch")', "// #591:")
    constants = "".join(f"const {name}={json.dumps(value)};" for name, value in values.items())
    done = subprocess.run(["node", "-"], input="\n".join((harness, constants, SETUP, results,
                                                           find_extras_view.script(), "{" + script + "}")),
                          text=True, capture_output=True, timeout=30)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


def _press(rows, label, outcome):
    return _node(PRESS, CASE=[rows, label, outcome])


def test_every_button_on_a_result_row_has_its_cases_here():
    shown = _node("""run(async()=>{const out=[];
      for(const rows of Object.keys(open))for(const b of buttons((await open[rows]())[0]))out.push([rows,b.textContent]);
      return out});""")
    assert sorted(map(tuple, shown)) == sorted([*ADDS, *OTHERS]), "give a new result-row button its four outcomes"


@pytest.mark.parametrize(("rows", "label"), ADDS)
def test_an_accepted_add_sends_one_request_and_says_so(rows, label):
    link, accepted, _retry = ADDS[rows, label]
    done = _press(rows, label, "success")
    [(path, body)] = done["posts"]
    assert (path, body["url"]) == ("/api/link-jobs", link)
    assert done["text"] == accepted
    assert done["disabled"], "an accepted row cannot be sent again by accident"
    assert done["status"] in {"Accepted by the room", "Added to Up Next: Sintel clip",
                              "Download requested; casts when ready if the TV is free."}


@pytest.mark.parametrize(("outcome", "message"), [("rejected", "The room refused this download"),
                                                  ("network", "Failed to fetch")])
@pytest.mark.parametrize(("rows", "label"), ADDS)
def test_a_failed_add_says_why_and_the_same_button_tries_again(rows, label, outcome, message):
    done = _press(rows, label, outcome)
    assert len(done["posts"]) == 1, "a failure is never repeated without a press"
    assert done["status"] == message
    assert done["text"] == ADDS[rows, label][2] and not done["disabled"]
    assert done["retried"]["posts"] == 2 and done["retried"]["status"] != message


@pytest.mark.parametrize(("rows", "label"), ADDS)
def test_pressing_again_before_the_answer_sends_no_duplicate(rows, label):
    done = _press(rows, label, "duplicate")
    assert done["pending"] == 1 and done["busy"]
    assert len(done["posts"]) == 1


def test_a_list_file_fills_the_box_and_an_oversized_one_is_refused():
    done = _node(r"""run(async()=>{const file=$("findListFile"),box=$("findListText"),status=$("findListStatus"),out=[];
      for(const picked of [{size:30,text:async()=>"Sintel\nBig Buck Bunny"},{size:200001,text:async()=>"never read"}]){
        file.files=[picked];file.dispatchEvent({type:"change"});await settle();out.push([box.value,status.textContent])}
      return out});""")
    titles = "Sintel\nBig Buck Bunny"
    assert done == [[titles, ""], [titles, "That list file is too large (200 kB at most)."]]


def test_stop_ends_a_list_search_before_the_next_title():
    done = _node(r"""run(async()=>{const stop=$("findListStop"),status=$("findListStatus");stop.hidden=true;
      reply=async()=>({results:[]});
      setTimeout=(next)=>{globalThis.next=next;return 0};
      $("findListText").value="Sintel\nBig Buck Bunny";$("findListSearch").click();await settle();
      const during=[posts.length,stop.hidden,status.textContent];
      stop.click();next();await settle();
      return [during,[posts.length,stop.hidden,status.textContent]]});""")
    assert done == [[1, False, "Searching 1 of 2…"], [1, True, "Stopped."]]
