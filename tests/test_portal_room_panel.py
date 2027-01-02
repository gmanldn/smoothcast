"""Room panel (#708): renamed, beside Up Next, auto-refreshing cards, survey slot."""
import shutil
import subprocess

import pytest

import portal
import portal_page_css
import ui_tokens
from test_portal_pane_contract import room_nav_links

HTML = portal._HTML
SCRIPT = HTML.split("<script>", 1)[1].split("</script>", 1)[0]


def _node(source):
    if not shutil.which("node"):
        pytest.skip("Node.js required")
    subprocess.run(["node", "-"], input=source, check=True, text=True, timeout=30)


def test_people_label_is_room_everywhere_guests_look():
    panel = HTML[HTML.index('<section id="peoplePanel"'):HTML.index('<section id="advancedPanel"')]
    assert '<h2 id="peopleHeading" class="pane-title" tabindex="-1">Room</h2>' in panel
    assert "People in the room" not in HTML and "Participants" not in panel
    nav = room_nav_links(ui_tokens.web_room_nav_html())
    assert [label for attrs, label, _ in nav if attrs.get("href") == "#peoplePanel"] == ["Room"]
    assert '<option value="people">Room</option>' in HTML


def test_survey_slot_is_an_empty_documented_container_inside_room():
    panel = HTML[HTML.index('<section id="peoplePanel"'):HTML.index('<section id="advancedPanel"')]
    assert '<div id="roomSurvey" class="room-survey" data-owner="site-survey"></div>' in panel
    assert "lane T" in panel and ".room-survey:empty{display:none}" in portal_page_css.CSS


def test_room_and_queue_stay_exclusive_on_wide_screens_and_no_extra_poll():
    # #3999 (owner): only the selected pane shows at every width; the desktop Queue/Room
    # co-display (#3956) is superseded.
    css = portal_page_css.CSS
    assert '#dashboard[data-room-blade="queuePanel"]>:not(nav):not(#errorDash):not(#queuePanel)' in css
    assert '#dashboard[data-room-blade="peoplePanel"]>:not(nav):not(#errorDash):not(#peoplePanel)' in css
    assert "{display:none!important}" in css
    # No rule may single out the other pane inside a Queue or Room blade (that was the co-display).
    assert '[data-room-blade="queuePanel"]>#peoplePanel' not in css
    assert '[data-room-blade="peoplePanel"]>#queuePanel' not in css
    # Auto-refresh rides the one status poll / SSE render: the Room code owns no timer.
    block = SCRIPT[SCRIPT.index("function renderRoomPanel("):SCRIPT.index("function renderRoom(room)")]
    assert "setInterval" not in block and "setTimeout" not in block and "fetch(" not in block


def test_server_marks_host_role_without_addresses():
    source = open(portal.__file__, encoding="utf-8").read()
    assert "host_participant_ids" in source
    assert source.count('person["host"] = person.get("id") in host_ids') == 1


HARNESS = r"""
const assert=require("node:assert/strict");
class Node{constructor(tag){this.tag=tag;this.children=[];this.dataset={};this.style={};this._text="";this.className="";this.hidden=false;this.attrs={};
  const self=this;this.classList={toggle:(c,on)=>{const s=new Set(self.className.split(" ").filter(Boolean));on?s.add(c):s.delete(c);self.className=[...s].join(" ")}}}
  get textContent(){return this._text}set textContent(v){this._text=v}
  get lastChild(){return this.children[this.children.length-1]}
  get parent(){return this._parent}
  append(...n){for(const c of n){c._parent=this;this.children.push(c)}}
  setAttribute(k,v){this.attrs[k]=v}
  insertBefore(n,b){const i=this.children.indexOf(n);if(i>=0)this.children.splice(i,1);n._parent=this;this.children.splice(b?this.children.indexOf(b):this.children.length,0,n)}
  remove(){const p=this._parent;if(p)p.children.splice(p.children.indexOf(this),1);this._parent=null}}
const nodes={};for(const id of ["people","peopleEmpty","roomRecent","roomRecentEmpty","roomLive","peoplePanel"])nodes[id]=new Node(id);
const $=id=>nodes[id];
const document={createElement:t=>new Node(t)};
const window=globalThis;  // as in a browser; Find's own script adds scFindConnection to it later
const initials=n=>n[0].toUpperCase(),describe=e=>"event "+e.seq,ago=()=>"just now";
let lastRoomStatusAt=0,rateDelayUntil=0;
"""


