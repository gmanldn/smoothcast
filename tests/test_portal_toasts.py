"""In-page notification toasts (#3360): playback finished, error and receiver lost."""
from __future__ import annotations

import notifications
import portal
import portal_toasts as t
import state_labels


def test_transitions_follow_the_shared_state_vocabulary():
    play, ready = state_labels.present("PLAYING").label, state_labels.present("IDLE").label
    err, off = state_labels.present("ERROR").label, state_labels.present("OFFLINE").label
    assert t.transition(play, ready) == ("info", "Playback finished")
    assert t.transition(play, err) == ("error", notifications.event_title(notifications.ERROR))
    assert t.transition(play, off) == ("warn", notifications.event_title(notifications.DEVICE_LOST))
    assert t.transition(ready, err) == ("error", err)       # failure to start still alerts
    assert t.transition(ready, ready) is None
    assert t.transition(ready, play) is None and t.transition("—", ready) is None
    assert t.transition(err, err) is None                   # no repeat for an unchanged state


def test_panel_is_accessible_bounded_and_never_uses_os_notifications():
    html = t.panel_html()
    assert 'id="toastRegion"' in html and 'role="status"' in html and 'aria-live="polite"' in html
    assert "Notification(" not in html and "requestPermission" not in html   # in-app only
    assert "prefers-reduced-motion" in html and f"MAX={t.MAX_TOASTS}" in html.replace(" ", "")
    for label in (state_labels.present(k).label for k in ("PLAYING", "IDLE", "ERROR", "OFFLINE")):
        assert label in html


def test_page_serves_the_toast_region():
    assert 'id="toastRegion"' in portal._HTML


def test_toast_interaction_and_burst_lifecycle():
    """Execute the emitted script with deterministic timers and focus events."""
    import shutil
    import subprocess

    import pytest

    if not shutil.which("node"):
        pytest.skip("Node.js unavailable")
    script = t.panel_html().split('<script type="text/javascript">', 1)[1].split("</script>", 1)[0]
    harness = r"""
const assert=require("node:assert/strict");
let seq=0,now=0,observe;
const timers=new Map();
const setTimeout=(fn,ms)=>{timers.set(++seq,{fn,at:now+ms});return seq};
const clearTimeout=id=>timers.delete(id);
function advance(ms){
  const until=now+ms;
  while(true){
    const due=[...timers].filter(([,t])=>t.at<=until).sort((a,b)=>a[1].at-b[1].at)[0];
    if(!due)break;
    now=due[1].at;timers.delete(due[0]);due[1].fn();
  }
  now=until;
}
class Element{
  constructor(){this.children=[];this.dataset={};this.handlers={};this.textContent="";this.parent=null}
  append(...nodes){for(const n of nodes){n.parent=this;this.children.push(n)}}
  remove(){if(this.parent){this.parent.children=this.parent.children.filter(n=>n!==this);this.parent=null}}
  get firstElementChild(){return this.children[0]}
  setAttribute(){}
  addEventListener(name,fn){this.handlers[name]=fn}
  emit(name,event={}){this.handlers[name]?.(event)}
  contains(node){return node===this||this.children.some(n=>n.contains(node))}
}
const state=new Element(),region=new Element();
const document={getElementById:id=>id==="state"?state:region,createElement:()=>new Element()};
class MutationObserver{constructor(fn){observe=fn}observe(){}}
function change(label){state.textContent=label;observe()}
"""
    scenario = r"""
change("Playing");change("Playback error");
const protectedToast=region.children[0],close=protectedToast.children[1];
assert.equal(timers.size,1);
protectedToast.emit("focusin");
advance(8000);
assert.equal(region.children[0],protectedToast,"do not remove keyboard-focused toast");
assert.equal(timers.size,0);
protectedToast.emit("pointerenter");
protectedToast.emit("focusout",{relatedTarget:null});
advance(8000);assert.equal(region.children[0],protectedToast,"hover still protects");
protectedToast.emit("pointerleave");
assert.equal(timers.size,1);
protectedToast.emit("focusin");
assert.equal(timers.size,0);
// New arrivals evict the oldest unprotected notification, not the focus owner.
for(let i=0;i<20;i++){change("Playing");change("Receiver offline")}
assert.equal(region.children.length,3);
assert.equal(region.children[0],protectedToast);
assert.equal(timers.size,2,"one timer per unprotected toast");
close.emit("click");
assert.equal(region.children.length,2);
assert.equal(timers.size,2);
const next=region.children[0];
next.children[1].emit("click");
assert.equal(timers.size,1,"manual dismissal cancels timer");
advance(7000);
assert.equal(region.children.length,0);assert.equal(timers.size,0);
change("Playing");change("Playback error");
const resumed=region.children[0];
resumed.emit("focusin");advance(2000);
resumed.emit("focusout",{relatedTarget:resumed.children[1]});
advance(8000);assert.equal(region.children[0],resumed,"internal focus move is not departure");
resumed.emit("focusout",{relatedTarget:null});
advance(6999);assert.equal(region.children[0],resumed);
advance(1);assert.equal(region.children.length,0);
assert.equal(timers.size,0);
// With every slot interaction-protected, keep the hard cap.
for(let i=0;i<3;i++){change("Playing");change("Playback error");region.children.at(-1).emit("pointerenter")}
const saturated=region.children.slice();
change("Playing");change("Receiver offline");
assert.equal(region.children.length,3);
for(let i=0;i<3;i++)assert.equal(region.children[i],saturated[i]);
assert.equal(timers.size,0);
for(const toast of saturated)toast.emit("pointerleave");
assert.equal(timers.size,3);
advance(7000);assert.equal(region.children.length,0);
assert.equal(timers.size,0);
"""
    subprocess.run(["node", "-"], input=harness + script + scenario,
                   text=True, check=True, timeout=10)


def test_dismiss_button_keeps_a_44px_target_and_visible_keyboard_focus():
    import re

    html = t.panel_html()
    rule = re.search(r"#toastRegion \.toast button\{([^}]*)\}", html)
    assert rule, "dismiss button rule missing"
    assert "min-height:44px" in rule.group(1) and "min-width:44px" in rule.group(1)
    focus = re.search(r"#toastRegion \.toast button:focus-visible\{([^}]*)\}", html)
    assert focus and "outline:2px solid" in focus.group(1)
    assert "outline:none" not in focus.group(1) and "outline:0" not in focus.group(1)
