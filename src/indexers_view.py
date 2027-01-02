"""Host Settings markup and script for "Search with Prowlarr" (#10479). Pure presentation.

Prowlarr on this computer is found and connected without typing (``prowlarr_local``, #10779), so
the page leads with one state and one next step. Connecting one elsewhere, or another app, is the
folded part below it. Once that is open, the steps, what each box expects and an example are all
in view, never only in a placeholder or a tooltip. Everything a
server or the host typed is set as text, never as markup. The key box is write-only: the page
is never given a saved key.
"""
from __future__ import annotations

SECTION_HTML = """
<div class="tracker-manager source-card" id="indexerSection">
<div class="tracker-heading"><h6 id="indexerHeading" tabindex="-1">Search with Prowlarr</h6><span id="indexerCount" class="field-hint"></span></div>
<p>Prowlarr searches many torrent sites at once for everyone in this room. In Find, what it finds is marked "Indexer".</p>
<div id="prowlarrHere" role="status" aria-live="polite">
<p id="indexerState" class="source-state"></p>
<p id="prowlarrStep"></p>
</div>
<form id="prowlarrKeyForm" class="source-field" autocomplete="off" hidden>
<label for="prowlarrKey">API key</label>
<input id="prowlarrKey" type="password" maxlength="256" required spellcheck="false" autocapitalize="off" autocomplete="off" aria-describedby="prowlarrStep prowlarrKeyNote" title="Why use it: Prowlarr only answers requests that carry its key.">
<p id="prowlarrKeyNote" class="field-hint">The key stays on this computer. Guests never see it.</p>
<div class="queue-actions"><button id="prowlarrKeySave" type="submit" title="Why use it: connect the Prowlarr on this computer with its key.">Connect</button></div>
</form>
<div class="queue-actions" id="prowlarrActions">
<a id="prowlarrLink" target="_blank" rel="noopener noreferrer" hidden></a>
<button id="prowlarrConnect" type="button" hidden title="Why use it: search with the Prowlarr on this computer again."></button>
<button id="prowlarrCheck" type="button" class="secondary" data-entry-skip hidden title="Why use it: look for Prowlarr on this computer again, now.">Check again</button>
<button id="prowlarrIgnore" type="button" class="secondary" data-entry-skip hidden title="Why use it: stop looking for Prowlarr on this computer, and put this notice away.">Do not use it</button>
<button id="prowlarrOff" type="button" class="secondary" data-entry-skip hidden title="Why use it: stop searching with it. It stays off until you turn it on.">Turn off</button>
<button id="prowlarrRemove" type="button" class="secondary" data-entry-skip hidden title="Why use it: forget it and delete its key from SmoothCast. It is not connected again unless you ask.">Remove</button>
</div>
<p id="indexerStatus" class="setup-result" role="status" aria-live="polite"></p>
<ul id="indexerRows" aria-label="Connected apps"></ul>
<p id="indexerRoom" class="field-hint" hidden></p>
<details class="help" id="indexerElsewhere"><summary>Prowlarr is on another computer, or you use Jackett</summary>
<div class="indexer-elsewhere">
<div class="queue-actions" id="indexerMore"><button id="indexerAddAnother" type="button" title="Why use it: connect a second Prowlarr, for example on another computer.">Add another Prowlarr</button></div>
<form id="indexerForm" autocomplete="off" aria-labelledby="indexerFormTitle">
<strong id="indexerFormTitle">Connect Prowlarr</strong>
<ol class="setup-steps" data-indexer-kind="prowlarr">
<li>Open Prowlarr in your browser.</li>
<li>Copy the address from the top of the browser window, and paste it in the first box.</li>
<li>In Prowlarr, open <strong>Settings</strong>, then <strong>General</strong>, and copy the <strong>API Key</strong>. Paste it in the second box.</li>
<li>Press <strong>Test and save</strong>. SmoothCast finds your torrent sites and lists them here.</li>
</ol>
<ol class="setup-steps" data-indexer-kind="other" hidden>
<li>Open Jackett, or the other app, in your browser.</li>
<li>Copy the Torznab address of one torrent site. In Jackett, press <strong>Copy Torznab Feed</strong> beside the site.</li>
<li>Paste it in the first box, and the app's API key in the second. Jackett shows its key at the top right.</li>
<li>Press <strong>Test and save</strong>. Do this once for each site.</li>
</ol>
<div class="source-field">
<label for="indexerAddress"><span data-indexer-kind="prowlarr">Prowlarr address</span><span data-indexer-kind="other" hidden>Torznab address</span></label>
<p id="indexerAddressHelp" class="field-hint"><span data-indexer-kind="prowlarr">The address your browser shows when Prowlarr is open. Example: <code>192.168.1.20:9696</code>, with the number of the computer Prowlarr runs on.</span><span data-indexer-kind="other" hidden>The whole address the app gives for one site, with http: or https: at the start. After that it looks like this: <code>localhost:9117/api/v2.0/indexers/example/results/…</code></span></p>
<input id="indexerAddress" type="text" inputmode="url" maxlength="2048" required spellcheck="false" autocapitalize="off" autocomplete="off" aria-describedby="indexerAddressHelp indexerAddressNote" title="Why use it: this is where SmoothCast finds the app.">
<p id="indexerAddressNote" class="field-hint" role="status"></p>
</div>
<div class="source-field">
<label for="indexerKey">API key</label>
<p id="indexerKeyHelp" class="field-hint"><span data-indexer-kind="prowlarr">A long code of letters and numbers. In Prowlarr, open Settings, then General, and copy the box called API Key. Example: <code>a1b2c3d4e5f60718293a4b5c6d7e8f90</code></span><span data-indexer-kind="other" hidden>A long code of letters and numbers from the app. Example: <code>a1b2c3d4e5f60718293a4b5c6d7e8f90</code></span></p>
<input id="indexerKey" type="password" maxlength="256" spellcheck="false" autocapitalize="off" autocomplete="off" aria-describedby="indexerKeyHelp indexerKeyNote" title="Why use it: the app only answers requests that carry its key.">
<p id="indexerKeyNote" class="field-hint">The key stays on this computer. It is not shown again, and guests never see it or the address.</p>
</div>
<div class="source-field">
<label for="indexerName">Name <span data-indexer-kind="prowlarr">(you can leave this empty)</span></label>
<p id="indexerNameHelp" class="field-hint">Helps you tell them apart if you connect more than one. Only you see it. Example: Living room computer</p>
<input id="indexerName" type="text" maxlength="40" autocomplete="off" aria-describedby="indexerNameHelp" title="Why use it: tell your connections apart.">
</div>
<div class="queue-actions"><button id="indexerSave" type="submit" title="Why use it: check the address and key, and save them only if they work.">Test and save</button><button id="indexerCancel" type="button" class="secondary" data-entry-skip hidden title="Why use it: close this without changing anything.">Cancel</button></div>
</form>
<div class="source-second" id="indexerSecond">
<p class="field-hint" data-indexer-kind="prowlarr">Using Jackett, or another app that gives you a Torznab address? You can connect that instead.</p>
<p class="field-hint" data-indexer-kind="other" hidden>You are connecting Jackett or another app.</p>
<div class="queue-actions"><button id="indexerOther" type="button" class="secondary" data-entry-skip title="Why use it: switch between connecting Prowlarr and connecting one site from another app.">Use Jackett or another app</button></div>
</div>
</div></details>
<p class="field-hint">Torrents only: SmoothCast cannot download from Usenet, so Usenet sites and results are left out. Adult, PC and console results are left out too. SmoothCast does not choose or check these sites, so only use ones you are allowed to use.</p>
</div>
"""

