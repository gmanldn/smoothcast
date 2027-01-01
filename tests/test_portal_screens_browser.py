"""Headless browser-screen DOM stability and command targeting, no GTK/TV."""
from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import portal_screen_page


@pytest.mark.skipif(not shutil.which("node"), reason="requires Node.js")
def test_status_refresh_preserves_screen_controls_and_uses_latest_state():
    """Polling must not interrupt selection, focus, or receiver-specific commands."""
    panel = portal_screen_page.panel_html()
    script = panel.split("<script>", 1)[1].split("</script>", 1)[0]
    harness = r"""
const assert=require("node:assert/strict");
class FakeNode {
  constructor(tag){
    this.tagName=tag.toUpperCase();this.children=[];this.dataset={};this.listeners={};
    this.hidden=false;this.value="";this.className="";this.textContent="";
    this.parentElement=null;this.attrs={};
  }
  append(...items){for(const item of items){item.remove();item.parentElement=this;this.children.push(item)}}
  replaceChildren(...items){
    for(const item of this.children)item.parentElement=null;
    this.children=[];this.append(...items);
  }
  insertBefore(node,reference){
    node.remove();
    let index=reference?this.children.indexOf(reference):this.children.length;
    if(index<0)index=this.children.length;
    this.children.splice(index,0,node);node.parentElement=this;
  }
  remove(){
    if(this.parentElement){
      const children=this.parentElement.children,index=children.indexOf(this);
      if(index>=0)children.splice(index,1);
      this.parentElement=null;
    }
  }
  setAttribute(name,value){this.attrs[name]=value}
  addEventListener(name,handler){this.listeners[name]=handler}
  get firstElementChild(){return this.children[0]||null}
  get previousElementSibling(){
    if(!this.parentElement)return null;
    const index=this.parentElement.children.indexOf(this);
    return this.parentElement.children[index-1]||null;
  }
  contains(node){for(let cursor=node;cursor;cursor=cursor.parentElement)if(cursor===this)return true;return false}
  focus(){document.activeElement=this}
  after(node){
    if(!this.parentElement)return;
    const index=this.parentElement.children.indexOf(this);
    this.parentElement.insertBefore(node,this.parentElement.children[index+1]||null);
  }
}
const list=new FakeNode("ul"),panelNode=new FakeNode("section"),heading=new FakeNode("h2");
const queuePanel=new FakeNode("section");queuePanel.after=()=>{};
const elements={
  screensList:list,screensPanel:panelNode,screensCount:new FakeNode("span"),
  screensMsg:new FakeNode("p"),dashboard:new FakeNode("div"),
  queuePanel,screensPanelHeading:heading
};
const document={
  activeElement:null,getElementById:id=>elements[id]||null,
  createElement:tag=>new FakeNode(tag)
};
const window={};let csrf="session-fixture";
const setInterval=()=>{};let timerId=0;const timers=new Map();
const setTimeout=(fn,ms)=>{timers.set(++timerId,{fn,ms});return timerId};
const clearTimeout=id=>timers.delete(id);
class AbortController{constructor(){this.signal={aborted:false}}abort(){this.signal.aborted=true}}
function expire(){const entry=[...timers].find(([,t])=>t.ms===8000);assert.ok(entry);timers.delete(entry[0]);entry[1].fn()}
const requests=[];
let fetch=async(url,options)=>{
  requests.push({url,body:JSON.parse(options.body)});
  return {ok:true,json:async()=>({})};
};
"""
    scenario = r"""
(async()=>{
const one={id:"screen-1",name:"Kitchen",ready:true,video:false,
  state:"paused",item:"track",title:"First",position:0,duration:60};
window.scRenderScreens({screens:[one],queue:[{id:"track",title:"First"}]});
const row=list.children[0],pick=row.children[1].children[0];
const play=row.children[1].children[1],toggle=row.children[1].children[2];
pick.value="track";pick.listeners.change();pick.focus();
assert.equal(play.disabled,false);
window.scRenderScreens({screens:[{...one,state:"playing",title:"Changed",position:12}],
  queue:[{id:"track",title:"First"}]});
assert.equal(list.children[0],row,"poll must preserve row identity");
assert.equal(row.children[1].children[0],pick,"poll must preserve select identity");
assert.equal(row.children[1].children[1],play,"poll must preserve button identity");
assert.equal(document.activeElement,pick,"poll must not steal keyboard focus");
assert.equal(toggle.textContent,"Pause");
assert.match(row.children[0].children[1].textContent,/Changed/);
window.scRenderScreens({screens:[{...one,ready:false}],queue:[{id:"track",title:"First"}]});
assert.equal(play.disabled,true);
assert.equal(toggle.disabled,true);
assert.equal(document.activeElement,pick);
window.scRenderScreens({screens:[one],queue:[{id:"track",title:"First"}]});
toggle.listeners.click();
assert.equal(requests.at(-1).body.action,"resume","handler must use the latest state");
for(let i=0;i<16;i++)await Promise.resolve();
window.scRenderScreens({screens:[{...one,state:"playing"}],
  queue:[{id:"track",title:"First"}]});
toggle.listeners.click();
assert.equal(requests.at(-1).body.action,"pause","handler must not capture a stale state");
for(let i=0;i<16;i++)await Promise.resolve();
window.scRenderScreens({screens:[{...one,state:"playing"}],queue:[]});
assert.equal(list.children[0],row,"queue changes must retain the screen row");
assert.equal(pick.value,"");
assert.equal(play.disabled,true,"removed queue item must not be playable");
assert.equal(document.activeElement,pick);
const second={...one,id:"screen-2",name:"Study"};
window.scRenderScreens({screens:[one,second],queue:[]});
const secondRow=list.children[1];
const nativeInsert=list.insertBefore.bind(list);
list.insertBefore=(node,reference)=>{
  nativeInsert(node,reference);
  document.activeElement=null; // Simulate browsers that blur controls on node moves.
};
window.scRenderScreens({screens:[second,one],queue:[]});
assert.equal(list.children[0],secondRow);
assert.equal(list.children[1],row);
assert.equal(document.activeElement,pick,"reordering must recover focused control");
list.insertBefore=nativeInsert;
toggle.focus();
window.scRenderScreens({screens:[],queue:[]});
assert.equal(document.activeElement,heading,"disconnected focused screen returns to heading");
assert.equal(list.children[0].textContent,"No screens yet. Open the screen page on a TV, tablet or laptop to add one.");
window.scRenderScreens({screens:[one],queue:[{id:"track",title:"First"}]});
const liveRow=list.children[0],buttons=liveRow.children[1].children;
const select=buttons[0],livePlay=buttons[1],liveToggle=buttons[2];
select.value="track";select.listeners.change();
const pending=[],before=requests.length;
fetch=(url,options)=>new Promise(resolve=>{
  requests.push({url,body:JSON.parse(options.body),signal:options.signal});
  pending.push(resolve);
});
liveToggle.listeners.click();livePlay.listeners.click();liveToggle.listeners.click();
assert.equal(requests.length,before+1,"duplicate taps must be coalesced");
assert.equal(liveRow.attrs["aria-busy"],"true");
assert.equal(livePlay.attrs["aria-disabled"],"true");
window.scRenderScreens({screens:[one],queue:[{id:"track",title:"First"}]});
assert.equal(livePlay.attrs["aria-disabled"],"true","poll must not unlock pending commands");
const other={...one,id:"screen-2",name:"Study"};
window.scRenderScreens({screens:[one,other],queue:[{id:"track",title:"First"}]});
const otherRow=list.children[1],otherToggle=otherRow.children[1].children[2];
otherToggle.listeners.click();
assert.equal(requests.length,before+2,"another screen must not be blocked");
assert.equal(otherRow.attrs["aria-busy"],"true");
pending[0]({ok:true,json:async()=>({})});
for(let i=0;i<16;i++)await Promise.resolve();
assert.equal(liveRow.attrs["aria-busy"],"false");
assert.equal(livePlay.attrs["aria-disabled"],"false");
assert.equal(otherRow.attrs["aria-busy"],"true","other screen still waiting");
otherToggle.listeners.click();
assert.equal(requests.length,before+2,"duplicate on second screen suppressed");
pending[1]({ok:true,json:async()=>({})});
for(let i=0;i<16;i++)await Promise.resolve();
assert.equal(otherRow.attrs["aria-busy"],"false");
liveToggle.listeners.click();
assert.equal(requests.length,before+3);
csrf="replacement";
elements.screensMsg.textContent="New room";
pending[2]({ok:true,json:async()=>({})});
for(let i=0;i<16;i++)await Promise.resolve();
assert.equal(elements.screensMsg.textContent,"New room");
assert.equal(timers.size,0,"completed commands must clear deadline");
liveToggle.listeners.click();
const timed=requests.length-1;
assert.equal(liveRow.attrs["aria-busy"],"true");
expire();
for(let i=0;i<16;i++)await Promise.resolve();
assert.equal(requests[timed].signal.aborted,true);
assert.equal(liveRow.attrs["aria-busy"],"false");
assert.match(elements.screensMsg.textContent,/No confirmation from Kitchen/);
assert.equal(requests.length,timed+1,"never replay a timed-out mutation");
liveToggle.listeners.click();
const newer=requests.length-1;
pending.at(-2)({ok:true,json:async()=>({})});
for(let i=0;i<16;i++)await Promise.resolve();
assert.equal(liveRow.attrs["aria-busy"],"true","late reply cannot unlock newer command");
assert.match(elements.screensMsg.textContent,/Sending command to Kitchen/);
pending.at(-1)({ok:true,json:()=>new Promise(()=>{})});
for(let i=0;i<16;i++)await Promise.resolve();
expire();
for(let i=0;i<16;i++)await Promise.resolve();
assert.equal(requests[newer].signal.aborted,true,"body stall bounded too");
assert.equal(liveRow.attrs["aria-busy"],"false");
window.scRenderScreens({screens:[{...one,ready:false}],queue:[{id:"track",title:"First"}]});
assert.equal(liveToggle.attrs["aria-disabled"],"true","unavailable remains accessible as disabled");
assert.equal(timers.size,0);
})().catch(error=>{console.error(error);process.exitCode=1});
"""
    subprocess.run(
        ["node", "-"], input=harness + script + scenario,
        check=True, text=True, timeout=12,
    )


