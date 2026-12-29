"""Instant Live first paint (#3980): the Live card paints from the last known snapshot
before the first status reply, is visibly marked stale, reconciles in place, and a
rejected optimistic transport control rolls back.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import threading

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import portal

HTML = portal._HTML
SCRIPT = HTML.split("<script>", 1)[1].split("</script>", 1)[0]


def _function(name: str) -> str:
    start = SCRIPT.index(f"function {name}(")
    end = SCRIPT.index("\nfunction ", start + 1)
    return SCRIPT[start:end]


FAKE_DOM = r"""
const assert=require("node:assert/strict");
class El{constructor(id){this.id=id;this.textContent="";this.hidden=false;this.title="";this.value=0;this.max=1;this.disabled=false;
  this.dataset={};this.attrs={};const c=new Set();this.classList={add:x=>c.add(x),remove:x=>c.delete(x),contains:x=>c.has(x)}}
  replaceChildren(...nodes){this.children=nodes;this.textContent=nodes.map(n=>n.textContent).join("")}
  setAttribute(k,v){this.attrs[k]=String(v)}getAttribute(k){return k in this.attrs?this.attrs[k]:null}}
const els={};const $=id=>els[id]||(els[id]=new El(id));
const buttons=["previous","play_pause","next","stop"].map(a=>{const b=new El(a);b.dataset.action=a;return b});
const posterCalls=[],floatCalls=[];
globalThis.window={scFloatBar:s=>floatCalls.push(s),scLivePoster:{update:(...a)=>posterCalls.push(a)}};
globalThis.document={createElement:tag=>new El(tag),querySelector:sel=>buttons.find(b=>sel.includes('"'+b.dataset.action+'"'))||null,
  querySelectorAll:sel=>sel==="[data-action]"?buttons:[]};
const LIVE_SNAPSHOT_MAX_AGE_MS=86400000;
"""

LIFTED = ("clock", "nowPlayingTitle", "renderNowIdentity", "mediaKindLabel", "monitorText", "playbackToggleCopy", "upNextStart",
          "renderPlaybackToggle", "sourceResumeStart", "renderTimelineStart", "liveSnapshotOf", "readLiveSnapshot", "paintLiveSnapshot",
          "clearLiveSnapshotMarker")

PAINT_CASES = r"""
const levelCalls=[];function renderLevels(levels){levelCalls.push(levels)}
const now=1_000_000_000;
const status={state:"PLAYING",state_label:"Playing",title:"Big Buck Bunny",receiver:"Lounge TV",media_kind:"video",
  active:true,can_seek:true,duration:596,volume:35,length_label:"9:56",room:{name:"Secret room"},pin:"1234",
  csrf:"tok",cover_id:"c".repeat(32),preview_id:"p".repeat(32),queue:[{id:"q1",title:"Next"}]};
const stored={...liveSnapshotOf(status,62.4),at:now-5000};
const raw=JSON.stringify(stored);
for(const secret of ["Secret room","1234","tok","ccccc","ppppp","q1","Next"])assert.ok(!raw.includes(secret),"snapshot never stores "+secret);
const snap=readLiveSnapshot(raw,now);
assert.ok(snap);
assert.ok(paintLiveSnapshot(snap));
assert.ok($("playback").classList.contains("is-stale"),"stale is visible");
assert.equal($("playback").dataset.stale,"1");
assert.match($("state").textContent,/^Last known · Playing · updating…$/);
assert.equal($("title").textContent,"Big Buck Bunny");
assert.equal($("receiver").textContent,"Playing on: Lounge TV · Video");
assert.equal($("timelineStart").textContent,"0:00","cached known timeline starts at zero");
assert.equal($("elapsed").textContent,"1:02","the clock is frozen at the last known position");
assert.equal($("duration").textContent,"9:56");
assert.equal($("seek").hidden,false);assert.equal($("progress").hidden,true);assert.equal($("seek").disabled,true);
assert.equal($("seekHelp").hidden,true);assert.equal($("idleHint").hidden,true);
assert.equal($("volume").disabled,true);assert.equal($("volumeText").textContent,"35%");
for(const b of buttons)assert.equal(b.disabled,true,"no control is sent from a stale card");
assert.equal(floatCalls.at(-1).state,"PLAYING");assert.equal(floatCalls.at(-1).room.can_manage_receivers,true,"the quick-control row is reserved");
assert.equal(liveSnapshotOf({...status,room:{can_manage_receivers:false}},0).quick_controls,false);
assert.equal(buttons[1].textContent,"Pause");
assert.equal($("transcriptOpen").hidden,false,"the transcript button's row is reserved");assert.equal($("transcriptOpen").disabled,true);
assert.equal(posterCalls.length,1);assert.equal(posterCalls[0][1],null,"no session token reaches the poster while stale");
assert.deepEqual(levelCalls,[null],"the output-meter row is reserved before the first status");
clearLiveSnapshotMarker();
assert.ok(!$("playback").classList.contains("is-stale"));assert.equal($("playback").dataset.stale,undefined);
// Untrusted storage: bad shapes, old or future snapshots and wrong types fall back to nothing / safe values.
for(const bad of ["", "{", "null", "[]", JSON.stringify({...stored,v:2}), JSON.stringify({...stored,at:now-86400001}),
  JSON.stringify({...stored,at:now+1000}), JSON.stringify({...stored,at:"x"})])assert.equal(readLiveSnapshot(bad,now),null,bad);
