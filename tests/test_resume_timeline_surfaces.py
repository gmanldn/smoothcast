"""Room surfaces name the resume origin, position and length of a source timeline (#9085)."""
import shutil
import subprocess

import pytest

import js_slice
import portal
import portal_mesh_panel
import portal_screen_page


def _assert_node(program):
    result = subprocess.run(["node", "-"], input=program, capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
def test_room_playback_names_resume_position_and_length_for_our_cast_only():
    page = portal._HTML
    target = js_slice.functions(page, "playbackFeedback", "quickCastDestinationCopy", "roomTimelineCopy", "renderQueueDestination")
    origin = js_slice.functions(page, "sourceResumeStart")
    _assert_node(r'''
const assert=require("node:assert/strict"),nodes={};
const $=id=>nodes[id]??={textContent:"",hidden:false};
const clock=s=>String(s);
''' + origin + target + r'''
const film={active:true,state:"PLAYING",state_label:"Playing",title:"Film",receiver:"Lounge TV",
  source_start:1800,position:2550,duration:7200};
const line=patch=>{renderQueueDestination({...film,...patch});return $("liveRoomPlayback").textContent};
assert.equal(line({}),"Playing · Film · Resume from 1800 · Position 2550 · Length 7200");
assert.equal(line({duration_provisional:true}),"Playing · Film · Resume from 1800 · Position 2550 · Length 7200 (estimated)");
for(const source_start of [null,0,-1,NaN,7201,"1800",true])
  assert.equal(line({source_start}),"Playing · Film · Position 2550 · Length 7200",String(source_start));
assert.equal(line({duration:0}),"Playing · Film · Resume from 1800 · Position 2550");
assert.equal(line({active:false}),"Playing");
assert.equal(line({state:"EXTERNAL"}),"Playing · Film");
assert.equal(line({external_view:true}),"Playing · Film");
''')


def _function(source, name):
    start = source.index(f"function {name}(")
    depth = 0
    for index in range(source.index("{", start), len(source)):
        depth += {"{": 1, "}": -1}.get(source[index], 0)
        if not depth:
            return source[start:index + 1]
    raise AssertionError(f"unterminated {name}")


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
def test_observed_external_row_labels_position_and_never_claims_a_resume_origin():
    page = portal_mesh_panel.panel_html()
    helpers = page[page.index("function meshExternalRow(state){"):page.index("function meshDeviceRows(state){")]
    timing = page[page.index("const timing=value=>"):page.index("// Receivers are polled every 15 s")]
    _assert_node(r'''
const assert=require("node:assert/strict");
''' + timing + helpers + r'''
const state={state:"EXTERNAL",source_start:1800,external:{receiver:"Den TV",app:"YouTube",title:"Clip",
  paused:false,position:62,duration_provenance:"receiver"}};
assert.equal(meshExternalDetail(meshExternalRow(state)),"YouTube · Playing · Clip · Position 1:02");
state.external.duration_provenance="estimate";
assert.equal(meshExternalDetail(meshExternalRow(state)),"YouTube · Playing · Clip");
''')


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
def test_screen_row_labels_position_and_length():
    update = _function(portal_screen_page.panel_html(), "updateScreenRow")
    _assert_node(r'''
const assert=require("node:assert/strict");
const node=()=>({dataset:{},textContent:"",className:"",value:"",disabled:false,children:[],replaceChildren(){},setAttribute(){}});
const label={playing:"Playing"},items=[],queueOptionsKey="",screenById=new Map(),clock=String;
const el=()=>({...node(),setAttribute(){}}),updateScreenPlayButton=()=>{},markScreenPending=()=>{},choice={};
''' + update + r'''
const head=node(),info=node(),box=node(),actions=node(),li=node();
box.children=[head,info];actions.children=[node(),node(),node(),node()];li.children=[box,actions];li.dataset.optionsKey="";
const screen={id:1,name:"Wall",video:true,ready:true,state:"playing",title:"Film",position:62,duration:7200};
updateScreenRow(li,screen);
assert.equal(info.textContent,"Playing — Film · Position 62 · Length 7200");
updateScreenRow(li,{...screen,duration:0});
assert.equal(info.textContent,"Playing — Film");
''')
