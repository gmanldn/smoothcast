"""Live poster for the web Now Playing card (#635, #2076). GTK-free.

The desktop "preview" during a cast is a title slate; the browser can do
better with the room's existing scrub-frame cache (``/api/preview``, #2071):
it shows the real frame at the current playback position, refreshed every few
seconds with a soft crossfade, and the exact frame when paused.

Cost bounds: one request in flight per tab, at most one every
``REFRESH_PLAYING_MS`` while playing, none while the tab is hidden, the card is
off screen or another pane is open. The server answers from its bounded,
shared cache (a nearby frame immediately, the exact slot decoded lazily), so
several viewers share decodes. No new route, no new capability, no external
asset: frames are drawn to canvases because the page CSP has no ``blob:``.

The script mounts its figure above the Now Playing timeline itself, and the
page feeds it room snapshots through ``window.scLivePoster.update``.
"""
from __future__ import annotations

REFRESH_PLAYING_MS = 5000
MIN_GAP_MS = 2500
MAX_BACKOFF_MS = 10000
FADE_MS = 450

CSS = """
#livePoster{position:relative;margin:10px 0 12px;aspect-ratio:16/9;width:100%;max-width:640px;
border-radius:var(--sc-radius-md);overflow:hidden;background:#0b111a;box-shadow:0 8px 28px rgba(0,0,0,.28)}
#livePoster[hidden]{display:none}
#livePoster canvas{position:absolute;inset:0;width:100%;height:100%;object-fit:contain;opacity:0;
transition:opacity __FADE__ms ease}
#livePoster canvas.on{opacity:1}
#livePoster figcaption{position:absolute;left:10px;bottom:10px;display:flex;gap:6px;align-items:center;
padding:3px 9px;border-radius:var(--sc-radius-pill);background:rgba(8,12,18,.62);color:#eef3fa;font-size:.78rem;
font-variant-numeric:tabular-nums;backdrop-filter:blur(6px)}
#livePoster figcaption::before{content:"";width:7px;height:7px;border-radius:50%;background:#e5484d}
#livePoster[data-paused] figcaption::before{background:#9aa6b2}
#livePoster[data-empty] figcaption{display:none}
@media (prefers-reduced-motion:reduce){#livePoster canvas{transition:none}}
""".replace("__FADE__", str(FADE_MS))

