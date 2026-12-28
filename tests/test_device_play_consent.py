"""User-approved device LOADs and independent browser playback."""
from __future__ import annotations

import shutil
import subprocess
from types import SimpleNamespace

import pytest
import portal_page_js
from cast_portal_queue import require_cast_target
from portal_errors import PortalRequestError


@pytest.mark.parametrize("target", [None, "", True, "b" * 64, "a" * 63])
def test_authenticated_manual_load_rejects_missing_or_changed_target(target):
    host = SimpleNamespace(_portal_upload_target=lambda: {"target_id": "a" * 64})
    with pytest.raises(PortalRequestError) as raised:
        require_cast_target(host, {"_portal_auth_key": "fixture", "cast_target": target})
    assert raised.value.status == 409


def test_confirmed_receiver_passes_and_internal_owner_contract_is_unchanged():
    host = SimpleNamespace(_portal_upload_target=lambda: {"target_id": "a" * 64})
    require_cast_target(host, {"_portal_auth_key": "fixture", "cast_target": "a" * 64})
    require_cast_target(host, {})


@pytest.mark.skipif(not shutil.which("node"), reason="requires Node.js")
def test_queue_device_play_never_dispatches_before_confirmation():
    source = portal_page_js.JS
    script = source[source.index("async function confirmDeviceTarget("):
                    source.index('window.addEventListener("sc-play-to-device"')]
    harness = r"""
const assert=require("node:assert/strict");
let csrf="session",stalePage=false,statusFailures=0,roomUnconfirmed=false,busy=false,rateDelayUntil=0,queueRevision=1,queueCommandSeq=0,transportRollback=null,statusRequest=null,pendingQueueAnnouncement=null;
const pendingControls=new Map(),writes=[],prompts=[];
const targetId="a".repeat(64);
let answer=false,response={receiver:"Living Room",target_id:targetId,active:false},rotate=false;
const window={confirm:text=>{prompts.push(text);return answer}};
const post=async(path,body)=>{writes.push([path,body]);if(path==="/api/uploads/target"){if(rotate)csrf="replacement";return response}return{ok:true,message:"accepted"}};
const showError=()=>{},waitCopy=()=>"",optimisticTransport=()=>{},paintParkedSeek=()=>{},rollbackTransport=()=>{},refresh=()=>{},$=()=>({textContent:""}),announceQueueMove=()=>{};
"""
    scenario = r"""
async function check(){
 await act("queue_play",undefined,{id:"item"});
 assert.equal(writes.length,1,"cancel only reads destination");
 assert.equal(writes[0][0],"/api/uploads/target");
 assert.match(prompts[0],/switch its input to Chromecast/);
 writes.length=0;answer=true;
 await act("queue_play",undefined,{id:"item"});
 assert.equal(writes.length,2);
 assert.equal(writes[1][1].cast_target,targetId);
 assert.equal(writes[1][1].id,"item");
 writes.length=0;response={receiver:"Living Room",target_id:"bad"};
 await act("queue_play",undefined,{id:"item"});
 assert.equal(writes.length,1);
 response={receiver:"Living Room",target_id:targetId,active:false};writes.length=0;rotate=true;
 await act("queue_play",undefined,{id:"item"});
 assert.equal(writes.length,1);
 rotate=false;writes.length=0;busy=true;
 await act("queue_play",undefined,{id:"item"});
 assert.equal(writes.length,0);
 assert.equal(pendingControls.size,0,"never replay delayed device play");
}
check().catch(error=>{console.error(error);process.exitCode=1});
"""
    subprocess.run(["node", "-"], input=harness + script + scenario,
                   text=True, check=True, timeout=30)


def test_local_player_uses_explicit_device_action_below_timeline():
    import portal_local_preview as local

    assert "Play Locally</button>" in local.HTML
    assert "Play to Device</button>" in local.HTML
    # Below the room timeline, or below the control deck while an external stream is active.
    import portal
    page = portal._page().decode("utf-8")
    assert page.index('class="np-timeline"') < page.index('id="localPreview"')
    assert 'after(root)' not in local.SCRIPT  # placement is static: status never moves the player
    assert 'disableremoteplayback' in local.HTML
    assert 'new CustomEvent("sc-play-to-device"' in local.SCRIPT
    assert '"/api/action"' not in local.SCRIPT
