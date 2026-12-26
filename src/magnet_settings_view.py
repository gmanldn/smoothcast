"""Pure presentation of the host magnet discovery settings."""
from __future__ import annotations

import find_extras_view
import magnet_settings_guide
import magnet_tracker_box
import stremio_addons_view
import torrent_search_links_view
import torznab_settings_view


def panel_html() -> str:
    panel = _PANEL.replace("<!--SC_FIND_EXTRAS-->", find_extras_view.settings_html())
    panel = panel.replace("<!--SC_MAGNET_GUIDE-->", stremio_addons_view.SECTION_HTML + magnet_settings_guide.map_html()
                          + torznab_settings_view.section_html(), 1)
    return magnet_settings_guide.decorate(panel)


_PANEL = """
<section id="magnetSettingsPanel" class="preference-map" hidden aria-labelledby="magnetSettingsHeading">
<h4 id="magnetSettingsHeading">Torrent sources &amp; trackers</h4>
<p>Each part below does one job; press a name to go to it, or rest on it to read what it is for. Trackers locate peers for a known authorised torrent; they cannot search by title. These settings affect new requests on this computer. Save changes before leaving.</p>
<!--SC_MAGNET_GUIDE-->
<form id="magnetSettingsForm">
<!--SC_SEARCH_LINKS-->
<!--SC_FIND_EXTRAS-->
<h5>Catalogues and peer discovery</h5>
<div class="host-setting-grid">
<label class="host-setting" for="magnetSettingArchive"><strong>Internet Archive catalogue</strong><input id="magnetSettingArchive" type="checkbox" aria-describedby="magnetArchiveHelp"><span id="magnetArchiveHelp" class="field-hint setting-tooltip" role="tooltip">Why use it: finds public-domain and openly licensed films held by the Internet Archive. <span id="magnetHealthArchive"></span></span></label>
<label class="host-setting" for="magnetSettingWebtorrent"><strong>WebTorrent open films</strong><input id="magnetSettingWebtorrent" type="checkbox" aria-describedby="magnetWebtorrentHelp"><span id="magnetWebtorrentHelp" class="field-hint setting-tooltip" role="tooltip">Why use it: adds the reviewed WebTorrent open-film catalogue to Find results. <span id="magnetHealthWebtorrent"></span></span></label>
<label class="host-setting" for="magnetSettingBooks"><strong>Internet Archive books</strong><input id="magnetSettingBooks" type="checkbox" aria-describedby="magnetBooksHelp"><span id="magnetBooksHelp" class="field-hint setting-tooltip" role="tooltip">Why use it: finds public-domain and openly licensed books on the Internet Archive as copy-only magnet links in Find. Book downloads are not supported yet. <span id="magnetHealthBooks"></span></span></label>
<label class="host-setting" for="magnetSettingLimit"><strong>Maximum search results</strong><input id="magnetSettingLimit" type="number" min="1" max="50" step="1" required aria-describedby="magnetLimitHelp"><span id="magnetLimitHelp" class="field-hint setting-tooltip" role="tooltip">Why use it: keep Find short on a phone, or raise it to see more candidates (1 to 50 combined results; live catalogue work is separately bounded).</span></label>
<label class="host-setting" for="magnetSettingDht"><strong>Enable DHT peer discovery</strong><input id="magnetSettingDht" type="checkbox" aria-describedby="magnetDhtHelp"><span id="magnetDhtHelp" class="field-hint setting-tooltip" role="tooltip">Why use it: finds peers without any tracker, so downloads still start when trackers are down. Default on; needs a qualified peer-capable worker.</span></label>
</div>
<div class="tracker-manager">
<div class="tracker-heading"><h6>My trackers</h6><span id="magnetTrackerCount" class="field-hint"></span></div>
<p class="field-hint">One box for every announce tracker you want used. Paste anything: one per line, separated by commas or spaces, or whole magnet links (their trackers are taken out for you). Every tracker here is given to every authorised download, best measured first. Trackers find peers for a torrent you already chose; they cannot search by title.</p>
<label for="magnetSettingTrackers" class="sr-only">My trackers, one announce address per line</label>
<textarea id="magnetSettingTrackers" title="Why use it: keep every announce tracker you trust in one place. Paste a list, add a line or delete a line; nothing changes until you save." rows="14" maxlength="40000" spellcheck="false" autocapitalize="off" autocomplete="off" aria-describedby="magnetTrackerFeedback" placeholder="One announce address per line. Paste a whole list or magnet links; they are sorted out for you."></textarea>
<div class="queue-actions"><button id="magnetTrackerTidy" title="Why use it: put one tracker on each line, merge repeats and unpack pasted magnet links. Lines that cannot be used are kept so you can fix them." type="button" class="secondary">Tidy the list</button><button id="magnetTrackerBundled" title="Why use it: add the bundled public trackers that are missing from your list, without removing any of yours." type="button" class="secondary">Add the bundled trackers</button><button id="magnetTrackerTest" title="Why use it: save this list, then measure each of your trackers now: how fast it answers and how many peers it returns. The order of use follows the result." type="button" class="secondary">Save and test my trackers</button></div>
<p id="magnetTrackerFeedback" class="field-hint" role="status" aria-live="polite"></p>
<ul id="magnetTrackerProblems" class="tracker-problems" aria-label="Lines that cannot be used"></ul>
<div class="tracker-heading"><h6>Order of use, as measured</h6><span id="magnetTrackerMeasured" class="field-hint"></span></div>
<p class="field-hint">Best first: trackers that return peers, most peers and quickest answer on top; then those that answer; then those not measured; last, those not answering. All are still used. Only HTTPS can be measured from this computer: plain HTTP and UDP (which needs a port) are used unmeasured. Each tracker learns your IP address and the torrent you chose. Private addresses, sign-in details and address parameters are refused.</p>
<ul id="magnetTrackerRows" aria-label="My trackers in order of use"></ul>
<label class="host-setting" for="magnetSettingHarvested"><strong>Use the managed tracker list</strong><input id="magnetSettingHarvested" type="checkbox" aria-describedby="magnetHarvestedHelp"><span id="magnetHarvestedHelp" class="field-hint setting-tooltip" role="tooltip">Why use it: adds a refreshed list of well-performing public trackers after yours, so more peers are found. <span id="magnetBookStatus"></span></span></label>
<fieldset class="host-setting"><legend><strong>Published tracker lists to harvest</strong></legend><div id="magnetListRows"></div><span class="field-hint">Lists are cached and refreshed daily. Keep at least one on.</span></fieldset>
<details><summary id="magnetManagedSummary">Managed tracker directory</summary><ul id="magnetManagedRows" aria-label="Managed trackers by priority"></ul></details>
</div>
<div class="queue-actions"><button type="submit" id="magnetSettingsSave" title="Why use it: apply this draft to future searches and authorised downloads.">Save magnet settings</button><button type="button" class="secondary" id="magnetSettingsDefaults" title="Why use it: return discovery options to their starting values; review before saving.">Restore defaults</button><button type="button" class="secondary" id="magnetSettingsRefresh" title="Why use it: retry source health checks when search results are missing or stale.">Refresh provider health</button></div>
<p id="magnetSettingsStatus" role="status" aria-live="polite"></p>
</form></section>""".replace("<!--SC_SEARCH_LINKS-->\n", torrent_search_links_view.SETTINGS_HTML)


