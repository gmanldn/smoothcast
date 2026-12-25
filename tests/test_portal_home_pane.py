"""Ticket 624: the concise Home landing pane and its navigation.

The room dashboard now opens on a single Home pane that summarises the selected
device, the shared queue and who is in the room, and offers the four workflow
actions (upload/transfer, YouTube link, magnet link, find). These are pure
source/DOM checks: no GUI, network or receiver is touched.
"""
from __future__ import annotations

import shutil
import subprocess
from html.parser import HTMLParser

import pytest
import portal
from test_portal_pane_contract import room_nav_links


class _Home(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack: list[tuple[str, dict]] = []
        self.ids: list[str] = []
        self.parent: dict[str, str] = {}
        self.ancestors: dict[str, list[str]] = {}
        self.tags: dict[str, str] = {}
        self.anchors: list[dict] = []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if "id" in a:
            self.ids.append(a["id"])
            self.tags[a["id"]] = tag
            self.parent[a["id"]] = self.stack[-1][1].get("id", "") if self.stack else ""
            self.ancestors[a["id"]] = [t[1]["id"] for t in self.stack if "id" in t[1]]
        if tag == "a":
            self.anchors.append(a)
        void = {"meta", "link", "input", "img", "br", "hr", "source", "path"}
        if tag not in void:
            self.stack.append((tag, a))

    def handle_endtag(self, tag):
        for i in range(len(self.stack) - 1, -1, -1):
            if self.stack[i][0] == tag:
                del self.stack[i:]
                break


def _page():
    parser = _Home()
    parser.feed(portal._page().decode("utf-8"))
    return parser


def test_home_is_the_default_dashboard_pane_with_unique_ids():
    page = _page()
    assert len(page.ids) == len(set(page.ids)), "duplicate ids break DOM binding"
    assert page.tags["homePanel"] == "section"
    assert page.parent["homePanel"] == "dashboard"
    # Home and Queue are independently routed dashboard siblings.
    assert "homePanel" in page.ancestors["playback"]
    assert page.parent["queuePanel"] == "dashboard"
    assert "homePanel" not in page.ancestors["queuePanel"]
    assert page.parent["screensPanel"] == "meshPanel"
    assert [(a.get("href"), label) for a, label, _ in room_nav_links(portal._page().decode("utf-8"))
            if a.get("href") == "#queuePanel"] == [("#queuePanel", "Queue")]
    assert page.tags["homeHeading"] == "h2"
    assert '<a href="#playback">Now Playing</a>' not in portal._HTML
    assert 'id="homeHeading" class="pane-title" tabindex="-1"' in portal._HTML


def test_home_pane_has_a_nav_entry_and_the_four_workflow_actions():
    page = _page()
    nav = room_nav_links(portal._page().decode("utf-8"))
    assert [(a.get("href"), label) for a, label, _ in nav if a.get("href") == "#homePanel"] == [
        ("#homePanel", "Live")]
    expected = [
        ("homeUpload", "#uploadCard", None),
        ("homeYoutube", "#queuePanel", "youtube"),
        ("homeMagnet", "#queuePanel", "magnet"),
        ("homeFind", "#findPanel", None),
    ]
    actions = [a for a in page.anchors if "home-action" in a.get("class", "").split()
               and "homeActions" in page.ancestors.get(a.get("id"), [])]
    assert [(a.get("id"), a.get("href"), a.get("data-home-link")) for a in actions] == expected
    assert "homePanel" in page.ancestors["homeActions"]
    assert all(a.get("title", "").strip() for a in actions)
    assert all(target[1:] in page.ids for _, target, _ in expected)


def test_home_pane_surfaces_device_queue_and_people():
    page = _page()
    for element in ("receiver", "title", "queue", "queueCount", "homePeople"):
        assert element in page.ids, f"home pane must show {element}"
    assert page.tags["glance"] == "div"
    assert page.tags["glanceQueue"] == "a"
    assert 'id="glanceQueue" href="#queuePanel" aria-label="Open Up Next queue"' in portal._HTML
    assert "renderGlanceQueue(rows,total);" in portal._HTML
    assert 'function renderGlanceQueue(items,total){' in portal._HTML
    # The dedicated panes keep their own ids.
    for element in ("queue", "people", "playback"):
        assert element in page.ids


def test_home_glance_names_the_next_queue_item_and_waiting_count():
    if not shutil.which("node"):
        pytest.skip("Node.js needed for live Home queue summary check")
    html = portal._HTML
    start = html.index("function renderGlanceQueue(items,total){")
    # The function body closes at the first top-level brace; slicing to a later
    # marker pulled unrelated page wiring (event listeners) into the harness.
    end = html.index("\n}\n", start) + 2
    function = html[start:end]
    harness = r"""
const link={textContent:"",attrs:{},setAttribute(k,v){this.attrs[k]=v},getAttribute(k){return this.attrs[k]??null}};
const $=id=>id==="glanceQueue"?link:null;
const check=(ok,message)=>{if(!ok)throw Error(message)};
"""
    checks = r"""
renderGlanceQueue([]);
check(link.textContent==="Nothing waiting","empty queue is clear");
check(link.attrs["aria-label"]==="Up Next is empty. Open queue","empty queue has a clear accessible name");
renderGlanceQueue([{title:"  Quiet Film  "},{title:"Second"},{title:"Third"}]);
check(link.textContent==="Quiet Film · +2 more","next item and count are summarized");
check(link.attrs["aria-label"]==="Up Next: Quiet Film, 2 more waiting. Open queue","queue link explains its action");
"""
    subprocess.run(["node", "-"], input=harness + function + checks,
                   text=True, check=True, timeout=30)


def test_home_glance_names_online_people_and_omits_offline_guests():
    if not shutil.which("node"):
        pytest.skip("Node.js needed for live Home people summary check")
    html = portal._HTML
    start = html.index("function renderGlance(room){")
    end = html.index("\nfunction renderGlanceQueue", start)
    function = html[start:end]
    # Playback identity belongs to the canonical status renderer, not room participants.
    monitor = html[html.index("function monitorText(id,value){"):
                   html.index("\n", html.index("function monitorText(id,value){"))]
    title = html[html.index("function nowPlayingTitle("):
                 html.index("// Live card view (#2076)")]
    identity = html[html.index("function renderNowIdentity("):
                    html.index("function projectPosition(")]
    # Only applyStatus: cached first paint has separate wiring.
    status_start = html.index("function applyStatus(d){")
    status = html[status_start:html.index("\nfunction ", status_start + 1)]
    snapshot = "\n".join(
        line for line in status.splitlines()
        if ("const titleCopy=" in line
            or "renderNowIdentity(s,titleCopy);" in line
            or "const receiverCopy=" in line
            or 'monitorText("glanceWhere"' in line))
    harness = r"""
const assert=require("node:assert/strict");
const elements={glanceTitle:{textContent:""},glanceWhere:{textContent:""},glanceWho:{textContent:""},title:{textContent:"Movie"},receiver:{textContent:"Playing on: Lounge TV"}};
const $=id=>elements[id]||null;
const mediaKindLabel=()=>"";
const appPresence="";
const check=(ok,message)=>assert.ok(ok,message);
"""
    checks = r"""
renderGlance({me:{id:"me"},participants:[
  {id:"me",name:"Ari",online:true},{id:"sam",name:"Sam",online:true},
  {id:"jo",name:"Jo",online:true},{id:"alex",name:"Alex",online:false},
  {id:"lee",name:"Lee",online:true}
]});
check(elements.glanceWho.textContent==="You, Sam, Jo +1 more","online people are named and offline people omitted");
renderGlance({me:{id:"me"},participants:[{id:"me",name:"Ari",online:true}]});
check(elements.glanceWho.textContent==="Just you","empty room is clear");
commit({active:true,title:"Movie",receiver:"Lounge TV"});
check(elements.glanceTitle.textContent==="Movie","current title is shown");
check(elements.glanceWhere.textContent==="Lounge TV","selected target is shown");
const raw="Almost.Famous.2000.1080p.BluRay.mkv";
commit({active:true,title:raw,receiver:"Bedroom TV",cover_year:2000});
check(elements.title.textContent==="Almost Famous","headline remains compact");
check(elements.glanceTitle.textContent==="Almost Famous (2000)","glance preserves full film identity");
check(elements.glanceWhere.textContent==="Bedroom TV","changed target is shown");
renderGlance({me:{id:"me"},participants:[{id:"sam",name:"Sam",online:true}]});
check(elements.glanceWho.textContent==="You, Sam","people update independently");
check(elements.glanceTitle.textContent==="Almost Famous (2000)","participant refresh preserves identity");
check(elements.glanceWhere.textContent==="Bedroom TV","participant refresh preserves target");
commit({active:false,title:raw,receiver:""});
check(elements.glanceTitle.textContent==="Nothing playing","idle clears previous title");
check(elements.glanceWhere.textContent==="No TV or speaker yet","idle clears previous target");
commit({active:true,title:"",receiver:"Bedroom TV"});
check(elements.glanceTitle.textContent==="Media title unavailable","unknown title is not stale identity");
"""
    result = subprocess.run(
        ["node", "-"], input="\n".join((harness, function, monitor, title, identity,
                                       "function commit(s){\n" + snapshot + "\n}", checks)),
        text=True, capture_output=True, timeout=30)
    assert result.returncode == 0, result.stderr


def test_home_embeds_the_cast_entry_and_drops_the_old_welcome_block():
    page = _page()
    assert page.parent["castEntry"] == "homeFooter"
    assert page.parent["homeFooter"] == "homePanel"
    assert 'class="welcome"' not in portal._HTML


def test_default_view_is_home_and_every_panel_is_a_blade():
    html = portal._HTML
    assert ("#dashboard:not([data-room-blade])>:not(nav):not(#errorDash)"
            ":not(#homePanel){display:none!important}") in html
    for panel in ("homePanel", "queuePanel", "peoplePanel",
                  "meshPanel", "findPanel",
                  "advancedPanel"):
        assert f'#dashboard[data-room-blade="{panel}"]' in html
    assert ("#dashboard[data-room-blade]>#homePanel"
            ",#dashboard[data-room-blade]>#peoplePanel"
            ",#dashboard[data-room-blade]>#meshPanel"
            "{grid-column:1/-1}") in html


def test_home_rendering_hooks_wire_the_shared_snapshot():
    html = portal._HTML
    assert "function renderHomeQueue(items){" not in html
    assert "function renderHomePeople(room){" in html
    assert "renderQueue(s.queue,revision);" in html
    assert "renderHomePeople(room);" in html
    assert "homeQueueKey" not in html and "homePeopleKey" in html


def test_sync_home_blades_and_clears_back_to_home():
    if not shutil.which("node"):
        pytest.skip("Node.js needed for blade navigation checks")
    html = portal._HTML
    router = html[html.index("  let lastNavigatedHash=null;"):
                  html.index('  window.addEventListener("hashchange",()=>syncRoomBlade(true));')]
    harness = r"""
const location={hash:""},window={scrolls:0,scrollTo(){this.scrolls++}},document={activeElement:null};
const make=(id,blade=null)=>({id,attrs:{},scrolls:0,focuses:0,closest(){return blade||null},contains(x){return x===this||x?.parent===this},getClientRects(){return [{}]},scrollIntoView(){this.scrolls++},focus(){this.focuses++;document.activeElement=this},setAttribute(k,v){this.attrs[k]=v},removeAttribute(k){delete this.attrs[k]},getAttribute(k){return this.attrs[k]??null}});
const home=make("homePanel"),queue=make("queuePanel"),upload=make("uploadCard"),people=make("peoplePanel"),mesh=make("meshPanel"),find=make("findPanel");
home.closest=()=>home;queue.closest=()=>queue;upload.closest=()=>queue;upload.parent=queue;people.closest=()=>people;mesh.closest=()=>mesh;find.closest=()=>find;
const playback=make("playback");playback.closest=()=>home;playback.parent=home;
const live=make("localLivePanel");live.closest=()=>mesh;live.parent=mesh;
const homeHeading=make("homeHeading");homeHeading.parent=home;
const uploadHeading=make("uploadHeading");uploadHeading.parent=upload;
const elements={homePanel:home,playback,localLivePanel:live,queuePanel:queue,uploadCard:upload,peoplePanel:people,meshPanel:mesh,findPanel:find,homeHeading,uploadHeading};
const $=id=>elements[id]||null;
const links=["homePanel","queuePanel","peoplePanel","meshPanel","findPanel"].map(id=>{const a=make(id);a.attrs.href="#"+id;return a});
const dash=make("dashboard");dash.hidden=false;for(const panel of [home,queue,people,mesh,find])panel.parentElement=dash;dash.contains=x=>Object.values(elements).includes(x);dash.querySelectorAll=()=>links;
const check=(ok,msg)=>{if(!ok)throw Error(msg)};
"""
    checks = r"""
syncRoomBlade();check(!dash.getAttribute("data-room-blade"),"default shows home via overview");
for(const id of ["homePanel","peoplePanel","meshPanel","findPanel"]){
  location.hash="#"+id;syncRoomBlade(true);
  check(dash.getAttribute("data-room-blade")===id,"blade "+id);
}
location.hash="#queuePanel";syncRoomBlade(true);check(dash.getAttribute("data-room-blade")==="queuePanel","Queue deep link opens Queue");
location.hash="#uploadCard";syncRoomBlade(true);check(dash.getAttribute("data-room-blade")==="queuePanel","upload deep link opens Queue");
check(links[1].getAttribute("aria-current")==="page","Queue selected for upload");
check(upload.scrolls===1&&uploadHeading.focuses===1,"upload anchor scrolls and focuses");
location.hash="#localLivePanel";syncRoomBlade(true);check(dash.getAttribute("data-room-blade")==="meshPanel","legacy Live deep link opens Mesh");
location.hash="#playback";syncRoomBlade(true);check(dash.getAttribute("data-room-blade")==="homePanel","playback deep link opens Home");
check(links[0].getAttribute("aria-current")==="page","Home selected for playback");
location.hash="";syncRoomBlade();check(!dash.getAttribute("data-room-blade"),"home clears the blade");
check(links[0].getAttribute("aria-current")==="page","Home selected by default");
"""
    subprocess.run(["node", "-"], input=harness + router + checks,
                   text=True, check=True, timeout=30)


def test_mesh_combines_local_and_remote_activity():
    page = _page()
    assert page.parent["meshPanel"] == "dashboard"
    assert page.parent["localLivePanel"] == "meshPanel"
    assert page.parent["meshDetails"] == "meshPanel"
    assert sum(a.get("id") == "meshNavLink" and a.get("href") == "#meshPanel"
               for a in page.anchors) == 1
    assert '<a href="#localLivePanel">Live</a>' not in portal._HTML
    assert '#dashboard[data-room-blade="localLivePanel"]' not in portal._HTML


def test_queue_embeds_the_complete_uploader_without_a_separate_blade():
    page = _page()
    assert page.parent["queueContribution"] == "queuePanel"
    assert page.parent["uploadCard"] == "queueContribution"
    assert "queuePanel" in page.ancestors["uploadCard"]
    assert page.parent["queuePanel"] == "dashboard"
    assert page.tags["uploadHeading"] == "h3"
    assert '<a href="#uploadCard">Add files</a>' not in portal._HTML
    assert '#dashboard[data-room-blade="uploadCard"]' not in portal._HTML
    for element in ("videoFile", "uploadQueue", "uploadButton", "pauseUpload",
                    "cancelUpload", "transferJourney", "transferTech", "uploadStatus"):
        assert element in page.ids


def test_lower_live_disclosures_share_one_container_and_keep_all_actions():
    page = _page()
    assert page.parent["livePlaybackExtras"] == "playback"
    for ident in ("localPreview", "npFine", "nowMore"):
        assert page.parent[ident] == "livePlaybackExtras"
        assert page.tags[ident] == "details"
        assert page.ids.count(ident) == 1
    assert page.tags["localPreviewChooser"] == "dialog"
    assert page.ids.count("localPreviewChooser") == 1
    assert "localPreview" not in page.ancestors["localPreviewChooser"]
    for ident, owner in (("localPreviewPlay", "localPreviewChooser"), ("localPreviewDevice", "localPreviewChooser"),
                         ("localPreviewItem", "localPreviewChooser"),
                         ("liveDiagnosticsLink", "nowMore")):
        assert owner in page.ancestors[ident]
    assert "npFine" not in page.ancestors["seekBackTen"]  # the skips sit under the transport (#9362)
    assert "npFine" not in page.ancestors["toggleMute"]  # mute is never behind a disclosure (#9539)
    assert page.parent["homeFooter"] == "homePanel"
    assert portal._HTML.index('class="np-control-deck"') < portal._HTML.index('id="livePlaybackExtras"')
