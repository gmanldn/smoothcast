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
const see=value=>console.log(JSON.stringify(value));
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
const document={activeElement:input,hidden:false},window=globalThis,off=new Set(),location={hash:"#findPanel"};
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
for(const name of states)input.addEventListener("sc-find-resume-"+name,()=>{
  sent.push(name+":"+input.value.trim());scFindSource(name,"searching")});
const type=(text,extra={})=>{input.value=text;input.dispatchEvent({type:"input",...extra})};
const smartFind=()=>{input.dispatchEvent(new Event("sc-find-submit"));input.dispatchEvent(new Event("sc-find-external"))};
"""


def _node(steps: str) -> list:
    """Run ``steps`` against the served script; return every value they pass to ``see``, in order."""
    from portal_find_online_js import JS

    result = subprocess.run(["node", "-"], input=HARNESS + JS + WIRES + "(async()=>{" + steps
                            + "})().catch(e=>{console.error(e);process.exitCode=1});",
                            text=True, capture_output=True, timeout=30)
    assert result.returncode == 0, result.stderr
    return [json.loads(shown) for shown in result.stdout.splitlines()]


def _both(words: str) -> list[str]:
    return [f"magnet:{words}", f"youtube:{words}"]


@NODE
def test_a_pause_in_typing_sends_only_the_finished_words_once():
    typing, waiting, paused, same_words, changed = _node("""
type("the");pass(600);type("the mat");pass(600);type("the matrix");pass(900);see(sent);see(line.textContent);
pass(200);see(sent);
pass(60000);type("the matrix ");pass(5000);type("the matrix");pass(5000);see(sent);
type("the matrix 2");pass(1100);see(sent);
""")
    assert typing == [] and waiting == "Searching online in a moment…"
    assert paused == _both("the matrix")
    assert same_words == _both("the matrix"), "the same words are not sent again"
    assert changed == _both("the matrix") + _both("the matrix 2")


@NODE
def test_smartfind_is_immediate_and_takes_over_a_search_that_started_by_itself():
    at_once, pressed_again, refreshed = _node("""
type("the matrix");smartFind();see(sent);
pass(5000);smartFind();see(sent);
scFindSource("magnet","done",3);scFindSource("youtube","done",0);smartFind();see(sent);
""")
    assert at_once == _both("the matrix")
    assert pressed_again == _both("the matrix") * 2, "a second press starts afresh, as it always has"
    assert refreshed == _both("the matrix") * 3, "a finished one is refreshed"

    by_itself, taken_over, afresh = _node("""
type("the matrix");pass(1100);see(sent);smartFind();see(sent);smartFind();see(sent);
""")
    assert by_itself == _both("the matrix")
    assert taken_over == _both("the matrix"), "the search that had just started is not thrown away"
    assert afresh == _both("the matrix") * 2


@NODE
@pytest.mark.parametrize("text", [
    "ab", "artist:local", "https://example.invalid/private", "magnet:?xt=urn:btih:example",
    "www.example.invalid", "example.invalid/watch?v=1", "look at example.invalid/abc",
    "name@example.invalid", "/home/someone/film.mkv", r"\\nas\films\a.mkv", "a" * 40,
], ids=["short", "filter", "link", "magnet", "www", "bare-link", "link-in-words", "mail", "path", "share", "hash"])
def test_links_paths_and_filters_are_never_sent_by_themselves(text):
    # A title typed afterwards is sent, so silence was the rule at work and not a script that stopped.
    typed, sent, later = _node(f"type({json.dumps(text)});pass(9000);see(input.value);see(sent);"
                               'type("the matrix");pass(1100);see(sent);')
    assert typed == text
    assert sent == []
    assert later == _both("the matrix")


@NODE
@pytest.mark.parametrize("text", ["AC/DC", "Face/Off", "Mission: Impossible", "1917", "Se7en", "S.W.A.T. 2"])
def test_titles_that_look_unusual_are_searched(text):
    assert _node(f"type({json.dumps(text)});pass(1100);see(sent);") == [_both(text)]


@NODE
def test_a_word_being_composed_waits_until_it_is_finished():
    composing, finished = _node("""
input.dispatchEvent({type:"compositionstart"});type("まとり",{isComposing:true});pass(5000);see(sent);
input.value="マトリックス";input.dispatchEvent({type:"input",isComposing:true});input.dispatchEvent({type:"compositionend"});
pass(1100);see(sent);
""")
    assert composing == []
    assert finished == _both("マトリックス")


@NODE
def test_the_host_switch_the_source_pills_and_the_session_are_respected():
    switched_off, hint, button, one_source, no_source, why, signed_out, old_page = _node("""
