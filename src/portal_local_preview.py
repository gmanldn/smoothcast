"""Independent native browser preview; no room transport actions (#4420)."""
from __future__ import annotations

CSS = """
#localPreview{grid-column:1/-1;min-width:0;display:grid;gap:8px}
#localPreview[hidden],#localPreviewVideo[hidden],#localPreviewStop[hidden],#localPreviewPlay[hidden]{display:none}
#localPreview .local-preview-bar{display:flex;flex-wrap:wrap;align-items:center;gap:8px}
#localPreview .local-preview-bar button{min-height:44px}
#localPreviewStatus{flex:1 1 10rem;min-width:0;margin:0;overflow-wrap:anywhere}
#localPreviewVideo{display:block;width:100%;max-height:min(55vh,480px);aspect-ratio:16/9;background:#101720;border-radius:var(--sc-radius-sm);object-fit:contain}
#dashboard #homePanel #playback .np-overview:has(#localPreviewVideo:not([hidden])){grid-template-columns:minmax(0,1fr)}
#dashboard #homePanel #playback .np-overview:has(#localPreviewVideo:not([hidden])) #livePoster{display:none}
"""

HTML = """
<div id="localPreview" hidden role="group" aria-label="Local playback on this device">
<video id="localPreviewVideo" controls playsinline disableremoteplayback preload="none" tabindex="0" aria-label="Local media player, not the television" hidden></video>
<div class="local-preview-bar">
<button id="localPreviewPlay" type="button" class="secondary" title="Play this queued media in your browser, independently of the TV">Play here</button>
<button id="localPreviewStop" type="button" class="secondary" title="Stop only the local browser player" hidden>Stop local</button>
<p id="localPreviewStatus" class="field-hint" role="status"></p>
</div></div>
"""

SCRIPT = r"""
(function(){
"use strict";
const root=document.getElementById("localPreview"),video=document.getElementById("localPreviewVideo"),
      play=document.getElementById("localPreviewPlay"),stop=document.getElementById("localPreviewStop"),
      status=document.getElementById("localPreviewStatus");
let source=null,session=null,request=null,epoch=0,running=false,startAt=0;
function note(text){if(status.textContent!==text)status.textContent=text}
function changed(){window.dispatchEvent(new Event("sc-local-preview-change"))}
function ready(){note(source?"On this device · "+source.title:"")}
function clear(){
  epoch++;if(request)request.abort();request=null;
  const was=running;running=false;
  if(video.hasAttribute("src")){video.pause();video.removeAttribute("src");video.load()}
  video.hidden=true;stop.hidden=true;play.hidden=false;play.disabled=false;
  if(was)changed();
}
function select(s){
  if(!s||s.external_view||s.external||s.state==="EXTERNAL"||s.preparing)return null;
  const rows=Array.isArray(s.queue)?s.queue:[];
  const row=s.active?rows.find(x=>x&&x.id===s.queue_playing_id):rows[0];
  if(!row||typeof row.id!=="string"||!/^[A-Za-z0-9_-]{1,64}$/.test(row.id)
      ||!["video","audio"].includes(row.media_kind))return null;
  return {id:row.id,title:String(row.title||"Queued media"),
          key:JSON.stringify([row.id,s.active?s.session_id||"active":"idle"]),
          position:s.active&&Number.isFinite(s.position)?Math.max(0,s.position):0};
}
async function begin(){
  if(!source||!session||running)return;
  const selected=source,token=++epoch,controller=new AbortController();
  request=controller;running=true;play.hidden=true;stop.hidden=false;changed();
  note("Opening local preview…");
  const url="/api/media/"+selected.id+"?preview=1";
  const timer=setTimeout(()=>controller.abort(),8000);
  try{
    const reply=await fetch(url,{credentials:"same-origin",cache:"no-store",signal:controller.signal});
    if(!reply.ok)throw new Error(reply.status===415?"This format needs conversion for local playback.":"Local media unavailable. Check the queue.");
    const d=await reply.json();
    if(token!==epoch)return;
    if(controller.signal.aborted)throw new DOMException("Timed out","AbortError");
    clearTimeout(timer);
    if(!d.ok||typeof d.generation!=="string"||!/^[0-9a-f]{64}$/.test(d.generation)
        ||typeof d.mime!=="string"||!video.canPlayType(d.mime))throw new Error("This browser needs a converted preview for this media.");
    startAt=selected.position;
    video.hidden=false;video.src=url+"&generation="+d.generation;
    note("Loading on this device…");
    try{await video.play()}catch(err){
      if(token===epoch&&!video.error)note("Press play in the local player to begin.");
    }
  }catch(err){
    if(token===epoch){clear();note(err.name==="AbortError"?"Local preview request timed out. Retry.":err.message||"Local preview failed.")}
  }finally{clearTimeout(timer);if(request===controller)request=null}
}
video.addEventListener("loadedmetadata",()=>{
  if(!running||!video.hasAttribute("src"))return;
  if(startAt>0&&Number.isFinite(video.duration)){
    try{video.currentTime=Math.min(startAt,Math.max(0,video.duration-.05))}catch(_){}
  }
  startAt=0;
});
video.addEventListener("playing",()=>{if(running)note("Playing here · TV unchanged")});
video.addEventListener("pause",()=>{if(running&&!video.ended)note("Paused here · drag the local timeline to inspect a frame")});
video.addEventListener("ended",()=>{if(running)note("Finished here · TV unchanged")});
video.addEventListener("error",()=>{
  if(!running||!video.error||!video.hasAttribute("src"))return;
  clear();note("Local playback unavailable. This browser may need a converted copy.");
});
play.addEventListener("click",()=>void begin());
stop.addEventListener("click",()=>{clear();ready();play.focus()});
window.addEventListener("pagehide",()=>clear());
window.scLocalPreview={
  update(s,credential){
    const next=credential?select(s):null;
    if(session!==credential||source?.key!==next?.key){clear();session=credential;source=next;ready()}
    else source=next;
    root.hidden=!source;
  },
  reset(){clear();source=session=null;root.hidden=true;note("")},
  active(){return running}
};
})();
"""


def panel_html() -> str:
    # Like the other inline components, retain an explicit script type.
    # The bare script tag is reserved for the room controller's test boundary.
    return f'<style>{CSS}</style>{HTML}<script type="text/javascript">{SCRIPT}</script>'
