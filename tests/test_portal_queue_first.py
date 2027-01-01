"""Portal room layout and truthful target/link state (headless)."""
from html.parser import HTMLParser
import re
import shutil
import subprocess

import pytest
import js_slice
import portal
from test_portal_pane_contract import PANES
from test_portal_pane_navigation import _hidden_by_css


class Layout(HTMLParser):
    def __init__(self):
        super().__init__()
        self.ids = {}

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if "id" in attrs:
            assert attrs["id"] not in self.ids
            self.ids[attrs["id"]] = attrs


def test_queue_is_first_and_links_remain_discoverable():
    html = portal._HTML
    page = Layout()
    page.feed(html)
    ids = list(page.ids)
    # Home pane leads (now playing), then Up Next, then Find (#324).
    assert ids.index("homePanel") < ids.index("playback") < ids.index("queuePanel")
    assert ids.index("queuePanel") < ids.index("findPanel")
    assert ids.index("queueAddToolbar") < ids.index("linkAcquisition") < ids.index("queue")
    assert page.ids["queueHeading"]["tabindex"] == "-1"
    assert "disabled" not in page.ids["linkInput"]
    assert "disabled" in page.ids["linkSubmit"]
    assert "#dashboard>#queuePanel{grid-column:1/-1}" in html
    assert "#dashboard[data-room-blade]>#queuePanel{grid-column:1/-1}" in html
    assert "\n  #queuePanel{grid-column:1/-1}" not in html
    assert page.ids["roomRenameLink"]["href"] == "#roomNameForm"
    assert "hidden" in page.ids["roomRenameLink"]
    assert '<span id="roomIdentityPrefix">In Room:</span>' in html
    assert page.ids["roomIdentityBox"]["class"] == "home-room-title"
    assert 'id="roomNameForm" hidden' in html and 'id="roomNameInput" maxlength="40"' in html
    assert 'id="homeChooseScreen"' in html
    assert 'class="primary-action"' in html and "Choose a file to cast" in html
    assert "No screen selected. Choose one before casting, or add your file to Up Next instead." in html
    for section in ("Your profile", "This browser only"):
        assert section in html


def test_queue_select_all_shown_uses_signature_sweep():
    page = Layout()
    page.feed(portal._HTML)
    button = page.ids["selectVisibleQueue"]
    assert button["data-entry-action"] == "true"
    assert button["type"] == "button"
    assert "disabled" in button
    assert "secondary" not in button.get("class", "").split()
    assert "data-entry-action" not in page.ids["clearQueueSelection"]


def test_queue_mesh_targets_uses_signature_sweep():
    page = Layout()
    page.feed(portal._HTML)
    link = page.ids["queueMeshLink"]
    assert link["data-entry-action"] == "true"
    assert link["href"] == "#meshPanel"
    assert "hidden" in link
    assert "Open Mesh" in link["title"]


def test_room_heading_and_rename_controls_follow_host_permission():
    if not shutil.which("node"):
        pytest.skip("Node.js needed for headless browser checks")
    html = portal._HTML
    script = html.split("<script>", 1)[1].split("</script>", 1)[0]
    identity = script[script.index("function renderRoomIdentity(room){"):
                      script.index("function renderRoom(room){")]
    harness = r"""
const assert=require("node:assert/strict");
const elements={roomRenameLink:{hidden:true},roomNameForm:{hidden:true},roomNameInput:{value:""},
  homeHeading:{textContent:"Your room"},joinTitle:{textContent:"Join the house"},
  hostSettingsControls:{hidden:false}};
const document={activeElement:null};
const $=id=>elements[id];
let hostSettingsLoads=0;
const accessRenders=[];
const window={scRenderHostAccess:room=>accessRenders.push(room)};
function loadHostSettings(){hostSettingsLoads++}
"""
    scenario = r"""
renderRoomIdentity({name:"Lounge",can_rename:true});
assert.equal(elements.homeHeading.textContent,"Lounge");
assert.equal(elements.joinTitle.textContent,"Join Lounge");
assert.equal(elements.roomRenameLink.hidden,false);
assert.equal(elements.roomNameForm.hidden,false);
assert.equal(elements.roomNameInput.value,"Lounge");
assert.equal(hostSettingsLoads,1);
assert.equal(elements.hostSettingsControls.hidden,false);
renderRoomIdentity({name:"Studio",can_rename:false});
assert.equal(elements.homeHeading.textContent,"Studio");
assert.equal(elements.roomRenameLink.hidden,true);
assert.equal(elements.roomNameForm.hidden,true);
assert.equal(hostSettingsLoads,1);
assert.equal(elements.hostSettingsControls.hidden,true);
assert.deepEqual(accessRenders,[{name:"Lounge",can_rename:true},{name:"Studio",can_rename:false}]);
"""
    subprocess.run(["node", "-"], input=harness + identity + scenario,
                   text=True, check=True, timeout=30)


