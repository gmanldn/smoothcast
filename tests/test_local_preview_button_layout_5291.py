"""Static layout contract for the local preview bar (Refs #5291). No browser, no receiver."""
import re
import shutil
import subprocess

import pytest

import portal_local_preview as lp


def _ids(markup):
    return re.findall(r'<button id="(\w+)"', markup)


def test_play_locally_and_play_to_device_are_adjacent_and_lead_the_bar():
    bar = lp.HTML.split('class="local-preview-bar"', 1)[1].split("</div>", 1)[0]
    ids = _ids(bar)
    assert ids[:2] == ["localPreviewPlay", "localPreviewDevice"]
    assert bar.index("localPreviewItem") < bar.index("localPreviewPlay")


def test_device_play_is_disabled_until_a_target_is_confirmed():
    tag = re.search(r'<button id="localPreviewDevice"[^>]*>', lp.HTML).group(0)
    assert " disabled" in tag and "Ask before" in tag


def test_buttons_keep_a_44px_touch_target_and_local_only_labelling():
    assert "#localPreview .local-preview-bar button{min-height:44px}" in lp.CSS
    assert "independently of the TV" in lp.HTML


def test_thin_seek_track_keeps_the_touch_target():
    css = lp.CSS
    assert "#seek::-webkit-slider-runnable-track{height:6px" in css
    assert "#seek::-moz-range-track" in css
    assert not re.search(r"#seek\{[^}]*height:\s*[0-9.]+px", css), "input box must stay full height"


def test_preview_pane_is_single_column_and_hides_the_poster():
    assert "#playback:has(#localPreviewVideo:not([hidden])) .np-overview{grid-template-columns:minmax(0,1fr)}" in lp.CSS
    assert "#livePoster{display:none}" in lp.CSS


def test_independent_queue_player_has_explicit_disclosure_and_cannot_displace_transport():
    import portal

    assert '<details id="localPreview" hidden' in lp.HTML
    assert 'Play queued media locally or on device' in lp.HTML
    assert '#localPreview>summary{display:list-item' in lp.CSS
    assert '#localPreview:not([open])>.local-preview-bar' in lp.CSS
    assert portal._HTML.index('class="np-control-deck"') < portal._HTML.index('id="localPreview"') < portal._HTML.index('id="npFine"')
    assert portal._HTML.count('id="localPreview"') == 1
    assert 'anchor.after(root)' not in lp.SCRIPT


@pytest.mark.skipif(shutil.which("node") is None, reason="node is required")
def test_receiver_status_never_opens_closed_queued_media_disclosure():
    start = lp.SCRIPT.index("  update(s,credential){")
    end = lp.SCRIPT.index("  active(){", start)
    controls = lp.SCRIPT[start:end]
    harness = r"""
const assert=require("node:assert/strict");
const root={dataset:{},open:false,hidden:true},window={};
let running=false,session=null,source=null,removed=false,chosenLocal=null,roomBusy=false;
const device={},play={},picture={};
let playlist=[],clears=0,notes=[];
const clear=()=>{running=false;clears++},resetPicture=()=>{},updatePlaylist=s=>{playlist=s?.queue||[]};
const ready=()=>{},syncRoomTimeline=()=>{},syncControls=()=>{},note=text=>notes.push(text);
const select=s=>s?.queue?.[0]||null;
"""
    checks = r"""
const q={id:"a",key:"a",title:"Film"};
const update=(state={},credential="c")=>window.scLocalPreview.update({queue:[q],...state},credential);
update();assert.equal(root.hidden,false);assert.equal(root.open,false);
for(const state of [{active:true,state:"PLAYING"},{external_view:true},{state:"EXTERNAL"},
                    {state:"BUFFERING"},{active:false},{preparing:true}]){
  update(state);assert.equal(root.open,false);
}
root.open=true;update({state:"EXTERNAL"});update({state:"PLAYING"});assert.equal(root.open,true);
root.open=false;update();assert.equal(root.open,false);
root.open=true;update({},"new");assert.equal(root.open,false);
root.open=true;update({queue:[]},"new");assert.equal(root.hidden,true);assert.equal(root.open,false);
update({},"new");assert.equal(root.open,false);
running=true;update({state:"EXTERNAL"},"new");assert.equal(root.open,true);assert.equal(running,true);
update({state:"PLAYING"},"new");assert.equal(running,true);
update({queue:[]},"new");assert.equal(running,false);assert.equal(root.open,true);assert(notes.at(-1).includes("removed"));
window.scLocalPreview.reset();assert.equal(root.open,false);assert.equal(root.hidden,true);
update();assert.equal(root.open,false);
"""
    subprocess.run(["node", "-"], input=harness + "window.scLocalPreview={" + controls + "};" + checks,
                   text=True, check=True, timeout=30)
