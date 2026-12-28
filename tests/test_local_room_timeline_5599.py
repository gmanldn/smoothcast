"""The room timeline hides while a file plays locally and nothing is casting (#5599)."""
import json
import shutil
import subprocess

import pytest

import portal_local_preview

SOURCE = portal_local_preview.SCRIPT


def _function() -> str:
    start = SOURCE.index("let roomBusy=false;")
    return SOURCE[start:SOURCE.index("function clear(){", start)]


@pytest.mark.skipif(shutil.which("node") is None, reason="node is required")
def test_timeline_follows_local_playback_and_room_activity():
    script = """
const timeline={hidden:false,writes:0};
const tracked=new Proxy(timeline,{set(t,k,v){if(k==="hidden")t.writes++;t[k]=v;return true}});
const document={querySelector:()=>tracked};
let running=false;
const root={dataset:{view:"local"}},queueViewSwitch=null;
%s
const out=[];
const step=(r,busy)=>{running=r;roomBusy=busy;syncRoomTimeline();out.push(timeline.hidden)};
step(false,false);step(true,false);step(true,false);step(true,true);step(true,false);step(false,false);
step(true,false);selectQueueView("room");out.push(timeline.hidden);
selectQueueView("local");out.push(timeline.hidden);
console.log(JSON.stringify({out,writes:timeline.writes}));
""" % _function()
    result = json.loads(subprocess.run(["node", "-e", script], capture_output=True, text=True,
                                       check=True, timeout=30).stdout)
    # The last three: playing locally, then viewing the TV, then back to the local file.
    assert result["out"] == [False, True, True, False, True, False, True, False, True]
    assert result["writes"] == 7  # only real changes touch the page


def test_every_playback_transition_resyncs_the_timeline():
    assert "running=true;play.hidden=true;stop.hidden=false;syncControls();selectQueueView(view);" in SOURCE
    assert 'play.disabled=false;syncControls();selectQueueView("room");' in SOURCE
    assert "syncRoomTimeline();\n}" in SOURCE.split("function selectQueueView(view){", 1)[1].split("function clear(){", 1)[0]
    assert "roomBusy=!!(s&&(s.active||s.preparing));" in SOURCE
    assert "reset(){roomBusy=false;clear();" in SOURCE
    assert "#playback .np-timeline[hidden]{display:none}" in portal_local_preview.CSS


def _node(program: str):
    return json.loads(subprocess.run(["node", "-e", program], capture_output=True, text=True,
                                     check=True, timeout=30).stdout)


def _slice(start: str, end: str) -> str:
    at = SOURCE.index(start)
    return SOURCE[at:SOURCE.index(end, at)]


@pytest.mark.skipif(shutil.which("node") is None, reason="node is required")
def test_local_start_takes_only_our_own_casts_source_position():
    """#9085: a restart keeps the absolute source second; other provenance supplies none."""
    script = """
const playlist=[{id:"a"},{id:"b"}];let chosenLocal=null;
%s
const own={active:true,state:"BUFFERING",queue_playing_id:"b",session_id:"s",position:2550};
const pick=patch=>{const row=select({...own,...patch});return [row.id,row.position]};
console.log(JSON.stringify([pick({}),pick({external_view:true}),pick({external:{}}),
  pick({state:"EXTERNAL"}),pick({preparing:true}),pick({active:false})]));
""" % _slice("function select(s){", "const validGeneration")
    assert _node(script) == [["b", 2550]] + [["a", 0]] * 5


@pytest.mark.skipif(shutil.which("node") is None, reason="node is required")
def test_a_room_restart_or_move_never_touches_a_running_local_player():
    """#9085: local playback is independent of the TV's transport clock."""
    script = """
const touched=[],root={dataset:{},open:true,hidden:false};
const document={querySelector:()=>null},window={};
let running=true,session="c",removed=false,chosenLocal=null,roomBusy=false;
let source={id:"a",key:"local",position:0,title:"Film"};
const playlist=[{id:"a",title:"Film"}],device={},play={},picture={};
const clear=()=>touched.push("clear"),resetPicture=()=>{},updatePlaylist=()=>{},ready=()=>touched.push("ready");
const closeQueueChooser=()=>touched.push("close chooser");
const syncRoomTimeline=()=>{},syncControls=()=>{},note=text=>touched.push(text);
window.scLocalPreview={%s};
for(const patch of [{position:2550},{position:0,starting:true},{receiver:"Den TV",session_id:"next"},
                    {active:false},{state:"EXTERNAL",external:{}}])
  window.scLocalPreview.update({active:true,state:"PLAYING",queue_playing_id:"a",...patch},"c");
console.log(JSON.stringify({touched,source,running}));
""" % _slice("  update(s,credential){", "  reset(){")
    assert _node(script) == {"touched": [], "running": True,
                             "source": {"id": "a", "key": "local", "position": 0, "title": "Film"}}
