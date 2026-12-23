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
%s
const out=[];
const step=(r,busy)=>{running=r;roomBusy=busy;syncRoomTimeline();out.push(timeline.hidden)};
step(false,false);step(true,false);step(true,false);step(true,true);step(true,false);step(false,false);
console.log(JSON.stringify({out,writes:timeline.writes}));
""" % _function()
    result = json.loads(subprocess.run(["node", "-e", script], capture_output=True, text=True,
                                       check=True, timeout=30).stdout)
    assert result["out"] == [False, True, True, False, True, False]
    assert result["writes"] == 4  # only real changes touch the page


def test_every_playback_transition_resyncs_the_timeline():
    assert "running=true;play.hidden=true;stop.hidden=false;syncControls();syncRoomTimeline();" in SOURCE
    assert "play.disabled=false;syncControls();syncRoomTimeline();" in SOURCE
    assert "roomBusy=!!(s&&(s.active||s.preparing));" in SOURCE
    assert "reset(){roomBusy=false;clear();" in SOURCE
    assert "#playback .np-timeline[hidden]{display:none}" in portal_local_preview.CSS
