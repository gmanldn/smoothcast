"""Guest diagnostics distinguish missing local prerequisites from mesh availability."""
import shutil
import subprocess

import pytest
import js_slice
import portal


@pytest.mark.skipif(shutil.which("node") is None, reason="requires Node.js")
def test_link_prerequisites_explain_unavailable_worker_without_blocking_remote():
    page = portal._HTML
    controls = page[page.index("function updateLinkControls("):
                    page.index("function renderLinkJobs(")]
    harness = """
const assert=require("node:assert/strict");
const elements={linkInput:{value:"https://youtu.be/dQw4w9WgXcQ"}};const $=id=>elements[id]||= {};let linkCapabilities={},linkOwnerEnabled={youtube:true,magnet:true},linkLocalPrerequisites={youtube:{engine:false,probe:true,isolation:false},magnet:{engine:false,probe:false,isolation:true}},linkStorageAvailable=null,linkPosting=false,youtubeSearchBusy=false;
"""
    checks = """
assert.equal(updateLinkControls(),false);assert($("linkAvailability").textContent.includes("yt-dlp, isolated worker launcher"));linkCapabilities.youtube=true;assert.equal(updateLinkControls(),true);assert(!$("linkAvailability").textContent.includes("missing"));linkOwnerEnabled.youtube=false;linkCapabilities.youtube=false;updateLinkControls();assert($("linkAvailability").textContent.includes("enable guest downloads"));$("linkInput").value="magnet:?xt=urn:btih:"+"a".repeat(40);updateLinkControls();assert($("linkAvailability").textContent.includes("aria2c, FFprobe"));assert($("linkAvailability").textContent.includes("--setup-peer"));linkStorageAvailable=false;updateLinkControls();assert($("linkAvailability").textContent.includes("storage"));
"""
    subprocess.run(["node", "-"], input=harness + controls + checks,
                   text=True, check=True, timeout=30)

@pytest.mark.skipif(shutil.which("node") is None, reason="requires Node.js")
def test_find_says_how_to_get_a_download_worker():
    page = portal._HTML
    controls = page[page.index("function updateLinkControls("):page.index("function renderLinkJobs(")]
    harness = """
const assert=require("node:assert/strict");
const elements={};const $=id=>elements[id]||={};
let linkCapabilities={magnet_search:true,magnet:false},linkOwnerEnabled={youtube:true,magnet:true},linkStorageAvailable=true,linkPosting=false,youtubeSearchBusy=false,
linkLocalPrerequisites={youtube:{engine:true,probe:true,isolation:true},magnet:{engine:false,probe:true,isolation:true}};
"""
    checks = """
const shown=()=>{updateLinkControls();return $("magnetAvailability").textContent};
assert.match(shown(),/no qualified download worker available\\..*aria2c.*Maintenance → Check again/);
linkLocalPrerequisites.magnet.engine=true;
assert.match(shown(),/Maintenance → Check again/);assert(!shown().includes("missing"));
linkOwnerEnabled.magnet=false;
assert.match(shown(),/enable guest downloads/);assert(!shown().includes("Check again"));
linkOwnerEnabled.magnet=true;
globalThis.linkMagnetSetup="preparing";linkLocalPrerequisites.magnet.engine=false;
assert.match(shown(),/Getting magnet downloads ready…/);assert(!/Check again|aria2c|Ask the host/.test(shown()));
assert(!linkWorkerExplanation("youtube").includes("magnet"));
globalThis.linkMagnetSetup="";linkLocalPrerequisites.magnet.engine=true;
globalThis.linkWorkerUnsupported="Windows";
for(const search of [true,false]){linkCapabilities.magnet_search=search;
assert.match(shown(),/Magnet search and downloads are not available in SmoothCast for Windows yet/);
assert(!/install|curl|setup|Set up/i.test(shown()));}
$("linkInput").value="magnet:?xt=urn:btih:"+"a".repeat(40);updateLinkControls();
assert.match($("linkAvailability").textContent,/not available in SmoothCast for Windows yet/);
$("linkInput").value="";updateLinkControls();
assert.match($("linkAvailability").textContent,/not available in SmoothCast for Windows yet/);
assert(!/Maintenance|Ask the host/.test($("linkAvailability").textContent));
globalThis.linkWorkerUnsupported="";linkCapabilities.magnet_search=true;
const deadEnd=/Set up|setup|install|aria2c|--link-check/i;
globalThis.linkWorkerBlocked="downloads";linkLocalPrerequisites.magnet.engine=false;$("linkInput").value="";
assert.match(shown(),/^Search and copy magnets now; no qualified download worker available. Magnet downloads are not available here\\. On Ubuntu they work only in SmoothCast's \\.deb package/);
assert(!deadEnd.test(shown()));
assert.match($("linkAvailability").textContent,/Magnet downloads are not available here\\. On Ubuntu/);
$("linkInput").value="magnet:?xt=urn:btih:"+"a".repeat(40);updateLinkControls();
assert.match($("linkAvailability").textContent,/only in SmoothCast's \\.deb package/);assert(!deadEnd.test($("linkAvailability").textContent));
assert(!linkWorkerExplanation("youtube").includes("Ubuntu"));
globalThis.linkWorkerBlocked="all";linkCapabilities.magnet_search=false;
assert.match(shown(),/^Magnet search and downloads are not available here\\. On Ubuntu they work only in SmoothCast's \\.deb package/);assert(!deadEnd.test(shown()));
assert.match(linkWorkerExplanation("youtube"),/^YouTube search and downloads are not available on this Ubuntu version yet/);
globalThis.linkWorkerBlocked="";linkLocalPrerequisites.magnet.engine=true;linkCapabilities.magnet_search=true;$("linkInput").value="";
linkCapabilities.magnet=true;
assert(!shown().includes("worker"));
"""
    subprocess.run(["node", "-"], input=harness + controls + checks, text=True, check=True, timeout=30)


