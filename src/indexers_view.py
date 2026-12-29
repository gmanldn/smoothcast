"""Host Settings markup and script for the Indexers list (#10479). Pure presentation.

Everything an indexer or the host typed is set as text, never as markup. The key box
is write-only: the page is never given a saved key.
"""
from __future__ import annotations

SECTION_HTML = """
<div class="tracker-manager source-card" id="indexerSection">
<div class="tracker-heading"><h6 id="indexerHeading" tabindex="-1">Indexers</h6><span id="indexerCount" class="field-hint"></span></div>
<p>An indexer app that you run yourself, such as Prowlarr or Jackett, searches torrent sites for you. Connect it and everyone in the room can search through it.</p>
<p id="indexerState" class="source-state"></p>
<ul id="indexerRows" aria-label="Connected indexers"></ul>
<form id="indexerForm" autocomplete="off" aria-labelledby="indexerFormTitle">
<strong id="indexerFormTitle">Connect an indexer</strong>
<div class="source-fields">
<label for="indexerName">Name<input id="indexerName" type="text" maxlength="40" required autocomplete="off" placeholder="My Prowlarr" title="Why use it: tell your indexers apart. Only you see this name."></label>
<label for="indexerAddress">Address<input id="indexerAddress" type="text" inputmode="url" maxlength="2048" required spellcheck="false" autocapitalize="off" autocomplete="off" aria-describedby="indexerAddressNote" placeholder="http://localhost:9696/1/api" title="Why use it: where SmoothCast finds the indexer. Copy the Torznab address from the app."></label>
<label for="indexerKey">API key<input id="indexerKey" type="password" maxlength="256" spellcheck="false" autocapitalize="off" autocomplete="off" aria-describedby="indexerKeyNote" title="Why use it: the app only answers requests that carry its key."></label>
</div>
<p id="indexerAddressNote" class="field-hint" role="status"></p>
<p id="indexerKeyNote" class="field-hint">The key is kept on this computer. It is not shown again, and guests never see it or the address.</p>
<div class="queue-actions"><button id="indexerSave" type="submit" title="Why use it: ask the indexer what it can do, and save it only if it answers.">Test and save</button><button id="indexerCancel" type="button" class="secondary" hidden title="Why use it: leave this indexer as it was.">Cancel</button></div>
</form>
<p id="indexerStatus" class="field-hint" role="status" aria-live="polite"></p>
<details class="help"><summary>Where do I find the address and key?</summary><ul>
<li><strong>Prowlarr:</strong> open Indexers, choose one and copy its Torznab Url. The key is in Settings, General.</li>
<li><strong>Jackett:</strong> press Copy Torznab Feed beside an indexer. The key is at the top right of the page.</li>
<li><strong>Another app:</strong> look for its Torznab address, which usually ends in /api.</li>
</ul></details>
<p class="field-hint">Torrents only. SmoothCast cannot download from Usenet, so NZB results are left out. Adult, PC and console categories are left out too. SmoothCast does not choose or check what an indexer lists, so only connect sources you are allowed to use.</p>
</div>
"""