SCRIPT = r"""
(function(){
"use strict";
const REFRESH=__REFRESH__,MIN_GAP=__MIN_GAP__,MAX_BACKOFF=__MAX_BACKOFF__,TIMEOUT=5000,MAX_BYTES=262144;
// The page normally carries <figure id="livePoster" hidden> above the timeline; adopt it,
// or build one, then mount it there on the first snapshot.
const fig=document.getElementById("livePoster")||document.createElement("figure");
fig.id="livePoster";fig.hidden=true;fig.dataset.empty="";fig.replaceChildren();
fig.setAttribute("role","img");fig.setAttribute("aria-label","Current video frame");
const layers=[document.createElement("canvas"),document.createElement("canvas")];
const caption=document.createElement("figcaption");
layers.forEach(c=>{c.setAttribute("aria-hidden","true");fig.appendChild(c)});fig.appendChild(caption);
let observed=false,token=null,csrf=null,headers={},snap=null,shown=null,lastAt=-Infinity,flight=null,timer=null,
    failures=0,front=0,inView=true;
function lpMount(){
  const card=document.getElementById("playback"),line=card&&card.querySelector(".np-timeline");
  if(!line)return false;
  if(fig.parentNode!==card)card.insertBefore(fig,line);
  observed=true;
  if("IntersectionObserver" in window){
    new IntersectionObserver(e=>{inView=e.some(x=>x.isIntersecting);lpSchedule()}).observe(fig);
  }
  return true;
}
function lpClock(s){s=Math.floor(Math.max(0,s));const h=Math.floor(s/3600),m=Math.floor(s%3600/60),x=s%60;
  return h?h+":"+String(m).padStart(2,"0")+":"+String(x).padStart(2,"0"):m+":"+String(x).padStart(2,"0")}
function lpPosition(now){
  if(!snap)return null;
  const p=snap.playing?snap.position+(now-snap.at)/1000:snap.position;
  return Math.max(0,Number.isFinite(snap.duration)?Math.min(p,snap.duration):p);
}
function lpVisible(){
  const dash=document.getElementById("dashboard"),blade=dash&&dash.dataset.roomBlade;
  return !!(token&&csrf&&snap&&!fig.hidden&&!document.hidden&&inView&&(!blade||blade==="homePanel"));
}
function lpDueIn(now){
  if(failures)return Math.max(0,lastAt+Math.min(MAX_BACKOFF,1500*failures)-now);
  const gap=Math.max(0,lastAt+MIN_GAP-now);
  if(shown===null)return gap;
  if(snap.playing)return Math.max(gap,lastAt+REFRESH-now);
  return Math.abs(lpPosition(now)-shown)>1.5?gap:null; // paused: only after a seek
}
function lpSchedule(){
  if(timer!==null||flight||!lpVisible())return;
  const wait=lpDueIn(performance.now());
  if(wait===null)return;
  timer=setTimeout(()=>{timer=null;void lpFetchFrame()},wait);
}
function lpReset(){
  clearTimeout(timer);timer=null;if(flight)flight.abort();flight=null;
  shown=null;failures=0;lastAt=-Infinity;fig.dataset.empty="";delete fig.dataset.paused;
  layers.forEach(c=>{c.classList.remove("on");c.width=c.height=0});
}
async function lpFetchFrame(){
  if(!lpVisible()||flight)return;
  const now=performance.now(),wanted=lpPosition(now),exact=!snap.playing,tk=token,session=csrf;
  const controller=new AbortController(),deadline=setTimeout(()=>controller.abort(),TIMEOUT);
  flight=controller;lastAt=now;
  const current=()=>tk===token&&session===csrf&&!controller.signal.aborted;
  try{
    const r=await fetch("/api/preview",{method:"POST",credentials:"same-origin",signal:controller.signal,
      headers:Object.assign({"Content-Type":"application/json","X-CSRF-Token":session},headers),
      body:JSON.stringify({preview_id:tk,position:Math.round(wanted*1000)/1000,exact})});
    if(!current())return;
    if(r.status===409)return; // a newer snapshot carries the new token
    if(r.status!==200||r.headers.get("Content-Type")!=="image/jpeg"){failures++;return}
    const stamp=Number(r.headers.get("X-Preview-Position")),blob=await r.blob();
    if(!current()||!Number.isFinite(stamp)||blob.size>MAX_BYTES||typeof createImageBitmap!=="function"){failures++;return}
    const bitmap=await createImageBitmap(blob);
    try{
      if(!current())return;
      const back=layers[1-front];
      back.width=bitmap.width;back.height=bitmap.height;
      back.getContext("2d").drawImage(bitmap,0,0);
      back.classList.add("on");layers[front].classList.remove("on");front=1-front;
      shown=stamp;failures=0;delete fig.dataset.empty;
      if(snap.playing)delete fig.dataset.paused;else fig.dataset.paused="";
      caption.textContent=(snap.playing?"Live":"Paused")+" · "+lpClock(stamp);
      fig.setAttribute("aria-label","Video frame at "+lpClock(stamp));
    }finally{bitmap.close()}
  }catch(_){if(current())failures++}
  finally{clearTimeout(deadline);if(flight===controller)flight=null;lpSchedule()}
}
window.scLivePoster={
  update(s,session,extraHeaders){
    if(!observed&&!lpMount())return;
    const next=s&&s.can_preview&&typeof s.preview_id==="string"?s.preview_id:null;
    if(next!==token){lpReset();token=next}
    fig.hidden=!next;
    csrf=session||null;headers=extraHeaders||{};
    const p=Number(s&&s.position);
    snap=next&&Number.isFinite(p)?{position:Math.max(0,p),playing:s.state==="PLAYING",
      duration:Number(s.duration),at:performance.now()}:null;
    if(snap&&!snap.playing&&shown!==null&&Math.abs(snap.position-shown)>1.5){clearTimeout(timer);timer=null}
    lpSchedule();
  },
  // Read-only view for tests and diagnostics; never used to drive playback.
  _debug(){return {token,shown,failures,inView,flight:!!flight,timer:timer!==null}}
};
document.addEventListener("visibilitychange",lpSchedule);
})();
""".replace("__REFRESH__", str(REFRESH_PLAYING_MS)).replace(
    "__MIN_GAP__", str(MIN_GAP_MS)).replace("__MAX_BACKOFF__", str(MAX_BACKOFF_MS))


def panel_html() -> str:
    """Style and script; the script moves its figure into the Now Playing card."""
    return f"<style>{CSS}</style><script type=\"text/javascript\">{SCRIPT}</script>"