def settings_script() -> str:
    """Host Settings script for the magnet panel, spliced into the room page's main script scope."""
    return (torrent_search_links_view.script() + stremio_addons_view.SCRIPT + _SETTINGS_SCRIPT
            + find_extras_view.script())


_SETTINGS_SCRIPT = r"""let magnetSettingsLoaded=false,magnetSettingsLoading=false,magnetDefaults=null,magnetSettingsRetryAt=0;
let magnetTrackerLimit=100,magnetOwnerReport=[],magnetTestPolls=0;
function magnetSettingsUsable(on){for(const el of $("magnetSettingsForm").elements)el.disabled=!on;if(on)paintMagnetTrackers()}
""" + magnet_tracker_box.SCRIPT + r"""function renderManagedTrackers(book){
  if(!book)return;
  const date=book.last_refresh?new Date(book.last_refresh*1000).toLocaleString():"Not refreshed yet";
  const blacklistDate=book.blacklist_last_refresh?new Date(book.blacklist_last_refresh*1000).toLocaleString():"Not refreshed yet";
  $("magnetBookStatus").textContent=book.count+" of "+book.capacity+" retained · Last refresh: "+date+" · Blacklist: "+(book.blacklist_count||0)+" excluded ("+blacklistDate+"). Managed tracker limit: "+book.active_limit+".";
  $("magnetManagedSummary").textContent="Managed tracker directory ("+book.count+")";
  const list=$("magnetManagedRows");list.replaceChildren();
  for(const entry of (book.entries||book.top||[]).slice(0,100)){
    const row=document.createElement("li");row.className="tracker-row";
    const name=document.createElement("span");name.className="tracker-url";name.textContent=entry.url;
    const seen={returning:"Returning peers",responding:"Responding",silent:"Not answering"}[entry.health]||"Not yet checked";
    const state=document.createElement("span");state.className="field-hint";state.textContent=(entry.ready===false?"Cooling down":"Eligible to try")+" · "+seen+" · Priority "+entry.score;
    row.append(name,state);list.append(row);
  }
}
function renderTrackerLists(book){
  const box=$("magnetListRows");box.textContent="";
  for(const feed of book.lists||[]){
    const label=document.createElement("label");label.className="host-setting";
    const input=document.createElement("input");input.type="checkbox";input.checked=feed.on===true;input.dataset.list=feed.name;input.title="Why use it: include this published list in the managed tracker directory.";
    const title=document.createElement("span");title.textContent=feed.name.replace(/-/g," ");
    const note=document.createElement("span");note.className="field-hint";
    note.textContent=feed.last_attempt?(feed.ok?"Fetched ":"Last try failed ")+new Date(feed.last_attempt*1000).toLocaleString():"Not fetched yet";
    label.append(input,title,note);box.append(label);
  }
}
function trackerListChoice(){
  const choice={};for(const input of $("magnetListRows").querySelectorAll("input[data-list]"))choice[input.dataset.list]=input.checked;
  return choice;
}
function renderMagnetSettings(data){
  const policy=data.policy,health=data.health||{};
  if(data.defaults)magnetDefaults=data.defaults;
  paintAddons(data.addons);
  if(!policy)return;
  $("magnetSettingArchive").checked=policy.archive;
  $("magnetSettingWebtorrent").checked=policy.webtorrent;
  $("magnetSettingBooks").checked=policy.archive_texts;
  $("magnetSettingDht").checked=policy.dht;
  $("magnetSettingLimit").value=String(policy.result_limit);
  if(Number.isSafeInteger(data.tracker_limit)&&data.tracker_limit>0)magnetTrackerLimit=data.tracker_limit;
  if(Number.isSafeInteger(data.search_link_limit)&&data.search_link_limit>0)magnetLinkLimit=data.search_link_limit;
  if(data.search_links){
    magnetSavedLinks=data.search_links.map(l=>({...l}));magnetLinkDraft=data.search_links.map(l=>({...l}));
    resetMagnetLinkEditor();paintMagnetLinks();
  }
  if(Array.isArray(data.owner_trackers))magnetOwnerReport=data.owner_trackers;
  setTrackerDraft(policy.trackers);
  for(const url of data.tracker_catalogue||[])magnetCatalogue.add(url);
  paintTrackerTicks();
  if(data.tracker_book){$("magnetSettingHarvested").checked=data.tracker_book.enabled;renderManagedTrackers(data.tracker_book);renderTrackerLists(data.tracker_book)}
  renderMagnetHealth(health);
  if(data.find_features)paintFindExtras(data);
}
function renderMagnetHealth(health){
  for(const [key,id] of [["archive","magnetHealthArchive"],["archive_texts","magnetHealthBooks"],["webtorrent","magnetHealthWebtorrent"]]){
    const row=health[key];if(!row){$(id).textContent="";continue}
    const when=row.last_success?new Date(row.last_success*1000).toLocaleString():"Not yet verified";
    $(id).textContent=row.origin+" · "+(row.ready?"Ready to try":"Cooling down")+" · Last success: "+when;
  }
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
$("magnetSettingTrackers").addEventListener("input",()=>{paintMagnetTrackers();$("magnetTrackerFeedback").textContent=trackerDraftNote()});
$("magnetSettingTrackers").addEventListener("paste",()=>setTimeout(tidyTrackerBox,0));
$("magnetTrackerTidy").addEventListener("click",tidyTrackerBox);
$("magnetTrackerTest").addEventListener("click",()=>saveMagnetSettings(true));
$("magnetTrackerBundled").addEventListener("click",()=>{if(magnetDefaults)addMagnetTrackers(magnetDefaults.trackers||[])});
$("magnetSettingsDefaults").addEventListener("click",()=>{if(magnetDefaults){renderMagnetSettings({policy:magnetDefaults});$("magnetTrackerFeedback").textContent="Defaults restored to draft; save to apply."}});
$("magnetSettingsRefresh").addEventListener("click",async()=>{
  if(!csrf||stalePage||lastRoom?.can_rename!==true||magnetSettingsLoading)return;
  const session=csrf,button=$("magnetSettingsRefresh"),status=$("magnetSettingsStatus");
  button.disabled=true;magnetSettingsLoading=true;
  try{
    const response=await fetch("/api/settings/magnets",{credentials:"same-origin",cache:"no-store",headers:clientHeaders});
    const data=await response.json();
    if(!response.ok)throw Error(data.error||"Provider health unavailable.");
    if(session===csrf&&lastRoom?.can_rename===true){renderMagnetHealth(data.health||{});renderManagedTrackers(data.tracker_book);if(Array.isArray(data.owner_trackers)){magnetOwnerReport=data.owner_trackers;paintMagnetTrackers()}status.textContent="Provider and tracker status refreshed. Unsaved settings preserved."}
  }catch(error){if(session===csrf)status.textContent=error.message||"Could not refresh provider health."}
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
  const merged={entries:tidy.entries};
  const lists=trackerListChoice();
  if(Object.keys(lists).length&&!Object.values(lists).some(Boolean)){status.textContent="Keep at least one published tracker list on.";return}
  magnetSettingsUsable(false);status.textContent="Saving magnet settings…";
  const policy={archive:$("magnetSettingArchive").checked,archive_texts:$("magnetSettingBooks").checked,webtorrent:$("magnetSettingWebtorrent").checked,
    dht:$("magnetSettingDht").checked,result_limit:Number($("magnetSettingLimit").value),
    trackers:merged.entries,
    use_harvested_trackers:$("magnetSettingHarvested").checked};
  if(test)policy.test_trackers=true;
  if(Object.keys(lists).length)policy.tracker_lists=lists;
  policy.search_links=magnetLinkDraft;
  policy.find_features=Object.fromEntries([...document.querySelectorAll("input[data-find-feature]")].map(box=>[box.dataset.findFeature,box.checked]));
  try{
    const data=await post("/api/settings/magnets",policy);
    if(session===csrf&&lastRoom?.can_rename===true){
      renderMagnetSettings(data);status.textContent="Saved. Applies to new searches and acquisitions on this computer.";
      if(!test)$("magnetTrackerFeedback").textContent="";
      else if(data.tracker_test_started||data.tracker_testing){$("magnetTrackerFeedback").textContent="Saved. Measuring your trackers now…";magnetTestPolls=72;setTimeout(()=>pollTrackerTest(session),1500)}
      else $("magnetTrackerFeedback").textContent="Saved. Measuring is not available on this computer right now, so the order is unchanged.";
    }
  }catch(error){if(session===csrf)status.textContent=error.message||"Could not save magnet settings."}
  finally{if(session===csrf&&lastRoom?.can_rename===true)magnetSettingsUsable(true)}
}
"""