SCRIPT = r"""let indexerBusy=false,indexerShown=null,indexerEditing="",indexerRemoving="",indexerKind="prowlarr",indexerOpen=false,prowlarrLookedAt=0,prowlarrLooking=false;
const indexerUnfolded=new Set();
function indexerNode(tag,text,cls){const node=document.createElement(tag);if(text)node.textContent=text;if(cls)node.className=cls;return node}
function indexerButton(text,name,why,press){
  const button=indexerNode("button",text,"tiny secondary");button.type="button";button.title="Why use it: "+why;
  button.setAttribute("aria-label",text+" "+name);button.addEventListener("click",press);return button;
}
function indexerTicks(title,why,choices,save){
  // A group of tick boxes that is saved as one list on every change.
  const box=indexerNode("fieldset","","indexer-ticks");box.append(indexerNode("legend",title));
  for(const one of choices){
    const label=indexerNode("label"),tick=indexerNode("input");tick.type="checkbox";tick.checked=one.on;tick.dataset.choice=String(one.id);
    tick.title="Why use it: "+why;
    tick.addEventListener("change",()=>save([...box.querySelectorAll("input:checked")].map(input=>Number(input.dataset.choice)),tick));
    const words=indexerNode("span",one.name);
    if(one.note)words.append(indexerNode("span"," "+one.note,"indexer-note"));
    label.append(tick,words);box.append(label);
  }
  return box;
}
function indexerFormShown(){
  // With nothing connected the form is simply there; afterwards it opens on request.
  const none=!indexerShown?.indexers.length&&!indexerShown?.problem,shown=none||indexerOpen;
  $("indexerForm").hidden=!shown;$("indexerMore").hidden=shown||!!indexerShown?.problem;
  $("indexerCancel").hidden=none&&indexerKind==="prowlarr";
  for(const node of $("indexerSection").querySelectorAll("[data-indexer-kind]"))node.hidden=node.dataset.indexerKind!==(shown?indexerKind:"prowlarr");
  $("indexerOther").textContent=shown&&indexerKind==="other"?"Use Prowlarr instead":"Use Jackett or another app";
  $("indexerSecond").hidden=!!indexerEditing;
  $("indexerName").required=indexerKind==="other";
}
function openIndexerForm(kind,one,focus){
  indexerKind=kind;indexerOpen=true;indexerEditing=one?one.id:"";
  $("indexerFormTitle").textContent=one?"Change "+one.name:kind==="prowlarr"?(indexerShown?.indexers.length?"Connect another Prowlarr":"Connect Prowlarr"):"Connect Jackett or another app";
  $("indexerName").value=one?one.name:"";$("indexerAddress").value=one?one.address:"";$("indexerKey").value="";
  $("indexerKeyNote").textContent=(one&&one.has_key?"A key is saved. Leave this empty to keep it. ":"The key stays on this computer. ")+"It is not shown again, and guests never see it or the address.";
  if(focus)$("indexerElsewhere").open=true;
  indexerFormShown();indexerAddressNote();if(focus)$("indexerAddress").focus();
}
function closeIndexerForm(){openIndexerForm("prowlarr",null,false);indexerOpen=false;indexerFormShown()}
function paintIndexers(data){
  if(!data||!Array.isArray(data.indexers))return;
  indexerShown=data;
  const list=$("indexerRows"),names=data.category_names||{};list.replaceChildren();
  $("indexerCount").textContent=data.indexers.length?data.indexers.length+" connected":"";
  paintProwlarrHere(data);
  const left=data.indexers.filter(one=>one.on).reduce((sum,one)=>sum+one.sites.filter(site=>!site.on).length,0);
  $("indexerRoom").hidden=!left;
  $("indexerRoom").textContent=left?left+(left===1?" site is":" sites are")+" not searched, because "+(left===1?"it is":"they are")+" not ticked. SmoothCast asks at most "+data.max_sites+" sites in one search.":"";
  for(const one of data.indexers){
    const row=indexerNode("li","","tracker-row indexer-row"),use=indexerNode("input");
    use.type="checkbox";use.checked=one.on===true;use.setAttribute("aria-label","Search with "+one.name);
    use.title="Why use it: stop searching here without forgetting it.";
    use.addEventListener("change",()=>changeIndexer({action:"switch",id:one.id,on:use.checked},one.name+(use.checked?" is on.":" is off.")));
    const about=indexerNode("div","","indexer-about"),state=indexerNode("span",one.state,"source-state");
    state.dataset.tone=one.tone;
    about.append(indexerNode("strong",one.name),indexerNode("span",one.address,"tracker-url"),state);
    const where=one.has_key?indexerWhere(one.address,one.kind==="prowlarr"?"Prowlarr":"The app"):"";
    if(where)about.append(indexerNode("span",where,"field-hint"));
    const actions=indexerNode("div","","tracker-row-actions");
    actions.append(
      indexerButton("Test",one.name,"check that it answers right now, and look for new sites.",()=>changeIndexer({action:"test",id:one.id},"")),
      indexerButton("Change",one.name,"correct its name, address or key.",()=>openIndexerForm(one.kind,one,true)),
      indexerButton(indexerRemoving===one.id?"Press again to remove":"Remove",one.name,"forget it and delete its key from this computer.",()=>{
        if(indexerRemoving===one.id){indexerRemoving="";changeIndexer({action:"remove",id:one.id},one.name+" removed, and its key deleted.");return}
        indexerRemoving=one.id;paintIndexers(indexerShown);
        [...list.querySelectorAll("button")].find(button=>button.textContent==="Press again to remove")?.focus();
      }));
    const tick=indexerNode("label","","row-tick");tick.append(use);
    // The line above already says how the Prowlarr here is, and turns it off or removes it.
    const here=one.id===data.local?.id,more=here?indexerNode("details","","help"):row;
    if(here){
      actions.lastChild.remove();more.append(indexerNode("summary","Choose torrent sites"),actions);row.append(more);
      more.open=indexerUnfolded.has(one.id);more.addEventListener("toggle",()=>indexerUnfolded[more.open?"add":"delete"](one.id));
    }else row.append(tick,about,actions);
    if(one.sites.length)more.append(indexerTicks("Sites to search","search only the sites you want.",one.sites,
      ids=>changeIndexer({action:"sites",id:one.id,sites:ids},"Saved. "+ids.length+(ids.length===1?" site is":" sites are")+" ticked for "+one.name+".")));
    if(one.offered.length>1)more.append(indexerTicks("Kinds of result","search only the kinds you want.",
      one.offered.map(id=>({id,name:names[id]||String(id),on:one.categories.includes(id)})),(ids,tick)=>{
        if(!ids.length){tick.checked=true;$("indexerStatus").textContent="Keep at least one kind ticked, or switch it off.";return}
        changeIndexer({action:"categories",id:one.id,categories:ids},"Saved for "+one.name+".");
      }));
    list.append(row);
  }
  indexerFormShown();paintSources();
}
function paintProwlarrHere(data){
  // One state and one next step for the Prowlarr on this computer. Its words come from the computer.
  const local=data.local||{},using=Number(data.in_use)||0,elsewhere=!local.id&&data.indexers.length>0;
  const quiet=elsewhere&&["","missing"].includes(local.state||""),line=$("indexerState");
  let text=local.text||"Looking for Prowlarr on this computer…",step=local.step||"",tone=local.tone||"idle";
  if(data.problem){text=data.problem;step="";tone="bad"}
  else if(quiet){
    text=using?using+(using===1?" torrent site is":" torrent sites are")+" searched.":"Connected, but no torrent site is searched.";
    step="";tone=using?"good":"bad";
  }
  if(line.textContent!==text)line.textContent=text;
  line.dataset.tone=tone;
  if($("prowlarrStep").textContent!==step)$("prowlarrStep").textContent=step;
  const state=data.problem||quiet?"":local.state||"",on=!!state&&local.on===true;
  $("prowlarrKeyForm").hidden=state!=="key";
  $("prowlarrOff").hidden=!on;$("prowlarrRemove").hidden=!state||!local.id;
  // With nothing connected, a notice the host does not want can be sent away.
  $("prowlarrIgnore").hidden=!!local.id||!["key","sites","address","found","stopped","trouble"].includes(state);
  $("prowlarrRemove").textContent=local.id&&indexerRemoving===local.id?"Press again to remove":"Remove";
  $("prowlarrConnect").hidden=!["off","removed","found","moved"].includes(state);
  $("prowlarrConnect").textContent=state==="off"?"Turn on":"Connect";
  $("prowlarrCheck").hidden=!["key","sites","address","stopped","trouble","missing"].includes(state)&&!(on&&tone==="bad");
  // Both addresses come with this host-only reply. Only a web address is ever followed.
  const link=$("prowlarrLink"),to=state&&(local.get||local.open)||"";
  link.hidden=!/^https?:/.test(to);
  if(link.hidden)link.removeAttribute("href");
  else{link.href=to;link.textContent=local.get?"Get Prowlarr for "+local.system:"Open Prowlarr"}
}
async function findProwlarr(){
  // Once when this page comes into view. It never interrupts a change the host is making.
  if(prowlarrLooking||indexerBusy||!csrf||stalePage||lastRoom?.can_rename!==true||Date.now()-prowlarrLookedAt<60000)return;
  prowlarrLooking=true;prowlarrLookedAt=Date.now();const session=csrf,before=JSON.stringify(indexerShown);
  try{
    const data=await post("/api/settings/magnets",{indexer:{action:"find"}});
    if(session!==csrf||indexerBusy||JSON.stringify(indexerShown)!==before||JSON.stringify(data.indexers)===before)return;
    paintIndexers(data.indexers);
  }catch(_){if(session===csrf&&!indexerShown?.local?.state){$("indexerState").textContent="Could not look for Prowlarr just now.";$("prowlarrCheck").hidden=false}}
  finally{prowlarrLooking=false}
}
function indexerWhere(address,app){
  // One sentence on how safe the key is on its way there, the same in the form and in the list. Empty while unsure.
  const text=address.trim().toLowerCase(),scheme=(/^https?:/.exec(text)||[""])[0];
  const host=text.replace(/^https?:\/\//,"").split(/[/?#]/)[0].replace(/:\d+$/,""),four=/^(\d{1,3})\.(\d{1,3})\.\d{1,3}\.\d{1,3}$/.exec(host);
  const one=four?Number(four[1]):-1,two=four?Number(four[2]):-1;
  if(host==="localhost"||host==="[::1]"||one===127)return app+" is on this computer, so the key never leaves it.";
  if(one===100&&two>=64&&two<=127||host.endsWith(".ts.net")||host.startsWith("[fd7a:115c:a1e0:"))
    return "This is a Tailscale address. Tailscale encrypts the connection itself. Some internet providers use the same range of addresses, so use it only for a computer on your own Tailscale network.";
  if(scheme==="https:")return "This address uses https, so the key is encrypted on its way.";
  const home=one===10||one===192&&two===168||one===172&&two>=16&&two<=31||/^\[f[cd]/.test(host)||
    scheme&&(/^[a-z][a-z0-9-]*$/.test(host)||/\.(?:local|lan|home|internal|home\.arpa)$/.test(host));
  return home?"This is fine on your own home network. The key is sent without encryption, so do not use it on a shared or public network.":"";
}
function indexerAddressNote(){
  // A copied feed address can carry the key: move it to its own box so it is never kept in the address.
  const box=$("indexerAddress"),at=box.value.indexOf("?");
  if(at>=0){
    const key=new URLSearchParams(box.value.slice(at+1)).get("apikey");
    box.value=box.value.slice(0,at);if(key)$("indexerKey").value=key;
  }
  $("indexerAddressNote").textContent=indexerWhere(box.value,indexerKind==="prowlarr"?"Prowlarr":"The app");
}
async function changeIndexer(change,done){
  if(indexerBusy||!csrf||stalePage||lastRoom?.can_rename!==true)return;
  indexerBusy=true;const session=csrf,status=$("indexerStatus"),saving=change.action==="save",here=document.activeElement?.closest("#prowlarrActions,#prowlarrKeyForm");
  $("indexerSave").disabled=true;if(change.action!=="remove")indexerRemoving="";
  status.dataset.ok="";status.textContent=saving||["test","find","connect"].includes(change.action)?"Checking…":"Saving…";
  try{
    const data=await post("/api/settings/magnets",{indexer:change});
    if(session!==csrf)return;
    const test=data.indexer_test;
    indexerShown=data.indexers;
    if(saving&&test?.saved||change.action==="remove"&&indexerEditing===change.id)closeIndexerForm();
    paintIndexers(data.indexers);
    status.textContent=test?test.message:done;status.dataset.ok=test?String(test.ok):"";
    // The pressed button may be gone now: keep the keyboard where the host was.
    if(here&&!document.activeElement?.closest("#indexerSection"))[...$("prowlarrActions").querySelectorAll("a,button")].find(one=>!one.hidden)?.focus();
  }catch(error){if(session===csrf){paintIndexers(indexerShown);status.textContent=error.message||"That could not be changed.";status.dataset.ok="false"}}
  finally{indexerBusy=false;$("indexerSave").disabled=false}
}
$("indexerForm").addEventListener("submit",event=>{
  event.preventDefault();indexerAddressNote();
  changeIndexer({action:"save",kind:indexerKind,name:$("indexerName").value,address:$("indexerAddress").value,key:$("indexerKey").value,...(indexerEditing?{id:indexerEditing}:{})},"");
});
$("indexerAddress").addEventListener("input",indexerAddressNote);
$("indexerAddAnother").addEventListener("click",()=>{$("indexerStatus").textContent="";openIndexerForm("prowlarr",null,true)});
$("indexerOther").addEventListener("click",()=>{$("indexerStatus").textContent="";openIndexerForm(indexerOpen&&indexerKind==="other"?"prowlarr":"other",null,true)});
$("indexerCancel").addEventListener("click",()=>{closeIndexerForm();$("indexerStatus").textContent="Nothing was changed."});
$("prowlarrCheck").addEventListener("click",()=>{prowlarrLookedAt=Date.now();changeIndexer({action:"find"},"")});
$("prowlarrConnect").addEventListener("click",()=>changeIndexer({action:"connect"},""));
$("prowlarrKeyForm").addEventListener("submit",event=>{
  event.preventDefault();const box=$("prowlarrKey"),key=box.value;box.value="";changeIndexer({action:"connect",key},"");
});
$("prowlarrIgnore").addEventListener("click",()=>changeIndexer({action:"ignore"},"SmoothCast will not use it unless you press Connect."));
$("prowlarrOff").addEventListener("click",()=>{const one=indexerShown?.local?.id;if(one)changeIndexer({action:"switch",id:one,on:false},"Prowlarr is off. It stays off until you turn it on.")});
$("prowlarrRemove").addEventListener("click",()=>{
  const one=indexerShown?.local?.id;if(!one)return;
  if(indexerRemoving===one){indexerRemoving="";changeIndexer({action:"remove",id:one},"Prowlarr removed, and its key deleted from SmoothCast.");return}
  indexerRemoving=one;paintIndexers(indexerShown);
});
if(typeof IntersectionObserver!=="undefined")
  new IntersectionObserver(seen=>{if(seen.some(one=>one.isIntersecting))void findProwlarr()}).observe($("indexerSection"));
indexerFormShown();
"""