@pytest.mark.skipif(not shutil.which("node"), reason="requires Node.js")
def test_screen_start_failure_is_retryable_and_shortcuts_respect_input():
    """Registration failure cannot strand the screen or start polling prematurely."""
    html = portal_screen_page.screen_page().decode()
    script = html.split("<script>", 1)[1].split("</script>", 1)[0]
    harness = r"""
const nodes=new Map();
function node(id){
  if(!nodes.has(id))nodes.set(id,{hidden:true,disabled:false,value:"",textContent:"",listeners:{},
    classList:{add(){},remove(){},toggle(){}},style:{},addEventListener(k,fn){this.listeners[k]=fn},
    canPlayType(){return "maybe"}});
  return nodes.get(id);
}
let fullscreens=0,beats=0;
const document={getElementById:node,createElement:node,listeners:{},hidden:false,
  addEventListener(k,fn){this.listeners[k]=fn},
  documentElement:{requestFullscreen(){fullscreens++;return Promise.resolve()}}};
const location={host:"127.0.0.1"};
const navigator={},window={addEventListener(){}};
const localStorage={getItem(){return ""},setItem(){}},sessionStorage=localStorage;
const setInterval=()=>{beats++},timers=new Map();let timerId=0;
const setTimeout=(fn,ms)=>{timers.set(++timerId,{fn,ms});return timerId};
const clearTimeout=id=>timers.delete(id);
function expire(ms){const match=[...timers].find(([,t])=>t.ms===ms);if(!match)throw Error("No timer "+ms);timers.delete(match[0]);match[1].fn()}
class AbortController {constructor(){this.signal={aborted:false}}abort(){this.signal.aborted=true}}
const requests=[],pending=[];
const fetch=(url,options)=>new Promise((resolve,reject)=>{
  requests.push({url,options});pending.push({resolve,reject});
});
function check(ok,msg){if(!ok)throw Error(msg)}
const response=(status,data)=>({ok:status<400,status,json:async()=>data});
const event={preventDefault(){}};
"""
    scenario = r"""
(async()=>{
  node("name").value="Office";node("pin").value="123456";
  const login1=login(event),login2=login(event);
  check(requests.length===1,"duplicate join");check(node("loginSubmit").disabled,"join busy");
  pending[0].resolve(response(200,{csrf:"test"}));await Promise.all([login1,login2]);
  check(!node("startView").hidden,"start visible");
  const start1=begin(),start2=begin();
  check(requests.length===2,"duplicate start");check(node("startButton").disabled,"start busy");
  check(!started&&beats===0,"premature start");
  pending[1].reject(Error("network"));await Promise.all([start1,start2]);
  check(!started&&!node("startView").hidden&&node("slate").hidden,"failed start must remain retryable");
  check(!node("startButton").disabled&&node("startError").textContent.includes("try again"),"retry guidance");
  const retry=begin();pending[2].resolve(response(401,{}));await retry;
  check(!node("loginView").hidden&&!started&&beats===0,"expired registration needs login");
  const login3=login(event);pending[3].resolve(response(200,{csrf:"new"}));await login3;
  const success=begin();pending[4].resolve(response(200,{screen:{id:"s",name:"Office",seq:0,play_seq:0}}));await success;
  check(started&&!node("slate").hidden&&beats===1,"successful registration starts heartbeat");
  check(requests.length===6&&requests[5].url.includes("/poll?"),"poll only after success");
  const key=(target,extra={})=>document.listeners.keydown({key:"f",target,preventDefault(){},...extra});
  key({tagName:"INPUT"});key({tagName:"DIV",isContentEditable:true});key({tagName:"DIV"},{ctrlKey:true});key({tagName:"DIV"},{repeat:true});
  check(fullscreens===0,"typing/modified keys must not fullscreen");
  key({tagName:"DIV"});check(fullscreens===1,"fullscreen shortcut remains available");
  check(timers.size>0,"poll deadline exists");
  expire(POLL_TIMEOUT);
  for(let i=0;i<12;i++)await Promise.resolve();
  check(requests[5].options.signal.aborted,"stalled poll aborted");
  check(node("slateText").textContent.includes("Reconnecting"),"first failure shown");
  expire(1000);
  for(let i=0;i<12;i++)await Promise.resolve();
  check(requests.length===7,"poll retried after backoff");
  pending[6].resolve(response(200,{orders:[],queue_empty:true}));
  for(let i=0;i<20;i++)await Promise.resolve();
  check(node("slateText").textContent===READY,"recovery shown");
  check(requests.length===8,"next poll started");
  const slow=requestJSON("/slow",{method:"GET"});
  let timedOut=false;const observed=slow.catch(err=>{timedOut=err.message.includes("did not respond")});
  pending[8].resolve({ok:true,status:200,json:()=>new Promise(()=>{})});
  expire(REQUEST_TIMEOUT);await observed;
  check(timedOut&&requests[8].options.signal.aborted,"deadline includes response body");
  const noReply=requestJSON("/no-reply",{method:"GET"});
  const rejected=noReply.catch(err=>err.message);
  expire(REQUEST_TIMEOUT);
  check((await rejected).includes("did not respond"),"deadline rejects even if transport ignores abort");
})()
.catch(error=>{console.error(error);process.exitCode=1});
"""
    subprocess.run(["node", "-"], input=harness + script + scenario,
                   check=True, text=True, timeout=12)


