"""Masthead receiver chip and missing-default prompt (#7884). GTK-free.

Shows which TV or speaker is the room's default, lets anyone with receiver
control switch it, and, when the saved receiver's identity has vanished (a
Chromecast replaced by a Google TV), offers the one same-named receiver for the
user to confirm. Driven only by the status document (``receiver``, ``receivers``,
``receiver_default``); selecting uses the existing ``/api/receivers`` select op.

Stable ids: ``receiverChip`` (button), ``receiverDialog`` (modal), ``receiverMenu`` (list), ``receiverDefaultBanner``.
"""
from __future__ import annotations

CSS = """
#appBar .receiver-chip{margin-left:auto;order:99;font:inherit;font-size:.8rem;padding:var(--sc-space-xs) 10px;border-radius:var(--sc-radius-pill);border:1px solid var(--room-glow);background:transparent;color:inherit;cursor:pointer;max-width:16em;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
#appBar .receiver-chip[data-state="missing"]{border-style:dashed}
#receiverDialog{position:fixed;inset:0;margin:auto;box-sizing:border-box;width:min(92vw,30rem);max-width:none;max-height:calc(100vh - 2rem);max-height:calc(100dvh - 2rem);overflow:auto;padding:var(--sc-space-lg);border-radius:var(--sc-radius-md);border:1px solid var(--line);background:var(--card);color:var(--text)}
#receiverDialog::backdrop{background:var(--scrim)}
#receiverDialog h2{margin:0 0 var(--sc-space-sm)}
#receiverDialog .receiver-dialog-head{display:flex;gap:var(--sc-space-sm);align-items:center;justify-content:space-between}
#receiverDialog .receiver-dialog-head button{flex:none;min-height:44px}
#receiverMenu{margin:var(--sc-space-sm) 0 0;padding:0;list-style:none;display:grid;gap:var(--sc-space-xs)}
#receiverMenu button{width:100%;min-height:44px;text-align:left;white-space:normal;overflow-wrap:anywhere}
#receiverDefaultBanner{display:flex;gap:10px;flex-wrap:wrap;align-items:center;padding:var(--sc-space-sm) 14px;border-bottom:1px solid var(--room-glow)}
"""

SCRIPT = r"""
(()=>{
const bar=document.getElementById("appBar");
if(!bar||document.getElementById("receiverChip"))return;
const chip=document.createElement("button");chip.type="button";chip.id="receiverChip";chip.className="receiver-chip";
chip.setAttribute("aria-haspopup","dialog");chip.setAttribute("aria-expanded","false");chip.setAttribute("aria-controls","receiverDialog");
const dialog=document.createElement("dialog");dialog.id="receiverDialog";dialog.setAttribute("aria-labelledby","receiverDialogHeading");
const head=document.createElement("div");head.className="receiver-dialog-head";
const heading=document.createElement("h2");heading.id="receiverDialogHeading";heading.textContent="Room cast target";
const close=document.createElement("button");close.type="button";close.className="secondary";close.textContent="Close";close.autofocus=true;
close.addEventListener("click",()=>dialog.close());head.append(heading,close);
const menu=document.createElement("ul");menu.id="receiverMenu";dialog.append(head,menu);
const banner=document.createElement("div");banner.id="receiverDefaultBanner";banner.setAttribute("role","status");banner.hidden=true;
bar.append(chip);bar.after(dialog,banner);
let state=null,dismissed="",note="",menuKey="";
const can=()=>Boolean(typeof lastRoom!=="undefined"&&lastRoom&&(lastRoom.can_manage_receivers||lastRoom.can_rename));
async function act(body,ok){
  try{await post("/api/receivers",body);note=ok;}catch(error){note=error.message||"Could not change the TV."}
  if(body.op==="select"&&dialog.open)dialog.close();draw();
}
function draw(){
  const s=state;if(!s)return;
  const def=s.receiver_default||{},rows=Array.isArray(s.receivers)?s.receivers:[];
  const sel=rows.find(r=>r&&r.selected),label=def.state==="bound"&&def.name?def.name:(sel&&sel.name)||s.receiver||"";
  chip.dataset.state=label?"bound":def.state==="missing"?"missing":"none";
  chip.textContent=label?"TV: "+label:def.state==="missing"?"TV: "+def.name+" not found":"Choose a TV";
  chip.title=note||(can()?"Change where this room casts":"Where this room casts");
  chip.disabled=!can()&&!label&&!rows.length;
  const cand=def.candidate;
  const show=def.state==="missing"&&cand&&dismissed!==cand.id&&can();
  banner.hidden=!show;
  if(show&&banner.dataset.id!==cand.id){
    banner.dataset.id=cand.id;banner.replaceChildren();
    const text=document.createElement("span");
    text.textContent="Your saved TV \u201c"+def.name+"\u201d wasn\u2019t found. Use "+cand.name+(cand.model?" ("+cand.model+")":"")+" instead?";
    const yes=document.createElement("button");yes.type="button";yes.textContent="Use it";
    yes.addEventListener("click",()=>act({op:"select",id:cand.id},"Using "+cand.name+"."));
    const no=document.createElement("button");no.type="button";no.className="secondary";no.textContent="Not now";
    no.addEventListener("click",()=>{dismissed=cand.id;banner.hidden=true});
    banner.append(text,yes,no);
  }
  if(!show)banner.dataset.id="";
  if(dialog.open&&!can())dialog.close();
  const key=JSON.stringify([rows,s.receivers_scanning]);
  if(key===menuKey)return;
  menuKey=key;
  menu.replaceChildren(...rows.filter(r=>r&&r.name).map(r=>{
    const li=document.createElement("li"),b=document.createElement("button");
    b.type="button";b.className="secondary";b.disabled=!r.selectable||r.selected;
    b.textContent=(r.selected?"In use: ":"")+r.name+(r.model&&r.model!==r.name?" ("+r.model+")":"");
    b.addEventListener("click",()=>act({op:"select",id:r.id},"Using "+r.name+"."));
    li.append(b);return li}));
  const scan=document.createElement("li"),sb=document.createElement("button");
  sb.type="button";sb.className="secondary";sb.textContent=s.receivers_scanning?"Scanning\u2026":"Scan again";sb.disabled=Boolean(s.receivers_scanning);
  sb.addEventListener("click",()=>act({op:"scan"},"Scanning for TVs and speakers."));
  scan.append(sb);menu.append(scan);
}
chip.addEventListener("click",()=>{
  if(!can())return;
  if(dialog.open)return;
  dialog.showModal();chip.setAttribute("aria-expanded","true");
  post("/api/receivers",{op:"scan"}).catch(()=>{});
});
dialog.addEventListener("close",()=>{chip.setAttribute("aria-expanded","false")});
window.scSyncReceiverChip=s=>{state=s;draw()};
})();
"""
