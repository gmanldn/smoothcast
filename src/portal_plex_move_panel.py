"""The "Move from Plex" block of the host's export and import panel (#10591).

It sends the file in pieces to ``portal_plex_move`` and draws the state that comes back. The state
lives on the SmoothCast computer, so a page opened later shows the same move. Everything that comes
from Plex is written with ``textContent``.
"""
from __future__ import annotations

PANEL = r"""<div id="plexMove" class="host-setting"><strong>Move from Plex</strong>
<span class="field-hint">Brings over what everybody at home has watched, where they stopped, their ratings and playlists, and your collections. You see the result first. Nothing changes until you press Move.</span>
<details><summary>Where to find the file</summary><span class="field-hint">In Plex, open Settings, then Troubleshooting, and choose Download databases. Send the zip it gives you. Or take com.plexapp.plugins.library.db, or the newest dated copy beside it, from Plug-in Support, Databases in Plex's data folder.</span></details>
<div id="plexMovePick" class="host-setting"><label for="plexMoveFile">Plex database or zip</label>
<input id="plexMoveFile" type="file">
<button id="plexMoveSend" type="button" class="secondary">Preview the move</button></div>
<progress id="plexMoveBar" max="1" hidden aria-labelledby="plexMoveStatus"></progress>
<span id="plexMoveStatus" class="field-hint" role="status" aria-live="polite"></span>
<div id="plexMoveReport" class="host-setting" hidden></div>
<datalist id="plexMoveHouse"></datalist>
<span><button id="plexMoveApply" type="button" hidden>Move to SmoothCast</button>
<button id="plexMoveCancel" type="button" class="secondary" hidden>Cancel</button>
<button id="plexMoveUndo" type="button" class="secondary" hidden>Undo the last move</button></span>
<script type="text/javascript">
(()=>{
const byId=id=>document.getElementById(id),box=byId("plexMove"),pick=byId("plexMoveFile"),send=byId("plexMoveSend"),bar=byId("plexMoveBar"),status=byId("plexMoveStatus"),report=byId("plexMoveReport"),house=byId("plexMoveHouse"),choose=byId("plexMovePick"),apply=byId("plexMoveApply"),cancel=byId("plexMoveCancel"),undo=byId("plexMoveUndo");
if(!box||!window.IntersectionObserver)return;
let now={step:"idle"},sending=false,timer=0,drawn="";
const STAGES={reading:"Reading the Plex database…",matching:"Matching it to your files…",writing:"Writing…"};
const say=text=>{if(status.textContent!==text)status.textContent=text};
const el=(tag,text,cls)=>{const e=document.createElement(tag);if(text!==undefined)e.textContent=text;if(cls)e.className=cls;return e};
const ask=(op,more)=>post("/api/update",{action:"plex_move",op,...more});
const wait=ms=>new Promise(done=>setTimeout(done,ms));
const megabytes=n=>n<1048576?"under 1 MB":Math.round(n/1048576).toLocaleString()+" MB";
const amounts=rows=>rows.length?rows.map(r=>r.what[0].toUpperCase()+r.what.slice(1)+": "+r.out.toLocaleString()+" of "+r.in.toLocaleString()).join(" · "):"Nothing to bring";
function person(row,done){
  const li=el("li"),who=row.plex||"Plex account "+row.account;
  if(done)li.append(el("strong",row.house?who+" in Plex, "+row.house+" here":who));
  else{const label=el("label","Who is "+who+" from Plex here?"),name=el("input");name.type="text";name.maxLength=40;name.value=row.house;name.dataset.account=row.account;name.autocomplete="off";name.setAttribute("list","plexMoveHouse");name.placeholder="left out";label.append(name);name.addEventListener("input",buttons);li.append(label)}
  li.append(el("span",row.why||amounts(row.counts)+(row.new&&!done?" · New here, will be added":"")));return li;
}
function reason(row){
  const d=el("details"),ul=el("ul");d.append(el("summary",row.count.toLocaleString()+" × "+row.why),ul);
  ul.append(...row.names.map(n=>el("li",n)));if(row.count>row.names.length)ul.append(el("li","and "+(row.count-row.names.length).toLocaleString()+" more, in the full list"));return d;
}
async function full(){
  try{const d=await ask("list"),a=el("a");a.href=URL.createObjectURL(new Blob([d.text],{type:"text/plain;charset=utf-8"}));a.download="plex-move.txt";a.click();setTimeout(()=>URL.revokeObjectURL(a.href),60000)}
  catch(error){say(error.message)}
}
function draw(p,done){
  const key=JSON.stringify([p,done]);if(key===drawn)return;drawn=key;
  report.replaceChildren();report.hidden=!p;if(!p)return;
  house.replaceChildren(...p.house.map(n=>{const o=el("option");o.value=n;return o}));
  const people=el("ul");people.append(...p.people.map(r=>person(r,done)));
  report.append(el("strong",done?"What came across":"Who is who"));
  if(!done)report.append(el("span","Change a name to give the history to somebody else. Leave it empty to leave that person out.","field-hint"));
  report.append(people,el("strong","In total"),el("span",amounts(p.all),"field-hint"));
  if(p.missing.length)report.append(el("strong",done?"What did not come across":"What will not come across"),...p.missing.map(reason));
  report.append(...p.notes.map(n=>el("span",n,"field-hint")));
  const link=el("button","Save the full list","secondary");link.type="button";link.addEventListener("click",full);report.append(link);
}
const names=()=>Object.fromEntries([...report.querySelectorAll("input[data-account]")].map(i=>[i.dataset.account,i.value.trim()]));
const renamed=()=>!!now.preview&&now.preview.people.some(r=>{const n=names()[r.account];return n!==undefined&&n!==r.house});
function buttons(){
  const step=now.step,ready=step==="ready",free=!sending&&(step==="idle"||step==="receiving");
  choose.hidden=!free;pick.disabled=send.disabled=sending;
  apply.hidden=!ready;apply.textContent=renamed()?"Preview with these names":"Move to SmoothCast";
  apply.disabled=ready&&!renamed()&&!now.preview.changes;
  cancel.hidden=!["receiving","checking","ready"].includes(step);
  undo.hidden=!(step==="idle"&&now.undo);
}
function line(){
  const o=now.outcome,left=now.preview;
  if(now.step==="receiving")return sending?"Sending: "+megabytes(now.received)+" of "+megabytes(now.size)+". Keep this page open.":now.name+" was only partly sent ("+megabytes(now.received)+" of "+megabytes(now.size)+"). Choose it again to carry on.";
  if(now.step==="checking")return (STAGES[now.stage]||"Waiting to start…")+" You can close this page.";
  if(now.step==="applying")return (STAGES[now.stage]||"Waiting to start…")+" You can close this page.";
  if(now.step==="undoing")return "Putting everything back…";
  if(now.step==="ready")return now.problem||(left.changes?"Ready: "+left.changes.toLocaleString()+" records will change. Nothing has changed yet.":"There is nothing to change: everything that can come across is already here.");
  if(!o)return now.undo?"Last move: "+new Date(now.undo.at*1000).toLocaleString()+", "+now.undo.changed.toLocaleString()+" records.":"";
  if(o.kind==="applied")return o.changed?"Done. "+o.changed.toLocaleString()+" records changed.":"There was nothing to change.";
  if(o.kind==="undone")return "Undone. "+o.restored.toLocaleString()+" records are as they were."+(o.kept_count?" "+o.kept_count.toLocaleString()+" changed since then, so they stay: "+o.kept.join(", ")+(o.kept_count>o.kept.length?" and more":"")+".":"");
  return o.text;
}
function show(d){
  now=d;const step=d.step,working=["checking","applying","undoing"].includes(step);
  bar.hidden=!(working||step==="receiving");
  const share=step==="receiving"?d.received/d.size:d.share;
  if(typeof share==="number")bar.value=share;else bar.removeAttribute("value");
  const applied=step==="idle"&&d.outcome&&d.outcome.kind==="applied";
  if(step==="ready"||applied)draw(applied?d.outcome.preview:d.preview,applied);else if(!working)draw(null,false);
  say(line());buttons();
  clearTimeout(timer);if(working)timer=setTimeout(load,1000);
}
async function load(){
  try{show(await ask("state"))}
  catch(error){if(["checking","applying","undoing"].includes(now.step))timer=setTimeout(load,3000);else say(error.message)}
}
async function act(op,more){
  for(const b of [apply,cancel,undo])b.disabled=true;
  try{show(await ask(op,more))}catch(error){say(error.message);try{now=await ask("state")}catch(_){}buttons()}
  finally{cancel.disabled=undo.disabled=false}
}
async function piece(file,offset,id){
  const end=Math.min(file.size,offset+now.piece);
  const r=await fetch("/api/update",{method:"POST",credentials:"same-origin",cache:"no-store",headers:{"X-CSRF-Token":csrf,...clientHeaders,"Content-Type":"application/octet-stream","Content-Range":"bytes "+offset+"-"+(end-1)+"/"+file.size,"X-Move-Id":id},body:file.slice(offset,end)});
  const d=await r.json();if(!r.ok)throw Object.assign(Error(d.error||"The file could not be sent."),{answered:r.status!==429});
  return d;
}
send.addEventListener("click",async()=>{
  const file=pick.files&&pick.files[0];
  if(!file){say("Choose the Plex database or zip first.");return}
  sending=true;send.disabled=true;
  try{
    show(await ask("start",{name:file.name,size:file.size,modified:file.lastModified||0}));
    const id=now.id;let failures=0;
    while(now.step==="receiving"&&now.id===id){
      try{const d=await piece(file,now.received,id);failures=0;show(d)}
      catch(error){
        if(error.answered||++failures>5)throw error.answered?error:Error("The connection was lost. Choose the file again to carry on.");
        await wait(1000*failures);const d=await ask("state");if(d.id!==id)throw Error("The move was cancelled.");now=d;
      }
    }
  }catch(error){sending=false;await load();say(error.message)}
  finally{sending=false;buttons()}
});
apply.addEventListener("click",()=>renamed()?act("preview",{id:now.id,people:names()}):act("apply",{id:now.id}));
cancel.addEventListener("click",()=>act("cancel"));
undo.addEventListener("click",()=>act("undo"));
new IntersectionObserver((seen,watch)=>{if(seen.some(s=>s.isIntersecting)){watch.disconnect();void load()}}).observe(box);
})();
</script></div>"""
