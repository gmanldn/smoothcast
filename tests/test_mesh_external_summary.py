"""Mesh renders the existing room-visible external status without widening disclosure."""
import shutil
import subprocess

import pytest

from portal_mesh_panel import panel_html


def test_mesh_external_room_summary():
    if shutil.which("node") is None:
        pytest.skip("Node is required for browser helper assertions")
    page = panel_html()
    start = page.index("function meshRoomPlaybackSummary(state){")
    end = page.index("  window.scRenderMeshRoom=function(state){", start)
    assert 'const [playbackTitle,playbackDetail]=meshRoomPlaybackSummary(state);' in page
    script = r"""
const assert=require('node:assert/strict');
const external={state:'EXTERNAL',active:false,external:{title:'Example',receiver:'TV',app:'Netflix',paused:false}};
assert.deepEqual(meshRoomPlaybackSummary(external),['Example','TV · Netflix · External playback · Playing']);
assert.equal(meshRoomPlaybackSummary({...external,external:{...external.external,paused:true}})[1],'TV · Netflix · External playback · Paused');
assert.match(meshRoomPlaybackSummary({...external,external:{...external.external,buffering:true}})[1],/Buffering$/);
assert.equal(meshRoomPlaybackSummary({...external,external:{...external.external,title:null}})[0],'Media title unavailable');
assert.equal(meshRoomPlaybackSummary({...external,snapshot_age_ms:15000})[0],'External observation out of date');
const app={external_app_presence:{app:'iPlayer',receiver:'Bravia',provenance:'receiver_app',playback_confirmed:false}};
assert.deepEqual(meshRoomPlaybackSummary(app),['iPlayer is open','Bravia · Playback not confirmed']);
assert.equal(meshRoomPlaybackSummary({...app,starting:true})[0],'Nothing playing');
assert.equal(meshRoomPlaybackSummary({...app,active:true,title:'Our film'})[0],'Our film');
assert.equal(meshRoomPlaybackSummary({})[0],'Nothing playing');
assert.equal(meshRoomPlaybackSummary({...app,external_app_presence:{...app.external_app_presence,playback_confirmed:true}})[0],'Nothing playing');
"""
    subprocess.run(["node", "-"], input=page[start:end]+script, text=True,
                   check=True, timeout=10)