def test_destination_and_link_controls_without_receiver_or_provider():
    if not shutil.which("node"):
        pytest.skip("Node.js needed for headless browser checks")
    html = portal._HTML
    # Only the destination renderer is exercised; stop before the transport rollback
    # helpers (they call playhead/toggle helpers this harness never defines).
    target = js_slice.functions(html, "playbackFeedback", "quickCastDestinationCopy", "roomTimelineCopy", "renderQueueDestination")
    origin = js_slice.functions(html, "sourceResumeStart")
    links = html[html.index("function updateLinkControls("):
                 html.index("function renderLinkJobs(")]
    harness = """
const assert=require("node:assert/strict");
const elements={linkInput:{value:"magnet:?xt=urn:btih:0123456789abcdef0123456789abcdef01234567"},meshNavLink:{hidden:true},meshDetails:{hidden:true}};
const $=id=>elements[id] ||= {};
let linkCapabilities={},linkStorageAvailable=null,linkOwnerEnabled=null,linkPosting=false,
    youtubeSearchBusy=false;
"""
    checks = """
renderQueueDestination({});
assert.equal($("quickCastStatus").textContent,"No screen selected. Choose one before casting, or add your file to Up Next instead.");
assert.equal($("liveRoomTarget").textContent,"No casting target selected");
assert.equal($("liveRoomPlayback").textContent,"Playback state unavailable");
renderQueueDestination({receiver:"Lounge TV",state_label:"Idle",title:"Old",active:false});
assert.equal($("quickCastStatus").textContent,"Selected screen: Lounge TV. SmoothCast checks availability before sending any file.");
assert.equal($("liveRoomTarget").textContent,"Lounge TV");
assert.equal($("liveRoomPlayback").textContent,"Idle");
renderQueueDestination({receiver:"Lounge TV",state_label:"Playing",title:"Film",active:true});
assert.equal($("liveRoomPlayback").textContent,"Playing · Film");
renderQueueDestination({receiver:"Lounge TV",state_label:"State unavailable",cast_feedback:{receiver:"Lounge TV",state:"failed",message:"Receiver did not return status."}});
assert.equal($("liveRoomPlayback").textContent,"Cast failed: Receiver did not return status.");
renderQueueDestination({receiver:"Bedroom TV",state_label:"Idle",cast_feedback:{receiver:"Lounge TV",state:"failed",message:"Old failure"}});
assert.equal($("liveRoomPlayback").textContent,"Idle");
updateLinkControls();
assert.equal($("linkInput").disabled,false);
assert.equal($("linkSubmit").disabled,true);
linkCapabilities={magnet:true};
updateLinkControls();
assert.equal($("linkSubmit").disabled,false);
linkPosting=true;
updateLinkControls();
assert.equal($("linkInput").disabled,true);
assert.equal($("linkSubmit").disabled,true);
"""
    subprocess.run(["node", "-"], input=harness + "const clock=String;\n" + origin + target + links + checks,
                   text=True, check=True, timeout=30)


