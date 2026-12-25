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
<div class="tracker-heading"><h6>My trackers</h6><span id="magnetTrackerCount" class="field-hint"></span></div>
<p class="field-hint">One box for every announce tracker you want used. Paste anything: one per line, separated by commas or spaces, or whole magnet links (their trackers are taken out for you). Every tracker here is given to every authorised download, best measured first. Trackers find peers for a torrent you already chose; they cannot search by title.</p>
<label for="magnetSettingTrackers" class="sr-only">My trackers, one announce address per line</label>
<textarea id="magnetSettingTrackers" title="Why use it: keep every announce tracker you trust in one place. Paste a list, add a line or delete a line; nothing changes until you save." rows="14" maxlength="40000" spellcheck="false" autocapitalize="off" autocomplete="off" aria-describedby="magnetTrackerFeedback" placeholder="One announce address per line. Paste a whole list or magnet links; they are sorted out for you."></textarea>
<div class="queue-actions"><button id="magnetTrackerTidy" title="Why use it: put one tracker on each line, merge repeats and unpack pasted magnet links. Lines that cannot be used are kept so you can fix them." type="button" class="secondary">Tidy the list</button><button id="magnetTrackerBundled" title="Why use it: add the bundled public trackers that are missing from your list, without removing any of yours." type="button" class="secondary">Add the bundled trackers</button><button id="magnetTrackerTest" title="Why use it: save this list, then measure each of your trackers now: how fast it answers and how many peers it returns. The order of use follows the result." type="button" class="secondary">Save and test my trackers</button></div>
<p id="magnetTrackerFeedback" class="field-hint" role="status" aria-live="polite"></p>
<ul id="magnetTrackerProblems" class="tracker-problems" aria-label="Lines that cannot be used"></ul>
<div class="tracker-heading"><h6>Order of use, as measured</h6><span id="magnetTrackerMeasured" class="field-hint"></span></div>
<p class="field-hint">Best first: trackers that return peers, most peers and quickest answer on top; then those that answer; then those not measured; last, those not answering. All are still used. HTTPS is preferred; UDP needs a port and cannot be measured from this computer. Each tracker learns your IP address and the torrent you chose. Private addresses, sign-in details and address parameters are refused.</p>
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
    return torrent_search_links_view.script() + _SETTINGS_SCRIPT + find_extras_view.script()


