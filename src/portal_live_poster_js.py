"""Preview lifecycle script for the Live poster (#635, #2076, #3254); GTK-free.

The script mounts its figure above the Now Playing timeline itself, and the page
feeds it room snapshots through ``window.scLivePoster.update`` and scrub
positions through ``window.scLivePoster.scrub``.
"""
from __future__ import annotations

SETTLE_MS = 250
RETRY_MS = 500
MAX_TRIES = 8
# External receiver art plus catalogue fallback can take over 20 seconds.
# Twelve linear 500ms pending attempts span 33 seconds; scrub remains at eight.
COVER_MAX_TRIES = 12
SCRIPT = r"""
(function(){
"use strict";
const SETTLE=__SETTLE__,RETRY=__RETRY__,MAX_TRIES=__TRIES__,COVER_MAX_TRIES=__COVER_TRIES__,TIMEOUT=5000,MAX_FRAME=262144,MAX_ART=1572864;
const fig=document.getElementById("livePoster")||document.createElement("figure");
fig.id="livePoster";fig.hidden=true;fig.dataset.kind="";fig.replaceChildren();
fig.setAttribute("role","img");fig.setAttribute("aria-label","Preview");
const layers=[document.createElement("canvas"),document.createElement("canvas")];
const card=document.createElement("div"),cardTitle=document.createElement("strong"),cardNote=document.createElement("span");
const caption=document.createElement("figcaption"),cardWhy=document.createElement("small");
// #10755: the closed reasons the room may give for a missing picture, in plain words.
const WHY={__proto__:null,ambiguous:"Artwork: several titles match",lookup_off:"Artwork look-up is off",
  provider_failed:"Artwork service did not answer",image_failed:"Artwork could not be loaded"};
let why="",says="Preview",said="Preview";
card.className="lp-card";
const brand=document.getElementById("scIdleBrand")?.content?.cloneNode(true);
if(brand)card.append(brand);
cardWhy.className="lp-why";cardWhy.hidden=true;card.append(cardTitle,cardNote,cardWhy);
layers.forEach(c=>{c.setAttribute("aria-hidden","true");fig.appendChild(c)});fig.append(card,caption);
let observed=false,key=null,frameToken=null,coverToken=null,csrf=null,headers={},wanted=null,coverFlight=null,
    frameFlight=null,coverRetry=null,frameRetry=null,settleTimer=null,front=0,coverTries=0,coverEpoch=0,coverMissing=false;
function lpMount(){
  const host=document.getElementById("playback"),line=host&&host.querySelector(".np-timeline");
  if(!line)return false;
  if(!host.contains(fig))host.insertBefore(fig,line);
  const description=host.querySelector(".np-description"),scene=document.getElementById("scLiveBrand");
  if(description&&scene&&!description.querySelector(".np-brand"))description.prepend(scene.content.cloneNode(true));
  observed=true;return true;
}
function lpClock(s){s=Math.floor(Math.max(0,s));const h=Math.floor(s/3600),m=Math.floor(s%3600/60),x=s%60;
  return h?h+":"+String(m).padStart(2,"0")+":"+String(x).padStart(2,"0"):m+":"+String(x).padStart(2,"0")}
function lpSay(text){says=text;const label=text+(cardWhy.hidden?"":". "+cardWhy.textContent);if(said!==label){said=label;fig.setAttribute("aria-label",label)}}
function lpWhy(){
  const text=fig.dataset.kind==="placeholder"&&(!coverToken||coverMissing)&&WHY[why]||"";
  if(cardWhy.textContent!==text)cardWhy.textContent=text;
  cardWhy.hidden=!text;lpSay(says);
}
function lpKind(kind,label){
  fig.dataset.kind=kind;delete fig.dataset.exact;if(kind!=="art")delete fig.dataset.portrait;
  card.hidden=kind!=="placeholder";
  if(kind!=="placeholder")layers[1-front].classList.remove("on");
  if(kind==="placeholder")layers.forEach(c=>c.classList.remove("on"));
  caption.hidden=false;
  caption.textContent=kind==="frame"?label:kind==="art"?"SmoothCast · cover art":"";
  caption.hidden=kind==="placeholder";
  says=(kind==="frame"?"Video frame at "+label:kind==="art"?"Cover art for "+(fig.dataset.title||cardTitle.textContent):"SmoothCast title card for "+cardTitle.textContent);lpWhy();
}
function lpPaint(bitmap,maxWidth){
  const back=layers[1-front],w=Math.min(maxWidth,bitmap.width);
  back.width=w;back.height=Math.max(1,Math.round(bitmap.height*w/bitmap.width));
  back.getContext("2d").drawImage(bitmap,0,0,back.width,back.height);
  back.classList.add("on");layers[front].classList.remove("on");front=1-front;
}
function lpAbort(keepCover=false,drainCover=false){
  clearTimeout(frameRetry);clearTimeout(settleTimer);frameRetry=settleTimer=null;wanted=null;
  if(!keepCover){
    clearTimeout(coverRetry);coverRetry=null;
    coverEpoch++;coverTries=0;coverMissing=false;
    if(!drainCover){if(coverFlight)coverFlight.abort();coverFlight=null}
  }
  if(frameFlight)frameFlight.abort();frameFlight=null;
}
function lpPost(url,body,controller){
  return fetch(url,{method:"POST",credentials:"same-origin",signal:controller.signal,
    headers:Object.assign({"Content-Type":"application/json","X-CSRF-Token":csrf},headers),body:JSON.stringify(body)});
}
function lpMissingCover(){
  coverMissing=true;lpWhy();
  if(fig.dataset.kind==="placeholder"&&cardNote.textContent.includes("Finding artwork…")){
    cardNote.textContent=cardNote.textContent.replace("Finding artwork…","External media");fig.dataset.pending="false";lpSay("SmoothCast title card for "+cardTitle.textContent);
  }
}
async function lpFetchCover(){
  const tk=coverToken,session=csrf,epoch=coverEpoch;if(!tk||!session||coverMissing||coverFlight||coverRetry!==null||fig.dataset.kind==="frame")return;
  const controller=new AbortController();
  coverFlight=controller;
  const same=()=>coverFlight===controller&&epoch===coverEpoch&&tk===coverToken&&session===csrf;
  const deadline=setTimeout(()=>{controller.abort();if(same())lpMissingCover()},TIMEOUT);
  const current=()=>epoch===coverEpoch&&tk===coverToken&&session===csrf&&!controller.signal.aborted;
  let again=false;
  try{
    const r=await lpPost("/api/cover",{cover_id:tk},controller);
    // Same-session rotation retires the flight without aborting its JSON body.
    // Its original deadline and credential revocation still bound the read.
    // Only the current request may change the UI or schedule a retry.
    if(r.status===202||r.status===404){
      const result=await r.json();
      if(!current())return;
      if(r.status===202&&result?.pending===true){
        again=++coverTries<COVER_MAX_TRIES;if(!again)lpMissingCover();
      }else lpMissingCover();
      return;
    }
    if(!current())return;
    const type=r.headers.get("Content-Type");
    if(r.status!==200||(type!=="image/jpeg"&&type!=="image/png"&&type!=="image/webp")){lpMissingCover();return} // keep the placeholder
    const blob=await r.blob();
    if(!current())return;
    if(blob.size>MAX_ART||typeof createImageBitmap!=="function"){lpMissingCover();return}
    const bitmap=await createImageBitmap(blob);
    try{
      if(!current()||fig.dataset.kind==="frame")return; // a scrubbed still outranks late art
      lpPaint(bitmap,480);fig.dataset.portrait=String(bitmap.height>bitmap.width*1.15);lpKind("art");
    }finally{bitmap.close()}
  }catch(_){if(same())lpMissingCover()}
  finally{
    clearTimeout(deadline);
    if(coverFlight===controller){
      coverFlight=null;
      // Coalesce same-session media churn to the latest token, never a stale retry.
      if(epoch!==coverEpoch)void lpFetchCover();
    }
    if(again&&current()&&fig.dataset.kind!=="frame")coverRetry=setTimeout(()=>{coverRetry=null;if(current())void lpFetchCover()},RETRY*coverTries);
  }
}
function lpPump(){
  if(!wanted||frameFlight||frameRetry!==null)return;
  void lpFetchFrame();
}
async function lpFetchFrame(){
  const want=wanted,tk=frameToken,session=csrf;if(!want||!tk||!session||frameFlight)return;
  const controller=new AbortController(),deadline=setTimeout(()=>controller.abort(),TIMEOUT);
  frameFlight=controller;
  const current=()=>tk===frameToken&&session===csrf&&!controller.signal.aborted;
  try{
    const r=await lpPost("/api/preview",{preview_id:tk,position:Math.round(want.position*1000)/1000,exact:want.exact},controller);
    if(!current())return;
    if(r.status===202||r.status===429){
      if(wanted===want&&++want.tries>=MAX_TRIES)wanted=null;
      return;
    }
    if(r.status!==200||r.headers.get("Content-Type")!=="image/jpeg"){if(wanted===want)wanted=null;return}
    const stamp=Number(r.headers.get("X-Preview-Position")),blob=await r.blob();
    if(!current()||!Number.isFinite(stamp)||blob.size>MAX_FRAME||typeof createImageBitmap!=="function"){
      if(wanted===want)wanted=null;return}
    const bitmap=await createImageBitmap(blob);
    try{
      if(!current()||!wanted)return;
      if(Math.abs(stamp-wanted.position)>6){if(wanted===want&&++want.tries>=MAX_TRIES)wanted=null;return}
      clearTimeout(coverRetry);coverRetry=null; // Frame wins; let the bounded cover body finish.
      lpPaint(bitmap,320);lpKind("frame",lpClock(stamp));
      if(Math.abs(stamp-want.position)<=0.05)fig.dataset.exact="1";
      if(wanted===want){if(Math.abs(stamp-want.position)<=0.05||!want.exact)wanted=null;else if(++want.tries>=MAX_TRIES)wanted=null}
    }finally{bitmap.close()}
  }catch(_){if(current()&&wanted===want)wanted=null}
  finally{
    clearTimeout(deadline);if(frameFlight===controller)frameFlight=null;
    if(wanted&&current()){frameRetry=setTimeout(()=>{frameRetry=null;if(current())lpPump()},wanted.tries?RETRY:0)}
  }
}
function lpReset(s,keepCover=false,drainCover=false){
  lpAbort(keepCover,drainCover);
  const keepArt=keepCover&&fig.dataset.kind==="art";
  if(!keepArt)layers.forEach(c=>{c.classList.remove("on");c.width=c.height=0});
  cardTitle.textContent=fig.dataset.title=String((s&&(s.cover_title||s.title))||"Media title unavailable");
  cardNote.textContent=s&&s.cover_year?String(s.cover_year):"";
  lpKind(keepArt?"art":"placeholder");
}
window.scLivePoster={
  update(s,session,extraHeaders){
    if(!observed&&!lpMount())return;
    const nextSession=session||null,sessionChanged=csrf!==nextSession;
    csrf=nextSession;headers=extraHeaders||{};
    const active=!!(s&&s.active);
    const nextCover=active&&typeof s.cover_id==="string"?s.cover_id:null;
    frameToken=active&&s.can_preview&&typeof s.preview_id==="string"?s.preview_id:null;
    const external=!!(s&&(s.external_view||s.external)&&s.title);
    why=(active||external)&&typeof s.artwork_reason==="string"?s.artwork_reason:"";
    const next=active?JSON.stringify([s.session_id||"",s.title||"",s.cover_title||"",s.cover_year||"",external,nextCover,frameToken]):
      external?"external:"+String(s.title):"idle";
    // A cached pre-auth paint or a renewed session must not strand a cover.
    // Session changes also revoke all in-flight work from the previous session.
    if(next===key&&!sessionChanged){lpWhy();return} // status-only changes never repaint
    // Metadata enrichment does not revoke the same authenticated cover ID.
    // Preserve pending, painted and terminal-missing outcomes across enrichment.
    const keepCover=!!(nextCover&&nextCover===coverToken&&!sessionChanged&&
      (coverMissing||(coverFlight&&!coverFlight.signal.aborted)||coverRetry!==null||fig.dataset.kind==="art"));
    key=next;coverToken=nextCover;fig.dataset.external=String(external);
    fig.dataset.idle=String(!active&&!external);fig.hidden=false;lpReset(s,keepCover,!sessionChanged&&!!csrf);
    if(fig.dataset.kind==="art")return; // Same authenticated cover: keep pixels and updated label.
    if(!active&&!external){cardTitle.textContent="SmoothCast";cardNote.textContent="Ready to play";caption.textContent="SmoothCast · preview";lpSay("SmoothCast preview: ready to play")}
    else if(external){
      cardTitle.textContent=fig.dataset.title||"External media";
      const pending=coverToken&&!coverMissing;fig.dataset.pending=String(!!pending);
      cardNote.textContent=[s.cover_year?String(s.cover_year):"",pending?"Finding artwork…":"External media"].filter(Boolean).join(" · ");
      lpSay(pending?"External source artwork pending":"SmoothCast title card for "+cardTitle.textContent);
    }
    else if(!cardNote.textContent)cardNote.textContent="SmoothCast";
    caption.hidden=true;lpWhy();
    if(coverToken)void lpFetchCover();
  },
  // The user moved the scrubber to `position`: show the still there (latest wins, exact one settles).
  scrub(position){
    if(!frameToken||!csrf||!Number.isFinite(position)||position<0)return;
    wanted={position,exact:false,tries:0};clearTimeout(frameRetry);frameRetry=null;lpPump();
    clearTimeout(settleTimer);
    settleTimer=setTimeout(()=>{settleTimer=null;if(frameToken){wanted={position,exact:true,tries:0};
      clearTimeout(frameRetry);frameRetry=null;lpPump()}},SETTLE);
  },
  _debug(){return {key,kind:fig.dataset.kind,frameToken,coverToken,frame:!!frameFlight,cover:!!coverFlight}}
};
})();
""".replace("__SETTLE__", str(SETTLE_MS)).replace("__RETRY__", str(RETRY_MS)).replace("__TRIES__", str(MAX_TRIES)).replace("__COVER_TRIES__", str(COVER_MAX_TRIES))
