"""Pure presentation of the host's torrent settings, in two groups (#10479).

"Where results come from" holds Prowlarr, add-ons and the open films; "How downloads
find people" holds trackers and DHT. A line at the top says what is set up and missing.
"""
from __future__ import annotations

import find_extras_view
import indexers_view
import magnet_tracker_box
import stremio_addons_view


def panel_html() -> str:
    return (_PANEL.replace("<!--SC_ADDONS-->", stremio_addons_view.SECTION_HTML, 1)
            .replace("<!--SC_INDEXERS-->", indexers_view.SECTION_HTML, 1)
            .replace("<!--SC_FIND_EXTRAS-->", find_extras_view.settings_html(), 1))


_PANEL = """
<section id="magnetSettingsPanel" class="preference-map" hidden aria-labelledby="magnetSettingsHeading">
<h4 id="magnetSettingsHeading">Torrent sources and trackers</h4>
<p id="sourceSummary" role="status"></p>
<p id="torrentRuntimeStatus" class="source-state" role="status">Waiting for current room status…</p>
<p class="field-hint">Only searching for and downloading torrents uses this page. A file you upload, or one that is already downloaded, needs none of it.</p>
<section class="source-group" aria-labelledby="sourceGroupHeading">
<h5 id="sourceGroupHeading">Where results come from</h5>
<p>These look up a title and list the torrents for it.</p>
<!--SC_INDEXERS-->
<!--SC_ADDONS-->
<div class="tracker-manager source-card">
<div class="tracker-heading"><h6>Built in</h6></div>
<div class="host-setting-grid">
<label class="host-setting" for="magnetSettingOpenFilms"><strong>Search reviewed open films</strong><input id="magnetSettingOpenFilms" form="magnetSettingsForm" type="checkbox" aria-describedby="magnetOpenFilmsHelp"><span id="magnetOpenFilmsHelp" class="field-hint setting-tooltip" role="tooltip">Why use it: finds four Creative Commons films from the Blender Foundation with nothing else set up: Big Buck Bunny, Cosmos Laundromat, Sintel and Tears of Steel. webtorrent.io is asked only when a search matches one of these titles. Default on.</span></label>
<label class="host-setting" for="magnetSettingLimit"><strong>Maximum search results</strong><input id="magnetSettingLimit" type="number" min="1" max="50" step="1" form="magnetSettingsForm" required aria-describedby="magnetLimitHelp"><span id="magnetLimitHelp" class="field-hint setting-tooltip" role="tooltip">Why use it: keep Find short on a phone, or raise it to see more of what your torrent sites and add-ons list (1 to 50).</span></label>
</div></div>
</section>
<form id="magnetSettingsForm">
<section class="source-group" aria-labelledby="peerGroupHeading">
<h5 id="peerGroupHeading">How downloads find people</h5>
<p>Once you pick a torrent, these find the people sharing it. They cannot search by title.</p>
<div class="tracker-manager source-card">
<div class="tracker-heading"><h6>Trackers</h6><span id="magnetTrackerCount" class="field-hint"></span></div>
<p>A tracker keeps a list of who is sharing a torrent, and every one here is asked for every download.</p>
<p id="trackerState" class="source-state"></p>
<p class="field-hint">Paste anything: one per line, separated by commas or spaces, or whole magnet links (their trackers are taken out for you).</p>
<label for="magnetSettingTrackers" class="sr-only">Trackers, one announce address per line</label>
<textarea id="magnetSettingTrackers" title="Why use it: keep every announce tracker you trust in one place. Paste a list, add a line or delete a line; nothing changes until you save." rows="14" maxlength="40000" spellcheck="false" autocapitalize="off" autocomplete="off" aria-describedby="magnetTrackerFeedback" placeholder="One announce address per line. Paste a whole list or magnet links; they are sorted out for you."></textarea>
<div class="queue-actions"><button id="magnetTrackerTidy" title="Why use it: put one tracker on each line, merge repeats and unpack pasted magnet links. Lines that cannot be used are kept so you can fix them." type="button" class="secondary">Tidy the list</button><button id="magnetTrackerBundled" title="Why use it: add the bundled public trackers that are missing from your list, without removing any of yours." type="button" class="secondary">Add the bundled trackers</button><button id="magnetTrackerUpstream" title="Fill available slots with the highest-ranked missing cached ngosang trackers, keeping your entries. Review and save; maximum 100." type="button" class="secondary">Add latest upstream trackers</button><button id="magnetTrackerTest" title="Why use it: save this list, then measure each of your trackers now: how fast it answers and how many peers it returns. The order of use follows the result." type="button" class="secondary">Save and test my trackers</button></div>
<p id="magnetTrackerUpstreamStatus" class="field-hint" role="status"></p>
<p id="magnetTrackerFeedback" class="field-hint" role="status" aria-live="polite"></p>
<ul id="magnetTrackerProblems" class="tracker-problems" aria-label="Lines that cannot be used"></ul>
<div class="tracker-heading"><h6>Order of use, as measured</h6><span id="magnetTrackerMeasured" class="field-hint"></span></div>
<p class="field-hint">Best first: trackers that return peers, most peers and quickest answer on top; then those that answer; then those not measured; last, those not answering. All are still used. Only HTTPS can be measured from this computer: plain HTTP and UDP (which needs a port) are used unmeasured. Each tracker learns your IP address and the torrent you chose. Private addresses, sign-in details and address parameters are refused.</p>
<ul id="magnetTrackerRows" aria-label="My trackers in order of use"></ul>
</div>
<div class="tracker-manager source-card">
<div class="tracker-heading"><h6>Peer discovery (DHT)</h6></div>
<p>DHT finds people through each other, with no tracker, so downloads still start when trackers are down.</p>
<p id="dhtState" class="source-state"></p>
<div class="host-setting-grid">
<label class="host-setting" for="magnetSettingDht"><strong>Enable DHT peer discovery</strong><input id="magnetSettingDht" type="checkbox" aria-describedby="magnetDhtHelp"><span id="magnetDhtHelp" class="field-hint setting-tooltip" role="tooltip">Why use it: finds peers without any tracker, so downloads still start when trackers are down. Default on.</span></label>
</div>
<div class="queue-actions"><button id="dhtTest" type="button" class="secondary" title="Why use it: check that this computer can reach the DHT. It asks once and downloads nothing.">Test</button></div>
<p id="dhtStatus" class="field-hint" role="status" aria-live="polite"></p>
</div>
</section>
<details class="help"><summary>Lists and automatic search</summary>
<!--SC_FIND_EXTRAS-->
</details>
<p class="field-hint">Prowlarr and add-ons are saved as you change them. Everything else on this page is saved with this button.</p>
<div class="queue-actions"><button type="submit" id="magnetSettingsSave" title="Why use it: apply this draft to future searches and downloads.">Save changes</button><button type="button" class="secondary" id="magnetSettingsDefaults" title="Why use it: return these options to their starting values; review before saving.">Restore defaults</button><button type="button" class="secondary" id="magnetSettingsRefresh" title="Why use it: refresh connected source status and tracker measurements without losing unsaved changes.">Refresh status</button></div>
<p id="magnetSettingsStatus" role="status" aria-live="polite"></p>
</form></section>"""


