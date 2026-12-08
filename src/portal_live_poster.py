"""Preview window of the web live pane (#635, #2076, #3254). GTK-free.

OWNER CONTRACT (docs/WEB_DESKTOP_PARITY.md, tests/test_live_pane_contract.py): the window
is NOT kept updated while playing. It changes only (1) when media loads: the host's
cover art (``/api/cover``) inside a visible SmoothCast frame, or a bordered placeholder
when there is none, and (2) when the user scrubs: a real still from the room's
scrub-frame cache (``/api/preview``, #2071), shown WITHOUT the frame. Scrubbing never
touches playback itself; the page's seek control does that. Stills stay until the next
scrub or the next media. One request in flight per kind, bounded retries, frames drawn
to canvases because the page CSP has no ``blob:``.

The script mounts its figure above the Now Playing timeline itself, and the page feeds
it room snapshots through ``window.scLivePoster.update`` and scrub positions through
``window.scLivePoster.scrub``.
"""
from __future__ import annotations

import portal_brand_scene
import smoothcast_assets

SETTLE_MS = 250
RETRY_MS = 500
MAX_TRIES = 8
FADE_MS = 300

CSS = """
#livePoster{position:relative;margin:10px 0 12px;aspect-ratio:16/9;width:100%;max-width:360px;box-sizing:border-box;
border-radius:var(--sc-radius-md);overflow:hidden;background:#0b111a;box-shadow:0 8px 28px rgba(0,0,0,.28);border:0 solid transparent}
#livePoster[hidden]{display:none}
#livePoster[data-kind="art"],#livePoster[data-kind="placeholder"]{border:3px solid var(--accent,#3b82f6)}
#livePoster canvas{position:absolute;inset:0;width:100%;height:100%;object-fit:contain;opacity:0;
transition:opacity __FADE__ms ease}
#livePoster canvas.on{opacity:1}
#livePoster .lp-card{position:absolute;inset:0;display:flex;flex-direction:column;align-items:center;justify-content:center;
gap:4px;padding:12px;text-align:center;color:#eef3fa;background:linear-gradient(160deg,#16243a,#0b111a)}
#livePoster .lp-card[hidden]{display:none}
#livePoster .lp-card strong,#livePoster .lp-card span{position:relative;z-index:1}
#playback .np-description{position:relative;isolation:isolate;min-width:0}
#playback .np-brand{position:absolute;inset:0;overflow:hidden;z-index:-1;pointer-events:none;opacity:.13;mask-image:linear-gradient(90deg,transparent,currentColor)}
#playback .np-brand .sc-cityscape{position:absolute;inset:0;width:100%;height:100%;object-fit:cover}
#playback .np-brand-mark{position:absolute;right:5%;bottom:12%;width:16%;opacity:.35}
#playback .np-brand-mark svg{width:100%;height:auto}
#playback #nowFilename{font-size:.75rem;opacity:.75;overflow-wrap:anywhere;margin:.25rem 0 .5rem}
#playback #nowTech{font-size:.76rem;color:var(--accent);font-weight:650;letter-spacing:.025em;margin:.2rem 0}
#playback #nowFilename[hidden],#playback #nowTech[hidden]{display:none}
@media(forced-colors:active){#playback .np-brand{display:none}}
#livePoster .lp-card strong{font-size:1.05rem;overflow-wrap:anywhere}
#livePoster .lp-card strong:empty{display:none}
#livePoster .lp-card span{font-size:.8rem;color:#bac8da}
#livePoster figcaption{position:absolute;left:8px;bottom:8px;display:flex;gap:6px;align-items:center;
padding:3px 9px;border-radius:var(--sc-radius-pill);background:rgba(8,12,18,.7);color:#eef3fa;font-size:.74rem;
font-variant-numeric:tabular-nums}
@media (prefers-reduced-motion:reduce){#livePoster canvas{transition:none}}
""".replace("__FADE__", str(FADE_MS))