def test_find_and_now_playing_have_exclusive_full_width_blades():
    # Updated for the current routing (#3990/#4001/#4041): the page CSS hides every other pane
    # with per-blade `display:none!important` rules, `mediaPanel` is a blade, and syncRoomBlade
    # keys scrolling on `lastNavigatedHash` and only moves focus for blade/queue/upload/playback
    # targets. Intent unchanged: each blade is exclusive and full width. The per-pane CSS
    # contract is also asserted in test_portal_pane_contract.py / test_portal_pane_navigation.py.
    html = portal._HTML
    for blade in PANES:
        assert (f'#dashboard[data-room-blade="{blade}"]>:not(nav):not(#errorDash):not(#{blade})'
                in html), blade
        hidden = _hidden_by_css(blade)
        assert blade not in hidden and hidden == set(PANES) - {blade}, blade
    assert _hidden_by_css(None) == set(PANES) - {"homePanel"}
    assert ('#dashboard:not([data-room-blade])>:not(nav):not(#errorDash):not(#homePanel)'
            '{display:none!important}') in html
    assert ('#dashboard[data-room-blade]>#findPanel,#dashboard[data-room-blade]>#projectsPanel,'
            '#dashboard[data-room-blade]>#advancedPanel'
            '{grid-column:1/-1}') in html
    assert ('#dashboard[data-room-blade]>#homePanel,#dashboard[data-room-blade]>#peoplePanel,'
            '#dashboard[data-room-blade]>#meshPanel'
            '{grid-column:1/-1}') in html
    assert '#dashboard[data-room-blade]>#queuePanel{grid-column:1/-1}' in html
    assert 'id="findHeading" class="pane-title" tabindex="-1"' in html
    assert 'id="roomSettingsHeading" class="pane-title" tabindex="-1"' in html
    assert 'id="localLiveHeading" tabindex="-1"' in html
    assert 'syncRoomBlade();\n    lastNavigatedHash=location.hash;\n    window.scrollTo' in html
    if not shutil.which("node"):
        pytest.skip("Node.js needed for blade navigation checks")
    router = html[html.index("  let lastNavigatedHash=null;"):
                  html.index('  window.addEventListener("hashchange",()=>syncRoomBlade(true));')]
    harness = r"""
const location={hash:""},document={activeElement:null};
const window={scrolls:0,scrollTo(){this.scrolls++}};
const make=id=>({id,attrs:{},scrolls:0,focuses:0,parent:null,parentElement:null,owner:null,hidden:false,
  closest(){return this.owner},getClientRects(){return [1]},
  contains(x){return x===this||x?.parent===this},scrollIntoView(){this.scrolls++},
  focus(){this.focuses++;document.activeElement=this},setAttribute(k,v){this.attrs[k]=v},
  removeAttribute(k){delete this.attrs[k]},getAttribute(k){return this.attrs[k]??null}});
const dash=make("dashboard");
const panels=["homePanel","queuePanel","findPanel","mediaPanel","peoplePanel","meshPanel","advancedPanel"];
const elements={};
for(const id of panels){const p=make(id);p.parentElement=dash;p.owner=p;elements[id]=p}
// Inner elements as shipped: playback lives in Home, uploadCard in Queue, localLivePanel in Mesh.
for(const [id,pane] of Object.entries({playback:"homePanel",uploadCard:"queuePanel",
  localLivePanel:"meshPanel",screensPanel:"meshPanel",findInput:"findPanel"})){
  const e=make(id);e.parent=elements[pane];e.owner=elements[pane];elements[id]=e}
for(const [head,parent] of Object.entries({queueHeading:"queuePanel",uploadHeading:"uploadCard",
  playbackHeading:"playback",homeHeading:"homePanel",findHeading:"findPanel",peopleHeading:"peoplePanel",
  screensPanelHeading:"screensPanel",meshTitle:"meshPanel",roomSettingsHeading:"advancedPanel",
  localLiveHeading:"localLivePanel"})){elements[head]=make(head);elements[head].parent=elements[parent];}
const links=panels.map(id=>{const a=make(id);a.attrs.href="#"+id;return a});
dash.contains=x=>!!x&&x!==dash&&Object.values(elements).includes(x);dash.querySelectorAll=()=>links;
const $=id=>elements[id]||null;
const check=(ok,msg)=>{if(!ok)throw Error(msg)};
const current=()=>links.filter(a=>a.getAttribute("aria-current")==="page").map(a=>a.id).join(",");
"""
    checks = r"""
syncRoomBlade();
check(!dash.getAttribute("data-room-blade"),"no blade at rest");
check(current()==="homePanel","home link is current when no blade is selected");
location.hash="#findPanel";syncRoomBlade(true);
check(dash.getAttribute("data-room-blade")==="findPanel"&&current()==="findPanel"
  &&elements.findHeading.focuses===1&&window.scrolls===1,"find blade");
location.hash="#advancedPanel";syncRoomBlade(true);
check(dash.getAttribute("data-room-blade")==="advancedPanel"&&current()==="advancedPanel"
  &&elements.roomSettingsHeading.focuses===1,"settings blade");
location.hash="#queuePanel";syncRoomBlade(true);
check(dash.getAttribute("data-room-blade")==="queuePanel"&&current()==="queuePanel"
  &&window.scrolls===3&&elements.queueHeading.focuses===1,"queue scrolls to top and focuses its heading");
location.hash="#playback";syncRoomBlade(true);
check(dash.getAttribute("data-room-blade")==="homePanel"&&current()==="homePanel"
  &&elements.playback.scrolls===1&&elements.playbackHeading.focuses===1,
  "playback lives in the Home blade: selects it, scrolls to it and focuses its heading");
document.activeElement=elements.findInput;location.hash="#findInput";syncRoomBlade(true);
check(dash.getAttribute("data-room-blade")==="findPanel"&&elements.findInput.scrolls===1
  &&elements.findHeading.focuses===1&&document.activeElement===elements.findInput,
  "a deep link keeps the focused input");
location.hash="#localLivePanel";syncRoomBlade(true);
check(dash.getAttribute("data-room-blade")==="meshPanel"&&elements.localLivePanel.scrolls===1
  &&elements.localLiveHeading.focuses===0,"the live panel lives inside the mesh blade and is scrolled to");
location.hash="#screensPanel";syncRoomBlade(true);
check(dash.getAttribute("data-room-blade")==="meshPanel"&&current()==="meshPanel"
  &&elements.screensPanel.scrolls===1&&elements.screensPanelHeading.focuses===1,
  "legacy screen link selects Mesh and focuses its nested heading");
location.hash="#homePanel";dash.hidden=true;syncRoomBlade(true);
check(elements.homeHeading.focuses===0,"a signed-out page does not steal focus");
dash.hidden=false;syncRoomBlade(true);
check(elements.homeHeading.focuses===1,"focus returns after joining");
location.hash="";syncRoomBlade(true);
check(!dash.getAttribute("data-room-blade")&&current()==="homePanel","home clears the blade");
"""
    subprocess.run(["node", "-"], input=harness + router + checks,
                   text=True, check=True, timeout=30)