const taken=()=>see(sent.splice(0));
linkCapabilities.auto_search=false;type("the matrix");pass(9000);taken();see(line.textContent);
smartFind();taken();
linkCapabilities.auto_search=true;off.add("youtube");type("other film");pass(1100);taken();
off.add("magnet");type("third film");pass(9000);taken();see(line.textContent);
off.clear();csrf="";type("fourth film");pass(9000);taken();
csrf="room";stalePage=true;type("fifth film");pass(9000);taken();
""")
    assert switched_off == [] and hint == "Press SmartFind to search online."
    assert button == _both("the matrix"), "the button still searches"
    assert one_source == ["magnet:other film"]
    assert no_source == [] and "switched off in this browser" in why
    assert signed_out == [] and old_page == []


@NODE
def test_only_words_typed_in_the_box_start_a_search():
    restored, hint, cleared, typed = _node("""
document.activeElement=null;type("restored words");pass(9000);see(sent);see(line.textContent);
document.activeElement=input;type("the matrix");document.activeElement=null;input.value="";pass(9000);see(sent);
document.activeElement=input;type("the matrix");pass(1100);see(sent);
""")
    assert restored == [] and hint == "Press SmartFind to search online."
    assert cleared == []
    assert typed == _both("the matrix")


@NODE
def test_the_line_says_what_is_searched_found_and_still_to_do():
    *lines, hidden, lacking, unavailable, library = _node("""
const tell=(name,state,count)=>{scFindSource(name,state,count);see(line.textContent)};
type("the matrix");pass(1100);see(line.textContent);
tell("magnet","done",50);tell("youtube","done",1);tell("youtube","failed");
scFindSource("magnet","done",0);tell("youtube","done",0);
type("another");tell("youtube","done",2);
type("");see(line.hidden);
linkCapabilities={youtube_search:true,auto_search:true};type("no magnets");pass(1100);tell("magnet","failed");
linkCapabilities={auto_search:true};type("no helper");pass(1100);smartFind();scFindSource("magnet","failed");
tell("youtube","idle");library.textContent=scFindNotInLibrary();see(library.textContent);
""")
    assert lines == [
        "Searching magnets and YouTube…",
        "Found 50 magnet results. Still searching YouTube…",
        "Found 50 magnet results and 1 YouTube result.",
        "Found 50 magnet results. Search of YouTube did not finish. Press SmartFind to try again.",
        "Nothing found online. Try another title.",
        "Found 2 YouTube results. Press SmartFind to search magnets too.",
    ]
    assert hidden is True, "an empty box needs no line"
    assert lacking == "Searching YouTube…", "a source this computer lacks is not an unfinished search"
    assert unavailable == "Online search is not available on the SmoothCast computer."
    assert library == 'No shared library matches "no helper".'


@NODE
def test_no_match_is_said_only_when_nothing_online_is_left():
    *early, over, other = _node("""
const tell=(name,state,count)=>{scFindSource(name,state,count);see(library.textContent)};
type("the matrix");library.textContent=scFindNotInLibrary();see(library.textContent);
pass(1100);see(library.textContent);
tell("magnet","done",50);tell("magnet","done",0);tell("youtube","failed");tell("youtube","done",0);
library.textContent="3 results";tell("youtube","done",4);
""")
    # Not asked yet, running, with results, YouTube still running, YouTube not finished.
    assert early == ["Not in your shared libraries."] * 5
    assert over == 'No shared library matches "the matrix".'
    assert other == "3 results", "another library message is left alone"


@NODE
def test_a_busy_host_is_asked_again_and_a_newer_search_ends_the_wait():
    free, waited, newer, other_error, too_often = _node("""
const real=()=>new Promise(setImmediate),wait=async done=>{for(let n=0;n<200&&!done();n++){await real();pass(150)}};
let over=null,job={};const began=now;
scFindTurn({status:429},job,()=>true).then(v=>over=v);await wait(()=>over!==null);see(over);see(now-began);
let live=true;over=null;scFindTurn({status:429},job,()=>live).then(v=>over=v);live=false;await wait(()=>over!==null);see(over);
see(await scFindTurn({status:503},{},()=>true));
see(await scFindTurn({status:429},{turns:8},()=>true));
""")
    assert free is True and waited >= 1500, "it asks again, after a pause"
    assert newer is False
    assert other_error is False, "only a busy answer is repeated"
    assert too_often is False, "and not for ever"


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


@NODE
def test_interrupted_online_search_retries_once_after_authenticated_reconnect():
    offline, before, resumed, after, library = _node("""