SCRIPT = r"""let indexerBusy=false,indexerShown=null,indexerEditing="",indexerRemoving="";
function indexerNode(tag,text,cls){const node=document.createElement(tag);if(text)node.textContent=text;if(cls)node.className=cls;return node}
function indexerButton(text,name,why,press){
  const button=indexerNode("button",text,"tiny secondary");button.type="button";button.title="Why use it: "+why;
  button.setAttribute("aria-label",text+" "+name);button.addEventListener("click",press);return button;
}
function paintIndexers(data){
  if(!data||!Array.isArray(data.indexers))return;
  indexerShown=data;
  const list=$("indexerRows"),names=data.category_names||{};list.replaceChildren();
  $("indexerCount").textContent=data.indexers.length+" of "+data.limit+" connected";
  const on=data.indexers.filter(one=>one.on).length;
  $("indexerState").textContent=data.problem||(data.indexers.length?on+" of "+data.indexers.length+" switched on.":"None connected.");
  $("indexerState").dataset.tone=data.problem?"bad":on?"good":"idle";
  for(const one of data.indexers){
    const row=indexerNode("li","","tracker-row indexer-row"),use=indexerNode("input");
    use.type="checkbox";use.checked=one.on===true;use.setAttribute("aria-label","Use "+one.name);
    use.title="Why use it: stop asking this indexer without forgetting it.";
    use.addEventListener("change",()=>changeIndexer({action:"switch",id:one.id,on:use.checked},one.name+(use.checked?" is on.":" is off.")));
    const about=indexerNode("div","","indexer-about"),state=indexerNode("span",one.state,"source-state");
    state.dataset.tone=one.tone;
    about.append(indexerNode("strong",one.name),indexerNode("span",one.address,"tracker-url"),state);
    if(one.unencrypted)about.append(indexerNode("span","This address uses http, so the key travels unencrypted.","field-hint"));
    const actions=indexerNode("div","","tracker-row-actions");
    actions.append(
      indexerButton("Test",one.name,"check that this indexer answers right now.",()=>changeIndexer({action:"test",id:one.id},"")),
      indexerButton("Change",one.name,"correct its name, address or key.",()=>editIndexer(one)),
      indexerButton(indexerRemoving===one.id?"Press again to remove":"Remove",one.name,"forget this indexer and delete its key from this computer.",()=>{
        if(indexerRemoving===one.id){indexerRemoving="";changeIndexer({action:"remove",id:one.id},one.name+" removed, and its key deleted.");return}
        indexerRemoving=one.id;paintIndexers(indexerShown);
        [...list.querySelectorAll("button")].find(button=>button.textContent==="Press again to remove")?.focus();
      }));
    row.append(use,about,actions);
    if(one.offered.length>1){
      const box=indexerNode("fieldset","","indexer-categories");box.append(indexerNode("legend","Look in"));
      for(const id of one.offered){
        const label=indexerNode("label"),tick=indexerNode("input");tick.type="checkbox";tick.checked=one.categories.includes(id);tick.dataset.category=String(id);
        tick.title="Why use it: search only the kinds you want.";
        tick.addEventListener("change",()=>{
          const chosen=[...box.querySelectorAll("input:checked")].map(input=>Number(input.dataset.category));
          if(!chosen.length){tick.checked=true;$("indexerStatus").textContent="Keep at least one ticked, or switch the indexer off.";return}
          changeIndexer({action:"categories",id:one.id,categories:chosen},"Saved for "+one.name+".");
        });
        label.append(tick,indexerNode("span",names[id]||String(id)));box.append(label);
      }
      row.append(box);
    }
    list.append(row);
  }
  paintSources();
}
function editIndexer(one){
  indexerEditing=one?one.id:"";
  $("indexerFormTitle").textContent=one?"Change "+one.name:"Connect an indexer";
  $("indexerName").value=one?one.name:"";$("indexerAddress").value=one?one.address:"";$("indexerKey").value="";
  $("indexerKey").placeholder=one&&one.has_key?"Saved. Leave empty to keep it.":"";
  $("indexerCancel").hidden=!one;indexerAddressNote();if(one)$("indexerName").focus();
}
function indexerAddressNote(){
  // A copied feed address can carry the key: move it to its own box so it is never kept in the address.
  const box=$("indexerAddress"),at=box.value.indexOf("?");
  if(at>=0){
    const key=new URLSearchParams(box.value.slice(at+1)).get("apikey");
    box.value=box.value.slice(0,at);if(key)$("indexerKey").value=key;
  }
  $("indexerAddressNote").textContent=/^\s*http:\/\//i.test(box.value)?"This address uses http, so the key travels unencrypted. That is only allowed on this computer and your home network.":
    /^\s*https:\/\//i.test(box.value)?"This address uses https, so the key is encrypted on its way.":
    "On this computer or your home network, http:// is fine. An indexer on the internet needs https://.";
}
async function changeIndexer(change,done){
  if(indexerBusy||!csrf||stalePage||lastRoom?.can_rename!==true)return;
  indexerBusy=true;const session=csrf,status=$("indexerStatus"),saving=change.action==="save";
  $("indexerSave").disabled=true;if(change.action!=="remove")indexerRemoving="";
  status.dataset.ok="";status.textContent=saving||change.action==="test"?"Asking the indexer…":"Saving…";
  try{
    const data=await post("/api/settings/magnets",{indexer:change});
    if(session!==csrf)return;
    const test=data.indexer_test;
    if(saving&&test?.saved)editIndexer(null);
    if(change.action==="remove"&&indexerEditing===change.id)editIndexer(null);
    paintIndexers(data.indexers);
    status.textContent=test?test.message:done;status.dataset.ok=test?String(test.ok):"";
  }catch(error){if(session===csrf){paintIndexers(indexerShown);status.textContent=error.message||"Could not change the indexer list.";status.dataset.ok="false"}}
  finally{indexerBusy=false;$("indexerSave").disabled=false}
}
$("indexerForm").addEventListener("submit",event=>{
  event.preventDefault();indexerAddressNote();
  changeIndexer({action:"save",name:$("indexerName").value,address:$("indexerAddress").value,key:$("indexerKey").value,...(indexerEditing?{id:indexerEditing}:{})},"");
});
$("indexerAddress").addEventListener("input",indexerAddressNote);
$("indexerCancel").addEventListener("click",()=>{editIndexer(null);$("indexerStatus").textContent="Nothing was changed."});
indexerAddressNote();
"""
