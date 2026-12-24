"""Pure presentation of the host magnet discovery settings."""
from __future__ import annotations


def panel_html() -> str:
    return """
<section id="magnetSettingsPanel" class="preference-map" hidden aria-labelledby="magnetSettingsHeading">
<h4 id="magnetSettingsHeading">Magnet search &amp; peer discovery</h4>
<p>Choose reviewed open-media catalogues. Trackers help find peers for a selected authorised torrent, not titles. Settings apply on this computer to new requests.</p>
<form id="magnetSettingsForm">
<div class="tracker-manager">
<div class="tracker-heading"><h5>Torrent search links</h5><span id="magnetLinkCount" class="field-hint"></span></div>
<p class="field-hint">Ticked links appear in Find, under Magnet search results, as “Search …” links that open in your browser. SmoothCast never fetches them. The starting list is open and lawful catalogues.</p>
<ul id="magnetLinkRows" class="magnet-ticks" aria-label="Torrent search links"></ul>
<label class="host-setting magnet-link-field" for="magnetLinkName"><strong>Link name</strong><input id="magnetLinkName" type="text" maxlength="60" autocomplete="off"></label>
<label class="host-setting magnet-link-field" for="magnetLinkUrl"><strong>Search address, with {query}</strong><input id="magnetLinkUrl" type="text" inputmode="url" maxlength="512" autocomplete="off" spellcheck="false" placeholder="Site search address containing {query}"></label>
<div class="queue-actions"><button id="magnetLinkAdd" type="button" class="secondary">Add link</button><button id="magnetLinkAll" type="button" class="secondary">Tick all links</button><button type="submit">Save links</button></div>
<p id="magnetLinkFeedback" class="field-hint" role="status" aria-live="polite"></p>
</div>
<div class="tracker-manager">
<div class="tracker-heading"><h5>Trackers</h5><span id="magnetTickCount" class="field-hint"></span></div>
<p class="field-hint">Public announce endpoints from SmoothCast’s bundled and published lists. Ticked trackers are tried first. Each one learns your IP and the selected infohash.</p>
<ul id="magnetTrackerTicks" class="magnet-ticks magnet-ticks-grid" aria-label="Public trackers"></ul>
<div class="queue-actions"><button id="magnetTrackerAll" type="button" class="secondary">Tick all trackers</button><button type="submit">Save trackers</button></div>
<p id="magnetTickFeedback" class="field-hint" role="status" aria-live="polite"></p>
</div>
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
<textarea id="magnetTrackerImport" rows="3" maxlength="8224" spellcheck="false" placeholder="Paste one public announce URL per line (HTTP, HTTPS or UDP)"></textarea></label>
<div class="queue-actions"><button id="magnetTrackerAdd" type="button" class="secondary">Add to list</button><button id="magnetTrackerBundled" type="button" class="secondary">Add bundled defaults</button></div>
<p id="magnetTrackerFeedback" class="field-hint" role="status" aria-live="polite"></p>
<details><summary>Bulk edit entire priority list</summary><label for="magnetSettingTrackers" class="field-hint">One announce URL per line. Changes are saved only when you select Save magnet settings.</label>
<textarea id="magnetSettingTrackers" rows="5" maxlength="8224" spellcheck="false"></textarea></details>
<p class="field-hint">HTTPS is preferred. UDP requires an explicit port. Each tracker learns your IP and selected infohash. Private addresses, credentials and URL parameters are rejected by the host.</p>
<label class="host-setting" for="magnetSettingHarvested"><strong>Use the managed tracker list</strong><input id="magnetSettingHarvested" type="checkbox" aria-describedby="magnetHarvestedHelp"><span id="magnetHarvestedHelp" class="field-hint setting-tooltip" role="tooltip">Why use it: adds a refreshed list of well-performing public trackers after yours, so more peers are found. <span id="magnetBookStatus"></span></span></label>
<fieldset class="host-setting"><legend><strong>Published tracker lists to harvest</strong></legend><div id="magnetListRows"></div><span class="field-hint">Lists are cached and refreshed daily. Keep at least one on.</span></fieldset>
<details><summary id="magnetManagedSummary">Managed tracker directory</summary><ul id="magnetManagedRows" aria-label="Managed trackers by priority"></ul></details>
</div>
<div class="queue-actions"><button type="submit" id="magnetSettingsSave">Save magnet settings</button><button type="button" class="secondary" id="magnetSettingsDefaults">Restore defaults</button><button type="button" class="secondary" id="magnetSettingsRefresh">Refresh provider health</button></div>
<p id="magnetSettingsStatus" role="status" aria-live="polite"></p>
</form></section>"""