SCRIPT = r"""
(function(){
"use strict";
const SETTLE=__SETTLE__,RETRY=__RETRY__,MAX_TRIES=__TRIES__,TIMEOUT=5000,MAX_FRAME=262144,MAX_ART=1572864;
const fig=document.getElementById("livePoster")||document.createElement("figure");
fig.id="livePoster";fig.hidden=true;fig.dataset.kind="";fig.replaceChildren();
fig.setAttribute("role","img");fig.setAttribute("aria-label","Preview");
const layers=[document.createElement("canvas"),document.createElement("canvas")];
const card=document.createElement("div"),cardTitle=document.createElement("strong"),cardNote=document.createElement("span");
const caption=document.createElement("figcaption");
card.className="lp-card";
const brand=document.getElementById("scIdleBrand")?.content?.cloneNode(true);
if(brand)card.append(brand);
card.append(cardTitle,cardNote);
layers.forEach(c=>{c.setAttribute("aria-hidden","true");fig.appendChild(c)});fig.append(card,caption);
let observed=false,key=null,frameToken=null,coverToken=null,csrf=null,headers={},wanted=null,coverFlight=null,
    frameFlight=null,coverRetry=null,frameRetry=null,settleTimer=null,front=0,coverTries=0;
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
function lpKind(kind,label){
  fig.dataset.kind=kind;delete fig.dataset.exact;
  card.hidden=kind!=="placeholder";
  if(kind!=="placeholder")layers[1-front].classList.remove("on");
  if(kind==="placeholder")layers.forEach(c=>c.classList.remove("on"));
  caption.hidden=false;
  caption.textContent=kind==="frame"?label:kind==="art"?"SmoothCast · cover art":"";
  caption.hidden=kind==="placeholder";
  fig.setAttribute("aria-label",kind==="frame"?"Video frame at "+label:kind==="art"?"Cover art for "+(fig.dataset.title||cardTitle.textContent):"SmoothCast title card for "+cardTitle.textContent);
}
function lpPaint(bitmap,maxWidth){
  const back=layers[1-front],w=Math.min(maxWidth,bitmap.width);
  back.width=w;back.height=Math.max(1,Math.round(bitmap.height*w/bitmap.width));
  back.getContext("2d").drawImage(bitmap,0,0,back.width,back.height);
  back.classList.add("on");layers[front].classList.remove("on");front=1-front;
}
function lpAbort(){
  clearTimeout(coverRetry);clearTimeout(frameRetry);clearTimeout(settleTimer);coverRetry=frameRetry=settleTimer=null;wanted=null;
  if(coverFlight)coverFlight.abort();if(frameFlight)frameFlight.abort();coverFlight=frameFlight=null;coverTries=0;
}
function lpPost(url,body,controller){
  return fetch(url,{method:"POST",credentials:"same-origin",signal:controller.signal,
    headers:Object.assign({"Content-Type":"application/json","X-CSRF-Token":csrf},headers),body:JSON.stringify(body)});
}
function lpMissingCover(){
  if(fig.dataset.kind==="placeholder"&&cardNote.textContent.includes("Finding artwork…")){
    cardNote.textContent=cardNote.textContent.replace("Finding artwork…","External media");fig.setAttribute("aria-label","SmoothCast title card for "+cardTitle.textContent);
  }
}
async function lpFetchCover(){
  const tk=coverToken,session=csrf;if(!tk||!session||coverFlight||coverRetry!==null||fig.dataset.kind==="frame")return;
  const controller=new AbortController(),deadline=setTimeout(()=>controller.abort(),TIMEOUT);
  coverFlight=controller;
  const current=()=>tk===coverToken&&session===csrf&&!controller.signal.aborted;
  let again=false;
  try{
    const r=await lpPost("/api/cover",{cover_id:tk},controller);
    if(!current())return;
    if(r.status===202){again=++coverTries<MAX_TRIES;if(!again)lpMissingCover();return}
    const type=r.headers.get("Content-Type");
    if(r.status!==200||(type!=="image/jpeg"&&type!=="image/png")){lpMissingCover();return} // keep the placeholder
    const blob=await r.blob();
    if(!current())return;
    if(blob.size>MAX_ART||typeof createImageBitmap!=="function"){lpMissingCover();return}
    const bitmap=await createImageBitmap(blob);
    try{
      if(!current()||fig.dataset.kind==="frame")return; // a scrubbed still outranks late art
      lpPaint(bitmap,480);lpKind("art");
    }finally{bitmap.close()}
  }catch(_){if(coverFlight===controller&&tk===coverToken&&session===csrf)lpMissingCover()}
  finally{
    clearTimeout(deadline);if(coverFlight===controller)coverFlight=null;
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
      clearTimeout(coverRetry);coverRetry=null;if(coverFlight)coverFlight.abort();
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
function lpReset(s){
  lpAbort();
  layers.forEach(c=>{c.classList.remove("on");c.width=c.height=0});
  cardTitle.textContent=fig.dataset.title=String((s&&(s.cover_title||s.title))||"Media title unavailable");
  cardNote.textContent=s&&s.cover_year?String(s.cover_year):"";
  lpKind("placeholder");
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
    const next=active?JSON.stringify([s.session_id||"",s.title||"",s.cover_title||"",s.cover_year||"",external,nextCover,frameToken]):
      external?"external:"+String(s.title):"idle";
    // A cached pre-auth paint or a renewed session must not strand a cover.
    // Session changes also revoke all in-flight work from the previous session.
    if(next===key&&!sessionChanged)return; // status-only changes never repaint
    key=next;coverToken=nextCover;fig.dataset.external=String(external);
    fig.dataset.idle=String(!active&&!external);fig.hidden=false;lpReset(s);
    if(!active&&!external){cardTitle.textContent="SmoothCast";cardNote.textContent="Ready to play";caption.textContent="SmoothCast · preview";fig.setAttribute("aria-label","SmoothCast preview: ready to play")}
    else if(external){
      cardTitle.textContent=fig.dataset.title||"External media";
      cardNote.textContent=[s.cover_year?String(s.cover_year):"",coverToken?"Finding artwork…":"External media"].filter(Boolean).join(" · ");
      fig.setAttribute("aria-label",coverToken?"External source artwork pending":"SmoothCast title card for "+cardTitle.textContent);
    }
    else if(!cardNote.textContent)cardNote.textContent="SmoothCast";
    caption.hidden=true;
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
""".replace("__SETTLE__", str(SETTLE_MS)).replace("__RETRY__", str(RETRY_MS)).replace("__TRIES__", str(MAX_TRIES))


def panel_html() -> str:
    """Style and script; the script moves its figure into the Now Playing card."""
    scene = portal_brand_scene.city_svg("idle")
    mark = smoothcast_assets.brand_svg("scIdle")
    live = portal_brand_scene.city_svg("live")
    emblem = smoothcast_assets.brand_svg("scLive")
    return (f'<template id="scIdleBrand">{scene}<div class="lp-brand-mark">{mark}</div></template>'
            f'<template id="scLiveBrand"><div class="np-brand" aria-hidden="true">{live}<div class="np-brand-mark">{emblem}</div></div></template>'
            f'<style>{CSS}</style><script type="text/javascript">{SCRIPT}</script>')
