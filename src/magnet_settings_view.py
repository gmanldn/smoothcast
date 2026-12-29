"""Pure presentation of the host magnet settings: addons, my trackers, and two switches."""
from __future__ import annotations

import find_extras_view
import magnet_tracker_box
import stremio_addons_view


def panel_html() -> str:
    return (_PANEL.replace("<!--SC_ADDONS-->", stremio_addons_view.SECTION_HTML, 1)
            .replace("<!--SC_FIND_EXTRAS-->", find_extras_view.settings_html(), 1))


_PANEL = """
<section id="magnetSettingsPanel" class="preference-map" hidden aria-labelledby="magnetSettingsHeading">
<h4 id="magnetSettingsHeading">Magnets</h4>
<p>Addons say where magnet results come from. Trackers and DHT find the people sharing a torrent you chose; they cannot search by title. These settings apply to new searches and downloads on this computer.</p>
<!--SC_ADDONS-->
<form id="magnetSettingsForm">
<div class="tracker-manager">
<div class="tracker-heading"><h5>My trackers</h5><span id="magnetTrackerCount" class="field-hint"></span></div>
<p class="field-hint">One box for every announce tracker you want used. Paste anything: one per line, separated by commas or spaces, or whole magnet links (their trackers are taken out for you). Every tracker here is given to every download, best measured first, followed by any the addon lists for that torrent.</p>
<label for="magnetSettingTrackers" class="sr-only">My trackers, one announce address per line</label>
<textarea id="magnetSettingTrackers" title="Why use it: keep every announce tracker you trust in one place. Paste a list, add a line or delete a line; nothing changes until you save." rows="14" maxlength="40000" spellcheck="false" autocapitalize="off" autocomplete="off" aria-describedby="magnetTrackerFeedback" placeholder="One announce address per line. Paste a whole list or magnet links; they are sorted out for you."></textarea>
<div class="queue-actions"><button id="magnetTrackerTidy" title="Why use it: put one tracker on each line, merge repeats and unpack pasted magnet links. Lines that cannot be used are kept so you can fix them." type="button" class="secondary">Tidy the list</button><button id="magnetTrackerBundled" title="Why use it: add the bundled public trackers that are missing from your list, without removing any of yours." type="button" class="secondary">Add the bundled trackers</button><button id="magnetTrackerUpstream" title="Fill available slots with the highest-ranked missing cached ngosang trackers, keeping your entries. Review and save; maximum 100." type="button" class="secondary">Add latest upstream trackers</button><button id="magnetTrackerTest" title="Why use it: save this list, then measure each of your trackers now: how fast it answers and how many peers it returns. The order of use follows the result." type="button" class="secondary">Save and test my trackers</button></div>
<p id="magnetTrackerUpstreamStatus" class="field-hint" role="status"></p>
<p id="magnetTrackerFeedback" class="field-hint" role="status" aria-live="polite"></p>
<ul id="magnetTrackerProblems" class="tracker-problems" aria-label="Lines that cannot be used"></ul>
<div class="tracker-heading"><h6>Order of use, as measured</h6><span id="magnetTrackerMeasured" class="field-hint"></span></div>
<p class="field-hint">Best first: trackers that return peers, most peers and quickest answer on top; then those that answer; then those not measured; last, those not answering. All are still used. Only HTTPS can be measured from this computer: plain HTTP and UDP (which needs a port) are used unmeasured. Each tracker learns your IP address and the torrent you chose. Private addresses, sign-in details and address parameters are refused.</p>
<ul id="magnetTrackerRows" aria-label="My trackers in order of use"></ul>
</div>
<div class="host-setting-grid">
<label class="host-setting" for="magnetSettingOpenFilms"><strong>Search reviewed open films</strong><input id="magnetSettingOpenFilms" type="checkbox" aria-describedby="magnetOpenFilmsHelp"><span id="magnetOpenFilmsHelp" class="field-hint setting-tooltip" role="tooltip">Why use it: finds four Creative Commons films from the Blender Foundation with no addon installed: Big Buck Bunny, Cosmos Laundromat, Sintel and Tears of Steel. webtorrent.io is asked only when a search matches one of these titles. Default on.</span></label>
<label class="host-setting" for="magnetSettingDht"><strong>Enable DHT peer discovery</strong><input id="magnetSettingDht" type="checkbox" aria-describedby="magnetDhtHelp"><span id="magnetDhtHelp" class="field-hint setting-tooltip" role="tooltip">Why use it: finds peers without any tracker, so downloads still start when trackers are down. Default on.</span></label>
<label class="host-setting" for="magnetSettingLimit"><strong>Maximum search results</strong><input id="magnetSettingLimit" type="number" min="1" max="50" step="1" required aria-describedby="magnetLimitHelp"><span id="magnetLimitHelp" class="field-hint setting-tooltip" role="tooltip">Why use it: keep Find short on a phone, or raise it to see more of what your addons list (1 to 50).</span></label>
</div>
<!--SC_FIND_EXTRAS-->
<div class="queue-actions"><button type="submit" id="magnetSettingsSave" title="Why use it: apply this draft to future searches and downloads.">Save magnet settings</button><button type="button" class="secondary" id="magnetSettingsDefaults" title="Why use it: return these options to their starting values; review before saving.">Restore defaults</button><button type="button" class="secondary" id="magnetSettingsRefresh" title="Why use it: read the latest tracker measurements without losing unsaved changes.">Refresh status</button></div>
<p id="magnetSettingsStatus" role="status" aria-live="polite"></p>
</form></section>"""


