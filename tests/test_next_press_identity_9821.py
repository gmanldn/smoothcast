"""A Next/Previous press moves only from the item the page was showing (#9821)."""
from __future__ import annotations

import json
import shutil
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

import headless_owner
import headless_portal as hp
import portal_page_js
from test_headless_owner import FakeReceiver


def _playing(tmp_path, at=0):
    h = hp.HeadlessPortalHost(headless_owner.HeadlessOwner(port=FakeReceiver()), cfg={},
                              save=lambda cfg: None)
    h._enqueue([str(tmp_path / f"{name}.wav") for name in "abcd"])
    h._portal_queue_action("queue_play", {"id": h._portal_queue_status()[at]["id"]})
    assert h.owner._load_idle.wait(5)
    return h


def _press(h, action, **body):
    reply = h._portal_handle(action, body)
    assert h.owner._load_idle.wait(5)
    return reply


def _on(h):
    return Path(h.now_playing).name[0]  # native separators: "\\" on Windows


@pytest.mark.parametrize("action,start,once,twice", [("next", 0, "b", "c"), ("previous", 3, "c", "b")])
def test_two_presses_from_the_same_screen_move_once(tmp_path, action, start, once, twice):
    h = _playing(tmp_path, start)
    shown = h.status()["queue_playing_id"]
    _press(h, action, current_id=shown)
    reply = _press(h, action, current_id=shown)  # held second click, or the other browser
    assert _on(h) == once and "Already" in reply
    _press(h, action, current_id=h.status()["queue_playing_id"])  # the page has caught up
    assert _on(h) == twice


def test_an_old_page_without_the_field_still_moves_every_press(tmp_path):
    h = _playing(tmp_path)
    _press(h, "next")
    _press(h, "next")
    assert _on(h) == "c"


def test_playing_item_removed_from_up_next_still_moves_only_once(tmp_path):
    h = _playing(tmp_path)
    assert h._remove_queue(0, expected_revision=h._portal_observe_queue())
    assert h.status()["queue_playing_id"] is None
    _press(h, "next", current_id="")
    _press(h, "next", current_id="")
    assert _on(h) == "b"


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
def test_the_page_sends_what_it_showed_when_pressed():
    source = portal_page_js.JS
    start = source.index("async function act(action,value,extra={})")
    act = source[start:source.index('window.addEventListener("sc-play-to-device"', start)]
    script = """
const pendingControls=new Map(),requests=[];
let csrf="s",stalePage=false,busy=false,statusFailures=0,roomUnconfirmed=false,rateDelayUntil=0,queueRevision=1,transportRollback=null;
let shortcutState={active:true,queue_playing_id:"a"};
const window={},statusRequest=null,pendingQueueAnnouncement=null;
const showError=()=>{},optimisticTransport=()=>{},rollbackTransport=()=>{},refresh=()=>{};
let release;
const post=(url,body)=>{requests.push(body);return new Promise(done=>{release=()=>done({})})};
""" + act + """
(async()=>{
  const tick=()=>new Promise(done=>setImmediate(done));
  act("next");act("next");                       // second click is held
  shortcutState={active:true,queue_playing_id:"b"}; // status arrives before it is sent
  release();await tick();release();await tick();
  act("previous");release();await tick();        // deliberate press on the updated page
  shortcutState=null;act("next");release();await tick();
  console.log(JSON.stringify(requests));
})();
"""
    out = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=20, check=True)
    assert json.loads(out.stdout) == [
        {"action": "next", "current_id": "a"}, {"action": "next", "current_id": "a"},
        {"action": "previous", "current_id": "b"}, {"action": "next"}]


def test_two_browsers_at_once_through_the_owner_queue_move_once(tmp_path):
    served = hp.HostedPortal(_playing(tmp_path), ("127.0.0.1", 0), "246810")
    try:
        run = served.host.dispatch(served.scheduler)
        shown = served.host.status()["queue_playing_id"]
        with ThreadPoolExecutor(2) as browsers:  # no wait for the LOAD between them
            replies = list(browsers.map(lambda _: run("next", {"current_id": shown}), range(2)))
        assert served.host.owner._load_idle.wait(5)
        assert _on(served.host) == "b" and sum("Already" in reply for reply in replies) == 1
    finally:
        served.close()
