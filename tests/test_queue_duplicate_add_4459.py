"""#4459: re-adding a library title says where it already is instead of claiming a second add."""
from __future__ import annotations

from pathlib import Path
import shutil
import subprocess
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import js_slice
import library_folders as lf
import portal
import queue_duplicate
from queue_metadata import portal_queue_id
from test_find_portal import Host
from test_room_conformance import RoomHarness


def _path(host: Host) -> str:
    return str((host.lib / "Alien (1979).mkv").resolve())


def test_re_adding_a_queued_title_names_its_row_and_adds_nothing(tmp_path):
    host = Host(tmp_path)
    host.now_playing = None
    first = host._portal_queue_action("queue_add_key", {"key": host.key})
    assert first == "Added to the queue."
    assert not isinstance(first, queue_duplicate.QueueNotice)

    again = host._portal_queue_action("queue_add_key", {"key": host.key})

    assert again == queue_duplicate.ALREADY_QUEUED
    assert again.duplicate == {"id": portal_queue_id(_path(host)), "playing": False}
    assert host.queue == [_path(host)] and host.enqueued == [_path(host)]
    # One file is one row, warned or not: no caller is told a second row exists.
    warned = host._portal_queue_action("queue_add_key", {"key": host.key, "warn_duplicate": True})
    assert warned == queue_duplicate.ALREADY_QUEUED and warned.duplicate == again.duplicate
    assert host.queue == [_path(host)] and host.enqueued == [_path(host)]


def test_playing_title_without_a_row_is_offered_and_add_anyway_is_honoured(tmp_path):
    host = Host(tmp_path)
    host.now_playing = _path(host)

    notice = host._portal_queue_action("queue_add_key", {"key": host.key, "warn_duplicate": True})
    assert notice == queue_duplicate.ALREADY_PLAYING
    assert notice.duplicate == {"id": None, "playing": True}
    assert host.queue == [] and host.enqueued == []

    # "Add anyway" is the same add without the warning request: never blocked.
    assert host._portal_queue_action("queue_add_key", {"key": host.key}) == "Added to the queue."
    assert host.queue == [_path(host)]
    # Now it has a row, so the hint points at it and says it is the playing one.
    notice = host._portal_queue_action("queue_add_key", {"key": host.key})
    assert notice == queue_duplicate.ALREADY_PLAYING
    assert notice.duplicate == {"id": portal_queue_id(_path(host)), "playing": True}


def test_add_next_places_a_playing_title_without_a_row_instead_of_hinting(tmp_path):
    host = Host(tmp_path)
    host.now_playing = _path(host)
    host._enqueue = lambda paths, position=None, expected_revision=None: host.queue.insert(
        position, paths[0])
    host._portal_queue_status()
    reply = host._portal_queue_action("queue_add_key", {
        "key": host.key, "placement": "next", "warn_duplicate": True,
        "queue_revision": host._portal_queue_revision})
    assert reply == "Queued next." and not isinstance(reply, queue_duplicate.QueueNotice)
    assert host.queue == [_path(host)]


@pytest.mark.parametrize("flag", [{}, {"warn_duplicate": "true"}, {"warn_duplicate": 1}])
def test_callers_that_cannot_prompt_still_queue_a_rowless_playing_title(tmp_path, flag):
    """CLI, pool panel and already-have redemption never asked to be warned (#4459)."""
    host = Host(tmp_path)
    host.now_playing = _path(host)
    reply = host._portal_queue_action("queue_add_key", {"key": host.key, **flag})
    assert reply == "Added to the queue." and not isinstance(reply, queue_duplicate.QueueNotice)
    assert host.queue == [_path(host)]


def test_local_preview_counts_as_playing(tmp_path):
    host = Host(tmp_path)
    host.now_playing, host._local_video_path = None, _path(host)
    notice = host._portal_queue_action("queue_add_key", {"key": host.key, "warn_duplicate": True})
    assert notice == queue_duplicate.ALREADY_PLAYING and host.queue == []


