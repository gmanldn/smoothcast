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


def test_mesh_external_device_row():
    if shutil.which("node") is None:
        pytest.skip("Node is required for browser helper assertions")
    page = panel_html()
    start = page.index("function meshExternalRow(state){")
    end = page.index("  window.scRenderMeshRoom=function(state){", start)
    assert "meshExternalRow(state)" in page
    script = r"""
const assert=require('node:assert/strict');
const timing=n=>n+'s';
const ext={state:'EXTERNAL',external:{title:'Show',receiver:'TV',app:'Tubi',paused:false,position:5,duration_provenance:'receiver'}};
let r=meshExternalRow(ext);
assert.equal(r.status,'Playing');assert.equal(r.title,'Show');assert.equal(r.pos,'5s');
assert.equal(meshExternalRow({state:'EXTERNAL',external:{...ext.external,duration_provenance:'estimate'}}).pos,'');
assert.equal(meshExternalRow({...ext,snapshot_age_ms:15000}).title,'');
assert.equal(meshExternalRow({...ext,snapshot_age_ms:15000}).status,'Out of date');
const app={external_app_presence:{app:'Tubi',receiver:'TV',provenance:'receiver_app',playback_confirmed:false}};
r=meshExternalRow(app);assert.equal(r.status,'App open');assert.equal(r.title,'');
assert.equal(meshExternalRow({...app,starting:true}),null);
assert.equal(meshExternalRow({}),null);
assert.equal(meshExternalRow({active:true,title:'Own'}),null);
assert.equal(meshExternalRow(ext).sig,meshExternalRow(JSON.parse(JSON.stringify(ext))).sig);
"""
    subprocess.run(["node", "-"], input=page[start:end]+script, text=True,
                   check=True, timeout=10)


def test_mesh_external_device_rows_are_keyed_dated_and_hide_stale_titles():
    if shutil.which("node") is None:
        pytest.skip("Node is required for browser helper assertions")
    page = panel_html()
    start = page.index("function meshDeviceRows(state){")
    end = page.index("  window.scRenderMeshRoom=function(state){", start)
    script = r"""
const assert=require('node:assert/strict');
const state={snapshot_age_ms:2000,external_devices:[
 {id:1,receiver:'Lounge TV',app:'YouTube',status:'playing',title:'Clip',observed_age_ms:3000},
 {id:2,receiver:'Kitchen',app:'iPlayer',status:'app_open',title:null,observed_age_ms:0},
 {id:3,receiver:'Bedroom',app:null,status:'paused',title:null,observed_age_ms:0},
 {id:4,receiver:'Odd',status:'guessed'}]};
const rows=meshDeviceRows(state);
assert.deepEqual(rows.map(r=>[r.key,r.label,r.detail]),[['1','Lounge TV','YouTube · Playing · Clip'],
 ['2','Kitchen','iPlayer · App open'],['3','Bedroom','Paused · Title not reported']]);
assert.match(rows[0].hover,/seen 5 s ago$/);
assert.match(rows[1].hover,/playback not confirmed/);
assert.equal(meshDeviceRows({...state,snapshot_age_ms:15000})[0].detail,'YouTube · Out of date');
assert.equal(meshDeviceRows({snapshot_age_ms:0,external_devices:[{...state.external_devices[0],observed_age_ms:44000}]})[0].detail,
 'YouTube · Last seen playing · Clip');
assert.deepEqual(meshDeviceRows({}),[]);
"""
    subprocess.run(["node", "-"], input=page[start:end]+script, text=True,
                   check=True, timeout=10)


def test_mesh_external_rows_are_outside_the_diagnostics_hidden_when_the_mesh_is_off():
    """One computer with no mesh is the ordinary home: the rows must still be reachable."""
    from html.parser import HTMLParser

    import portal

    class Parents(HTMLParser):
        stack, parents = [], {}

        def handle_starttag(self, tag, attrs):
            if tag in {"section", "div", "ul", "details"}:
                ident = dict(attrs).get("id")
                if ident:
                    self.parents[ident] = [item for item in self.stack if item]
                self.stack.append(ident or "")

        def handle_endtag(self, tag):
            if tag in {"section", "div", "ul", "details"} and self.stack:
                self.stack.pop()

    parser = Parents()
    parser.feed(portal._page_template().replace("<!--SC_MESH_DETAILS-->", panel_html(), 1))
    assert "meshPanel" in parser.parents["meshExternalRows"]
    assert "meshDetails" not in parser.parents["meshExternalRows"]