@pytest.fixture(scope="module")
def spatial_browser():
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as pw:
        try:
            browser = pw.chromium.launch(headless=True, executable_path=shutil.which("chromium"))
        except playwright.Error as exc:
            pytest.skip(f"headless Chromium unavailable: {exc}")
        yield browser
        browser.close()


@pytest.fixture
def spatial_page(spatial_browser):
    context = spatial_browser.new_context(viewport={"width": 800, "height": 600}, service_workers="block")
    page = context.new_page()
    page.route("**/*", lambda route: route.abort())
    page.set_content('''<style>button,input{position:absolute;width:80px;height:44px}</style>
      <div id="slate" hidden><button id="fsSlate">Slate</button></div>
      <div id="player"><div id="tools">
      <button id="center" style="left:300px;top:250px">Center</button>
      <button id="below" style="left:300px;top:380px">Below</button>
      <button id="left" style="left:120px;top:250px">Left</button>
      <button id="above" style="left:300px;top:100px">Above</button>
      <button id="fsButton" style="left:500px;top:250px">Right</button>
      <button id="disabled" disabled style="left:400px;top:250px">Disabled</button>
      <button id="invisible" style="visibility:hidden;left:420px;top:250px">Invisible</button>
      <button id="negative" tabindex="-1" style="left:440px;top:250px">Negative</button>
      </div></div><div id="loginView" hidden><input id="pin" value="1234"></div>''')
    html = portal_screen_page.screen_page().decode()
    block = "// One keydown" + html.split("// One keydown", 1)[1].split(
        '$("startButton").addEventListener("click",begin);', 1)[0]
    page.add_script_tag(content='const $=id=>document.getElementById(id);function wake(){}\n' + block)
    yield page
    context.close()


