"""Find searches online after a pause in typing and never reads as failed too early (#10772).

The served script runs in Node with a fake clock; the host half runs on a loopback room with a
fake provider. No search leaves this computer.
"""
from __future__ import annotations

import json
import shutil
import socket
import subprocess
import threading
import time

import pytest

import find_extras
from test_portal import PortalRig, decode, login

NODE = pytest.mark.skipif(shutil.which("node") is None, reason="requires Node.js")

HARNESS = r"""
const assert=require("node:assert/strict");
let now=0,timers=[],csrf="room",stalePage=false;
Date.now=()=>now;
globalThis.setTimeout=(fn,ms=0)=>{const id={fn,at:now+ms};timers.push(id);return id};
globalThis.clearTimeout=id=>{timers=timers.filter(t=>t!==id)};
const pass=ms=>{const end=now+ms;for(;;){const next=timers.filter(t=>t.at<=end).sort((a,b)=>a.at-b.at)[0];
  if(!next)break;now=next.at;clearTimeout(next);next.fn()}now=end};
let linkCapabilities={youtube_search:true,magnet_search:true,auto_search:true};
class Box{constructor(){this.textContent="";this.value="";this.hidden=false;this.on={}}
  addEventListener(n,f){(this.on[n]??=[]).push(f)}
  dispatchEvent(e){for(const f of this.on[e.type]||[])f(e)}}
const nodes={},$=id=>nodes[id]??=new Box(),input=$("findInput"),line=$("findOnlineStatus"),library=$("findStatus");
const document={activeElement:input},window=globalThis,off=new Set();
window.addEventListener=()=>{};window.findSourceOff=name=>off.has(name);
const sent=[],states=["magnet","youtube"];
"""
WIRES = r"""
// Each provider script reports its own state; SmartFind's event is what starts one.
for(const name of states){
  const forget=event=>{if(!scFindKeep(name,event))scFindSource(name,"idle")};
  input.on.input.unshift(forget);input.on["sc-find-submit"].unshift(forget);
  input.addEventListener("sc-find-external",event=>{if(off.has(name)||scFindKeep(name,event))return;
    sent.push(name+":"+input.value.trim());scFindSource(name,"searching")});
}
const type=(text,extra={})=>{input.value=text;input.dispatchEvent({type:"input",...extra})};
const smartFind=()=>{input.dispatchEvent(new Event("sc-find-submit"));input.dispatchEvent(new Event("sc-find-external"))};
const both=q=>["magnet:"+q,"youtube:"+q];
"""


def _node(checks: str) -> None:
    from portal_find_online_js import JS

    result = subprocess.run(["node", "-"], input=HARNESS + JS + WIRES + "(async()=>{" + checks
                            + "})().catch(e=>{console.error(e);process.exitCode=1});",
                            text=True, capture_output=True, timeout=30)
    assert result.returncode == 0, result.stderr


@NODE
def test_a_pause_in_typing_sends_only_the_finished_words_once():
    _node("""
type("the");pass(600);type("the mat");pass(600);type("the matrix");pass(900);
assert.deepEqual(sent,[]);assert.equal(line.textContent,"Searching online in a moment…");
pass(200);assert.deepEqual(sent,both("the matrix"));
pass(60000);type("the matrix ");pass(5000);type("the matrix");pass(5000);
assert.deepEqual(sent,both("the matrix"),"the same words are not sent again");
type("the matrix 2");pass(1100);assert.deepEqual(sent.slice(2),both("the matrix 2"));
""")


@NODE
def test_smartfind_is_immediate_and_joins_a_search_already_running():
    _node("""
type("the matrix");smartFind();assert.deepEqual(sent,both("the matrix"));
pass(5000);smartFind();assert.equal(sent.length,2,"a running search is not thrown away");
scFindSource("magnet","done",3);scFindSource("youtube","done",0);
smartFind();assert.equal(sent.length,4,"a finished one is refreshed");
""")