const odd=readLiveSnapshot(JSON.stringify({v:1,at:now,title:{x:1},position:-4,duration:NaN,volume:900,state:7,receiver:"r".repeat(5000)}),now);
assert.equal(odd.title,"");assert.equal(odd.position,0);assert.equal(odd.duration,0);assert.equal(odd.volume,null);
assert.equal(odd.state,"");assert.equal(odd.receiver.length,120);
// An idle last state paints the idle card the same way the live status would.
paintLiveSnapshot(readLiveSnapshot(JSON.stringify({...liveSnapshotOf({state:"IDLE",state_label:"Ready",receiver:""},0),at:now}),now));
assert.equal($("title").textContent,"Nothing playing");assert.equal($("idleHint").hidden,false);
assert.equal($("seek").hidden,true);assert.equal($("progress").hidden,false);assert.equal($("transcriptOpen").hidden,true);
console.log("ok");
"""


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
def test_live_paints_from_snapshot_before_first_status_in_node():
    script = FAKE_DOM + "\n".join(_function(n) for n in LIFTED) + PAINT_CASES
    result = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0 and result.stdout.strip() == "ok", result.stderr


ROLLBACK_CASES = r"""
let playhead={s:{state:"PLAYING",position:10,duration:100},age:0,at:0},transportRollback=null,stops=0,painted=0;
const performance={now:()=>1000};
function stopPlayhead(){stops++}function paintPlayhead(){painted++}function schedulePlayhead(){}
function projectPosition(s){return s.position}
let paintedAt=0;const toggles=[],lines=[];
function trackPlayhead(s){playhead={s,age:0,at:1000}}
function renderPlaybackToggle(state){toggles.push(state)}
function monitorText(id,v){if(id==="state")lines.push(v)}
const $=id=>({textContent:"Playing"});
const before=playhead;
optimisticTransport("play_pause");
assert.equal(playhead.s.state,"PAUSED","the card flips at once");
assert.ok(transportRollback);
rollbackTransport();
assert.equal(playhead,before,"the original clock anchor is restored");
assert.equal(toggles.at(-1),"PLAYING");assert.equal(lines.at(-1),"Playing");
assert.equal(transportRollback,null);
rollbackTransport();assert.equal(playhead,before,"a second rollback is a no-op");
optimisticTransport("stop");assert.ok(transportRollback);rollbackTransport();assert.equal(playhead,before);
playhead=null;optimisticTransport("play_pause");assert.equal(transportRollback,null);
console.log("ok");
"""


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
def test_rejected_transport_rolls_back_optimistic_ui_in_node():
    script = ('const assert=require("node:assert/strict");' + ROLLBACK_CASES.split("const before=", 1)[0]
              + _function("rollbackTransport") + _function("optimisticTransport")
              + "const before=" + ROLLBACK_CASES.split("const before=", 1)[1])
    result = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0 and result.stdout.strip() == "ok", result.stderr


def test_snapshot_wiring_is_bounded_private_and_reconciles():
    enter = _function("enterRoom")
    # Painted only after /api/session admitted us, and only before the first status.
    assert "if(!lastRoomStatusAt&&liveRoute)" in enter and enter.index("paintLiveSnapshot") < enter.index("refresh();")
    status = _function("applyStatus")
    assert status.index("if(busy)return true;") < status.index("clearLiveSnapshotMarker();") < status.index("renderPlaybackToggle(s.state)")
    assert "noteRecovery({live:[s,position]});" in status
    # Written on the recovery hint's throttle, only while joined; dropped when the session expires.
    write = _function("writeRecovery")
    assert "if(scRecovery.live&&csrf)" in write and "liveSnapshotOf(...scRecovery.live)" in write
    assert "forgetLiveSnapshot();" in _function("expireSession")
    # Rejected controls roll back; the existing optimistic entry point is unchanged.
    assert 'if(!busy&&(action==="play_pause"||action==="stop"))optimisticTransport(action);' in SCRIPT
    act = _function("act")
    assert "if(!queueEdit)rollbackTransport();" in act.split("}catch(err){", 1)[1]


# --- real headless browser (opt-in) -----------------------------------------------------

BROWSER = os.environ.get("SMOOTHCAST_BROWSER_SMOKE") == "1"


@pytest.mark.skipif(not BROWSER, reason="browser journey: set SMOOTHCAST_BROWSER_SMOKE=1")
def test_browser_live_renders_snapshot_then_reconciles_without_layout_shift():
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:  # pragma: no cover - environment dependent
        pytest.skip("Playwright is not installed")
    from test_portal import PortalRig

    rig = PortalRig()
    rig.server.pin_required = False
    release = threading.Event()
    live = {"state": "PLAYING", "state_label": "Playing", "title": "Big Buck Bunny", "receiver": "Lounge TV",
            "active": True, "media_kind": "video", "duration": 596.0, "position": 62.0, "can_seek": True,
            "volume": 35, "queue": []}

    def dispatch(action, payload):
        if action == "status":
            release.wait(20)
            return dict(live)
        return "accepted"

    rig.server.dispatch = dispatch
    origin = f"http://{rig.host}"
    try:
        with sync_playwright() as pw:
            try:
                browser = pw.chromium.launch(headless=True, args=["--disable-background-networking"])
            except Exception as exc:  # noqa: BLE001
                pytest.skip(f"Chromium is not installed: {exc}")
            context = browser.new_context(viewport={"width": 390, "height": 900}, service_workers="block")
            snapshot = {"v": 1, "at": 0, "state": "PLAYING", "state_label": "Playing", "title": "Big Buck Bunny",
                        "receiver": "Lounge TV", "media_kind": "video", "media_details": "", "media_size": "",
                        "external_view": False, "external_app": "", "length_label": "", "active": True,
                        "preparing": False, "can_seek": True, "position": 60.0, "duration": 596.0, "volume": 35}
            context.add_init_script(
                "try{const s=%s;s.at=Date.now()-3000;localStorage.setItem('sc.live',JSON.stringify(s))}catch(_){}" % json.dumps(snapshot))
            page = context.new_page()
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.route("**/*", lambda r: r.continue_() if r.request.url.startswith(origin + "/") else r.abort())
            page.goto(origin + "/", wait_until="domcontentloaded")
            page.locator("#name").fill("Snap")
            page.locator("#loginForm button").click()
            page.locator("#playback.is-stale").wait_for(timeout=5000)
            assert page.locator("#dashboard").is_visible()
            assert page.locator("#title").text_content() == "Big Buck Bunny"
            assert page.locator("#state").text_content().startswith("Last known")
            assert page.locator('[data-action="play_pause"]').is_disabled()
            assert page.locator("#floatBar").is_visible(), "the quick-control row is reserved by the snapshot"
            assert page.locator('[data-float="stop"]').is_disabled()
            before = page.locator("#playback").bounding_box()
            heading_before = page.locator("#playback .room-heading").bounding_box()
            assert page.locator("#timelineStart").text_content() == "0:00"
            release.set()
            # Locator polling works with the production CSP, unlike a bare
            # JavaScript expression passed to wait_for_function (uses eval).
            page.locator("#playback:not(.is-stale)").wait_for(state="visible", timeout=10000)
            page.locator("#playback.is-stale").wait_for(state="detached", timeout=10000)
            assert page.locator("#title").text_content() == "Big Buck Bunny"
            assert not page.locator('[data-action="play_pause"]').is_disabled()
            after = page.locator("#playback").bounding_box()
            heading_after = page.locator("#playback .room-heading").bounding_box()
            assert abs(heading_after["height"] - heading_before["height"]) < 2, (heading_before, heading_after)
            assert abs(after["height"] - before["height"]) < 2, (before, after)
            # Nothing above the card may appear or resize late either (#9787).
            page.locator("#updateBtn").wait_for(state="visible", timeout=10000)
            settled = page.locator("#playback").bounding_box()
            assert abs(settled["y"] - before["y"]) < 2, (before, settled)
            assert abs(settled["height"] - before["height"]) < 2, (before, settled)
            # The two heading buttons fit side by side or on their own rows, never over each other (#10210).
            for width in (390, 320):
                page.set_viewport_size({"width": width, "height": 900})
                heading = page.locator("#playback .room-heading").bounding_box()
                one, two = (page.locator(name).bounding_box() for name in ("#subtitlesOpen", "#transcriptOpen"))
                assert (one["x"] + one["width"] <= two["x"] or one["y"] + one["height"] <= two["y"]), (width, one, two)
                assert max(b["x"] + b["width"] for b in (one, two)) <= heading["x"] + heading["width"] + 1, (width, one, two)
            assert page.locator("#timelineStart").text_content() == "0:00"
            assert not errors, errors
            browser.close()
    finally:
        release.set()
        rig.server.shutdown()
        rig.server.server_close()
