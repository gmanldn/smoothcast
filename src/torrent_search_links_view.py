"""Settings rows and Find script for torrent search links and tracker tick boxes (#9139)."""
from __future__ import annotations

SETTINGS_HTML = """<div class="tracker-manager">
<div class="tracker-heading"><h5>Torrent search links</h5><span id="magnetLinkCount" class="field-hint"></span></div>
<p class="field-hint">Ticked links appear in Find, under Magnet search results, as “Search …” links that open in your browser. SmoothCast never fetches them. Guests see a link you add only after you tick Show to guests. The starting list is open and lawful catalogues.</p>
<ul id="magnetLinkRows" class="magnet-ticks" aria-label="Torrent search links"></ul>
<label class="host-setting magnet-link-field" for="magnetLinkName"><strong>Link name</strong><input id="magnetLinkName" title="Why use it: give an authorised catalogue a recognisable name in Find." type="text" maxlength="60" autocomplete="off"></label>
<label class="host-setting magnet-link-field" for="magnetLinkUrl"><strong>Search address, with {query}</strong><input id="magnetLinkUrl" title="Why use it: open a catalogue search in your browser with the current query; SmoothCast does not fetch this address." type="text" inputmode="url" maxlength="512" autocomplete="off" spellcheck="false" placeholder="Site search address containing {query}"></label>
<div class="queue-actions"><button id="magnetLinkAdd" title="Why use it: add or edit a browser-only search shortcut in your draft." type="button" class="secondary">Add link</button><button id="magnetLinkAll" title="Why use it: enable every listed browser search shortcut for Find." type="button" class="secondary">Tick all links</button><button type="submit" title="Why use it: persist the current search shortcut selections.">Save links</button></div>
<p id="magnetLinkFeedback" class="field-hint" role="status" aria-live="polite"></p>
</div>
<div class="tracker-manager">
<div class="tracker-heading"><h5>Trackers</h5><span id="magnetTickCount" class="field-hint"></span></div>
<p class="field-hint">Public announce endpoints from SmoothCast’s bundled and published lists. Ticked trackers are tried first. Each one learns your IP and the selected infohash.</p>
<ul id="magnetTrackerTicks" class="magnet-ticks magnet-ticks-grid" aria-label="Public trackers"></ul>
<div class="queue-actions"><button id="magnetTrackerAll" title="Why use it: select the listed public announce endpoints, subject to the configured limits." type="button" class="secondary">Tick all trackers</button><button type="submit" title="Why use it: apply the selected trackers to future authorised downloads.">Save trackers</button></div>
<p id="magnetTickFeedback" class="field-hint" role="status" aria-live="polite"></p>
</div>
"""


def script() -> str:
    """Spliced ahead of the magnet settings script, which fills these rows."""
    return _SCRIPT


_SCRIPT = r"""let magnetLinkLimit=24,magnetLinkDraft=[],magnetSavedLinks=[],magnetLinkEditing=-1;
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
    box.title="Why use it: show this browser-only shortcut in Find.";box.checked=link.on;box.addEventListener("change",()=>{link.on=box.checked;countMagnetLinks();$("magnetLinkFeedback").textContent="Unsaved changes."});
    actions.className="tracker-row-actions";
    const share=document.createElement("label"),shown=document.createElement("input");
    shown.type="checkbox";shown.title="Why use it: let room guests see this shortcut; leave off to keep it local.";shown.checked=link.guests===true;shown.setAttribute("aria-label","Show to guests: "+link.name);
    shown.addEventListener("change",()=>{link.guests=shown.checked;$("magnetLinkFeedback").textContent="Unsaved changes."});
    share.append(shown,"Show to guests");actions.append(share);
    for(const verb of ["Edit","Remove"]){
      const button=document.createElement("button");button.type="button";button.className="tiny secondary";button.textContent=verb;
      button.setAttribute("aria-label",verb+" "+link.name);button.title=verb==="Edit"?"Why use it: change the shortcut name or address.":"Why use it: remove the shortcut from your draft.";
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
  const edited=magnetLinkEditing>=0?magnetLinkDraft[magnetLinkEditing]:null;
  // A changed address is a new one: it stays hidden from guests until ticked again.
  if(edited)Object.assign(edited,{name,url,guests:edited.url===url&&edited.guests});
  else if(magnetLinkDraft.length>=magnetLinkLimit){feedback.textContent="Maximum "+magnetLinkLimit+" links. Remove one first.";return}
  else magnetLinkDraft.push({name,url,on:true,guests:false});
  resetMagnetLinkEditor();paintMagnetLinks();feedback.textContent="Unsaved changes. Save links to apply.";
}
let findShownQuery="",findSharedAfter=0;
// Guests read the ticked links; the host's own copy arrives with Settings. The room's own computer
// never asks: its old guest session is replaced while this would be in flight.
async function loadSharedFind(){
  if(!csrf||stalePage||(typeof HOST_CLIENT!=="undefined"&&HOST_CLIENT)||Date.now()<findSharedAfter)return;
  findSharedAfter=Date.now()+60000;const session=csrf;
  try{
    const response=await fetch("/api/find/links",{credentials:"same-origin",cache:"no-store",headers:clientHeaders});
    // Busy or restarting is no answer: keep what is shown. A refusal (403) withdraws it.
    if(!response.ok&&response.status!==403){findSharedAfter=Date.now()+10000;return}
    const data=response.ok?await response.json():{};
    if(session!==csrf||lastRoom?.can_rename===true)return;
    magnetSavedLinks=data.search_links||[];paintMagnetSearchLinks(findShownQuery);
    if(data.find_features)paintFindExtras(data);else $("findLists").hidden=true;
  }catch(_){findSharedAfter=Date.now()+10000}
}
window.scLoadSharedFind=loadSharedFind;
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
      const made=magnetTickRow(url);box=made.box;box.title="Why use it: prioritise this public announce endpoint for authorised downloads.";magnetTickBoxes.set(url,box);list.append(made.row);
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
$("magnetLinkAdd").addEventListener("click",addMagnetLink);
for(const id of ["magnetLinkName","magnetLinkUrl"])$(id).addEventListener("keydown",event=>{if(event.key==="Enter"){event.preventDefault();addMagnetLink()}});
$("magnetLinkAll").addEventListener("click",()=>{for(const link of magnetLinkDraft)link.on=true;paintMagnetLinks();$("magnetLinkFeedback").textContent="All ticked. Save links to apply."});
$("magnetTrackerAll").addEventListener("click",tickAllTrackers);
"""