def settings_script() -> str:
    """Host Settings script for the magnet panel, spliced into the room page's main script scope."""
    return _SOURCES_SCRIPT + stremio_addons_view.SCRIPT + indexers_view.SCRIPT + _SETTINGS_SCRIPT + find_extras_view.script()


_SOURCES_SCRIPT = r"""let sourcePolicy=null;
function sourceList(parts){return parts.length>1?parts.slice(0,-1).join(", ")+" and "+parts[parts.length-1]:parts[0]||""}
function sourceSummaryText(have){
  // What is set up, then what is missing and what that means.
  const count=(n,one,many)=>n+" "+(n===1?one:many),sources=[],peers=[],missing=[];
  if(have.sites)sources.push(count(have.sites,"torrent site","torrent sites"));
  if(have.addons)sources.push(count(have.addons,"add-on that lists torrents","add-ons that list torrents"));
  if(have.films)sources.push("the four open films");
  if(have.trackers)peers.push(count(have.trackers,"tracker","trackers"));
  if(have.dht)peers.push("DHT");
  if(!have.addons&&!have.sites)missing.push("somewhere to search. Connect Prowlarr, or add an add-on that lists torrents. "+(have.films?"Until then Find lists only the four open films.":"Until then Find lists no torrents."));
  if(!have.trackers&&!have.dht)missing.push("a way to find people. Add trackers or turn DHT on, or downloads may never start.");
  return "Search sources configured: "+(sourceList(sources)||"none")+". Peer discovery configured: "+(sourceList(peers)||"none")+". "+(missing.length?"Missing: "+missing.join(" Also missing: "):"Test sources to confirm that they answer.");
}
function torrentRuntimeText(state, explanation=""){
  if(!state)return "Connection interrupted — live search and download readiness are unknown. Configuration below is last known.";
  const search=state.magnet_search_available===true?"Available":state.magnet_search_available===false?"Unavailable":"Not yet confirmed";
  const capable=state.link_capabilities?.magnet;
  const worker=state.link_storage_available===false?"Storage unavailable":capable===true?"Ready":capable===false?"Unavailable":"Not yet confirmed";
  return "Title search: "+search+". Download worker: "+worker+"."+((worker==="Unavailable"||worker==="Storage unavailable")&&explanation?" "+explanation:"");
}
function renderTorrentReadiness(state){
  const line=$("torrentRuntimeStatus");if(!line)return;
  const why=state?.link_storage_available===false?"Check download storage on the host.":
    state?.link_capabilities?.magnet===false?linkWorkerExplanation("magnet"):"";
  const text=torrentRuntimeText(state,why);
  if(line.textContent!==text)line.textContent=text;
  line.dataset.tone=state?.magnet_search_available===false||state?.link_storage_available===false||state?.link_capabilities?.magnet===false?"bad":
    state?.magnet_search_available===true&&state?.link_capabilities?.magnet===true?"good":"idle";
}
window.scTorrentReadiness=renderTorrentReadiness;
function paintSources(){
  if(!sourcePolicy||!addonShown||!indexerShown)return;
  const p=sourcePolicy,trackers=p.trackers.length,answering=magnetOwnerReport.filter(row=>row.health==="returning"||row.health==="responding").length;
  const text=sourceSummaryText({addons:addonShown.addons.filter(a=>a.on&&a.streams).length,sites:Number(indexerShown.in_use)||0,
    films:p.webtorrent,trackers,dht:p.dht});
  if($("sourceSummary").textContent!==text)$("sourceSummary").textContent=text;
  $("sourceSummary").dataset.tone=text.includes("Missing:")?"bad":"good";
  $("trackerState").textContent=trackers?trackers+" in use. "+(answering?answering+" answered when last measured.":"None measured as answering yet."):"None in use.";
  $("trackerState").dataset.tone=trackers?"good":"idle";
  $("dhtState").textContent=p.dht?"On.":"Off.";$("dhtState").dataset.tone=p.dht?"good":"idle";
}
async function testDht(){
  if(!csrf||stalePage||lastRoom?.can_rename!==true)return;
  const button=$("dhtTest"),status=$("dhtStatus"),session=csrf;
  button.disabled=true;status.dataset.ok="";status.textContent="Asking the DHT…";
  try{const data=await post("/api/settings/magnets",{test_dht:true});if(session===csrf){status.textContent=data.dht_test.message;status.dataset.ok=String(data.dht_test.ok)}}
  catch(error){if(session===csrf)status.textContent=error.message||"Could not test the DHT."}
  finally{button.disabled=false}
}
$("dhtTest").addEventListener("click",testDht);
"""

