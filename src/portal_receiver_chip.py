"""Masthead receiver chip and missing-default prompt (#7884). GTK-free.

Shows which TV or speaker is the room's default, lets anyone with receiver
control switch it, and, when the saved receiver's identity has vanished (a
Chromecast replaced by a Google TV), offers the one same-named receiver for the
user to confirm. Driven only by the status document (``receiver``, ``receivers``,
``receiver_default``); selecting uses the existing ``/api/receivers`` select op.

Stable ids: ``receiverChip`` (button), ``receiverMenu`` (list), ``receiverDefaultBanner``.
"""
from __future__ import annotations

CSS = """
#appBar .receiver-chip{margin-left:auto;order:99;font:inherit;font-size:.8rem;padding:4px 10px;border-radius:999px;border:1px solid var(--room-glow,#3ddc97);background:transparent;color:inherit;cursor:pointer;max-width:16em;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
#appBar .receiver-chip[data-state="missing"]{border-style:dashed}
#appBar #receiverMenu{order:100;position:absolute;right:12px;top:100%;z-index:40;margin:4px 0 0;padding:6px;list-style:none;min-width:14em;border-radius:10px;border:1px solid var(--room-glow,#3ddc97);background:var(--panel,#10151c)}
#receiverMenu button{width:100%;text-align:left}
#receiverDefaultBanner{display:flex;gap:10px;flex-wrap:wrap;align-items:center;padding:8px 14px;border-bottom:1px solid var(--room-glow,#3ddc97)}
"""

SCRIPT = r"""
(()=>{
const bar=document.getElementById("appBar");
if(!bar||document.getElementById("receiverChip"))return;
const chip=document.createElement("button");chip.type="button";chip.id="receiverChip";chip.className="receiver-chip";
chip.setAttribute("aria-haspopup","true");chip.setAttribute("aria-expanded","false");
const menu=document.createElement("ul");menu.id="receiverMenu";menu.hidden=true;
const banner=document.createElement("div");banner.id="receiverDefaultBanner";banner.setAttribute("role","status");banner.hidden=true;
bar.append(chip,menu);bar.after(banner);
let state=null,dismissed="",note="";
const can=()=>Boolean(typeof lastRoom!=="undefined"&&lastRoom&&(lastRoom.can_manage_receivers||lastRoom.can_rename));
async function act(body,ok){
  try{await post("/api/receivers",body);note=ok;}catch(error){note=error.message||"Could not change the TV."}
  menu.hidden=true;chip.setAttribute("aria-expanded","false");draw();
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
  const open=menu.hidden;menu.hidden=!open;chip.setAttribute("aria-expanded",String(open));
  if(open)post("/api/receivers",{op:"scan"}).catch(()=>{});
});
document.addEventListener("click",e=>{if(!menu.hidden&&!menu.contains(e.target)&&e.target!==chip){menu.hidden=true;chip.setAttribute("aria-expanded","false")}});
window.scSyncReceiverChip=s=>{state=s;draw()};
})();
"""