@pytest.mark.parametrize("key,target", [("ArrowRight", "fsButton"), ("ArrowDown", "below"),
                                        ("ArrowLeft", "left"), ("ArrowUp", "above")])
def test_screen_arrows_follow_spatial_direction(spatial_page, key, target):
    spatial_page.locator("#center").focus()
    spatial_page.keyboard.press(key)
    assert spatial_page.evaluate("document.activeElement.id") == target


def test_screen_focus_wraps_and_native_activation_remains(spatial_page):
    page = spatial_page
    page.locator("#fsButton").focus()
    page.keyboard.press("ArrowRight")
    assert page.evaluate("document.activeElement.id") == "center"
    page.evaluate("() => {window.activations=0;document.querySelector('#center').onclick=()=>{window.activations++}}")
    page.keyboard.press("Enter")
    assert page.evaluate("window.activations") == 1
    page.keyboard.press("Escape")
    assert page.evaluate("document.activeElement===document.body")


def test_screen_pin_keeps_native_editing_and_tab_navigation(spatial_page):
    page = spatial_page
    page.evaluate("document.querySelector('#loginView').hidden=false")
    pin = page.locator("#pin")
    pin.focus()
    pin.evaluate("el=>el.setSelectionRange(2,2)")
    page.keyboard.press("ArrowLeft")
    assert pin.evaluate("el=>el.selectionStart") == 1
    assert page.evaluate("document.activeElement.id") == "pin"
    page.locator("#center").focus()
    page.keyboard.press("Tab")
    assert page.evaluate("document.activeElement.id") == "below"