_SETTINGS_SCRIPT = r"""let magnetSettingsLoaded=false,magnetSettingsLoading=false,magnetDefaults=null,magnetSettingsRetryAt=0;
let magnetTrackerLimit=100,magnetOwnerReport=[],magnetTestPolls=0,magnetUpstreamTrackers=[];
function paintUpstreamTrackers(daily){
  const status=$("magnetTrackerUpstreamStatus");if(!status)return;
  magnetUpstreamTrackers=Array.isArray(daily?.upstream_trackers)?daily.upstream_trackers:[];
  const when=Number(daily?.tracker_checked);
  status.textContent=magnetUpstreamTrackers.length?magnetUpstreamTrackers.length+" upstream trackers cached"+(when>0?" · "+new Date(when*1000).toLocaleString():"")+(daily.sources?.["ngosang public trackers"]===false?" · last good list (refresh failed)":"")+".":"No upstream list cached yet. Enable Daily source check.";
}
function magnetSettingsUsable(on){for(const el of $("magnetSettingsForm").elements)el.disabled=!on;if(on)paintMagnetTrackers()}
""" + magnet_tracker_box.SCRIPT + r"""function renderMagnetSettings(data){
  const policy=data.policy;
  if(data.defaults)magnetDefaults=data.defaults;
  paintAddons(data.addons);paintIndexers(data.indexers);
  if(!policy)return;
  $("magnetSettingDht").checked=policy.dht;
  $("magnetSettingOpenFilms").checked=policy.webtorrent;
  $("magnetSettingLimit").value=String(policy.result_limit);
  if(Number.isSafeInteger(data.tracker_limit)&&data.tracker_limit>0)magnetTrackerLimit=data.tracker_limit;
  if(Array.isArray(data.owner_trackers))magnetOwnerReport=data.owner_trackers;
  setTrackerDraft(policy.trackers);
  if(data.addons){sourcePolicy=policy;paintSources()}   // "Restore defaults" is only a draft
  if(data.find_features)paintFindExtras(data);
  if(data.find_daily)paintUpstreamTrackers(data.find_daily);
}
async function loadMagnetSettings(){
  if(magnetSettingsLoaded||magnetSettingsLoading||!csrf||stalePage||Date.now()<magnetSettingsRetryAt)return;
  magnetSettingsLoading=true;const session=csrf;
  try{
    const response=await fetch("/api/settings/magnets",{credentials:"same-origin",cache:"no-store",headers:clientHeaders});
    const data=await response.json();
    if(session!==csrf||lastRoom?.can_rename!==true)return;
    if(!response.ok)throw Error(data.error||"These settings are unavailable");
    renderMagnetSettings(data);magnetSettingsUsable(true);$("magnetSettingsStatus").textContent="";
    $("magnetSettingsPanel").hidden=false;magnetSettingsLoaded=true;
  }catch(error){
    // Shown, never silent (#3148): the form stays disabled so unloaded defaults cannot be saved over the host's choices.
    if(session===csrf&&lastRoom?.can_rename===true){
      magnetSettingsUsable(false);$("magnetSettingsPanel").hidden=false;
      $("magnetSettingsStatus").textContent=(error.message||"These settings are unavailable")+". Retrying shortly…";
      magnetSettingsRetryAt=Date.now()+10000;
    }
  }finally{magnetSettingsLoading=false}
}
let findSharedAfter=0;
// Guests read the list switches and new releases; the host's own copy arrives with Settings. The room's
// own computer never asks: its old guest session is replaced while this would be in flight.
async function loadSharedFind(){
  if(!csrf||stalePage||(typeof HOST_CLIENT!=="undefined"&&HOST_CLIENT)||Date.now()<findSharedAfter)return;
  findSharedAfter=Date.now()+60000;const session=csrf;
  try{
    const response=await fetch("/api/find/links",{credentials:"same-origin",cache:"no-store",headers:clientHeaders});
    // Busy or restarting is no answer: keep what is shown. A refusal (403) withdraws it.
    if(!response.ok&&response.status!==403){findSharedAfter=Date.now()+10000;return}
    const data=response.ok?await response.json():{};
    if(session!==csrf||lastRoom?.can_rename===true)return;
    if(data.find_features)paintFindExtras(data);else $("findLists").hidden=true;
  }catch(_){findSharedAfter=Date.now()+10000}
}
window.scLoadSharedFind=loadSharedFind;
$("magnetSettingTrackers").addEventListener("input",()=>{paintMagnetTrackers();$("magnetTrackerFeedback").textContent=trackerDraftNote()});
$("magnetSettingTrackers").addEventListener("paste",()=>setTimeout(tidyTrackerBox,0));
$("magnetTrackerTidy").addEventListener("click",tidyTrackerBox);
$("magnetTrackerTest").addEventListener("click",()=>saveMagnetSettings(true));
$("magnetTrackerBundled").addEventListener("click",()=>{if(magnetDefaults)addMagnetTrackers(magnetDefaults.trackers||[])});
$("magnetTrackerUpstream").addEventListener("click",()=>{
  if(magnetUpstreamTrackers.length)importUpstreamTrackers(magnetUpstreamTrackers);
  else $("magnetTrackerFeedback").textContent="No upstream trackers cached. Refresh status after the daily source check.";
});
$("magnetSettingsDefaults").addEventListener("click",()=>{if(magnetDefaults){renderMagnetSettings({policy:magnetDefaults});$("magnetTrackerFeedback").textContent="Defaults restored to draft; save to apply."}});
$("magnetSettingsRefresh").addEventListener("click",async()=>{
  if(!csrf||stalePage||lastRoom?.can_rename!==true||magnetSettingsLoading)return;
  const session=csrf,button=$("magnetSettingsRefresh"),status=$("magnetSettingsStatus");
  button.disabled=true;magnetSettingsLoading=true;
  const addonBefore=addonShown,indexerBefore=indexerShown,policyBefore=sourcePolicy;
  try{
    const response=await fetch("/api/settings/magnets",{credentials:"same-origin",cache:"no-store",headers:clientHeaders});
    const data=await response.json();
    if(!response.ok)throw Error(data.error||"Tracker status unavailable.");
    if(session===csrf&&lastRoom?.can_rename===true){
      // Refresh read-only source reports, never the user's draft fields or an
      // older response over a source change that completed while reading.
      if(data.policy&&sourcePolicy===policyBefore)sourcePolicy=data.policy;
      if(data.addons&&!addonBusy&&addonShown===addonBefore)paintAddons(data.addons);
      if(data.indexers&&!indexerBusy&&indexerShown===indexerBefore)paintIndexers(data.indexers);
      if(Array.isArray(data.owner_trackers)){magnetOwnerReport=data.owner_trackers;paintMagnetTrackers()}
      paintSources();if(data.find_daily)paintUpstreamTrackers(data.find_daily);
      status.textContent="Source and tracker status refreshed. Unsaved settings preserved.";
    }
  }catch(error){if(session===csrf)status.textContent=error.message||"Could not refresh tracker status."}
  finally{button.disabled=false;magnetSettingsLoading=false}
});
async function pollTrackerTest(session){
  // The measuring runs on this computer in the background for up to 150 s; show results as they land.
  if(session!==csrf||stalePage||lastRoom?.can_rename!==true||magnetTestPolls<=0)return;
  magnetTestPolls--;
  try{
    const response=await fetch("/api/settings/magnets",{credentials:"same-origin",cache:"no-store",headers:clientHeaders});
    const data=await response.json();
    if(session!==csrf||!response.ok)return;
    if(Array.isArray(data.owner_trackers)){magnetOwnerReport=data.owner_trackers;paintMagnetTrackers();paintSources()}
    if(data.tracker_testing&&magnetTestPolls>0){setTimeout(()=>pollTrackerTest(session),2500);return}
    magnetTestPolls=0;$("magnetTrackerFeedback").textContent=trackerTestSummary(magnetOwnerReport,data.tracker_test_since,data.tracker_testing);
  }catch(_error){magnetTestPolls=0;$("magnetTrackerFeedback").textContent="Could not read the results; press Refresh status in a moment."}
}
$("magnetSettingsForm").addEventListener("submit",event=>{event.preventDefault();saveMagnetSettings(false)});
async function saveMagnetSettings(test){
  if(!csrf||stalePage||lastRoom?.can_rename!==true||!magnetSettingsLoaded)return;
  const save=$("magnetSettingsSave"),status=$("magnetSettingsStatus"),session=csrf;
  if(save.disabled)return;
  const tidy=tidyTrackers($("magnetSettingTrackers").value,magnetTrackerLimit);
  if(tidy.problems.length||tidy.over){status.textContent="Not saved. "+trackerDraftNote();$("magnetTrackerFeedback").textContent=trackerDraftNote();$("magnetSettingTrackers").focus();return}
  magnetSettingsUsable(false);status.textContent="Saving…";
  const policy={dht:$("magnetSettingDht").checked,webtorrent:$("magnetSettingOpenFilms").checked,result_limit:Number($("magnetSettingLimit").value),trackers:tidy.entries};
  if(test)policy.test_trackers=true;
  policy.find_features=Object.fromEntries([...document.querySelectorAll("input[data-find-feature]")].map(box=>[box.dataset.findFeature,box.checked]));
  try{
    const data=await post("/api/settings/magnets",policy);
    if(session===csrf&&lastRoom?.can_rename===true){
      renderMagnetSettings(data);status.textContent="Saved. Applies to new searches and downloads on this computer.";
      if(!test)$("magnetTrackerFeedback").textContent="";
      else if(data.tracker_test_started||data.tracker_testing){$("magnetTrackerFeedback").textContent="Saved. Measuring your trackers now…";magnetTestPolls=72;setTimeout(()=>pollTrackerTest(session),1500)}
      else $("magnetTrackerFeedback").textContent="Saved. Measuring is not available on this computer right now, so the order is unchanged.";
    }
  }catch(error){if(session===csrf)status.textContent=error.message||"Could not save these settings."}
  finally{if(session===csrf&&lastRoom?.can_rename===true)magnetSettingsUsable(true)}
}
"""
