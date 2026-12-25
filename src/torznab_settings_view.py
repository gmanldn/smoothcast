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
<p class="field-hint">Torznab is the standard way indexer apps answer searches. If you run <strong>Prowlarr</strong>, <strong>Jackett</strong> or another Torznab app (NZBHydra2 and bitmagnet are two) on this computer, connect it here and Find will also ask it on every search. Its answers confirm titles that the catalogues below already list; they do not add other titles unless you turn on unverified results below, and searching never downloads anything. Only this computer is contacted.</p>
<label class="host-setting" for="torznabUnverified"><strong>Also show unverified results from my indexer</strong><input id="torznabUnverified" type="checkbox" aria-describedby="torznabUnverifiedHelp" title="Why use it: list everything your indexer finds, not only catalogue titles. SmoothCast does not check the rights to these results. Off unless you turn it on; saved straight away."><span id="torznabUnverifiedHelp" class="field-hint setting-tooltip" role="tooltip">Why use it: Find on this computer also lists what your own indexer answers, in a separate list marked unverified. Their rights are not checked, so make sure you may use anything you pick. Guests do not see them. Adult, PC and console categories are left out.</span></label>
<ul id="torznabRows" aria-label="Connected indexers"></ul>
<form id="torznabForm" autocomplete="off">
<div class="torznab-paste"><label for="torznabPaste"><strong>Quickest: paste the app's Torznab address</strong></label><input id="torznabPaste" type="text" maxlength="600" spellcheck="false" autocapitalize="off" autocomplete="off" aria-describedby="torznabPasteNote" placeholder="Paste the address the app gives you for one indexer" title="Why use it: fills the four boxes below for you, so nothing is mistyped. Prowlarr: Indexers, click the indexer, copy its Torznab Url. Jackett: press Copy Torznab Feed on the indexer. Other apps: copy the Torznab address from their settings or help page. If the address carries a key it goes into the API key box and the pasted text is cleared at once. Nothing is saved or contacted until you press Connect and test."><small id="torznabPasteNote" class="field-hint" role="status" aria-live="polite">Or fill in the four boxes yourself.</small></div>
<div class="host-setting-grid">
<label class="host-setting" for="torznabService"><strong>1. App</strong><select id="torznabService" aria-describedby="torznabServiceHelp"><option value="prowlarr">Prowlarr</option><option value="jackett">Jackett</option><option value="torznab">Another Torznab app</option></select><span id="torznabServiceHelp" class="field-hint setting-tooltip" role="tooltip">Why use it: tell SmoothCast which indexer app you run, because each one puts its Torznab address in a different place. Use case: you already use Prowlarr or Jackett with other apps and want Find to ask it too. Choose Another Torznab app for any program whose Torznab address ends in a name and then /api, such as NZBHydra2 or bitmagnet (both use torznab).</span></label>
<label class="host-setting" for="torznabPort"><strong>2. Port</strong><input id="torznabPort" type="number" min="1024" max="65535" step="1" required inputmode="numeric" aria-describedby="torznabPortHelp"><span id="torznabPortHelp" class="field-hint setting-tooltip" role="tooltip">Why use it: the number after the colon in the app's own address on this computer. Prowlarr: 9696 unless you changed it under Settings, General, Port Number. Jackett: 9117, shown in the address bar of its page. NZBHydra2: 5076. bitmagnet: 3333. Running the app in Docker: use the port you published to this computer. Only this computer is ever contacted, never another machine or a website.</span><small id="torznabPortHint" class="field-hint"></small></label>
<label class="host-setting" for="torznabIndexer"><strong id="torznabIndexerName">3. Indexer number</strong><input id="torznabIndexer" type="text" maxlength="64" required spellcheck="false" autocapitalize="off" autocomplete="off" aria-describedby="torznabIndexerHelp"><span id="torznabIndexerHelp" class="field-hint setting-tooltip" role="tooltip">Why use it: one indexer inside the app is connected at a time, so you choose exactly which. Prowlarr: open Indexers, click the indexer, and copy the number that comes just before /api in its Torznab Url, for example 3. Jackett: press Copy Torznab Feed on the indexer and take the short name that follows /indexers/, for example internetarchive. Jackett's combined feed called all is not accepted; add each indexer by name. Another Torznab app: the name that comes just before /api in its address, usually torznab.</span><small id="torznabIndexerHint" class="field-hint"></small></label>
<label class="host-setting" for="torznabKey"><strong>4. API key</strong><input id="torznabKey" type="password" minlength="16" maxlength="128" required spellcheck="false" autocapitalize="off" autocomplete="off" aria-describedby="torznabKeyHelp"><span id="torznabKeyHelp" class="field-hint setting-tooltip" role="tooltip">Why use it: the app only answers requests that carry its key. Prowlarr: Settings, General, Security, API Key. Jackett: the API Key box at the top right of its page. It is saved in a private file only your account on this computer can open. It is never shown again, never sent to guests or other computers, and never written to a log. To replace it later use Change key. Another Torznab app: leave it empty only if the app has no key, as bitmagnet does not; NZBHydra2 shows its key under Config, Main, API key.</span><small id="torznabKeyHint" class="field-hint"></small></label>
</div>
<div class="queue-actions"><button type="submit" id="torznabAdd" title="Why use it: save this indexer on this computer, then ask the app straight away whether it answers and accepts the key. The result appears under the indexer. It is turned on only when the test passes; otherwise the indexer stays saved but off, so you can correct the key, remove it, or press Turn on to ask it anyway.">Connect and test</button></div>
</form>
<p id="torznabStatus" role="status" aria-live="polite"></p>
<details class="help"><summary title="Why use it: read how the pieces fit before you connect anything.">How Torznab works here</summary>
<ul class="torznab-facts">
<li><strong>What Torznab is.</strong> A standard search address that indexer apps offer. An app asks it a question and gets back a list with each torrent's fingerprint, size and how many people are sharing it.</li>
<li><strong>What SmoothCast asks.</strong> First what the indexer can do (its search types, categories and page size), then a plain text search for what you typed in Find, up to 150 results.</li>
<li><strong>What SmoothCast does with the answer.</strong> It keeps results whose fingerprint matches a title in the catalogues ticked below. Other results are shown only if you turn on unverified results, only to you, marked unverified and with rights not checked. SmoothCast never downloads one by itself, and its links are never followed.</li>
<li><strong>What Test connection tells you.</strong> Whether the app answered, whether it accepted the key, and what the indexer offers. It runs only when you press it.</li>
<li><strong>Turning one off.</strong> Off keeps the indexer and its key but stops asking it. Remove deletes both.</li>
<li><strong>Apps in Docker or on another machine.</strong> SmoothCast asks this computer only. Publish the app's port to this computer and use that port. An app that can only be reached on another machine cannot be connected.</li>
<li><strong>Without a browser.</strong> The same list can be managed in a terminal; the command is <code>smoothcast-torznab list</code></li>
</ul></details>
<script type="text/javascript">
(()=>{
const el=id=>document.getElementById(id);
const panel=el("magnetSettingsPanel"),rows=el("torznabRows"),form=el("torznabForm"),status=el("torznabStatus");
if(!panel||!rows||!form||!status)return;
const unverified=el("torznabUnverified");
const service=el("torznabService"),port=el("torznabPort"),indexer=el("torznabIndexer"),key=el("torznabKey"),count=el("torznabCount"),add=el("torznabAdd");
const NAMES={prowlarr:"Prowlarr",jackett:"Jackett",torznab:"Torznab app"};
const paste=el("torznabPaste"),pasteNote=el("torznabPasteNote");
const MODES={"search":"text","tv-search":"TV","movie-search":"film","audio-search":"music","book-search":"book"};
let loaded=false,retryAt=0,busy=false,ports={prowlarr:9696,jackett:9117},limit=8,portTouched=false,tests={},editing="",confirming="",current=[];
const idOf=e=>e.service+"/"+e.indexer+"/"+e.port;
const make=(tag,text,cls)=>{const n=document.createElement(tag);if(text!=null)n.textContent=text;if(cls)n.className=cls;return n};
const WORDS={
  prowlarr:{name:"3. Indexer number",example:"for example 3",indexer:"Prowlarr: the number just before /api in the indexer's Torznab Url.",key:"Prowlarr: Settings, General, Security, API Key.",port:"Prowlarr uses 9696 unless you changed it."},
  jackett:{name:"3. Indexer name",example:"for example internetarchive",indexer:"Jackett: the short name after /indexers/ in Copy Torznab Feed.",key:"Jackett: the API Key box at the top right of its page.",port:"Jackett uses 9117 unless you changed it."},
  torznab:{name:"3. Address name",example:"usually torznab",indexer:"The name just before /api in the app's Torznab address.",key:"Leave empty only if the app has no key.",port:"NZBHydra2 uses 5076 and bitmagnet 3333."}};
function fieldWords(){
  const words=WORDS[service.value];
  el("torznabIndexerName").textContent=words.name;
  indexer.placeholder=words.example;
  indexer.inputMode=service.value==="prowlarr"?"numeric":"text";
  el("torznabIndexerHint").textContent=words.indexer;el("torznabKeyHint").textContent=words.key;el("torznabPortHint").textContent=words.port;
  key.required=service.value!=="torznab";key.minLength=service.value==="torznab"?0:16;
  if(!portTouched)port.value=ports[service.value]||"";
}
function readTorznabAddress(text){
  let raw=String(text||"").trim();
  if(!raw)return {problem:""};
  if(!/^[a-z][a-z0-9+.-]*:\/\//i.test(raw))raw="http:"+"//"+raw;
  let url;try{url=new URL(raw)}catch(e){return {problem:"That is not an address. Copy the whole Torznab address from the app."}}
  if(!/^https?:$/.test(url.protocol))return {problem:"That is not a web address. Copy the Torznab address from the app."};
  const found={notes:[]};
  const name=url.hostname.replace(/^\[|\]$/g,"").toLowerCase();
  if(!url.port)return {problem:"That address has no port number after the name, so the app cannot be found. Copy it again from the app."};
  found.port=Number(url.port);
  if(found.port<1024||found.port>65535)return {problem:"Port "+found.port+" cannot be used. The app must listen on a port from 1024 to 65535."};
  if(!["localhost","127.0.0.1","::1"].includes(name))return {problem:"That address names "+name+", which is not this computer, so nothing was filled in. SmoothCast only asks this computer. If the app is published on this computer, fill in the four boxes yourself."};
  const path=url.pathname.replace(/\/+$/,"");
  let match;
  if((match=/^\/api\/v2\.0\/indexers\/([^/]+)\/results\/torznab(?:\/api)?$/.exec(path))){found.service="jackett";try{found.indexer=decodeURIComponent(match[1]).toLowerCase()}catch(e){return {problem:"That Jackett indexer name cannot be used. Copy the Torznab Feed again."}}}
  else if((match=/^\/([1-9][0-9]{0,8})(?:\/api)?$/.exec(path))){found.service="prowlarr";found.indexer=match[1]}
  else if((match=/^\/([a-z0-9][a-z0-9_-]{0,63})\/api$/i.exec(path))||(match=/^\/([a-z0-9][a-z0-9_-]{0,63})$/i.exec(path))){found.service="torznab";found.indexer=match[1].toLowerCase()}
  else if(path===""){found.service=found.port===9117?"jackett":found.port===9696?"prowlarr":"";found.indexer="";found.notes.push("That is the app's own address, not one indexer's. The port is filled in; add the indexer yourself.")}
  else return {problem:"That does not look like a Torznab address. It should end in an indexer number or name, then /api."};
  if(found.service==="jackett"&&found.indexer==="all")return {problem:"That is Jackett's combined feed. Copy the Torznab Feed of one indexer instead."};
  if(found.service==="jackett"&&found.indexer&&!/^[a-z0-9][a-z0-9_-]{0,63}$/.test(found.indexer))return {problem:"That Jackett indexer name cannot be used. Copy the Torznab Feed again."};
  const carried=url.searchParams.get("apikey")||"";
  if(carried&&/^[A-Za-z0-9]{16,128}$/.test(carried))found.key=carried;
  else if(carried)found.notes.push("The key in the address is not usable; copy the API key from the app.");
  return found;
}
function usePasted(){
  const text=paste.value;
  if(!text.trim())return;
  paste.value="";   // it may carry a key: cleared before anything can fail
  const found=readTorznabAddress(text);
  if(found.problem!==undefined){pasteNote.textContent=found.problem;pasteNote.dataset.ok="false";return}
  if(found.service)service.value=found.service;
  portTouched=true;port.value=found.port;fieldWords();
  indexer.value=found.indexer;
  if(found.key)key.value=found.key;
  const filled=["port "+found.port];
  if(found.service)filled.unshift(found.service==="torznab"?"another Torznab app":NAMES[found.service]);
  if(found.indexer)filled.push((found.service==="prowlarr"?"indexer ":"name ")+found.indexer);
  if(found.key)filled.push("the key");
  pasteNote.textContent=["Filled in: "+filled.join(", ")+".",found.key||service.value==="torznab"?"":"Now paste the API key in box 4.",...found.notes].filter(Boolean).join(" ");
  pasteNote.dataset.ok="true";status.textContent="";
  (found.indexer?(found.key?add:key):indexer).focus();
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
  if("available" in data){unverified.checked=data.show_unverified===true;unverified.disabled=!usable}  // local redraws keep it
  count.textContent=usable?current.length+" of "+limit+" connected":"";
  if(!usable){rows.append(make("li",data.problem||"The indexer list is unavailable.","field-hint"));return}
  if(!current.length)rows.append(make("li","No indexer connected yet. Fill in the four boxes below, in order.","field-hint"));
  for(const e of current){
    const id=idOf(e),li=make("li",null,"tracker-row torznab-row"),name=make("div",null,"torznab-name");
    name.append(make("strong",NAMES[e.service]+(e.service==="torznab"?" · name ":" · indexer ")+e.indexer+" · port "+e.port));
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
    status.textContent={enrol:"Saved, off until the test passes. Testing…",rotate:"New key saved. Press Test connection to check it.",enable:"Turned on.",disable:"Turned off. Its details are kept.",remove:"Removed, and its key deleted.",test:data.test?.ok?"Test passed.":"Test finished: see the line under the indexer."}[action];
    return true;
  }catch(error){busy=false;render({endpoints:current,limit,ports});status.textContent=error.message||"That did not work. Nothing was changed.";return false}
}
service.addEventListener("change",fieldWords);
unverified.addEventListener("change",async()=>{
  const wanted=unverified.checked;unverified.disabled=true;
  try{
    render(await post("/api/settings/torznab",{action:"unverified",enabled:wanted}));
    status.textContent=wanted?"Find will also list unverified results from your indexer.":"Unverified results are off.";
    if(!wanted)clearUnverified();
  }catch(error){unverified.checked=!wanted;status.textContent=error.message||"That did not work. Nothing was changed."}
  unverified.disabled=false;
});
let unverifiedSeq=0,unverifiedBox=null;
function clearUnverified(){unverifiedSeq++;if(unverifiedBox)unverifiedBox.hidden=true}
function showUnverified(found,complete,searching){
  const anchor=el("magnetResultsPanel");
  if(!anchor)return;
  if(!unverifiedBox){unverifiedBox=make("section");unverifiedBox.id="torznabUnverifiedPanel";unverifiedBox.setAttribute("aria-label","Unverified results from your indexer");anchor.after(unverifiedBox)}
  const list=make("ul",null,"find-list"),note=make("p",null,"field-hint");
  note.setAttribute("role","status");
  note.textContent=searching?"Searching your indexer…":(found.length?"From your indexer, rights not checked. ":"No unverified results to show. ")+(complete?"":"An indexer did not answer in full. SmoothCast leaves a failing indexer alone for a while (30 seconds to 15 minutes), so try again later.");
  for(const row of found){
    const li=make("li"),magnet="magnet:?xt=urn:btih:"+row.id+"&dn="+encodeURIComponent(row.title);
    const facts=["UNVERIFIED: from your indexer, rights not checked"];
    if(row.size)facts.push((row.size/1048576).toFixed(row.size<10485760?1:0)+" MB");
    if(row.seeders!=null)facts.push(row.seeders+" seeders reported");
    const actions=make("div",null,"tracker-row-actions");
    // The box stays hidden until the page's own hash handler has opened it: fill after that.
    const fill=()=>{const box=el("linkInput");if(!box)return;box.value=magnet;box.dispatchEvent(new Event("input",{bubbles:true}));box.scrollIntoView({block:"center"});box.focus();box.select()};
    const use=()=>{
      if(location.hash==="#linkInput"){openLinkAcquisition();fill();return}
      addEventListener("hashchange",fill,{once:true});location.hash="linkInput";
    };
    actions.append(
      button("Put in link box","place this magnet in the paste-a-link box. Nothing is downloaded until you submit it there.",use),
      button("Copy magnet","copy this magnet link to use elsewhere.",async()=>{try{await navigator.clipboard.writeText(magnet);note.textContent="Magnet copied."}catch(e){use()}}));
    const name=make("strong",row.title),meta=make("span",facts.join(" · "),"field-hint");
    name.style.display=meta.style.display="block";name.style.overflowWrap="anywhere";
    li.append(name,meta,actions);
    list.append(li);
  }
  unverifiedBox.replaceChildren(make("h3","Unverified results from your indexer"),note,list);
  unverifiedBox.hidden=false;
}
async function findUnverified(){
  clearUnverified();
  const mine=unverifiedSeq,q=(el("findInput")?.value||"").trim();
  // Guests never ask: the owner's indexer is host only.
  if(q.length<3||typeof lastRoom==="undefined"||lastRoom?.can_rename!==true)return;
  try{
    const state=await fetch("/api/settings/torznab",{credentials:"same-origin"});
    if(!state.ok||!(await state.json()).show_unverified||mine!==unverifiedSeq)return;
    showUnverified([],true,true);
    const data=await post("/api/settings/torznab",{action:"search",q});
    if(mine!==unverifiedSeq)return;
    if(data.enabled)showUnverified(data.unverified,data.complete);else clearUnverified();  // switched off meanwhile
  }catch(e){if(mine===unverifiedSeq)showUnverified([],false)}
}
el("findForm")?.addEventListener("submit",()=>void findUnverified());
el("magnetSearch")?.addEventListener("click",()=>void findUnverified());
el("findInput")?.addEventListener("input",clearUnverified);
el("findClear")?.addEventListener("click",clearUnverified);
paste.addEventListener("paste",()=>setTimeout(usePasted,0));
paste.addEventListener("change",usePasted);
paste.addEventListener("keydown",event=>{if(event.key==="Enter"){event.preventDefault();usePasted()}});
port.addEventListener("input",()=>{portTouched=true});
form.addEventListener("submit",async event=>{
  event.preventDefault();
  const value=key.value.trim();key.value="";
  const target={service:service.value,indexer:indexer.value.trim().toLowerCase(),port:Number(port.value)};
  const done=await act("enrol",target,{api_key:value});
  if(done){
    indexer.value="";portTouched=false;fieldWords();pasteNote.textContent="Or fill in the four boxes yourself.";pasteNote.dataset.ok="";
    if(!await act("test",target))return;
    if(!tests[idOf(target)]?.ok)status.textContent="Saved but off, because the test did not pass: see the line under the indexer. Press Turn on to ask it anyway.";
    else if(await act("enable",target))status.textContent="Connected, answering and on.";
  }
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