@pytest.mark.parametrize("width", [390, 900, 1280, 1700, 1920])
def test_every_lyric_button_can_be_pressed_beside_home_and_the_version(spatial_browser, width):
    """Home and the version label once lay over "+¼ s": people could see it but not press it."""
    context = spatial_browser.new_context(viewport={"width": width, "height": 800}, service_workers="block")
    page = context.new_page()
    page.route("**/*", lambda route: route.abort())
    page.set_content(portal_screen_page.screen_page().decode())
    covered = page.evaluate("""() => {
      for (const view of ["loginView", "startView", "slate"]) document.getElementById(view).hidden = true;
      for (const id of ["player", "karaokeControls", "pipButton", "karaokeStatus"]) document.getElementById(id).hidden = false;
      document.getElementById("karaokeStatus").textContent = "Local lyric timing loaded · not independently verified.";
      return [...document.querySelectorAll("#tools button")].filter(b => b.getClientRects().length).filter(b => {
        const r = b.getBoundingClientRect();
        return document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2) !== b
          || document.elementFromPoint(r.left + 4, r.top + r.height / 2) !== b;
      }).map(b => b.id);
    }""")
    context.close()
    assert covered == []


def test_a_song_is_prepared_from_the_page_and_its_lyrics_come_up_by_themselves(spatial_browser):
    context = spatial_browser.new_context(viewport={"width": 390, "height": 844}, service_workers="block")
    page = context.new_page()
    page.route("**/*", lambda route: route.abort())
    page.set_content(portal_screen_page.screen_page().decode())
    page.evaluate("""() => {
      for (const view of ["loginView", "startView", "slate"]) document.getElementById(view).hidden = true;
      document.getElementById("player").hidden = false;
      csrf = "token"; screenId = "abcdef01"; current = {item: "one", seq: 4};
      globalThis.asked = [];
      globalThis.view = {state: "missing", download_mb: 600, licences: "MIT", can_control: true, waiting: 0};
      globalThis.found = {state: "missing", item: "one", play_seq: 4};
      globalThis.made = {state: "candidate", item: "one", play_seq: 4, revision: "sha256:r", delay: null, document: {
        recording: "sha256:x", source: "aligned", kind: "word", checked: true,
        lines: [{t: 0, end: 5, text: "Ho ho", words: [{t: 0, text: "Ho "}, {t: 1, text: "ho"}]}]}};
      api = async (method, path, body) => {
        asked.push([method, path, body && body.op].join(" "));
        return path.includes("/lyrics") ? found : view;
      };
    }""")
    page.click("#karaokeOpen")
    page.click("#karaokePrepare")
    text = page.locator("#karaokeWorkText")
    text.filter(has_text="one-time download of about 600 MB. MIT").wait_for()
    page.evaluate("view = {...view, can_control: false}")
    page.click("#karaokePrepare")
    page.click("#karaokePrepare")
    text.filter(has_text="Only the SmoothCast computer can start this").wait_for()
    assert not page.locator("#karaokeWork button:visible").count()
    page.evaluate("view = {...view, state: 'ready', can_control: true}")
    page.click("#karaokePrepare")
    page.click("#karaokePrepare")
    page.get_by_role("button", name="Prepare this song").wait_for()
    page.evaluate("view = {...view, song: {state: 'running', step: 'timing', part: 0.42}}")
    page.click("#karaokeWorkGo")
    text.filter(has_text="Finding when each word is sung… 42 %").wait_for()
    assert page.locator("#karaokeWorkBar").evaluate("bar => bar.value") == 0.42
    assert page.locator("#karaokeWorkStop").is_visible()
    page.locator("#karaokeStatus", has_text="No lyrics beside this song").wait_for()  # it looked first
    page.evaluate("found = made; view = {...view, song: {state: 'done', result: {outcome: 'partly'}}}")
    text.filter(has_text="not sure when every line is sung").wait_for()
    page.locator("#karaokeLine", has_text="Ho ho").wait_for()
    assert "POST /api/screens/preparation start" in page.evaluate("asked")
    # Made earlier: opening the panel shows them, unless other lyrics are on show already.
    page.evaluate("view = {...view, song: {state: 'done', result: {outcome: 'word', heard: true}}}; asked.length = 0")
    page.click("#karaokePrepare")
    page.click("#karaokePrepare")
    text.filter(has_text="wrote the words down by ear").wait_for()
    assert not [call for call in page.evaluate("asked") if "/lyrics" in call]
    page.click("#karaokeClear")
    page.evaluate("view = {...view, song: undefined}")  # and a restart has forgotten what it did
    page.click("#karaokePrepare")
    page.click("#karaokePrepare")
    page.locator("#karaokeLine", has_text="Ho ho").wait_for()
    asked = page.evaluate("asked")
    context.close()
    assert asked[-1].startswith("GET /api/screens/abcdef01/lyrics?item=one&play_seq=4")
