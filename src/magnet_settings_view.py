"""Pure presentation of the host magnet discovery settings."""
from __future__ import annotations

import find_extras_view
import torrent_search_links_view


def panel_html() -> str:
    return _PANEL.replace("<!--SC_FIND_EXTRAS-->", find_extras_view.settings_html())


_PANEL = """
<section id="magnetSettingsPanel" class="preference-map" hidden aria-labelledby="magnetSettingsHeading">
<h4 id="magnetSettingsHeading">Torrent sources &amp; trackers</h4>
<p>Manage automatic catalogue searches, browser-only search links and peer discovery separately. Trackers locate peers for a known authorised torrent; they cannot search by title. These settings affect new requests on this computer. Save changes before leaving.</p>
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
<div class="tracker-heading"><h6>My trackers, in priority order</h6><span id="magnetTrackerCount" class="field-hint"></span></div>
<p class="field-hint">Your priority list. New authorised downloads try these before the managed list. Trackers are public announce endpoints, not title catalogues.</p>
<ul id="magnetTrackerRows" aria-label="My trackers in priority order"></ul>
<label class="host-setting" for="magnetTrackerImport"><strong>Add trackers</strong>
<textarea id="magnetTrackerImport" title="Why use it: add public announce endpoints you trust to your priority list. Review and save before using them." rows="3" maxlength="8224" spellcheck="false" placeholder="Paste one public announce URL per line (HTTP, HTTPS or UDP)"></textarea></label>
<div class="queue-actions"><button id="magnetTrackerAdd" title="Why use it: append validated entries to the unsaved priority list." type="button" class="secondary">Add to list</button><button id="magnetTrackerBundled" title="Why use it: restore missing bundled public trackers to your draft without deleting your own entries." type="button" class="secondary">Add bundled defaults</button></div>
<p id="magnetTrackerFeedback" class="field-hint" role="status" aria-live="polite"></p>
<details><summary>Bulk edit entire priority list</summary><label for="magnetSettingTrackers" class="field-hint">One announce URL per line. Changes are saved only when you select Save magnet settings.</label>
<textarea id="magnetSettingTrackers" title="Why use it: edit or reorder the complete draft at once. Saving applies the changes." rows="5" maxlength="8224" spellcheck="false"></textarea></details>
<p class="field-hint">HTTPS is preferred. UDP requires an explicit port. Each tracker learns your IP and selected infohash. Private addresses, credentials and URL parameters are rejected by the host.</p>
<label class="host-setting" for="magnetSettingHarvested"><strong>Use the managed tracker list</strong><input id="magnetSettingHarvested" type="checkbox" aria-describedby="magnetHarvestedHelp"><span id="magnetHarvestedHelp" class="field-hint setting-tooltip" role="tooltip">Why use it: adds a refreshed list of well-performing public trackers after yours, so more peers are found. <span id="magnetBookStatus"></span></span></label>
<fieldset class="host-setting"><legend><strong>Published tracker lists to harvest</strong></legend><div id="magnetListRows"></div><span class="field-hint">Lists are cached and refreshed daily. Keep at least one on.</span></fieldset>
<details><summary id="magnetManagedSummary">Managed tracker directory</summary><ul id="magnetManagedRows" aria-label="Managed trackers by priority"></ul></details>
</div>
<div class="queue-actions"><button type="submit" id="magnetSettingsSave" title="Why use it: apply this draft to future searches and authorised downloads.">Save magnet settings</button><button type="button" class="secondary" id="magnetSettingsDefaults" title="Why use it: return discovery options to their starting values; review before saving.">Restore defaults</button><button type="button" class="secondary" id="magnetSettingsRefresh" title="Why use it: retry source health checks when search results are missing or stale.">Refresh provider health</button></div>
<p id="magnetSettingsStatus" role="status" aria-live="polite"></p>
</form></section>""".replace("<!--SC_SEARCH_LINKS-->\n", torrent_search_links_view.SETTINGS_HTML)


def settings_script() -> str:
    """Host Settings script for the magnet panel, spliced into the room page's main script scope."""
    return torrent_search_links_view.script() + _SETTINGS_SCRIPT + find_extras_view.script()