@pytest.mark.skipif(shutil.which("node") is None, reason="requires Node.js")
def test_live_maintenance_readiness_tracks_worker_not_last_setup_message():
    page = portal._HTML
    assert 'id="hostLinkLiveStatus"' in page
    assert 'Last setup: <span id="hostLinkSetupStatus"' in page
    js = js_slice.functions(page, "hostLinkReadiness", "renderHostLinkReadiness")
    harness = """
const assert=require("node:assert/strict");
let writes=0, text="";
const label={get textContent(){return text},set textContent(value){writes++;text=value}};
const $=id=>id==="hostLinkLiveStatus"?label:null;
"""
    checks = """
const state={link_owner_enabled:{youtube:true,magnet:true},
             link_capabilities:{youtube:false,magnet:false},
             link_search_available:true,magnet_search_available:true,
             link_local_prerequisites:{magnet:{engine:false,probe:true,isolation:true}}};
renderHostLinkReadiness(state);
assert(text.includes("YouTube — Search only")&&text.includes("BitTorrent — Missing aria2c"));
renderHostLinkReadiness(state);assert.equal(writes,1);
state.link_local_prerequisites.magnet.engine=true;
state.link_deferred_kinds=["magnet"];renderHostLinkReadiness(state);
assert(text.includes("Waiting for downloads to finish"));
state.link_deferred_kinds=[];state.link_capabilities.magnet=true;renderHostLinkReadiness(state);
assert(text.includes("BitTorrent — Ready")&&!text.includes("Waiting"));
state.link_storage_available=false;renderHostLinkReadiness(state);
assert(text.includes("BitTorrent — Storage unavailable"));
state.link_owner_enabled.magnet=false;renderHostLinkReadiness(state);
assert(text.includes("BitTorrent — Off"));
assert(hostLinkReadiness({}).includes("BitTorrent — Unknown"));
assert.match(hostLinkReadiness({link_worker_blocked:"downloads",magnet_search_available:true}),/YouTube — Unknown · BitTorrent — Search only; downloads on Ubuntu need the \\.deb package$/);
assert.match(hostLinkReadiness({link_magnet_setup:"preparing",link_owner_enabled:{youtube:true,magnet:true},link_local_prerequisites:{magnet:{engine:false}}}),/YouTube — Not ready · BitTorrent — Getting ready$/);
assert.match(hostLinkReadiness({link_worker_blocked:"all"}),/YouTube — Not available on this Ubuntu version yet · BitTorrent — On Ubuntu this needs the \\.deb package$/);
"""
    subprocess.run(["node", "-"], input=harness + js + checks,
                   text=True, check=True, timeout=30)


@pytest.mark.skipif(shutil.which("node") is None, reason="requires Node.js")
def test_torrent_settings_separate_configuration_search_and_worker_readiness():
    page = portal._HTML
    assert 'id="torrentRuntimeStatus" class="source-state" role="status"' in page
    js = js_slice.functions(page, "sourceList", "sourceSummaryText", "torrentRuntimeText", "renderTorrentReadiness")
    harness = """
const assert=require("node:assert/strict");
const line={textContent:"",dataset:{}},$=id=>id==="torrentRuntimeStatus"?line:null;
const linkWorkerExplanation=()=> "Missing aria2c. Check Maintenance.";
"""
    checks = """
const setup=sourceSummaryText({sites:2,addons:1,trackers:20,dht:true});
assert(setup.includes("Search sources configured: 2 torrent sites"));
assert(setup.includes("Peer discovery configured: 20 trackers"));
assert(!setup.includes("Nothing is missing"));
renderTorrentReadiness({magnet_search_available:true,link_capabilities:{magnet:false}});
assert(line.textContent.includes("Title search: Available. Download worker: Unavailable."));
assert(line.textContent.includes("aria2c"));assert.equal(line.dataset.tone,"bad");
renderTorrentReadiness({magnet_search_available:true,link_capabilities:{magnet:true}});
assert.equal(line.dataset.tone,"good");assert(!line.textContent.includes("aria2c"));
renderTorrentReadiness(null);assert(line.textContent.includes("unknown"));assert.equal(line.dataset.tone,"idle");
renderTorrentReadiness({});assert(line.textContent.includes("Not yet confirmed"));assert.equal(line.dataset.tone,"idle");
renderTorrentReadiness({magnet_search_available:true,link_capabilities:{magnet:true},link_storage_available:false});
assert(line.textContent.includes("Storage unavailable"));assert.equal(line.dataset.tone,"bad");
"""
    subprocess.run(["node", "-"], input=harness + js + checks, text=True, check=True, timeout=30)
    assert "globalThis.scTorrentReadiness?.(state)" in page
    assert "globalThis.scTorrentReadiness?.(null)" in page
