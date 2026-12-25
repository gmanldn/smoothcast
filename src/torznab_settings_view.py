"""The owner's Torznab section in Magnet settings: markup and page script.

Every field says what it is, where to find its value in Prowlarr and in
Jackett, and what happens to it. The key box is write-only: the page never
receives a saved key, so there is nothing to show or leak.
"""
from __future__ import annotations

import magnet_settings_guide

_SECTION = magnet_settings_guide.SECTIONS[0]


def section_html() -> str:
    return _HTML.replace("__ANCHOR__", _SECTION.anchor).replace("__TOOLTIP__", _SECTION.tooltip)


_HTML = r"""
<div class="tracker-manager torznab-manager" id="torznabSection">
<div class="tracker-heading"><h5 id="__ANCHOR__" tabindex="-1" title="__TOOLTIP__">Your own indexer (Torznab)</h5><span id="torznabCount" class="field-hint"></span></div>
<p class="field-hint">Torznab is the standard way indexer apps answer searches. If you run <strong>Prowlarr</strong> or <strong>Jackett</strong> on this computer, connect one of its indexers here and Find will also ask it on every search. Its answers confirm titles that the catalogues below already list; they do not add other titles, and searching never downloads anything. Only this computer is contacted.</p>
<ul id="torznabRows" aria-label="Connected indexers"></ul>
<form id="torznabForm" autocomplete="off">
<div class="host-setting-grid">
<label class="host-setting" for="torznabService"><strong>1. App</strong><select id="torznabService" aria-describedby="torznabServiceHelp"><option value="prowlarr">Prowlarr</option><option value="jackett">Jackett</option></select><span id="torznabServiceHelp" class="field-hint setting-tooltip" role="tooltip">Why use it: tell SmoothCast which indexer app you run, because each one puts its Torznab address in a different place. Use case: you already use Prowlarr with other apps and want Find to ask it too. Only Prowlarr and Jackett are accepted for now.</span></label>
<label class="host-setting" for="torznabPort"><strong>2. Port</strong><input id="torznabPort" type="number" min="1024" max="65535" step="1" required inputmode="numeric" aria-describedby="torznabPortHelp"><span id="torznabPortHelp" class="field-hint setting-tooltip" role="tooltip">Why use it: the number after the colon in the app's own address on this computer. Prowlarr: 9696 unless you changed it under Settings, General, Port Number. Jackett: 9117, shown in the address bar of its page. Only this computer is ever contacted, never another machine or a website.</span></label>
<label class="host-setting" for="torznabIndexer"><strong id="torznabIndexerName">3. Indexer number</strong><input id="torznabIndexer" type="text" maxlength="64" required spellcheck="false" autocapitalize="off" autocomplete="off" aria-describedby="torznabIndexerHelp"><span id="torznabIndexerHelp" class="field-hint setting-tooltip" role="tooltip">Why use it: one indexer inside the app is connected at a time, so you choose exactly which. Prowlarr: open Indexers, click the indexer, and copy the number that comes just before /api in its Torznab Url, for example 3. Jackett: press Copy Torznab Feed on the indexer and take the short name that follows /indexers/, for example internetarchive. Jackett's combined feed called all is not accepted; add each indexer by name.</span></label>
<label class="host-setting" for="torznabKey"><strong>4. API key</strong><input id="torznabKey" type="password" minlength="16" maxlength="128" required spellcheck="false" autocapitalize="off" autocomplete="off" aria-describedby="torznabKeyHelp"><span id="torznabKeyHelp" class="field-hint setting-tooltip" role="tooltip">Why use it: the app only answers requests that carry its key. Prowlarr: Settings, General, Security, API Key. Jackett: the API Key box at the top right of its page. It is saved in a private file only your account on this computer can open. It is never shown again, never sent to guests or other computers, and never written to a log. To replace it later use Change key.</span></label>
</div>
<div class="queue-actions"><button type="submit" id="torznabAdd" title="Why use it: save this indexer on this computer and start asking it on Find searches. Nothing is contacted when you save; use Test connection afterwards to check it answers.">Connect this indexer</button></div>
</form>
<p id="torznabStatus" role="status" aria-live="polite"></p>
<details class="help"><summary title="Why use it: read how the pieces fit before you connect anything.">How Torznab works here</summary>
<ul class="torznab-facts">
<li><strong>What Torznab is.</strong> A standard search address that indexer apps offer. An app asks it a question and gets back a list with each torrent's fingerprint, size and how many people are sharing it.</li>
<li><strong>What SmoothCast asks.</strong> First what the indexer can do (its search types, categories and page size), then a plain text search for what you typed in Find, up to 150 results.</li>
<li><strong>What SmoothCast does with the answer.</strong> It keeps only results whose fingerprint matches a title in the catalogues ticked below. Nothing else from the indexer is shown or downloaded, and its links are never followed.</li>
<li><strong>What Test connection tells you.</strong> Whether the app answered, whether it accepted the key, and what the indexer offers. It runs only when you press it.</li>
<li><strong>Turning one off.</strong> Off keeps the indexer and its key but stops asking it. Remove deletes both.</li>
<li><strong>Without a browser.</strong> The same list can be managed in a terminal; the command is <code>smoothcast-torznab list</code></li>
</ul></details>
<script type="text/javascript">
(()=>{
const el=id=>document.getElementById(id);
const panel=el("magnetSettingsPanel"),rows=el("torznabRows"),form=el("torznabForm"),status=el("torznabStatus");
if(!panel||!rows||!form||!status)return;
const service=el("torznabService"),port=el("torznabPort"),indexer=el("torznabIndexer"),key=el("torznabKey"),count=el("torznabCount"),add=el("torznabAdd");
const NAMES={prowlarr:"Prowlarr",jackett:"Jackett"};
const MODES={"search":"text","tv-search":"TV","movie-search":"film","audio-search":"music","book-search":"book"};
let loaded=false,retryAt=0,busy=false,ports={prowlarr:9696,jackett:9117},limit=8,portTouched=false,tests={},editing="",confirming="",current=[];
const idOf=e=>e.service+"/"+e.indexer+"/"+e.port;
const make=(tag,text,cls)=>{const n=document.createElement(tag);if(text!=null)n.textContent=text;if(cls)n.className=cls;return n};
function fieldWords(){
  const jackett=service.value==="jackett";
  el("torznabIndexerName").textContent=jackett?"3. Indexer name":"3. Indexer number";
  indexer.placeholder=jackett?"for example internetarchive":"for example 3";
  indexer.inputMode=jackett?"text":"numeric";
  if(!portTouched)port.value=ports[service.value];
}
function testWords(t){
  const d=t.detail,parts=[t.message];
  if(d){
    if(d.server)parts.push(d.server+(d.version?" "+d.version:""));
    if(d.modes.length)parts.push("Search types: "+d.modes.map(m=>MODES[m.mode]||m.mode).join(", "));
    parts.push(d.category_count+(d.category_count===1?" category":" categories"));
    if(d.limit_max)parts.push("Up to "+d.limit_max+" results a page");
  }
  return parts.join(" · ");
}
function button(text,why,fn){const b=make("button",text,"secondary");b.type="button";b.title="Why use it: "+why;b.addEventListener("click",fn);return b}
function render(data){
  current=Array.isArray(data.endpoints)?data.endpoints:[];limit=data.limit||limit;ports=data.ports||ports;
  if(data.test)tests[idOf(data.test)]=data.test;
  rows.replaceChildren();
  const usable=data.available!==false;
  for(const control of form.elements)control.disabled=!usable||busy;
  count.textContent=usable?current.length+" of "+limit+" connected":"";
  if(!usable){rows.append(make("li",data.problem||"The indexer list is unavailable.","field-hint"));return}
  if(!current.length)rows.append(make("li","No indexer connected yet. Fill in the four boxes below, in order.","field-hint"));
  for(const e of current){
    const id=idOf(e),li=make("li",null,"tracker-row torznab-row"),name=make("div",null,"torznab-name");
    name.append(make("strong",NAMES[e.service]+" · indexer "+e.indexer+" · port "+e.port));
    const state=make("span",e.enabled?"On: asked on every Find search":"Off: kept, but not asked","field-hint");
    state.dataset.on=String(e.enabled);name.append(state);
    const actions=make("div",null,"tracker-row-actions");
    actions.append(
      button("Test connection","check now that the app answers, accepts the key and offers text search. Nothing is changed.",()=>act("test",e)),
      button(e.enabled?"Turn off":"Turn on",e.enabled?"stop asking this indexer without losing its details.":"start asking this indexer again on Find searches.",()=>act(e.enabled?"disable":"enable",e)),
      button("Change key","replace the saved key after you regenerate it in the app. The old key is overwritten.",()=>{editing=editing===id?"":id;render({endpoints:current,limit,ports})}),
      button(confirming===id?"Confirm remove":"Remove","forget this indexer and delete its saved key from this computer. Press twice to confirm.",()=>{
        if(confirming===id){confirming="";void act("remove",e)}else{confirming=id;render({endpoints:current,limit,ports});setTimeout(()=>{if(confirming===id){confirming="";render({endpoints:current,limit,ports})}},5000)}
      }));
    li.append(name,actions);
    const t=tests[id];
    if(t){const line=make("p",testWords(t),"field-hint torznab-test");line.dataset.ok=String(t.ok);line.setAttribute("role","status");li.append(line)}
    if(editing===id){
      const box=make("form",null,"torznab-rotate"),input=make("input"),save=make("button","Save new key"),cancel=button("Cancel","leave the saved key as it is.",()=>{editing="";render({endpoints:current,limit,ports})});
      input.type="password";input.minLength=16;input.maxLength=128;input.required=true;input.autocomplete="off";input.spellcheck=false;
      input.setAttribute("aria-label","New API key for "+NAMES[e.service]+" indexer "+e.indexer);
      input.title="Why use it: paste the app's current API key. It replaces the saved one and is never shown again.";
      save.type="submit";save.title="Why use it: overwrite the saved key with this one.";
      box.append(input,save,cancel);
      box.addEventListener("submit",event=>{event.preventDefault();const value=input.value.trim();input.value="";void act("rotate",e,{api_key:value})});
      li.append(box);
    }
    rows.append(li);
  }
}
async function act(action,e,extra){
  if(busy)return false;
  busy=true;add.disabled=true;status.textContent=action==="test"?"Asking the app…":"Saving…";
  try{
    const data=await post("/api/settings/torznab",{action,service:e.service,indexer:e.indexer,port:e.port,...(extra||{})});
    if(action==="remove")delete tests[idOf(e)];
    if(action==="rotate")editing="";
    busy=false;render(data);
    status.textContent={enrol:"Connected. Press Test connection to check that it answers.",rotate:"New key saved. Press Test connection to check it.",enable:"Turned on.",disable:"Turned off. Its details are kept.",remove:"Removed, and its key deleted.",test:data.test?.ok?"Test passed.":"Test finished: see the line under the indexer."}[action];
    return true;
  }catch(error){busy=false;render({endpoints:current,limit,ports});status.textContent=error.message||"That did not work. Nothing was changed.";return false}
}
service.addEventListener("change",fieldWords);
port.addEventListener("input",()=>{portTouched=true});
form.addEventListener("submit",async event=>{
  event.preventDefault();
  const value=key.value.trim();key.value="";
  const done=await act("enrol",{service:service.value,indexer:indexer.value.trim(),port:Number(port.value)},{api_key:value});
  if(done){indexer.value="";portTouched=false;fieldWords()}
});
async function load(){
  try{
    const response=await fetch("/api/settings/torznab",{credentials:"same-origin"});
    if(!response.ok)throw new Error("unavailable");
    render(await response.json());status.textContent="";
  }catch(e){status.textContent="Could not read the indexer list. Retrying.";loaded=false;retryAt=Date.now()+15000}
}
fieldWords();
setInterval(()=>{
  const open=!panel.hidden;
  if(open&&!loaded&&Date.now()>=retryAt){loaded=true;void load()}
  if(!open)loaded=false;
},1500);
__GUIDE_SCRIPT__
})();
</script>
</div>""".replace("__GUIDE_SCRIPT__", magnet_settings_guide.SCRIPT)