@NODE
@pytest.mark.parametrize("text", [
    "ab", "artist:local", "https://example.invalid/private", "magnet:?xt=urn:btih:example",
    "www.example.invalid", "example.invalid/watch?v=1", "look at example.invalid/abc",
    "name@example.invalid", "/home/someone/film.mkv", "\\\\\\\\nas\\\\films\\\\a.mkv", "a" * 40,
], ids=["short", "filter", "link", "magnet", "www", "bare-link", "link-in-words", "mail", "path", "share", "hash"])
def test_links_paths_and_filters_are_never_sent_by_themselves(text):
    _node(f'type("{text}");pass(9000);assert.deepEqual(sent,[]);')


@NODE
@pytest.mark.parametrize("text", ["AC/DC", "Face/Off", "Mission: Impossible", "1917", "Se7en", "S.W.A.T. 2"])
def test_titles_that_look_unusual_are_searched(text):
    _node(f"type({json.dumps(text)});pass(1100);assert.deepEqual(sent,both({json.dumps(text)}));")


@NODE
def test_a_word_being_composed_waits_until_it_is_finished():
    _node("""
input.dispatchEvent({type:"compositionstart"});type("まとり",{isComposing:true});pass(5000);assert.deepEqual(sent,[]);
input.value="マトリックス";input.dispatchEvent({type:"input",isComposing:true});input.dispatchEvent({type:"compositionend"});
pass(1100);assert.deepEqual(sent,both("マトリックス"));
""")


@NODE
def test_the_host_switch_the_source_pills_and_the_session_are_respected():
    _node("""
linkCapabilities.auto_search=false;type("the matrix");pass(9000);assert.deepEqual(sent,[]);
assert.equal(line.textContent,"Press SmartFind to search online.");
smartFind();assert.deepEqual(sent,both("the matrix"),"the button still searches");sent.length=0;
linkCapabilities.auto_search=true;off.add("youtube");type("other film");pass(1100);
assert.deepEqual(sent,["magnet:other film"]);sent.length=0;
off.add("magnet");type("third film");pass(9000);assert.deepEqual(sent,[]);
assert.match(line.textContent,/switched off in this browser/);
off.clear();csrf="";type("fourth film");pass(9000);assert.deepEqual(sent,[]);
csrf="room";stalePage=true;type("fifth film");pass(9000);assert.deepEqual(sent,[]);
""")


@NODE
def test_only_words_typed_in_the_box_start_a_search():
    _node("""
document.activeElement=null;type("restored words");pass(9000);assert.deepEqual(sent,[]);
assert.equal(line.textContent,"Press SmartFind to search online.");
document.activeElement=input;type("the matrix");document.activeElement=null;input.value="";pass(9000);
assert.deepEqual(sent,[]);
""")


@NODE
def test_the_line_says_what_is_searched_found_and_still_to_do():
    _node("""
type("the matrix");pass(1100);
assert.equal(line.textContent,"Searching magnets and YouTube…");
scFindSource("magnet","done",50);
assert.equal(line.textContent,"Found 50 magnet results. Still searching YouTube…");
scFindSource("youtube","done",1);
assert.equal(line.textContent,"Found 50 magnet results and 1 YouTube result.");
scFindSource("youtube","failed");
assert.equal(line.textContent,"Found 50 magnet results. Search of YouTube did not finish. Press SmartFind to try again.");
scFindSource("magnet","done",0);scFindSource("youtube","done",0);
assert.equal(line.textContent,"Nothing found online. Try another title.");
type("another");scFindSource("youtube","done",2);
assert.equal(line.textContent,"Found 2 YouTube results. Press SmartFind to search magnets too.");
type("");assert.equal(line.hidden,true);
linkCapabilities={youtube_search:true,auto_search:true};type("no magnets");pass(1100);scFindSource("magnet","failed");
assert.equal(line.textContent,"Searching YouTube…","a source this computer lacks is not an unfinished search");
linkCapabilities={auto_search:true};type("no helper");pass(1100);smartFind();scFindSource("magnet","failed");
scFindSource("youtube","idle");library.textContent=scFindNotInLibrary();
assert.equal(line.textContent,"Online search is not available on the SmoothCast computer.");
assert.equal(library.textContent,'No shared library matches "no helper".');
""")