def settings_script() -> str:
    """Host Settings script for the magnet panel, spliced into the room page's main script scope."""
    return _SETTINGS_SCRIPT.rstrip("\n")


_SETTINGS_SCRIPT = r"""let magnetSettingsLoaded=false,magnetSettingsLoading=false,magnetDefaults=null,magnetSettingsRetryAt=0;
let magnetTrackerLimit=32,magnetLinkLimit=24,magnetLinkDraft=[],magnetSavedLinks=[],magnetLinkEditing=-1;
const magnetCatalogue=new Set(),magnetTickBoxes=new Map();
function magnetTickRow(text,note){
  const row=document.createElement("li"),label=document.createElement("label"),box=document.createElement("input"),words=document.createElement("span");
  box.type="checkbox";words.textContent=text;label.append(box,words);
  if(note){const hint=document.createElement("small");hint.className="field-hint";hint.textContent=note;words.append(hint)}
  row.append(label);return {row,box};
}
function countMagnetLinks(){$("magnetLinkCount").textContent=magnetLinkDraft.filter(l=>l.on).length+" of "+magnetLinkDraft.length+" ticked"}
function resetMagnetLinkEditor(){magnetLinkEditing=-1;$("magnetLinkName").value="";$("magnetLinkUrl").value="";$("magnetLinkAdd").textContent="Add link"}
function paintMagnetLinks(){
  const list=$("magnetLinkRows");list.replaceChildren();
  magnetLinkDraft.forEach((link,i)=>{
    const {row,box}=magnetTickRow(link.name,link.url),actions=document.createElement("div");
    box.checked=link.on;box.addEventListener("change",()=>{link.on=box.checked;countMagnetLinks();$("magnetLinkFeedback").textContent="Unsaved changes."});
    actions.className="tracker-row-actions";
    for(const verb of ["Edit","Remove"]){
      const button=document.createElement("button");button.type="button";button.className="tiny secondary";button.textContent=verb;
      button.setAttribute("aria-label",verb+" "+link.name);
      button.addEventListener("click",()=>{
        if(verb==="Edit"){magnetLinkEditing=i;$("magnetLinkName").value=link.name;$("magnetLinkUrl").value=link.url;$("magnetLinkAdd").textContent="Update link";$("magnetLinkName").focus();return}
        magnetLinkDraft.splice(i,1);resetMagnetLinkEditor();paintMagnetLinks();$("magnetLinkFeedback").textContent="Removed. Save links to apply.";
      });
      actions.append(button);
    }
    row.append(actions);list.append(row);
  });
  countMagnetLinks();
}
function addMagnetLink(){
  const name=$("magnetLinkName").value.trim(),url=$("magnetLinkUrl").value.trim(),feedback=$("magnetLinkFeedback");
  if(!name||!/^https?:\/\/[^\s\/@{}]+[\/?#]\S*$/i.test(url)||!url.includes("{query}")){feedback.textContent="Give a name and an http or https address containing {query} after the site name.";return}
  if(magnetLinkDraft.some((l,i)=>l.url===url&&i!==magnetLinkEditing)){feedback.textContent="That address is already listed.";return}
  if(magnetLinkEditing>=0&&magnetLinkDraft[magnetLinkEditing])Object.assign(magnetLinkDraft[magnetLinkEditing],{name,url});
  else if(magnetLinkDraft.length>=magnetLinkLimit){feedback.textContent="Maximum "+magnetLinkLimit+" links. Remove one first.";return}
  else magnetLinkDraft.push({name,url,on:true});
  resetMagnetLinkEditor();paintMagnetLinks();feedback.textContent="Unsaved changes. Save links to apply.";
}
let findShownQuery="",findSharedAfter=0;
// Guests read the ticked links; the host's own copy arrives with Settings.
async function loadSharedFind(){
  if(!csrf||stalePage||Date.now()<findSharedAfter)return;
  findSharedAfter=Date.now()+60000;const session=csrf;
  try{
    const response=await fetch("/api/find/links",{credentials:"same-origin",cache:"no-store",headers:clientHeaders});
    const data=response.ok?await response.json():{};
    if(session!==csrf||lastRoom?.can_rename===true)return;
    magnetSavedLinks=data.search_links||[];paintMagnetSearchLinks(findShownQuery);
  }catch(_){findSharedAfter=Date.now()+10000}
}
// Find calls this for the shown query. The browser opens these; nothing here requests them.
function paintMagnetSearchLinks(q){
  const box=$("magnetSearchLinks");if(!box)return;
  box.replaceChildren();
  findShownQuery=q;
  if(!q)return;
  for(const link of magnetSavedLinks){
    const href=link.url.split("{query}").join(encodeURIComponent(q));
    if(!link.on||!/^https?:\/\//i.test(href))continue;
    const a=document.createElement("a");a.className="find-watch-chip";a.href=href;a.target="_blank";a.rel="noopener noreferrer";
    a.textContent="Search "+link.name;box.append(a);
  }
}
function tickedTrackers(){return new Set(trackerDraft().map(v=>trackerCandidate(v)||v))}
function paintTrackerTicks(){
  const list=$("magnetTrackerTicks");if(!list)return;
  const ticked=tickedTrackers();
  for(const url of magnetCatalogue){
    let box=magnetTickBoxes.get(url);
    if(!box){
      const made=magnetTickRow(url);box=made.box;magnetTickBoxes.set(url,box);list.append(made.row);
      box.addEventListener("change",()=>tickTracker(url,box));
    }
    box.checked=ticked.has(url);
  }
  $("magnetTickCount").textContent=ticked.size+" ticked (limit "+magnetTrackerLimit+") of "+magnetCatalogue.size;
}
function tickTracker(url,box){
  const draft=trackerDraft(),feedback=$("magnetTickFeedback");
  if(box.checked){
    const merged=mergeTrackerDraft(draft,[url],magnetTrackerLimit);
    if(merged.error){box.checked=false;feedback.textContent=merged.error;return}
    setTrackerDraft(merged.entries);
  }else setTrackerDraft(draft.filter(v=>trackerCandidate(v)!==url));
  feedback.textContent="Unsaved changes. Save trackers to apply.";
}
function tickAllTrackers(){
  const draft=trackerDraft(),ticked=tickedTrackers(),rest=[...magnetCatalogue].filter(url=>!ticked.has(url));
  const add=rest.slice(0,Math.max(0,magnetTrackerLimit-ticked.size));
  const merged=mergeTrackerDraft(draft,add,magnetTrackerLimit),feedback=$("magnetTickFeedback");
  if(merged.error){feedback.textContent=merged.error;return}
  setTrackerDraft(merged.entries);
  feedback.textContent=(rest.length>add.length?"Ticked "+add.length+" more; the limit is "+magnetTrackerLimit+". The managed list switch below still adds others.":"All listed trackers are ticked.")+" Save trackers to apply.";
}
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
      button.setAttribute("aria-label",verb+" "+url);button.disabled=disabled||$("magnetSettingsSave").disabled;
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
    const input=document.createElement("input");input.type="checkbox";input.checked=feed.on===true;input.dataset.list=feed.name;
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
$("magnetLinkAdd").addEventListener("click",addMagnetLink);
for(const id of ["magnetLinkName","magnetLinkUrl"])$(id).addEventListener("keydown",event=>{if(event.key==="Enter"){event.preventDefault();addMagnetLink()}});
$("magnetLinkAll").addEventListener("click",()=>{for(const link of magnetLinkDraft)link.on=true;paintMagnetLinks();$("magnetLinkFeedback").textContent="All ticked. Save links to apply."});
$("magnetTrackerAll").addEventListener("click",tickAllTrackers);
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
  try{
    const data=await post("/api/settings/magnets",policy);
    if(session===csrf&&lastRoom?.can_rename===true){renderMagnetSettings(data);$("magnetTrackerFeedback").textContent="";status.textContent="Saved. Applies to new searches and acquisitions on this computer."}
  }catch(error){if(session===csrf)status.textContent=error.message||"Could not save magnet settings."}
  finally{if(session===csrf&&lastRoom?.can_rename===true)magnetSettingsUsable(true)}
});
"""