def test_detection_follows_content_identity_not_the_filename(tmp_path):
    host = Host(tmp_path)
    host.now_playing = None
    other = tmp_path / "other"
    other.mkdir()
    (other / "Alien (1979).mkv").write_bytes(b"y" * 64)        # same name, different bytes
    host._library_indexer.set_folders([lf.LibraryFolder("f_1", str(host.lib), "Films"),
                                       lf.LibraryFolder("f_2", str(other), "More")])
    host._library_indexer.scan_all()
    keys = {row["content_key"] for row in host._library_indexer.snapshot_page(None)[0]}
    assert len(keys) == 2 and host.key in keys
    twin = next(iter(keys - {host.key}))

    assert host._portal_queue_action("queue_add_key", {"key": host.key}) == "Added to the queue."
    added = host._portal_queue_action("queue_add_key", {"key": twin})

    assert added == "Added to the queue." and not isinstance(added, queue_duplicate.QueueNotice)
    assert len(host.queue) == 2 and len(set(host.queue)) == 2


def test_add_next_keeps_its_fenced_move_for_a_queued_title(tmp_path):
    host = Host(tmp_path)
    host.now_playing = None
    filler = str(tmp_path / "filler.mkv")
    host.queue += [filler]
    assert host._portal_queue_action("queue_add_key", {"key": host.key}) == "Added to the queue."
    host._rebuild_queue = lambda: None
    host.selected_index = None

    host._portal_queue_status()          # publish the authoritative revision
    reply = host._portal_queue_action("queue_add_key", {
        "key": host.key, "placement": "next", "queue_revision": host._portal_queue_revision})

    assert reply == "Queued next." and not isinstance(reply, queue_duplicate.QueueNotice)
    assert host.queue == [_path(host), filler]


class _DuplicateHarness(RoomHarness):
    def dispatch(self, action, payload):
        if action == "queue_add_key":
            with self.lock:
                self.calls.append((action, dict(payload)))
            if payload.get("warn_duplicate") is not True:
                return "Added to the queue."
            return queue_duplicate.QueueNotice(
                queue_duplicate.ALREADY_QUEUED, {"id": "abcdef012345", "playing": False})
        return super().dispatch(action, payload)


def test_http_reply_carries_the_duplicate_hint_and_replays_it():
    harness = _DuplicateHarness(count=1)
    try:
        guest = harness.login("Alice")
        command = {"action": "queue_add_key", "key": "qh:" + "a" * 32, "warn_duplicate": True,
                   "queue_revision": 0, "queue_command_id": "dup-1"}

        status, reply, _ = guest.action(command)

        assert status == 202 and reply["ok"] is True
        assert reply["message"] == "Already in Up Next."
        assert reply["duplicate"] == {"id": "abcdef012345", "playing": False}
        status, replay, _ = guest.action(command)
        assert status == 202 and replay == reply
        assert [action for action, _ in harness.calls].count("queue_add_key") == 1
        # "Add anyway" is a distinct command and an ordinary reply has no hint.
        anyway = {key: value for key, value in command.items() if key != "warn_duplicate"}
        status, forced, _ = guest.action({**anyway, "queue_command_id": "dup-2"})
        assert status == 202 and forced["message"] == "Added to the queue."
        assert "duplicate" not in forced
        assert "warn_duplicate" not in harness.calls[-1][1]
    finally:
        harness.close()