def test_room_cards_render_patch_in_place_and_go_stale_honestly():
    start = SCRIPT.index("const roomCards=new Map()")
    end = SCRIPT.index("function renderRoom(room){")
    scenario = r"""
const now=Date.now()/1000;
const room={me:{id:"a"},participants:[
 {id:"a",name:"Ann",color:"#123",online:true,host:true},
 {id:"b",name:"Ben",color:"#456",online:true,host:false},
 {id:"c",name:"Cy",color:"#789",online:false,host:false}],
 activity:[{seq:1,type:"action",actor:"b",at:now-5,data:{action:"queue_add_key"}},
           {seq:2,type:"action",actor:"a",at:now-5,data:{action:"seek"}},
           {seq:3,type:"action",actor:"c",at:now-5,data:{action:"seek"}}]};
renderRoomPanel(room);
const cards=nodes.people.children;
assert.equal(cards.length,3);
const f=i=>cards[i]._p;
assert.equal(f(0).name.textContent,"Ann (you)");assert.equal(f(0).role.textContent,"Host");
assert.equal(f(1).role.textContent,"Guest");
assert.equal(f(1).hint.textContent,"Adding to Up Next");
assert.equal(f(0).hint.textContent,"Active just now");
assert.equal(f(2).hint.textContent,"Away");assert.match(f(2).state.textContent,/Away/);
// #3982: spoken presence sits beside the coloured dot, so its text never sits on the dot's fill.
cards.forEach(c=>{assert.equal(c._p.dot.children.length,0);assert.equal(c._p.state.parent,c)});
assert.equal(nodes.roomLive.textContent,"Live");assert.equal(nodes.peopleEmpty.hidden,true);
// A second render reuses the very same card nodes (no flicker, focus survives).
const before=[...cards];
renderRoomPanel(room);
assert.deepEqual(nodes.people.children,before);
// Someone leaves, someone joins: only changed cards move.
room.participants=[room.participants[0],{id:"d",name:"Di",color:"#abc",online:true,host:false}];
renderRoomPanel(room);
assert.equal(nodes.people.children.length,2);assert.equal(nodes.people.children[0],before[0]);
// Alone: honest empty state.
room.participants=[room.participants[0]];renderRoomPanel(room);
assert.equal(nodes.peopleEmpty.hidden,false);
// Connection loss keeps the roster and says so. Find hears of it too (#10877).
const findHeard=[];window.scFindConnection=live=>findHeard.push(live);
lastRoomStatusAt=Date.now();
setRoomLive(false);
assert.deepEqual(findHeard,[false]);
assert.match(nodes.roomLive.textContent,/^Reconnecting\. Showing the room as it was at /);
assert.ok(nodes.peoplePanel.className.includes("is-stale"));assert.equal(nodes.people.children.length,1);
setRoomLive(false,"busy");assert.match(nodes.roomLive.textContent,/^Updates are busy/);
assert.deepEqual(findHeard,[false],"a busy room is not a lost connection");
renderRoomPanel(room);assert.deepEqual(findHeard,[false,true]);assert.equal(nodes.roomLive.textContent,"Live");assert.ok(!nodes.peoplePanel.className.includes("is-stale"));
// Privacy: nothing but name, colour, role and presence reaches the DOM.
assert.ok(!JSON.stringify(nodes.people.children.map(c=>c._text)).match(/\d+\.\d+\.\d+/));
"""
    _node(HARNESS + SCRIPT[start:end] + scenario)