@NODE
def test_no_match_is_said_only_when_nothing_online_is_left():
    _node("""
const quiet="Not in your shared libraries.",none='No shared library matches "the matrix".';
type("the matrix");library.textContent=scFindNotInLibrary();assert.equal(library.textContent,quiet,"not asked yet");
pass(1100);assert.equal(library.textContent,quiet,"running");
scFindSource("magnet","done",50);assert.equal(library.textContent,quiet,"has results");
scFindSource("magnet","done",0);assert.equal(library.textContent,quiet,"YouTube is still running");
scFindSource("youtube","failed");assert.equal(library.textContent,quiet,"YouTube did not finish");
scFindSource("youtube","done",0);assert.equal(library.textContent,none);
library.textContent="3 results";scFindSource("youtube","done",4);
assert.equal(library.textContent,"3 results","another library message is left alone");
""")


@NODE
def test_a_busy_host_is_asked_again_and_a_newer_search_ends_the_wait():
    _node("""
const real=()=>new Promise(setImmediate),wait=async done=>{for(let n=0;n<200&&!done();n++){await real();pass(150)}};
let over=null,job={};
scFindTurn({status:429},job,()=>true).then(v=>over=v);await wait(()=>over!==null);assert.equal(over,true);
let live=true;over=null;scFindTurn({status:429},job,()=>live).then(v=>over=v);live=false;await wait(()=>over!==null);
assert.equal(over,false);
assert.equal(await scFindTurn({status:503},{},()=>true),false,"only a busy answer is repeated");
assert.equal(await scFindTurn({status:429},{turns:8},()=>true),false,"and not for ever");
""")


class _Provider:
    kinds, tools, probe, launcher = frozenset(), {}, None, None

    def __init__(self):
        self.started, self.dropped = threading.Event(), threading.Event()

    def search_available(self):
        return True

    magnet_search_available = search_available

    def _hold(self, cancelled):
        self.started.set()
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            if cancelled():
                self.dropped.set()
                return []
            time.sleep(0.02)
        return []

    def search_youtube(self, value, cancelled):
        return self._hold(cancelled)

    def search_magnets(self, value, cancelled, on_source=None):
        return self._hold(cancelled)


@pytest.fixture()
def room():
    rig = PortalRig()
    rig.server.link_readiness_provider = _Provider()
    yield rig
    rig.close()


@pytest.mark.parametrize("path", ["/api/search/youtube", "/api/search/magnets/stream"], ids=["youtube", "magnets"])
def test_a_search_the_page_dropped_stops_on_the_host(room, path):
    provider = room.server.link_readiness_provider
    _status, data, cookie = login(room)
    body = json.dumps({"q": "the matrix"}).encode()
    with socket.create_connection(("127.0.0.1", room.port), timeout=10) as conn:
        conn.sendall((f"POST {path} HTTP/1.1\r\nHost: {room.host}\r\nOrigin: http://{room.host}\r\n"
                      f"Cookie: {cookie}\r\nX-CSRF-Token: {data['csrf']}\r\nContent-Type: application/json\r\n"
                      f"Content-Length: {len(body)}\r\n\r\n").encode() + body)
        assert provider.started.wait(10)
        assert not provider.dropped.wait(0.5), "a search whose page is waiting must go on"
    assert provider.dropped.wait(5), "the search kept the only slot after its page had gone"


def test_the_room_is_told_about_the_automatic_search_switch(room):
    _status, _data, cookie = login(room)

    def told():
        return decode(room.request("GET", "/api/status", cookie=cookie)[1])["state"]["find_auto_search"]

    assert told() is True
    assert find_extras.Features().save({"auto_search": False})
    assert told() is False
    assert find_extras.Features().save({"auto_search": True})
    assert told() is True