type("open film");smartFind();scFindSource("youtube","done",2);
let restored=0;window.scFindLibraryRecovered=()=>restored++;
scFindConnection(false);scFindSource("magnet","failed");see(line.textContent);
pass(60000);see(sent);
scFindConnection(true);pass(1);see(sent);
scFindSource("magnet","failed");scFindConnection(true);pass(60000);see(sent);
see(restored);
""")
    assert "reconnecting" in offline
    assert before == _both("open film")
    assert resumed == before + ["magnet:open film"]
    assert after == resumed
    assert library == 1


@NODE
def test_reconnect_does_not_replay_changed_query_or_session_or_disabled_source():
    changed, session, disabled = _node("""
type("open film");smartFind();scFindConnection(false);scFindSource("magnet","failed");
type("new words");document.activeElement=null;scFindConnection(true);pass(2000);see(sent);
type("new words");smartFind();scFindConnection(false);scFindSource("magnet","failed");
csrf="next-room";scFindConnection(true);pass(2000);see(sent);
smartFind();scFindConnection(false);scFindSource("magnet","failed");off.add("magnet");
scFindConnection(true);pass(2000);see(sent);
""")
    assert changed == _both("open film")
    assert session == changed + _both("new words")
    assert disabled == session + _both("new words")


@NODE
def test_after_a_restart_an_interrupted_search_goes_on_once_under_the_new_token():
    """#10860: the sign-in is kept but its token is new. One search for each source, whoever notices first."""
    away, back, later, quiet = _node("""
let library=0;window.scFindLibraryRecovered=()=>library++;
type("open film");smartFind();scFindConnection(false);scFindSource("magnet","failed");  // YouTube never answered
csrf="";scFindPaint();see(line.textContent);
csrf="next";scFindSessionMoved("room","next");pass(60000);see(sent);
scFindConnection(true);scFindConnection(true);pass(1);see(sent);
scFindSource("magnet","failed");scFindSource("youtube","done",1);scFindConnection(true);pass(60000);see([sent.length,library]);
""")
    assert away == ""
    assert back == _both("open film"), "not before the room is back"
    assert later == _both("open film") * 2
    assert quiet == [4, 1]


@NODE
def test_a_search_that_rejoined_by_itself_is_not_repeated_by_the_reconnect():
    by_itself, finished, refused = _node("""
type("open film");smartFind();scFindSource("youtube","done",2);
csrf="next";scFindSessionMoved("room","next");
sent.push("magnet:itself");scFindSource("magnet","searching");      // #8802: its own script asks again first
pass(60000);scFindConnection(false);scFindConnection(true);pass(60000);see(sent);
scFindSource("magnet","done",1);scFindConnection(true);pass(60000);see(sent.length);
smartFind();const before=sent.length;scFindSource("magnet","failed");pass(60000);see(sent.length-before);
""")
    assert by_itself == [*_both("open film"), "magnet:itself"]
    assert finished == 3 and refused == 0, "an ordinary failure is not repeated"


@NODE
def test_without_a_disconnect_the_new_token_still_repeats_once():
    once, changed = _node("""
type("open film");smartFind();csrf="next";scFindSessionMoved("room","next");pass(60000);see(sent);
csrf="third";scFindSessionMoved("next","third");type("new words");document.activeElement=null;pass(60000);see(sent);
""")
    assert once == _both("open film") * 2
    assert changed[:4] == once and not [words for words in changed[4:] if words.endswith("open film")]


@NODE
def test_a_page_that_an_update_left_open_does_not_wait_for_the_room():
    held, typed, back = _node("""
type("open film");smartFind();scFindConnection(false);scFindSource("magnet","failed");scFindSource("youtube","failed");
stalePage=true;window.scKeptPage=()=>true;
for(const name of states)scFindSource(name,"idle");
see(line.textContent);
type("new words");pass(1100);see(sent);
scFindConnection(true);pass(60000);see(sent);
""")
    assert "reconnecting" not in held
    assert typed == _both("open film") + _both("new words")
    assert back == typed, "only one of the two ways back searches"