def test_queue_workspace_consolidates_controls_without_losing_routes():
    html = portal._HTML
    page = Layout()
    page.feed(html)
    ids = list(page.ids)
    assert ids.index("queueAddToolbar") < ids.index("queueContribution") < ids.index("queue") < ids.index("queueManagement")
    assert ids.index("queueManagement") < ids.index("queueMeshLink") < ids.index("queueFeedback")
    assert ids.index("queueHeading") < ids.index("queueAddToolbar") < ids.index("openUploadEntry") < ids.index("queue")
    assert ids.index("queueContribution") < ids.index("uploadCard")
    assert ids.index("openFindEntry") < ids.index("queueShareFolder") < ids.index("queueHelp") < ids.index("queueContribution")
    assert ids.index("uploadCard") < ids.index("linkAcquisition") < ids.index("queueTransferSummary") < ids.index("queue")
    assert 'aria-label="Queue help">Help</summary>' in html
    assert "open" not in page.ids["queueHelp"]
    assert "How uploads and Play now work" not in html
    assert 'class="upload-view-queue"' not in html
    for control in ("selectVisibleQueue", "clearQueueSelection", "moveSelectedEarlier",
                    "moveSelectedLater", "removeSelectedQueue", "clearQueue", "videoFile",
                    "uploadQueue", "uploadButton", "pauseUpload", "cancelUpload",
                    "transferJourney", "transferRate", "transferEta", "transferTech",
                    "linkInput", "linkSubmit", "openFindEntry"):
        assert control in page.ids
    assert page.ids["openUploadEntry"]["aria-controls"] == "queueAddDialog"
    assert page.ids["openUploadEntry"]["aria-haspopup"] == "dialog"
    assert page.ids["queueAddNext"]["href"] == "#uploadCard"
    assert page.ids["openLinkAcquisition"]["href"] == "#linkAcquisition"
    assert page.ids["openFindEntry"]["href"] == "#findPanel"
    assert page.ids["queueAddToolbar"]["aria-labelledby"] == "contributeHeading"
    assert page.ids["queueShareFolder"]["aria-label"] == "Add a library folder as a mesh shared source"
    for ident in ("openUploadEntry", "queueAddNext", "openLinkAcquisition", "openFindEntry", "queueShareFolder"):
        assert page.ids[ident]["title"]
    assert "main:has(#dashboard:not([hidden])){width:100%;max-width:none;" in html


def test_queue_feedback_has_no_idle_approval_message():
    html = portal._HTML
    page = Layout()
    page.feed(html)
    assert page.ids["queueFeedback"]["role"] == "status"
    assert page.ids["queueFeedback"]["aria-live"] == "polite"
    assert 'id="queueFeedback" class="field-hint" role="status" aria-live="polite"></p>' in html
    assert "#queuePanel #queueFeedback:empty{" in html
    assert "Changes are confirmed by the room." not in html


def test_queue_adaptive_detail_has_all_contribution_routes():
    page = Layout()
    page.feed(portal._HTML)
    for ident, target in (("queueAddNext", "#uploadCard"),
                          ("openLinkAcquisition", "#linkAcquisition"), ("openFindEntry", "#findPanel"),
                          ("queueShareFolder", "#hostFolders")):
        assert page.ids[ident]["href"] == target
    assert "hidden" in page.ids["queueShareFolder"]
    assert "hidden" in page.ids["queueTransferDiagnostics"]


