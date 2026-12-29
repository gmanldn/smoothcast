"""Host Settings markup and script for the Addons list (#9462). Pure presentation."""
from __future__ import annotations

SECTION_HTML = """
<div class="tracker-manager source-card" id="addonSection">
<div class="tracker-heading"><h6 id="addonHeading" tabindex="-1">Add-ons</h6><span id="addonCount" class="field-hint"></span></div>
<p>An add-on is a service on the internet that you add by its link. Some name films and shows; others list the torrents for them. You need at least one that lists torrents.</p>
<p id="addonState" class="source-state"></p>
<ul id="addonRows" aria-label="Installed addons"></ul>
<div class="queue-actions"><label for="addonUrl" class="sr-only">Addon install link</label><input id="addonUrl" type="text" inputmode="url" maxlength="2048" spellcheck="false" autocapitalize="off" autocomplete="off" placeholder="Paste the install link; it ends with /manifest.json" title="Why use it: paste the install link an addon gives you. It is read once to learn what the addon offers."><button id="addonAdd" type="button" title="Why use it: install the pasted addon. It is used from the next search.">Add addon</button></div>
<p id="addonStatus" class="field-hint" role="status" aria-live="polite"></p>
<p class="field-hint">Add-ons use the Stremio protocol. A link can hold your own key, so guests never see it. SmoothCast does not choose or check what an add-on lists, so only add sources you are allowed to use.</p>
</div>
"""

SCRIPT = r"""let addonBusy=false,addonShown=null;
function paintAddons(data){
  if(!data||!Array.isArray(data.addons))return;
  addonShown=data;
  const list=$("addonRows");list.replaceChildren();
  $("addonCount").textContent=data.addons.length+" of "+data.limit+" installed";
  for(const addon of data.addons){
    const row=document.createElement("li");row.className="tracker-row";
    const on=document.createElement("input");on.type="checkbox";on.checked=addon.on===true;
    on.setAttribute("aria-label","Use "+addon.name);on.title="Why use it: switch this addon off without removing it.";
    on.addEventListener("change",()=>changeAddon({action:"switch",url:addon.url,on:on.checked},addon.name+(on.checked?" is on.":" is off.")));
    const name=document.createElement("span");name.className="tracker-url";name.textContent=addon.name+(addon.version?" "+addon.version:"");
    const what=document.createElement("span");what.className="field-hint";
    what.textContent=[addon.host,addon.titles?"Names titles":"",addon.streams?"Lists torrents":""].filter(Boolean).join(" \u00b7 ");
    const remove=document.createElement("button");remove.type="button";remove.className="tiny secondary";remove.textContent="Remove";
    remove.title="Why use it: stop using this addon and forget its install link.";
    remove.addEventListener("click",()=>changeAddon({action:"remove",url:addon.url},addon.name+" removed."));
    const test=document.createElement("button");test.type="button";test.className="tiny secondary";test.textContent="Test";
    test.title="Why use it: check that this addon answers right now.";test.setAttribute("aria-label","Test "+addon.name);
    test.addEventListener("click",()=>changeAddon({action:"test",url:addon.url},""));
    row.append(on,name,what,test,remove);list.append(row);
  }
  const listing=data.addons.filter(a=>a.on&&a.streams).length;
  $("addonState").textContent=listing?listing+(listing===1?" add-on that lists torrents is on.":" add-ons that list torrents are on."):"None that lists torrents is on.";
  $("addonState").dataset.tone=listing?"good":"idle";paintSources();
  if(!data.addons.some(a=>a.on&&a.streams)&&!$("addonStatus").textContent)$("addonStatus").textContent="No stream addons enabled. Reviewed built-in open films remain searchable.";
}
async function changeAddon(change,done){
  if(addonBusy||!csrf||stalePage||lastRoom?.can_rename!==true)return;
  addonBusy=true;const session=csrf,status=$("addonStatus");$("addonAdd").disabled=true;
  status.textContent=change.action==="install"?"Reading the addon\u2026":change.action==="test"?"Asking the addon\u2026":"Saving\u2026";
  try{
    const data=await post("/api/settings/magnets",{addon:change});
    if(session!==csrf)return;
    status.textContent=data.addon_test?data.addon_test.message:done;status.dataset.ok=data.addon_test?String(data.addon_test.ok):"";paintAddons(data.addons);
    if(change.action==="install")$("addonUrl").value="";
  }catch(error){if(session===csrf){paintAddons(addonShown);status.textContent=error.message||"Could not change the addon list."}}
  finally{addonBusy=false;$("addonAdd").disabled=false}
}
function addAddon(){
  const url=$("addonUrl").value.trim();
  if(!url){$("addonStatus").textContent="Paste an addon install link first.";$("addonUrl").focus();return}
  changeAddon({action:"install",url},"Addon installed. It is used from the next search.");
}
$("addonAdd").addEventListener("click",addAddon);
$("addonUrl").addEventListener("keydown",event=>{if(event.key==="Enter"){event.preventDefault();addAddon()}});
"""