_DOM = """
const assert=require("node:assert/strict");
class El{
  constructor(tag){this.tag=tag;this.children=[];this.listeners={};this.dataset={};this.attrs={};this._text="";this.disabled=false}
  set textContent(v){this._text=String(v);this.children=[]}
  get textContent(){return this._text+this.children.map(c=>typeof c==="string"?c:c.textContent).join("")}
  append(...nodes){this.children.push(...nodes)}
  setAttribute(k,v){this.attrs[k]=v}
  addEventListener(name,fn){this.listeners[name]=fn}
  click(){return this.listeners.click&&this.listeners.click()}
  querySelector(){return this.focusTarget||null}
  scrollIntoView(o){this.scrolled=o}
  buttons(){return this.children.flatMap(c=>typeof c==="string"?[]:[...(c.tag==="button"?[c]:[]),...c.buttons()])}
}
const posts=[],replies=[];let refreshed=0,hashListener=null;
const rows=[];
const document={createElement:tag=>new El(tag),querySelectorAll:sel=>{assert.equal(sel,"#queuePanel [data-queue-id]");return rows}};
const location={hash:"#findPanel"};
function addEventListener(name,fn,opts){assert.equal(name,"hashchange");assert.equal(opts.once,true);hashListener=fn}
function setTimeout(fn){fn()}
let csrf="session",queueRevision=7,queueCommandSeq=0;
async function post(url,body){posts.push(body);return replies.shift()}
function refresh(){refreshed++}
function where(){return""}
function clock(){return""}
async function confirmDeviceTarget(){return null}
const input={value:""};function run(){}
const tick=()=>new Promise(r=>setImmediate(r));
"""


def _find_row_script() -> str:
    # Only the row builder: a cut that ran on to ``render`` also took every feature
    # later written between the two (the playlist opener reads the page at load).
    return js_slice.function(portal._HTML, "item", "it,type")


@pytest.mark.skipif(shutil.which("node") is None, reason="requires Node.js")
def test_find_row_offers_jump_for_a_queued_title_and_add_anyway_for_a_rowless_one():
    checks = """
(async()=>{
  const li=item({id:"qh:k",title:"Alien",copies:[{online:true}]},"films");
  const add=li.buttons().find(b=>b.textContent==="Add to Up Next");
  const feedback=li.children[0].children.find(c=>c.attrs&&c.attrs.role==="status");

  // Already queued: the row is named, nothing claims "Added", and the guest can jump to it.
  replies.push({message:"Already in Up Next.",duplicate:{id:"abc123",playing:false}});
  add.click();await tick();
  assert.equal(posts[0].action,"queue_add_key");assert.equal(posts[0].warn_duplicate,true);
  assert.equal(add.textContent,"Add to Up Next");assert.equal(add.disabled,false);
  assert.ok(feedback.textContent.startsWith("Already in Up Next."));
  let choice=feedback.buttons();
  assert.equal(choice.length,1);assert.equal(choice[0].textContent,"Jump there");
  const target=new El("li");target.dataset.queueId="abc123";target.focusTarget={focus(){target.focused=true}};
  const decoy=new El("li");decoy.dataset.queueId="zzz";rows.push(decoy,target);
  choice[0].click();
  assert.equal(location.hash,"#queuePanel");assert.equal(target.scrolled,undefined);
  hashListener();
  assert.deepEqual(target.scrolled,{block:"center"});assert.equal(target.focused,true);
  assert.equal(decoy.scrolled,undefined);assert.equal(posts.length,1);

  // Playing with no row: "Add anyway" resubmits once without the warning request, under a fresh command id.
  replies.push({message:"Already playing.",duplicate:{id:null,playing:true}});
  add.click();await tick();
  choice=feedback.buttons();
  assert.equal(choice.length,1);assert.equal(choice[0].textContent,"Add anyway");
  replies.push({message:"Added to the queue."});
  choice[0].click();await tick();
  assert.equal(posts[1].warn_duplicate,true);
  assert.equal(posts.length,3);assert.equal("warn_duplicate" in posts[2],false);
  assert.notEqual(posts[2].queue_command_id,posts[1].queue_command_id);
  assert.equal(add.textContent,"Added");assert.equal(feedback.buttons().length,0);

  // The override is single use: a later ordinary add asks to be warned again.
  add.disabled=false;replies.push({message:"Added to the queue."});
  add.click();await tick();
  assert.equal(posts[3].warn_duplicate,true);
})().catch(e=>{console.error(e);process.exit(1)});
"""
    subprocess.run(["node", "-"], input=_DOM + _find_row_script() + checks,
                   text=True, check=True, timeout=30)
