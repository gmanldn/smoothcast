"""Static and handler contracts for the queued-media chooser (#9405). No receiver."""
import re
import shutil
import subprocess
from html.parser import HTMLParser
from xml.etree import ElementTree

import pytest

import portal_local_preview as lp


def _ids(markup):
    return re.findall(r'<button id="(\w+)"', markup)


def test_play_locally_and_play_to_device_are_adjacent_and_lead_the_bar():
    """Retain #5291 adjacency and leading order in the replacement modal."""
    chooser = lp.HTML.split('<dialog id="localPreviewChooser"', 1)[1].split("</dialog>", 1)[0]
    ids = _ids(chooser)
    assert ids[:2] == ["localPreviewPlay", "localPreviewDevice"]
    assert chooser.index("localPreviewItem") < chooser.index("localPreviewPlay")


def test_play_locally_and_play_to_device_exist_only_in_the_dialog():
    player, chooser = lp.HTML.split('<dialog id="localPreviewChooser"', 1)
    assert "local-preview-bar" not in lp.HTML + lp.CSS
    assert 'id="localPreviewStop"' in player
    assert 'id="localPreviewVideo"' in player
    assert not any(f'id="{ident}"' in player for ident in
                   ("localPreviewItem", "localPreviewPlay", "localPreviewDevice"))
    assert _ids(chooser) == ["localPreviewPlay", "localPreviewDevice", "localPreviewChooserCancel"]
    assert chooser.index("localPreviewItem") < chooser.index("localPreviewPlay")


def test_device_play_is_disabled_until_a_target_is_confirmed():
    tag = re.search(r'<button id="localPreviewDevice"[^>]*>', lp.HTML).group(0)
    assert " disabled" in tag and "Ask before" in tag


def test_buttons_keep_a_44px_touch_target_and_local_only_labelling():
    assert "#localPreviewChooser button,#localPreviewChooser select{min-height:44px}" in lp.CSS
    assert "independently of the TV" in lp.HTML


def test_thin_seek_track_keeps_the_touch_target():
    css = lp.CSS
    assert "#seek::-webkit-slider-runnable-track{height:6px" in css
    assert "#seek::-moz-range-track" in css
    assert not re.search(r"#seek\{[^}]*height:\s*[0-9.]+px", css), "input box must stay full height"


def test_preview_pane_is_single_column_and_hides_the_poster():
    """The local view replaces the whole room overview, poster included (#10011)."""
    import portal

    local = "#playback:has(#localPreview[data-view=local]:not([hidden]))"
    assert local + ">:is(.np-overview,.np-timeline,.np-control-deck," in lp.CSS
    assert "#localPreview{grid-column:1/-1;" in lp.CSS
    assert "#localPreview[data-view=room]" in lp.CSS
    # The child selector only reaches the poster if the served page nests it this way.
    served = ElementTree.Element("page")
    stack = [served]

    class Tree(HTMLParser):
        def handle_starttag(self, tag, attrs):
            node = ElementTree.SubElement(stack[-1], tag, {key: value or "" for key, value in attrs})
            if tag not in ("br", "hr", "img", "input", "link", "meta", "source", "track"):
                stack.append(node)

        def handle_endtag(self, tag):
            for index in range(len(stack) - 1, 0, -1):
                if stack[index].tag == tag:
                    del stack[index:]
                    return

    Tree().feed(portal._HTML)
    overview = served.find(".//section[@id='playback']/div[@class='np-overview']")
    assert overview is not None and overview.find(".//figure[@id='livePoster']") is not None
    for ident in ("localPreviewViewSwitch", "localPreviewAudioCard", "localPreviewTitle"):
        assert f'id="{ident}"' in lp.HTML


def test_independent_queue_player_has_explicit_disclosure_and_cannot_displace_transport():
    import portal

    assert '<details id="localPreview" hidden' in lp.HTML
    assert 'aria-haspopup="dialog" aria-controls="localPreviewChooser"' in lp.HTML
    assert '#localPreview>summary{display:list-item' in lp.CSS
    assert '#localPreviewChooser:not([open]){display:none!important}' in lp.CSS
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
let chooserOpen=false;const closeQueueChooser=()=>{chooserOpen=false};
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
root.open=true;chooserOpen=true;update({},"new");assert.equal(root.open,false);assert.equal(chooserOpen,false);
root.open=true;chooserOpen=true;update({queue:[]},"new");assert.equal(root.hidden,true);assert.equal(root.open,false);assert.equal(chooserOpen,false);
update({},"new");assert.equal(root.open,false);
running=true;update({state:"EXTERNAL"},"new");assert.equal(root.open,true);assert.equal(running,true);
update({state:"PLAYING"},"new");assert.equal(running,true);
update({queue:[]},"new");assert.equal(running,false);assert.equal(root.open,true);assert(notes.at(-1).includes("removed"));
chooserOpen=true;window.scLocalPreview.reset();assert.equal(root.open,false);assert.equal(root.hidden,true);assert.equal(chooserOpen,false);
update();assert.equal(root.open,false);
"""
    result = subprocess.run(["node", "-"], input=harness + "window.scLocalPreview={" + controls + "};" + checks,
                            capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr


def test_explicit_chooser_actions_never_start_playback_on_open_or_cancel():
    start = lp.SCRIPT.index("const chooser=document.getElementById")
    end = lp.SCRIPT.index('stop.addEventListener("click"', start)
    harness = r"""
const assert=require("node:assert/strict");
const nodes={};
function el(id){return nodes[id]??=( {open:false,hidden:false,events:{},
  addEventListener(type,fn){this.events[type]=fn},
  showModal(){this.open=true},close(){this.open=false}} )}
const document={getElementById:el};
const root=el("localPreview"),play=el("localPreviewPlay"),device=el("localPreviewDevice");
let session="auth",source={id:"a"},running=false,playlist=[source],starts=0,casts=[];
const begin=()=>{starts++},window={dispatchEvent:e=>casts.push(e.detail.id)};
const CustomEvent=function(type,opts){this.detail=opts.detail};
"""
    checks = r"""
const click=node=>node.events.click({preventDefault(){}});
assert.equal(chooser.open,false);
click(play);click(device);assert.equal(starts,0);assert.equal(casts.length,0);
let stopped=false;chooser.events.keydown({stopPropagation(){stopped=true}});assert.equal(stopped,true);
click(disclosure);assert.equal(chooser.open,true);assert.equal(starts,0);
click(el("localPreviewChooserCancel"));assert.equal(chooser.open,false);assert.equal(starts,0);
click(disclosure);click(play);assert.equal(chooser.open,false);assert.equal(starts,1);
click(disclosure);click(device);assert.equal(chooser.open,false);assert.equal(casts[0],"a");
running=true;click(disclosure);click(play);assert.equal(starts,1);
closeQueueChooser();session=null;click(disclosure);assert.equal(chooser.open,false);
session="auth";root.hidden=true;click(disclosure);assert.equal(chooser.open,false);
"""
    result = subprocess.run(["node", "-"], input=harness + lp.SCRIPT[start:end] + checks,
                            capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