_SETTINGS_SCRIPT = r"""let magnetSettingsLoaded=false,magnetSettingsLoading=false,magnetDefaults=null,magnetSettingsRetryAt=0;
let magnetTrackerLimit=32;
function magnetSettingsUsable(on){for(const el of $("magnetSettingsForm").elements)el.disabled=!on;if(on)paintMagnetTrackers()}
function trackerDraft(){return $("magnetSettingTrackers").value.split(/\r?\n/).map(s=>s.trim()).filter(Boolean)}
function trackerCandidate(value){
  // Advisory syntax check. The host canonicalises and validates all URLs on save.
  if(typeof value!=="string"||!value||value.length>256||/[^\x21-\x7e]|[,\\%@?#\[\]]/.test(value))return null;
  const m=/^(https?|udp):\/\/([a-z0-9.-]+)(?::(\d{1,5}))?(\/[a-z0-9._/-]{0,64})?$/i.exec(value);
  if(!m)return null;
  const scheme=m[1].toLowerCase(),host=m[2].toLowerCase(),port=m[3]?Number(m[3]):null;
  if(!host.includes(".")||/\.(?:local|localhost|internal|lan|home|onion|i2p)$/.test(host)||
     (port!==null&&(port<1||port>65535))||(!port&&scheme==="udp")||(!m[4]&&scheme!=="udp"))return null;
  const show=port===null||(scheme==="https"&&port===443)||(scheme==="http"&&port===80)?"":":"+port;
  return scheme+"://"+host+show+(m[4]||"/announce");
}
function mergeTrackerDraft(current, additions, limit){
  const entries=[],seen=new Set();
  for(const value of [...current,...additions]){
    const key=trackerCandidate(value);
    if(!key)return {error:"Invalid tracker format. Check the URL, scheme, path and port.",entries:current};
    if(!seen.has(key)){seen.add(key);entries.push(key)}
  }
  if(entries.length>limit)return {error:"Maximum "+limit+" distinct trackers. Remove an entry first.",entries:current};
  return {entries,error:null};
}
function setTrackerDraft(entries){
  for(const value of entries){const url=trackerCandidate(value);if(url)magnetCatalogue.add(url)}
  $("magnetSettingTrackers").value=entries.join("\n");paintMagnetTrackers();
}
function paintMagnetTrackers(){
  paintTrackerTicks();
  const list=$("magnetTrackerRows"),count=$("magnetTrackerCount");if(!list||!count)return;
  const entries=trackerDraft();count.textContent=entries.length+" / "+magnetTrackerLimit;
  list.replaceChildren();
  for(const [i,url] of entries.entries()){
    const row=document.createElement("li");row.className="tracker-row";
    const name=document.createElement("span");name.className="tracker-url";name.textContent=(i+1)+". "+url;row.append(name);
    const actions=document.createElement("div");actions.className="tracker-row-actions";
    for(const [label,verb,disabled] of [["↑","Move up",i===0],["↓","Move down",i===entries.length-1],["Remove","Remove",false]]){
      const button=document.createElement("button");button.type="button";button.className="tiny secondary";button.textContent=label;
      button.setAttribute("aria-label",verb+" "+url);button.title=verb==="Remove"?"Why use it: exclude this endpoint from the draft.":"Why use it: change the order in which your trackers are tried.";button.disabled=disabled||$("magnetSettingsSave").disabled;
      button.addEventListener("click",()=>{const next=trackerDraft();if(next[i]!==url)return;
        if(verb==="Remove")next.splice(i,1);else{const j=i+(verb==="Move up"?-1:1);if(j<0||j>=next.length)return;[next[i],next[j]]=[next[j],next[i]]}
        setTrackerDraft(next);$("magnetTrackerFeedback").textContent="Unsaved changes.";});
      actions.append(button);
    }
    row.append(actions);list.append(row);
  }
  if(!entries.length){const row=document.createElement("li");row.textContent="No custom trackers. Managed discovery can still be used.";list.append(row)}
}
function addMagnetTrackers(values,clearInput=false){
  const draft=trackerDraft(),merged=mergeTrackerDraft(draft,values,magnetTrackerLimit),feedback=$("magnetTrackerFeedback");
  if(merged.error){feedback.textContent=merged.error;return}
  setTrackerDraft(merged.entries);
  if(clearInput)$("magnetTrackerImport").value="";
  feedback.textContent=(merged.entries.length-draft.length>0?"Trackers added.":"No new trackers (duplicates removed).")+" Save magnet settings to apply.";
}
function renderManagedTrackers(book){
  if(!book)return;
  const date=book.last_refresh?new Date(book.last_refresh*1000).toLocaleString():"Not refreshed yet";
  $("magnetBookStatus").textContent=book.count+" of "+book.capacity+" retained · Last refresh: "+date+" · Up to "+book.active_limit+" total per download, including your entries.";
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
$("magnetSettingTrackers").addEventListener("input",paintMagnetTrackers);
$("magnetTrackerAdd").addEventListener("click",()=>addMagnetTrackers($("magnetTrackerImport").value.split(/\r?\n/).map(s=>s.trim()).filter(Boolean),true));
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
    if(session===csrf&&lastRoom?.can_rename===true){renderMagnetHealth(data.health||{});renderManagedTrackers(data.tracker_book);status.textContent="Provider and tracker status refreshed. Unsaved settings preserved."}
  }catch(error){if(session===csrf)status.textContent=error.message||"Could not refresh provider health."}
  finally{button.disabled=false;magnetSettingsLoading=false}
});
$("magnetSettingsForm").addEventListener("submit",async event=>{
  event.preventDefault();if(!csrf||stalePage||lastRoom?.can_rename!==true||!magnetSettingsLoaded)return;
  const save=$("magnetSettingsSave"),status=$("magnetSettingsStatus"),session=csrf;
  if(save.disabled)return;
  const merged=mergeTrackerDraft([],trackerDraft(),magnetTrackerLimit);
  if(merged.error){status.textContent=merged.error;return}
  const lists=trackerListChoice();
  if(Object.keys(lists).length&&!Object.values(lists).some(Boolean)){status.textContent="Keep at least one published tracker list on.";return}
  magnetSettingsUsable(false);status.textContent="Saving magnet settings…";
  const policy={archive:$("magnetSettingArchive").checked,archive_texts:$("magnetSettingBooks").checked,webtorrent:$("magnetSettingWebtorrent").checked,
    dht:$("magnetSettingDht").checked,result_limit:Number($("magnetSettingLimit").value),
    trackers:merged.entries,
    use_harvested_trackers:$("magnetSettingHarvested").checked};
  if(Object.keys(lists).length)policy.tracker_lists=lists;
  policy.search_links=magnetLinkDraft;
  policy.find_features=Object.fromEntries([...document.querySelectorAll("input[data-find-feature]")].map(box=>[box.dataset.findFeature,box.checked]));
  try{
    const data=await post("/api/settings/magnets",policy);
    if(session===csrf&&lastRoom?.can_rename===true){renderMagnetSettings(data);$("magnetTrackerFeedback").textContent="";status.textContent="Saved. Applies to new searches and acquisitions on this computer."}
  }catch(error){if(session===csrf)status.textContent=error.message||"Could not save magnet settings."}
  finally{if(session===csrf&&lastRoom?.can_rename===true)magnetSettingsUsable(true)}
});
"""
