"""#4412: the Live timeline can be moved from the keyboard, and one key press is one seek.

The arrow, Home, End and Page keys of a range slider are the browser's own: it changes the
value, then fires ``input`` and ``change``. These checks run the page's real handlers against
that sequence, and hold the two things the page could do to break it: swallow the key, or
take the slider out of the Tab order. The journey in a real browser is opt-in.
"""
from __future__ import annotations

from html.parser import HTMLParser
import shutil
import subprocess

import pytest

import js_slice
import portal
from portal_page_js import JS

HARNESS = r"""
const assert=require("node:assert/strict");
class Element{
  constructor(){this.listeners={};this.value="0";this.max="100";this.textContent="";this.open=false}
  addEventListener(k,f){(this.listeners[k]??=[]).push(f)}
  closest(css){return css.split(",").includes(this.tag)?this:null}
}
const els={seek:new Element(),progress:new Element(),elapsed:new Element(),shortcutsHelp:new Element(),volume:new Element()};
els.seek.tag="input";
const $=id=>els[id],keys=[],window={addEventListener:(k,f)=>{if(k==="keydown")keys.push(f)}};
const performance={now:()=>0},clock=String,scrubAt=()=>{},commands=[],shortcuts=[];
const projectPosition=s=>s.position,act=(...call)=>commands.push(call);
const shortcutMap={get:key=>{shortcuts.push(key)}};
let seekCanceled=false,playhead={s:{position:40},age:0,at:0};
const editingControls=new Set();
"""

CHECKS = r"""
const fire=(type,event={})=>{for(const f of els.seek.listeners[type]||[])f(event)};
function press(key,value){           // what a browser does for a key on a focused range slider
  const event={key,target:els.seek,defaultPrevented:false,preventDefault(){this.defaultPrevented=true}};
  fire("keydown",event);
  for(const f of keys)f(event);
  if(event.defaultPrevented)return false;
  editingControls.add("seek");els.seek.value=String(value);fire("input");fire("change");
  return true;
}
let expected=[];
for(const [key,value] of [["ArrowRight",41],["ArrowLeft",40],["ArrowUp",41],["ArrowDown",40],
    ["PageUp",50],["PageDown",40],["End",100],["Home",0]]){
  assert.ok(press(key,value),key+" is left to the slider");
  expected.push(["seek",value]);
  assert.deepEqual(commands,expected,key+" sends one seek");
  assert.equal(els.elapsed.textContent,String(value));
  assert.equal(editingControls.has("seek"),false,key+" lets the clock move on");
}
assert.deepEqual(shortcuts,[],"a key on the slider is not also a room shortcut");
els.seek.value="77";
assert.equal(press("Escape"),false);
assert.equal(els.seek.value,40,"Escape puts the slider back");
assert.deepEqual(commands,expected);
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js required")
def test_each_key_on_the_timeline_sends_one_seek():
    start = JS.index('$("seek").addEventListener("pointerdown"')
    last = '$("seek").addEventListener("change",commitSeekPreview);'
    wiring = JS[start:JS.index(last, start) + len(last)]
    shortcuts = JS.index('window.addEventListener("keydown",event=>{\n  if(event.defaultPrevented||event.repeat')
    room = JS[shortcuts:JS.index("\n});", shortcuts) + 4]
    functions = js_slice.functions(JS, "cancelSeekPreview", "commitSeekPreview")
    done = subprocess.run(["node", "-"], input="\n".join((HARNESS, functions, wiring, room, CHECKS)),
                          text=True, capture_output=True, timeout=30)
    assert done.returncode == 0, done.stderr


def test_the_timeline_is_a_named_slider_in_the_tab_order():
    found = []

    class Page(HTMLParser):
        def handle_starttag(self, tag, attrs):
            if dict(attrs).get("id") == "seek":
                found.append((tag, dict(attrs)))

    Page().feed(portal._HTML)
    [(tag, attrs)] = found
    assert (tag, attrs["type"], attrs["aria-label"]) == ("input", "range", "Playback position")
    assert "tabindex" not in attrs