_SETTINGS_SCRIPT = r"""let magnetSettingsLoaded=false,magnetSettingsLoading=false,magnetDefaults=null,magnetSettingsRetryAt=0;
let magnetTrackerLimit=100,magnetOwnerReport=[],magnetTestPolls=0;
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
function trackerProblem(value){
  // Why a line cannot be used, in plain words. Only called when trackerCandidate refused it.
  if(value.length>256)return "is longer than 256 characters";
  if(/^wss?:\/\//i.test(value))return "is a WebTorrent (ws) tracker; only http, https and udp are used";
  if(!/^[a-z][a-z0-9+.-]*:\/\//i.test(value))return "is not an address; it should start with https, http or udp, then a colon and two slashes";
  if(!/^(https?|udp):\/\//i.test(value))return "uses a scheme that is not http, https or udp";
  if(/@/.test(value))return "contains sign-in details, which are never sent to a tracker";
  if(/[?#]/.test(value))return "has parameters after the address; remove everything from the ? or #";
  if(/[^\x21-\x7e]|[,\\%\[\]]/.test(value))return "contains characters that are not allowed in a tracker address";
  const m=/^(https?|udp):\/\/([^\/:]+)(?::([^\/]*))?(\/.*)?$/i.exec(value);
  if(!m)return "is not a complete address";
  const host=m[2].toLowerCase();
  if(!host.includes(".")||/\.(?:local|localhost|internal|lan|home|onion|i2p)$/.test(host))return "is a private or local name; only public trackers are used";
  if(m[3]!==undefined&&(!/^\d{1,5}$/.test(m[3])||Number(m[3])<1||Number(m[3])>65535))return "has a port that is not a number from 1 to 65535";
  if(m[1].toLowerCase()==="udp"&&m[3]===undefined)return "is a UDP tracker without a port; add one, for example :6969";
  if(m[1].toLowerCase()!=="udp"&&!m[4])return "has no path; most trackers end in /announce";
  if(m[4]&&!/^\/[a-z0-9._\/-]{0,64}$/i.test(m[4]))return "has a path with characters that are not allowed, or longer than 64";
  return "is not a public tracker address";
}
function trackerTokens(text){
  // Everything pasted becomes candidate addresses: lines, commas, spaces, and the tr= entries of magnet links.
  const out=[];
  for(const [index,raw] of String(text).split(/\r?\n/).entries()){
    const line=raw.trim();
    if(!line||line.startsWith("#"))continue;
    for(const part of line.split(/[\s,;]+/).filter(Boolean)){
      if(/^magnet:\?/i.test(part)){
        let found=0;
        for(const pair of part.slice(part.indexOf("?")+1).split("&")){
          if(!/^tr(\.\d+)?=/i.test(pair))continue;
          let value=pair.slice(pair.indexOf("=")+1);
          try{value=decodeURIComponent(value.replace(/\+/g," "))}catch(_error){/* kept as typed; reported below */}
          out.push({line:index+1,text:value.trim()});found++;
        }
        if(!found)out.push({line:index+1,text:part.length>60?part.slice(0,57)+"…":part,reason:"is a magnet link with no trackers in it"});
      }else out.push({line:index+1,text:part});
    }
  }
  return out;
}
function tidyTrackers(text,limit){
  // entries: usable, canonical, first-seen order. lines: the same with unusable text kept in place.
  const entries=[],lines=[],problems=[],seen=new Set();let duplicates=0;
  for(const token of trackerTokens(text)){
    const url=token.reason?null:trackerCandidate(token.text);
    if(!url){problems.push({line:token.line,text:token.text,reason:token.reason||trackerProblem(token.text)});lines.push(token.text);continue}
    if(seen.has(url)){duplicates++;continue}
    seen.add(url);entries.push(url);lines.push(url);
  }
  return {entries,lines,problems,duplicates,over:Math.max(0,entries.length-limit)};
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
function trackerMeasureText(row){
  const when=row.probed?" · checked "+new Date(row.probed*1000).toLocaleTimeString([],{hour:"2-digit",minute:"2-digit"}):"";
  if(row.health==="returning")return "Returning "+Number(row.peers).toLocaleString()+" peers · "+row.probe_ms+" ms"+when;
  if(row.health==="responding")return "Answering, no peers for the test torrent · "+row.probe_ms+" ms"+when;
  if(row.health==="silent")return "Not answering"+when;
  if(row.measurable===false)return row.url.startsWith("udp:")?"Used · UDP cannot be measured from this computer":"Used · this address has no page to measure";
  return "Not measured yet";
}
function paintMagnetTrackers(){
  paintTrackerTicks();
  const list=$("magnetTrackerRows"),count=$("magnetTrackerCount"),box=$("magnetSettingTrackers");if(!list||!count||!box)return;
  const tidy=tidyTrackers(box.value,magnetTrackerLimit);
  count.textContent=tidy.entries.length+" of "+magnetTrackerLimit;
  const problems=$("magnetTrackerProblems");problems.replaceChildren();
  for(const item of tidy.problems.slice(0,12)){
    const row=document.createElement("li");row.textContent="Line "+item.line+": "+item.text+" "+item.reason+".";problems.append(row);
  }
  if(tidy.problems.length>12){const row=document.createElement("li");row.textContent="…and "+(tidy.problems.length-12)+" more.";problems.append(row)}
  const saved=new Map(magnetOwnerReport.map(row=>[row.url,row]));
  const known=magnetOwnerReport.filter(row=>tidy.entries.includes(row.url)),fresh=tidy.entries.filter(url=>!saved.has(url));
  list.replaceChildren();
  for(const [i,row] of [...known,...fresh.map(url=>({url,pending:true}))].entries()){
    const item=document.createElement("li");item.className="tracker-row";
    const name=document.createElement("span");name.className="tracker-url";name.textContent=(i+1)+". "+row.url;
    const state=document.createElement("span");state.className="field-hint tracker-measure";
    state.textContent=row.pending?"Not saved yet":trackerMeasureText(row);
    if(!row.pending)state.dataset.health=row.health;
    item.append(name,state);list.append(item);
  }
  if(!tidy.entries.length){const row=document.createElement("li");row.textContent="No trackers of your own. The managed list and DHT can still find peers.";list.append(row)}
  const measured=known.filter(row=>row.health==="returning"||row.health==="responding").length;
  $("magnetTrackerMeasured").textContent=known.length?measured+" of "+known.length+" answering":"";
}
function trackerDraftNote(){
  const tidy=tidyTrackers($("magnetSettingTrackers").value,magnetTrackerLimit),parts=[];
  if(tidy.problems.length)parts.push(tidy.problems.length+(tidy.problems.length===1?" line cannot be used; fix or delete it before saving":" lines cannot be used; fix or delete them before saving"));
  if(tidy.over)parts.push(tidy.over+" over the limit of "+magnetTrackerLimit);
  if(tidy.duplicates)parts.push(tidy.duplicates+(tidy.duplicates===1?" repeat will be merged":" repeats will be merged"));
  return parts.length?parts.join(" · ")+".":"Unsaved changes.";
}
function tidyTrackerBox(){
  const box=$("magnetSettingTrackers"),tidy=tidyTrackers(box.value,magnetTrackerLimit);
  box.value=tidy.lines.join("\n");paintMagnetTrackers();
  $("magnetTrackerFeedback").textContent=tidy.problems.length||tidy.over?trackerDraftNote():tidy.entries.length+" trackers, one per line"+(tidy.duplicates?" ("+tidy.duplicates+" repeats merged)":"")+". Save magnet settings to apply.";
}
function addMagnetTrackers(values,clearInput=false){
  const draft=trackerDraft(),merged=mergeTrackerDraft(draft,values,magnetTrackerLimit),feedback=$("magnetTrackerFeedback");
  if(merged.error){feedback.textContent=merged.error;return}
  setTrackerDraft(merged.entries);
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
  // The measuring runs on this computer in the background; show results as they land, for at most a minute.
  if(session!==csrf||stalePage||lastRoom?.can_rename!==true||magnetTestPolls<=0)return;
  magnetTestPolls--;
  try{
    const response=await fetch("/api/settings/magnets",{credentials:"same-origin",cache:"no-store",headers:clientHeaders});
    const data=await response.json();
    if(session!==csrf||!response.ok)return;
    if(Array.isArray(data.owner_trackers)){magnetOwnerReport=data.owner_trackers;paintMagnetTrackers()}
    if(data.tracker_testing&&magnetTestPolls>0){setTimeout(()=>pollTrackerTest(session),2500);return}
    magnetTestPolls=0;$("magnetTrackerFeedback").textContent="Measured. The order of use below follows the result.";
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
      else if(data.tracker_test_started||data.tracker_testing){$("magnetTrackerFeedback").textContent="Saved. Measuring your trackers now…";magnetTestPolls=24;setTimeout(()=>pollTrackerTest(session),1500)}
      else $("magnetTrackerFeedback").textContent="Saved. Measuring is not available on this computer right now, so the order is unchanged.";
    }
  }catch(error){if(session===csrf)status.textContent=error.message||"Could not save magnet settings."}
  finally{if(session===csrf&&lastRoom?.can_rename===true)magnetSettingsUsable(true)}
}
"""