def test_idle_queue_review_is_hidden_until_media_selection():
    page = Layout()
    page.feed(portal._HTML)
    assert page.ids["uploadCard"]["data-review"] == "idle"
    assert '#uploadCard[data-review="idle"]>:is(#videoFile,#uploadSelectionHint,#uploadSelectionSummary,.toggle,.actions){display:none}' in portal._HTML
    assert "card.dataset.review=files.length||pendingUpload||batchFiles||uploading" in portal._HTML
    assert 'document.querySelector("#queueHelp .help-body")' in portal._HTML


def test_queue_rows_have_lighter_masthead_blue_in_both_states():
    html = portal._HTML
    # Check the final shared row rules, not just a token elsewhere in the page.
    assert ('#queuePanel #queue>.queue-item,#queuePanel #queue>.queue-item:first-child,'
            '#queuePanel #queue>.queue-item:last-child{border-color:var(--info);'
            'background:color-mix(in srgb,var(--info) 26%,var(--input))}') in html
    assert ('#queuePanel #queue>.queue-item[data-expanded="true"]{border-left:3px solid var(--info);'
            'background:color-mix(in srgb,var(--info) 30%,var(--input))}') in html
    assert '#queuePanel #queue>.queue-item.now{border-left:3px solid var(--accent)}' in html


def test_current_queue_tint_and_link_layout_follow_visible_state():
    from portal_page_queue_finish_css import CSS

    # Final fragment, not an obsolete details[open] rule or a hard-coded colour.
    current = '#queuePanel #queue>.queue-item[data-queue-id]:not(.pinned)[aria-current="true"]'
    pinned = '#queuePanel #queue>.queue-item.pinned[aria-current="true"]'
    lead = ('#queuePanel #queue:not(:has(>.queue-item[aria-current="true"]))>'
            '.queue-item[data-queue-id]:not(.pinned):nth-child(1 of .queue-item[data-queue-id]:not(.pinned))')
    assert current + ",\n" + pinned + ",\n" + lead + "{\n" in CSS
    assert 'background:color-mix(in srgb,var(--info) 16%,var(--input));' in CSS
    assert 'background:color-mix(in srgb,var(--info) 34%,var(--input));' in CSS
    assert '#queuePanel #linkAcquisition[hidden]{display:none}' in CSS
    assert '#queuePanel #queueContribution>#linkAcquisition:not([hidden]){\n  grid-column:1/-1;' in CSS
    assert '#queuePanel #linkAcquisition #linkForm{grid-template-columns:auto minmax(0,1fr) auto}' in CSS
    assert '#queueAddDialog{width:min(94vw,64rem);' in CSS
    assert '#queueAddDialog .queue-add-options{grid-template-columns:repeat(2,minmax(0,1fr))}' in CSS
    assert portal._HTML.index(current + ",\n") > portal._HTML.index(
        'background:color-mix(in srgb,var(--info) 34%,var(--input));')

def test_closed_queue_help_is_one_button_in_the_row_of_queue_actions():
    """#10048: closed help never takes a row of its own; only opening it may widen it.

    The painted size at 320, 768 and 1280 px is measured in
    ``test_empty_up_next_explains_itself_and_disables_bulk_actions``.
    """
    html = portal._HTML
    row = html.split('class="queue-add-links"', 1)[1].split("</details>", 1)[0]
    assert "</div>" not in row.split('id="queueHelp"', 1)[0], "help left the row of action buttons"
    css = re.sub(r"/\*.*?\*/", "", "".join(re.findall(r"<style[^>]*>(.*?)</style>", html, re.S)), flags=re.S)
    closed, summary, opened = {}, {}, {}
    for selectors, body in re.findall(r"([^{}]+)\{([^{}]*)\}", css):
        rules = dict(re.sub(r"\s*!important", "", part).split(":", 1) for part in body.split(";") if ":" in part)
        for selector in selectors.split(","):
            for target, found in (("#queueHelp", closed), ("#queueHelp>summary", summary), ("#queueHelp[open]", opened)):
                if selector.strip().endswith(target):
                    found.update({name.strip(): value.strip() for name, value in rules.items()})
    assert closed["flex"] == "0 0 auto", "closed help keeps its own size"
    assert not {"width", "min-height", "flex-basis", "grid-column", "display"} & set(closed), closed
    assert closed["min-width"] == closed["margin"] == closed["padding"] == "0"
    assert summary["width"] == "max-content" and summary["min-width"] == summary["min-height"] == "44px"
    assert opened["flex-basis"] == "100%", "opened help may use the whole row"