def settings_script() -> str:
    """Host Settings script for the magnet panel, spliced into the room page's main script scope."""
    return stremio_addons_view.SCRIPT + _SETTINGS_SCRIPT + find_extras_view.script()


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
  paintAddons(data.addons);
  if(!policy)return;
  $("magnetSettingDht").checked=policy.dht;
  $("magnetSettingOpenFilms").checked=policy.webtorrent;
  $("magnetSettingLimit").value=String(policy.result_limit);
  if(Number.isSafeInteger(data.tracker_limit)&&data.tracker_limit>0)magnetTrackerLimit=data.tracker_limit;
  if(Array.isArray(data.owner_trackers))magnetOwnerReport=data.owner_trackers;
  setTrackerDraft(policy.trackers);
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
    if(!response.ok)throw Error(data.error||"Magnet settings are unavailable");
    renderMagnetSettings(data);magnetSettingsUsable(true);$("magnetSettingsStatus").textContent="";
    $("magnetSettingsPanel").hidden=false;magnetSettingsLoaded=true;
  }catch(error){
    // Shown, never silent (#3148): the form stays disabled so unloaded defaults cannot be saved over the host's choices.
    if(session===csrf&&lastRoom?.can_rename===true){
      magnetSettingsUsable(false);$("magnetSettingsPanel").hidden=false;
      $("magnetSettingsStatus").textContent=(error.message||"Magnet settings are unavailable")+". Retrying shortly…";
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
  try{
    const response=await fetch("/api/settings/magnets",{credentials:"same-origin",cache:"no-store",headers:clientHeaders});
    const data=await response.json();
    if(!response.ok)throw Error(data.error||"Tracker status unavailable.");
    if(session===csrf&&lastRoom?.can_rename===true){if(Array.isArray(data.owner_trackers)){magnetOwnerReport=data.owner_trackers;paintMagnetTrackers()}if(data.find_daily)paintUpstreamTrackers(data.find_daily);status.textContent="Tracker status refreshed. Unsaved settings preserved."}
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
    if(Array.isArray(data.owner_trackers)){magnetOwnerReport=data.owner_trackers;paintMagnetTrackers()}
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
  magnetSettingsUsable(false);status.textContent="Saving magnet settings…";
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
  }catch(error){if(session===csrf)status.textContent=error.message||"Could not save magnet settings."}
  finally{if(session===csrf&&lastRoom?.can_rename===true)magnetSettingsUsable(true)}
}
"""
