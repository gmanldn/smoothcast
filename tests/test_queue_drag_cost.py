"""What a long Up Next costs the page while a row is dragged, and while nothing happens (#9370).

A timing test depends on how busy the machine is, so these count the writes that make the
browser restyle. The page's own functions run under Node over plain stand-in rows.
"""
from __future__ import annotations

import json
import shutil
import subprocess

import pytest

import js_slice
import portal_host_maintenance
import portal_page_js

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")

DRAG = js_slice.functions(portal_page_js.JS, "queueSlots", "startQueueDrag", "paintQueueDrag",
                          "aimQueueDrag", "finishQueueDrag")
ROWS = r"""
let written=new Set();
const makeRow=id=>{
  const names=new Set(["queue-item"]),style={},kept={transition:"",transform:""};
  const row={dataset:{queueId:id},style,querySelector:()=>({textContent:id}),
    get className(){return [...names].join(" ")},
    classList:{add(...n){written.add(id);n.forEach(x=>names.add(x))},remove(...n){written.add(id);n.forEach(x=>names.delete(x))},
      toggle(n,on){written.add(id);on?names.add(n):names.delete(n)}},
    getBoundingClientRect(){return {top:queueElement.children.indexOf(row)*50,height:46}}};
  for(const key of Object.keys(kept))Object.defineProperty(style,key,{get:()=>kept[key],set(v){written.add(id);kept[key]=v}});
  return row};
const window={scrollY:0},getComputedStyle=()=>({rowGap:"4px"}),cancelAnimationFrame=()=>{};
const queueNoMotion=()=>STILL,queueCurrentRow=()=>false,clearQueuePress=()=>{};
let queueDrag=null;
const queueElement={dataset:{},children:[]};
queueElement.children=Array.from({length:200},(_,i)=>makeRow("r"+i));
const rows=queueElement.children;
const aimAt=i=>{written=new Set();queueDrag.y=i*50+20;aimQueueDrag();return written.size};
const marks=()=>rows.filter(r=>/drag-(target|before|after)/.test(r.className)).map(r=>r.dataset.queueId+" "+r.className);
const moved=()=>rows.filter(r=>r!==queueDrag?.row&&r.style.transform).map(r=>r.dataset.queueId+" "+r.style.transform);
const dirty=()=>rows.filter(r=>r.className!=="queue-item"||r.style.transform||r.style.transition).length;
"""


def _node(source: str) -> dict:
    done = subprocess.run(["node", "-"], input=source, capture_output=True, text=True, timeout=30)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


@pytest.mark.parametrize("still", [False, True], ids=["motion", "reduced-motion"])
def test_a_drag_through_200_rows_writes_only_the_rows_whose_place_changed(still):
    out = _node(ROWS.replace("STILL", json.dumps(still)) + DRAG + r"""
      startQueueDrag(rows[10],520,false);const lift=written.size;
      const first=aimAt(12),same=aimAt(12),next=aimAt(13),seen={marks:marks(),moved:moved()};
      const back=aimAt(8),after={marks:marks(),moved:moved()};
      written=new Set();finishQueueDrag();
      console.log(JSON.stringify({lift,first,same,next,seen,back,after,end:written.size,dirty:dirty()}))""")
    assert out["lift"] == 1, "picking a row up must not write the others"
    assert out["first"] <= 4 and out["same"] <= 1 and out["next"] <= 4 and out["back"] <= 8, out
    # The picture is still right after each move, in both directions.
    assert out["seen"]["marks"] == ["r13 queue-item drag-target drag-after"]
    assert out["after"]["marks"] == ["r8 queue-item drag-target drag-before"]
    assert out["seen"]["moved"] == ([] if still else [f"r{i} translateY(-50px)" for i in (11, 12, 13)])
    assert out["after"]["moved"] == ([] if still else [f"r{i} translateY(50px)" for i in (8, 9)])
    assert out["dirty"] == 0 and out["end"] <= 8, out


def test_a_list_redrawn_during_a_drag_leaves_no_mark_behind():
    """New slots are taken while rows still carry the drag's styles; every one is cleaned."""
    out = _node(ROWS.replace("STILL", "false") + DRAG + r"""
      startQueueDrag(rows[10],520,false);aimAt(14);
      queueDrag.slots=queueSlots();queueDrag.to=12;paintQueueDrag();
      const seen={marks:marks(),moved:moved()};finishQueueDrag();
      console.log(JSON.stringify({seen,dirty:dirty()}))""")
    assert out["seen"] == {"marks": ["r12 queue-item drag-target drag-after"],
                           "moved": ["r11 translateY(-50px)", "r12 translateY(-50px)"]}
    assert out["dirty"] == 0


def test_the_loop_buttons_write_nothing_while_nothing_changes():
    """Once a second they rewrote the same words, and each write restyled the whole page."""
    source = next(value for value in vars(portal_host_maintenance).values()
                  if isinstance(value, str) and "function addAbRepeat(){" in value)
    out = _node(r"""
      let writes=[],tick=null;const byId={};
      const make=()=>{let text="";const el={dataset:{},setAttribute(){},addEventListener(){},append(){},after(){}};
        Object.defineProperty(el,"textContent",{get:()=>text,set(v){writes.push(v);text=v}});
        Object.defineProperty(el,"id",{set(v){byId[v]=el}});return el};
      const document={getElementById:id=>id==="audioTrackRow"?make():null,createElement:make};
      const setInterval=f=>{tick=f};let busy=false,stalePage=false,csrf="c",shortcutState=null;
      """ + js_slice.function(source, "addAbRepeat") + r"""
      addAbRepeat();const count=()=>{writes=[];tick();return writes.slice()};
      const idle=count();
      shortcutState={active:true,state:"PLAYING",session_id:"s",revision:1,ab_repeat:{a:12,b:null,a_label:"A · 0:12",b_label:"Mark B"}};
      const marked=count(),again=count();
      shortcutState={...shortcutState,state:"BUFFERING"};const waiting=count(),still=count();
      console.log(JSON.stringify({idle,marked,again,waiting,still,label:byId.abMarkA.textContent}))""")
    assert out["idle"] == out["again"] == out["still"] == []
    assert out["marked"] == ["A · 0:12"] and out["label"] == "A · 0:12"
    assert out["waiting"] == ["Still buffering. Mark A and B once it is playing or paused."]
