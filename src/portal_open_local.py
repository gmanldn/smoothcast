"""Open & Play Locally (#5586): play a file from this device in the browser.

The file never leaves the device: it plays from an object URL, nothing is uploaded
and no room or receiver command is sent. ``HELPERS`` is pure (no DOM) so the
subtitle conversion and file sorting are tested directly; ``SCRIPT`` is the player.
"""
from __future__ import annotations

import portal_caption_tools

BUTTON = (
    '<button id="openLocalNow" data-entry-action="true" class="primary-action" type="button" aria-describedby="quickCastStatus" '
    'aria-controls="openLocal" title="Choose a video or audio file and play it here, on this device. '
    'Nothing is uploaded and the TV is unchanged.">Open &amp; Play Locally</button>'
)

MEDIA_ACCEPT = "video/*,audio/*,.mkv,.mp4,.m4v,.mov,.webm,.avi,.mp3,.m4a,.flac,.ogg,.opus,.wav,.srt,.vtt,.ass,.ssa"

CSS = """
#openLocal{display:grid;gap:8px;min-width:0;margin:0 0 var(--sc-space-sm,8px);padding:10px;border:1px solid var(--sc-border,#364454);border-radius:var(--r-md,14px);background:var(--card,transparent)}
#openLocal[hidden],#openLocal [hidden]{display:none}
/* One visible playback surface per destination; retain both engines and their state. */
/* !important: the shared entry-button rule is more specific and showed this switch on an idle pane (issue 10158). */
#openLocalViewSwitch{display:none!important;justify-self:start;min-height:44px}
#openLocalViewSwitch:has(+ #openLocal[data-view]:not([hidden])){display:inline-flex!important;align-items:center}
#playback>#openLocal[data-view=room]{display:none}
#playback:has(>#openLocal[data-view=local]:not([hidden]))>:is(.np-overview,.np-timeline,.np-control-deck,#livePlaybackExtras,#liveToneStrip,#transcriptLine,#transcriptProgress){display:none!important}
#playback:has(>#openLocal[data-view=local]:not([hidden]))>.room-heading>:not(h2){display:none!important}
#openLocalAudioPreview{display:none}
#openLocalStage[data-kind=audio] #openLocalAudioPreview{display:grid;place-content:center;justify-items:center;gap:var(--sc-space-sm);min-height:clamp(100px,24vw,240px);background:var(--media-surface);color:var(--text);border-radius:var(--sc-radius-sm);text-align:center}
#openLocalAudioPreview svg{width:clamp(36px,7vw,72px);height:auto;color:var(--accent)}
#openLocalAudioPreview strong{font-size:1.15rem}
#localFileRecovery{min-width:0;grid-column:1/-1;margin-block:var(--sc-space-sm,8px)}
#localFileRecovery>p{margin:0 0 var(--sc-space-sm,8px)}
#localFileRecovery #openLocal{margin:0}
#openLocal .open-local-head{display:flex;flex-wrap:wrap;align-items:center;gap:8px;min-width:0}
#openLocal .open-local-head button{flex:0 0 auto;min-height:44px;min-width:44px;padding:0 12px}
#openLocal .open-local-gap{flex:1 1 0;min-width:0}
#openLocalTitle{flex:1 1 8rem;min-width:0;margin:0;font-weight:700;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
#openLocal .open-local-badge{flex:0 0 auto;padding:2px var(--sc-space-sm);border-radius:var(--sc-radius-pill);border:1px solid var(--accent);font-size:.75rem;font-weight:650;white-space:nowrap}
#openLocalStage{display:flex;flex-direction:column;gap:8px;min-width:0;background:transparent}
#openLocalVideo{display:block;width:100%;max-height:min(56vh,560px);aspect-ratio:16/9;background:#000;border-radius:var(--sc-radius-sm,10px);cursor:pointer}
#openLocalStage[data-kind=audio] #openLocalVideo{aspect-ratio:auto;height:0;max-height:0}
#openLocalVideo::cue{font-size:clamp(1rem,2.6vw,1.6rem);background:rgba(0,0,0,.72);color:white}
#openLocalVideo[data-sub-size="small"]::cue{font-size:clamp(.8rem,1.8vw,1.2rem)}
#openLocalVideo[data-sub-size="large"]::cue{font-size:clamp(1.2rem,3.5vw,2.2rem)}
#openLocalVideo[data-sub-background="transparent"]::cue{background:transparent;text-shadow:0 1px 3px black,0 0 2px black}
#openLocalSmartSubs{margin-inline-start:auto}
#openLocalSubtitleDialog .subtitle-style-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,10rem),1fr));gap:var(--sc-space-sm)}
#openLocalSubtitleDialog .subtitle-style-grid label{display:grid;gap:var(--sc-space-xs)}
#openLocalStage:fullscreen{background:#000;padding:0;gap:0;justify-content:center}
#openLocalStage:fullscreen #openLocalVideo{flex:1 1 auto;min-height:0;max-height:none;aspect-ratio:auto;border-radius:0}
#openLocalStage:fullscreen #openLocalControls{flex:0 0 auto;background:rgba(12,16,22,.92);color:#fff;border:0;border-radius:0}
#openLocalControls{display:flex;flex-wrap:wrap;align-items:center;gap:8px;min-width:0;padding:8px;border:1px solid var(--sc-border,#364454);border-radius:var(--sc-radius-sm,10px)}
#openLocalControls button,#openLocalControls select{min-height:44px;min-width:44px;flex:0 0 auto;padding:0 12px}
#openLocalToggle{min-width:5.5rem}
#openLocalControls label{display:flex;align-items:center;gap:6px;margin:0;min-width:0}
#openLocal .open-local-timeline{display:flex;align-items:center;gap:8px;flex:1 1 100%;min-width:0}
#openLocalSeek{flex:1 1 auto;min-width:0;min-height:44px;margin:0;padding:0}
#openLocal output{font-variant-numeric:tabular-nums;min-width:4ch;text-align:center}
#openLocalVolume{width:clamp(80px,22vw,150px);min-height:44px;padding:0}
#openLocalSubs[aria-pressed=true]{outline:2px solid var(--accent);outline-offset:-2px}
#openLocalStatus{margin:0}
#openLocalStatus[data-tone=error]{color:var(--danger,#ff8a80);font-weight:650}
@media(max-width:520px){#openLocalControls{gap:6px;padding:6px}#openLocalVideo{max-height:48vh}#openLocal .open-local-gap{display:none}}

"""

HTML = f"""
<button id="openLocalViewSwitch" type="button" class="secondary" aria-controls="openLocal" title="Switch the visible playback controls without stopping either device">Show TV / speaker</button>
<div id="openLocal" role="region" hidden aria-labelledby="openLocalTitle">
<input id="openLocalFile" type="file" accept="{MEDIA_ACCEPT}" multiple hidden tabindex="-1" aria-hidden="true">
<input id="openLocalSubFile" type="file" accept=".srt,.vtt,.ass,.ssa,text/vtt" multiple hidden tabindex="-1" aria-hidden="true">
<div class="open-local-head"><h3 id="openLocalTitle" tabindex="-1">Playing on this device</h3><span class="open-local-badge" title="This file plays in your browser only. It is not uploaded and the TV is unchanged.">This device only</span>
<button id="openLocalAnother" type="button" class="secondary" title="Choose a different file from this device">Open another</button>
<button id="openLocalClose" type="button" class="secondary" aria-label="Close the local player" title="Close the local player. The file stays on this device.">Close</button></div>
<div id="openLocalStage" data-kind="video" tabindex="-1">
<div id="openLocalAudioPreview" role="img" aria-label="SmoothCast local audio preview">
<svg viewBox="0 0 64 64" fill="none" stroke="currentColor" stroke-width="4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" focusable="false"><path d="M25 47V14l29-6v32M25 24l29-6"/><ellipse cx="16" cy="48" rx="9" ry="6"/><ellipse cx="45" cy="41" rx="9" ry="6"/></svg><strong>SmoothCast</strong><span>Local audio · this device</span></div>
<video id="openLocalVideo" playsinline disableremoteplayback preload="metadata" aria-label="Local player on this device, not the television"></video>
<div id="openLocalControls" role="group" aria-label="Local player controls, TV unchanged">
<div class="open-local-timeline"><output id="openLocalElapsed" for="openLocalSeek" title="Position in this file">0:00</output><input id="openLocalSeek" type="range" min="0" max="1" step="0.1" value="0" disabled aria-label="Position in this file" title="Drag to any point in the file; playback continues from there"><output id="openLocalDuration" for="openLocalSeek" title="Length of this file">—</output></div>
<button id="openLocalToggle" data-entry-action="true" type="button" aria-label="Play" title="Play or pause here (Space or K)">Play</button>
<button id="openLocalBack" data-entry-action="true" type="button" class="secondary" aria-label="Back 10 seconds" title="Back 10 seconds (Left arrow)" disabled>−10s</button>
<button id="openLocalForward" data-entry-action="true" type="button" class="secondary" aria-label="Forward 10 seconds" title="Forward 10 seconds (Right arrow)" disabled>+10s</button>

<button id="openLocalFullscreen" data-entry-action="true" type="button" class="secondary" aria-pressed="false" title="Full screen (F or double-click the picture)">Full screen</button>
<span class="open-local-gap" aria-hidden="true"></span>
<button id="openLocalMute" data-entry-action="true" type="button" class="secondary" aria-pressed="false" title="Mute this device only (M)">Mute</button>
<label for="openLocalVolume">Volume <input id="openLocalVolume" type="range" min="0" max="100" step="1" value="100" title="Volume on this device only"></label>
<label for="openLocalRate">Speed <select id="openLocalRate" title="Playback speed on this device only"><option value="0.5">0.5×</option><option value="0.75">0.75×</option><option value="1" selected>1×</option><option value="1.25">1.25×</option><option value="1.5">1.5×</option><option value="2">2×</option></select></label>
<button id="openLocalSmartSubs" data-entry-action="true" type="button" class="secondary" aria-haspopup="dialog" aria-controls="openLocalSubtitleDialog" title="Manage captions on this device only" disabled>Smart Subtitles…</button>
</div>
<dialog id="openLocalSubtitleDialog" aria-labelledby="openLocalSubtitleHeading">
<h3 id="openLocalSubtitleHeading">Smart Subtitles</h3>
<p class="field-hint">This device only. A subtitle file in an old writing, or an .ass file, is read by the SmoothCast computer and not kept there; others never leave your browser.</p>
<div class="actions"><button id="openLocalSubs" data-entry-action="true" type="button" class="secondary" aria-pressed="false" title="Subtitles (C): add a subtitle file, then press again to switch between subtitles and off">Add subtitles…</button>
<button id="openLocalSubAdd" data-entry-action="true" type="button" class="secondary" title="Add another subtitle file (.srt, .vtt or .ass) from this device" hidden>Add subtitle file</button></div>
<div class="subtitle-style-grid"><label for="openLocalSubPosition">Position<select id="openLocalSubPosition"><option value="original">Original</option><option value="top">Top</option><option value="bottom">Bottom</option></select></label>
<label for="openLocalSubSize">Size<select id="openLocalSubSize"><option value="small">Small</option><option value="normal" selected>Normal</option><option value="large">Large</option></select></label>
<label for="openLocalSubBackground">Background<select id="openLocalSubBackground"><option value="shaded">Shaded</option><option value="transparent">Transparent</option></select></label></div>
{portal_caption_tools.html("openLocal")}
<p id="openLocalSubtitleStatus" class="field-hint" role="status" aria-live="polite"></p>
<p class="field-hint">Appearance changes are live on this device and do not alter the file. Burn-in and automatic speech transcription are not available here yet.</p>
<form method="dialog"><button type="submit" class="secondary">Done</button></form>
</dialog>
</div>
<p id="openLocalStatus" class="field-hint" role="status" aria-live="polite"></p>
</div>
"""

# Pure helpers: no DOM, no network. Evaluated on their own by the tests.
HELPERS = r"""
const OpenLocalHelpers=(function(){
"use strict";
const MEDIA_EXT=new Set(["mkv","mp4","m4v","mov","webm","avi","mp3","m4a","flac","ogg","oga","ogv","opus","wav","aac"]);
const AUDIO_EXT=new Set(["mp3","m4a","flac","ogg","oga","opus","wav","aac"]);
const SUB_EXT=new Set(["srt","vtt","ass","ssa"]);
const MAX_SUB_BYTES=5*1024*1024,MAX_SUBS=8;
function ext(name){const m=/\.([A-Za-z0-9]{1,5})$/.exec(String(name||""));return m?m[1].toLowerCase():""}
function stem(name){return String(name||"").replace(/\.[A-Za-z0-9]{1,5}$/,"")}
function isSubtitle(file){return SUB_EXT.has(ext(file&&file.name))}
function isMedia(file){
  if(!file||isSubtitle(file))return false;
  const type=String(file.type||"");
  return type.startsWith("video/")||type.startsWith("audio/")||MEDIA_EXT.has(ext(file.name));
}
function kindOf(file){
  const type=String(file&&file.type||"");
  if(type.startsWith("audio/"))return "audio";
  if(type.startsWith("video/"))return "video";
  return AUDIO_EXT.has(ext(file&&file.name))?"audio":"video";
}
// One selection may hold a film and its subtitle files: the first playable file is the
// media; subtitles named after it come first, the rest keep the order they were chosen in.
function sortFiles(list){
  const files=Array.from(list||[]),media=files.find(isMedia)||null;
  let subtitles=files.filter(isSubtitle);
  if(media){
    const base=stem(media.name).toLowerCase();
    const own=subtitles.filter(f=>stem(f.name).toLowerCase().startsWith(base));
    subtitles=own.concat(subtitles.filter(f=>!own.includes(f)));
  }
  const tooMany=subtitles.length>MAX_SUBS;
  return {media,subtitles:subtitles.slice(0,MAX_SUBS),tooMany,
          ignored:files.filter(f=>f!==media&&!isSubtitle(f)).length};
}
function languageOf(name,mediaName){
  let rest=stem(name);
  const base=stem(mediaName||"");
  if(base&&rest.toLowerCase().startsWith(base.toLowerCase()))rest=rest.slice(base.length);
  const m=/(?:^|[._\- ])([A-Za-z]{2,3})(?:[._\- ](?:forced|sdh|cc|hi))?$/.exec(rest);
  return m?m[1].toLowerCase():"";
}
function subtitleLabel(name,mediaName,index,displayName){
  const code=languageOf(name,mediaName);
  let label="";
  if(code&&typeof displayName==="function"){try{label=displayName(code)||""}catch(_){label=""}}
  if(label&&label.toLowerCase()===code)label="";
  if(!label)label="Subtitles "+(index+1);
  if(/[._\- ]forced$/i.test(stem(name)))label+=" (forced)";
  if(/[._\- ](sdh|cc|hi)$/i.test(stem(name)))label+=" (SDH)";
  return label.slice(0,60);
}
// SRT and WebVTT differ in the header, the cue numbers and the decimal comma. Anything
// that has no valid cue timing is refused, never guessed.
const TIMING=/^\s*(?:(\d{1,3}):)?(\d{1,2}):(\d{2})[.,](\d{1,3})\s+-->\s+(?:(\d{1,3}):)?(\d{1,2}):(\d{2})[.,](\d{1,3})(.*)$/;
function stamp(h,m,s,ms){return String(h||"0").padStart(2,"0")+":"+String(m).padStart(2,"0")+":"+s+"."+String(ms).padEnd(3,"0")}
// A browser silently drops a cue with minutes or seconds past 59 or an end that is not after
// its start; accept only cues it will show, so the cue count never overstates what appears.
function seconds(h,m,s,ms){return Number(h||0)*3600+Number(m)*60+Number(s)+Number("0."+ms)}
function showable(t){
  if(Number(t[2])>59||Number(t[3])>59||Number(t[6])>59||Number(t[7])>59)return false;
  return seconds(t[5],t[6],t[7],t[8])>seconds(t[1],t[2],t[3],t[4]);
}
// A local-only subtitle offset (seconds, positive = later). It is clamped, applied to the
// cue times of one track at load, and never sent to the receiver. Cues that end at or
// before 0 after a negative shift are dropped; a start before 0 is clamped to 0.
const OFFSET_MAX=600;
function clampOffset(value){
  const n=Number(value);
  return Number.isFinite(n)?Math.round(Math.max(-OFFSET_MAX,Math.min(OFFSET_MAX,n))*1000)/1000:0;
}
function shifted(h,m,s,ms,offsetMs){
  return Math.max(0,Math.round(seconds(h,m,s,ms)*1000)+offsetMs);
}
function stampMs(total){
  const h=Math.floor(total/3600000),m=Math.floor(total%3600000/60000),s=Math.floor(total%60000/1000);
  return stamp(h,m,String(s).padStart(2,"0"),String(total%1000).padStart(3,"0"));
}
function toVtt(text,offset){
  const offsetMs=Math.round(clampOffset(offset)*1000);
  const lines=String(text||"").replace(/^﻿/,"").replace(/\r\n?/g,"\n").split("\n");
  const out=["WEBVTT",""];
  let cues=0,inCue=false,start=0;
  if(/^WEBVTT/.test(lines[0]||"")){start=1;while(start<lines.length&&lines[start].trim()!=="")start++}
  for(let i=start;i<lines.length;i++){
    const line=lines[i],timing=TIMING.exec(line);
    if(timing){
      if(!showable(timing)){if(inCue&&out[out.length-1]!=="")out.push("");inCue=false;continue}
      // VTT cue settings survive; SRT position tags ("X1:.. Y1:..") are dropped.
      const from=shifted(timing[1],timing[2],timing[3],timing[4],offsetMs);
      const to=shifted(timing[5],timing[6],timing[7],timing[8],offsetMs);
      if(to<=from){if(inCue&&out[out.length-1]!=="")out.push("");inCue=false;continue}
      const settings=/\b(?:line|position|size|align|vertical|region):/.test(timing[9])?" "+timing[9].trim():"";
      if(out[out.length-1]!=="")out.push("");
      out.push(stampMs(from)+" --> "+stampMs(to)+settings);
      cues++;inCue=true;continue;
    }
    if(line.trim()===""){if(inCue){out.push("");inCue=false}continue}
    if(!inCue)continue;                          // cue numbers, NOTE and STYLE blocks
    out.push(line.replace(/\{\\an?\d+\}/g,"").replace(/-->/g,"→"));
  }
  if(!cues)return null;
  return out.join("\n").replace(/\n+$/,"")+"\n";
}
// Text in Unicode, or null: an old writing is not guessed here, the room's computer recognises it.
function unicode(buffer){
  const bytes=new Uint8Array(buffer);
  if(bytes.length>=2&&(bytes[0]===0xFF&&bytes[1]===0xFE||bytes[0]===0xFE&&bytes[1]===0xFF))
    return new TextDecoder(bytes[0]===0xFF?"utf-16le":"utf-16be").decode(bytes);
  try{return new TextDecoder("utf-8",{fatal:true}).decode(bytes)}
  catch(_){return null}
}
function clock(seconds){
  if(!Number.isFinite(seconds)||seconds<0)return "0:00";
  const total=Math.floor(seconds),h=Math.floor(total/3600),m=Math.floor(total%3600/60),s=total%60;
  return (h?h+":"+String(m).padStart(2,"0"):String(m))+":"+String(s).padStart(2,"0");
}
function spoken(seconds){
  if(!Number.isFinite(seconds)||seconds<0)return "0 seconds";
  const total=Math.floor(seconds),h=Math.floor(total/3600),m=Math.floor(total%3600/60),s=total%60;
  const part=(n,word)=>n?n+" "+word+(n===1?"":"s"):"";
  return [part(h,"hour"),part(m,"minute"),part(s,"second")].filter(Boolean).join(" ")||"0 seconds";
}
// Off -> first -> ... -> last -> Off. ``current`` is -1 when subtitles are off.
function captionAppearance(position,size,background){
  return {position:["top","bottom"].includes(position)?position:"original",
    size:["small","large"].includes(size)?size:"normal",
    background:background==="transparent"?"transparent":"shaded"};
}
// Only active cues need updating. Preserve authored placement when Original is selected.
function positionCue(cue,position,originals){
  if(!cue||typeof cue.snapToLines!=="boolean"||!["top","bottom","original"].includes(position))return;
  // Unsupported native cue types must not disrupt playback.
  try{
    if(position==="original"){
      const original=originals.get(cue);
      if(original){cue.snapToLines=original.snapToLines;cue.line=original.line;originals.delete(cue)}
    }else{
      if(!originals.has(cue))originals.set(cue,{snapToLines:cue.snapToLines,line:cue.line});
      const line=position==="top"?0:-1;
      if(!cue.snapToLines)cue.snapToLines=true;
      if(cue.line!==line)cue.line=line;
    }
  }catch(_){}
}
function nextSubtitle(current,count){
  if(!(count>0))return -1;
  return current+1>=count?-1:Math.max(-1,current)+1;
}
function resumeKey(file){
  const text=[file.name,file.size,file.lastModified].join("|");
  let hash=2166136261;
  for(let i=0;i<text.length;i++){hash^=text.charCodeAt(i);hash=Math.imul(hash,16777619)}
  return (hash>>>0).toString(36)+"-"+Number(file.size||0).toString(36);
}
// Resume only where it helps: not in the first seconds, not in the closing credits.
function resumeAt(saved,duration){
  if(!Number.isFinite(saved)||!Number.isFinite(duration)||duration<60)return 0;
  return saved>=10&&saved<=duration-15?saved:0;
}
// Move the existing player, never reconstruct it or assign its media source.
function movePlayer(parent,player,before=null){
  if(typeof parent.moveBefore==="function"){
    try{parent.moveBefore(player,before);return}catch(_){}
  }
  // Older browsers lack atomic DOM moves. Reinsert synchronously in this
  // document; do not call load(), pause() or play() as part of relocation.
  parent.insertBefore(player,before);
}
return {isMedia,isSubtitle,kindOf,sortFiles,languageOf,subtitleLabel,toVtt,clampOffset,OFFSET_MAX,unicode,clock,spoken,
        nextSubtitle,captionAppearance,positionCue,resumeKey,resumeAt,movePlayer,MAX_SUB_BYTES,MAX_SUBS};
})();
"""

SCRIPT = r"""
(function(){
"use strict";
const H=OpenLocalHelpers,$=id=>document.getElementById(id);
const open=$("openLocalNow"),input=$("openLocalFile"),subInput=$("openLocalSubFile"),root=$("openLocal"),
      stage=$("openLocalStage"),video=$("openLocalVideo"),title=$("openLocalTitle"),status=$("openLocalStatus"),
      toggle=$("openLocalToggle"),back=$("openLocalBack"),forward=$("openLocalForward"),seek=$("openLocalSeek"),
      elapsed=$("openLocalElapsed"),length=$("openLocalDuration"),subs=$("openLocalSubs"),subAdd=$("openLocalSubAdd"),
      full=$("openLocalFullscreen"),mute=$("openLocalMute"),volume=$("openLocalVolume"),rate=$("openLocalRate"),
      another=$("openLocalAnother"),close=$("openLocalClose");
if(!open||!root||!video)return;
const smart=$("openLocalSmartSubs"),subDialog=$("openLocalSubtitleDialog"),subPosition=$("openLocalSubPosition"),
      subSize=$("openLocalSubSize"),subBackground=$("openLocalSubBackground"),subStatus=$("openLocalSubtitleStatus");
const cueOriginals=new WeakMap(),styledTracks=new WeakSet();
const recovery=$("localFileRecovery"),viewSwitch=$("openLocalViewSwitch");
function selectView(view){
  root.dataset.view=view;
  if(viewSwitch)viewSwitch.textContent=view==="local"?"Show TV / speaker":"Show local file";
}
viewSwitch?.addEventListener("click",()=>selectView(root.dataset.view==="local"?"room":"local"));
let originalSlot=null;
function relocate(parent,before=null){
  const focused=root.contains(document.activeElement)?document.activeElement:null;
  H.movePlayer(parent,root,before);
  if(focused&&document.activeElement!==focused){
    try{focused.focus({preventScroll:true})}catch(_){}
  }
}
// Room access can expire while the browser owns a private file. The room's
// authenticated UI remains hidden; only the existing local player is parked.
window.scParkOpenLocal=()=>{
  if(!recovery||root.hidden||!video.getAttribute("src")?.startsWith("blob:"))return false;
  if(root.parentNode!==recovery){
    originalSlot={parent:root.parentNode,before:root.nextSibling};
    recovery.hidden=false;
    relocate(recovery);
  }
  return true;
};
window.scRestoreOpenLocal=()=>{
  if(!originalSlot)return false;
  const {parent,before}=originalSlot;
  relocate(parent,before?.parentNode===parent?before:null);
  originalSlot=null;recovery.hidden=true;
  return true;
};
const RESUME_STORE="sc-open-local-resume",RESUME_MAX=24;
let file=null,url="",kind="video",scrubbing=false,failed=false,epoch=0,savedAt=0,resumed=false,chosen=null;
const set=(element,property,value)=>{if(element[property]!==value)element[property]=value};
function note(text,tone){
  if(status.textContent!==text)status.textContent=text;
  if(subDialog.open&&subStatus.textContent!==text)subStatus.textContent=text;
  if(tone)status.dataset.tone=tone;else delete status.dataset.tone;
}
function loaded(){return !!file&&!failed&&video.hasAttribute("src")}
function seekable(){return loaded()&&video.readyState>=1&&Number.isFinite(video.duration)&&video.duration>0}
function displayName(code){
  try{return new Intl.DisplayNames([navigator.language||"en"],{type:"language"}).of(code)}catch(_){return ""}
}
function captionTracks(){
  return Array.from(video.textTracks||[]).filter(t=>t.kind==="subtitles"||t.kind==="captions");
}
function activeSubtitle(){return chosen?captionTracks().indexOf(chosen):-1}
// Exactly the chosen track shows. A browser's own track selection may switch others on
// as they load; two sets of subtitles must never overlap.
function applyCaptionAppearance(){
  const style=H.captionAppearance(subPosition.value,subSize.value,subBackground.value);
  video.dataset.subSize=style.size;video.dataset.subBackground=style.background;
  if(chosen){
    for(const cue of Array.from(chosen.activeCues||[])){
      H.positionCue(cue,style.position,cueOriginals);
    }
  }
}
function enforceSubtitles(){
  const tracks=captionTracks();
  if(chosen&&!tracks.includes(chosen))chosen=null;
  for(const track of tracks){
    const want=track===chosen?"showing":"disabled";
    if(track.mode!==want)track.mode=want;
    if(!styledTracks.has(track)){
      styledTracks.add(track);
      track.addEventListener("cuechange",()=>{if(track===chosen)applyCaptionAppearance()});
    }
  }
  applyCaptionAppearance();
}
function fullscreenElement(){return document.fullscreenElement||document.webkitFullscreenElement||null}
function canFullscreen(){
  return kind==="video"&&!!(stage.requestFullscreen||stage.webkitRequestFullscreen||video.webkitEnterFullscreen);
}
function sync(){
  const ready=seekable(),duration=ready?video.duration:0,now=ready?Math.min(video.currentTime,duration):0;
  set(seek,"disabled",!ready);set(back,"disabled",!ready);set(forward,"disabled",!ready);
  set(toggle,"disabled",!loaded());
  if(ready){
    set(seek,"max",String(duration));
    if(!scrubbing)set(seek,"value",String(now));
    const shown=scrubbing?Number(seek.value):now;
    set(elapsed,"textContent",H.clock(shown));set(length,"textContent",H.clock(duration));
    seek.setAttribute("aria-valuetext",H.spoken(shown)+" of "+H.spoken(duration));
  }else{
    set(seek,"value","0");set(elapsed,"textContent","0:00");set(length,"textContent","—");
    seek.removeAttribute("aria-valuetext");
  }
  const playing=loaded()&&!video.paused&&!video.ended;
  set(toggle,"textContent",playing?"Pause":video.ended?"Replay":"Play");
  toggle.setAttribute("aria-label",playing?"Pause":video.ended?"Replay from the start":"Play");
  const tracks=captionTracks(),active=chosen?tracks.indexOf(chosen):-1;
  set(subs,"disabled",!loaded());set(smart,"disabled",!loaded());
  set(subs,"textContent",!tracks.length?"Add subtitles…":active<0?"Subtitles: Off":"Subtitles: "+(tracks[active].label||"On"));
  subs.setAttribute("aria-pressed",String(active>=0));
  subs.setAttribute("aria-label",!tracks.length?"Add a subtitle file from this device"
    :active<0?"Subtitles off. Press to show "+(tracks[0].label||"subtitles")
    :"Showing "+(tracks[active].label||"subtitles")+". Press for "+(tracks[active+1]?tracks[active+1].label||"the next subtitles":"subtitles off"));
  set(subAdd,"hidden",!loaded()||!tracks.length||tracks.length>=H.MAX_SUBS);
  const isFull=fullscreenElement()===stage;
  set(full,"hidden",!canFullscreen());set(full,"disabled",!loaded());
  set(full,"textContent",isFull?"Exit full screen":"Full screen");
  full.setAttribute("aria-pressed",String(isFull));
  set(mute,"textContent",video.muted?"Unmute":"Mute");mute.setAttribute("aria-pressed",String(video.muted));
  if(document.activeElement!==volume)set(volume,"value",String(Math.round(video.volume*100)));
  volume.setAttribute("aria-valuetext",Math.round(video.volume*100)+"%");
  const speed=String(video.playbackRate);
  if(Array.from(rate.options).some(o=>o.value===speed))set(rate,"value",speed);
}
function readResume(){
  try{const data=JSON.parse(localStorage.getItem(RESUME_STORE)||"{}");return data&&typeof data==="object"&&!Array.isArray(data)?data:{}}
  catch(_){return {}}
}
function saveResume(force){
  if(!seekable()||!file)return;
  const now=Date.now();
  if(!force&&now-savedAt<5000)return;
  savedAt=now;
  try{
    const data=readResume(),key=H.resumeKey(file);
    delete data[key];
    if(!video.ended&&H.resumeAt(video.currentTime,video.duration))data[key]=Math.floor(video.currentTime);
    const keys=Object.keys(data);
    for(const old of keys.slice(0,Math.max(0,keys.length-RESUME_MAX)))delete data[old];
    localStorage.setItem(RESUME_STORE,JSON.stringify(data));
  }catch(_){}
}
const tools=CaptionTools.create(video,"openLocal",text=>{if(text)note(text)});
function dropTracks(){tools.clear();chosen=null}
function release(){
  saveResume(true);epoch++;
  if(subDialog.open)subDialog.close();
  if(fullscreenElement()===stage)void (document.exitFullscreen||document.webkitExitFullscreen)?.call(document)?.catch?.(()=>{});
  video.pause();dropTracks();
  if(video.hasAttribute("src")){video.removeAttribute("src");video.load()}
  if(url)URL.revokeObjectURL(url);
  url="";file=null;failed=false;scrubbing=false;resumed=false;
}
function shut(){
  release();set(root,"hidden",true);delete root.dataset.view;note("");sync();
  open.setAttribute("aria-expanded","false");
  const parked=window.scRestoreOpenLocal();
  window.dispatchEvent(new Event("sc-open-local-change"));
  try{(parked?$("name"):open)?.focus({preventScroll:true})}catch(_){}
}
function showSubtitle(index){
  chosen=captionTracks()[index]||null;
  enforceSubtitles();sync();
}
function cycleSubtitles(){
  if(!loaded())return;
  const tracks=captionTracks();
  if(!tracks.length){subInput.value="";subInput.click();return}
  const next=H.nextSubtitle(activeSubtitle(),tracks.length);
  showSubtitle(next);
  note(next<0?"Subtitles off.":"Subtitles: "+(tracks[next].label||"on")+".");
}
async function addSubtitles(files,show){
  const visit=epoch,owner=file;
  if(!owner||!files.length)return 0;
  let added=0,refused=0,why="";
  const token=typeof csrf==="string"?csrf:"";
  for(const item of files){
    if(video.querySelectorAll("track").length>=H.MAX_SUBS){refused++;continue}
    if(!H.isSubtitle(item)||item.size>H.MAX_SUB_BYTES){refused++;continue}
    let text=null;
    try{text=await CaptionTools.read(item,token)}catch(err){why=err.message}
    if(visit!==epoch||file!==owner)return added;
    if(!text||video.querySelectorAll("track").length>=H.MAX_SUBS){refused++;continue}
    const index=video.querySelectorAll("track").length;
    tools.add({label:H.subtitleLabel(item.name,owner.name,index,displayName),language:H.languageOf(item.name,owner.name),
      text,lettered:true,load:code=>CaptionTools.read(item,typeof csrf==="string"?csrf:"",code)});
    enforceSubtitles();
    added++;
  }
  if(added&&show){
    const tracks=captionTracks(),first=tracks.length-added;
    const mine=(navigator.language||"").slice(0,2).toLowerCase();
    let pick=first;
    for(let i=first;i<tracks.length;i++)if(mine&&(tracks[i].language||"").toLowerCase().startsWith(mine)){pick=i;break}
    showSubtitle(pick);
    note("Subtitles: "+(tracks[pick].label||"on")+(refused?" · "+refused+" subtitle file"+(refused===1?" was":"s were")+" not readable.":"."));
  }else if(refused&&!added){
    note(why||"That subtitle file could not be read. Choose an .srt, .vtt or .ass file under 5 MB.","error");
  }
  sync();
  return added;
}
function stopQueuePreview(){
  const other=$("localPreviewStop");
  if(other&&!other.hidden)other.click();
}
async function start(next,subtitles){
  release();
  const token=epoch;
  file=next;kind=H.kindOf(next);failed=false;
  stage.dataset.kind=kind;
  set(title,"textContent",next.name||"Local file");title.title=next.name||"";
  set(root,"hidden",false);selectView("local");open.setAttribute("aria-expanded","true");
  stopQueuePreview();
  url=URL.createObjectURL(next);
  video.playbackRate=1;video.defaultPlaybackRate=1;
  video.src=url;
  window.dispatchEvent(new Event("sc-open-local-change"));
  note("Opening on this device…");sync();
  try{root.scrollIntoView({block:"nearest",behavior:matchMedia("(prefers-reduced-motion: reduce)").matches?"auto":"smooth"})}catch(_){}
  try{toggle.focus({preventScroll:true})}catch(_){}
  if(subtitles.length)void addSubtitles(subtitles,true);
  try{await video.play()}
  catch(err){if(token===epoch&&!failed&&video.paused)note("Ready. Press Play to begin on this device.")}
}
function choose(list){
  const sorted=H.sortFiles(list);
  if(!sorted.media){
    if(sorted.subtitles.length&&loaded()){void addSubtitles(sorted.subtitles,true);return}
    if(!root.hidden||list.length)note(sorted.subtitles.length?"Choose the video or audio file first, then add its subtitles."
      :"That file is not a video or audio file this device can open.","error");
    if(root.hidden&&list.length){set(root,"hidden",false);stage.hidden=true}
    return;
  }
  stage.hidden=false;
  void start(sorted.media,sorted.subtitles);
}
open.setAttribute("aria-expanded","false");
open.addEventListener("click",()=>{input.value="";input.click()});
another.addEventListener("click",()=>{input.value="";input.click()});
input.addEventListener("change",()=>choose(Array.from(input.files||[])));
subInput.addEventListener("change",()=>{void addSubtitles(Array.from(subInput.files||[]),true)});
subAdd.addEventListener("click",()=>{subInput.value="";subInput.click()});
subs.addEventListener("click",cycleSubtitles);
smart.addEventListener("click",()=>{if(loaded()){subStatus.textContent="";subDialog.showModal()}});
for(const control of [subPosition,subSize,subBackground])control.addEventListener("change",applyCaptionAppearance);
close.addEventListener("click",shut);
function togglePlay(){
  if(!loaded())return;
  if(video.ended){try{video.currentTime=0}catch(_){}}
  if(video.paused)void video.play().catch(()=>note("This device would not start playback. Press Play again."));
  else video.pause();
}
function seekTo(seconds){
  if(!seekable()||!Number.isFinite(seconds))return;
  try{video.currentTime=Math.max(0,Math.min(video.duration,seconds))}catch(_){}
  sync();
}
function toggleFullscreen(){
  if(!loaded()||!canFullscreen())return;
  if(fullscreenElement()===stage){void (document.exitFullscreen||document.webkitExitFullscreen).call(document)?.catch?.(()=>{});return}
  const enter=stage.requestFullscreen||stage.webkitRequestFullscreen;
  if(enter){
    const result=enter.call(stage);
    if(result&&result.catch)result.catch(()=>note("Full screen was blocked by this browser. Try the button again."));
  }else if(video.webkitEnterFullscreen){try{video.webkitEnterFullscreen()}catch(_){note("Full screen is not available here.")}}
}
toggle.addEventListener("click",togglePlay);
video.addEventListener("click",togglePlay);
video.addEventListener("dblclick",toggleFullscreen);
back.addEventListener("click",()=>seekTo(video.currentTime-10));
forward.addEventListener("click",()=>seekTo(video.currentTime+10));
full.addEventListener("click",toggleFullscreen);
mute.addEventListener("click",()=>{video.muted=!video.muted;sync()});
volume.addEventListener("input",()=>{
  const value=Number(volume.value);
  if(Number.isFinite(value)&&value>=0&&value<=100){video.volume=value/100;if(value>0&&video.muted)video.muted=false}
  sync();
});
rate.addEventListener("change",()=>{
  const value=Number(rate.value);
  if(value>=.5&&value<=2){video.defaultPlaybackRate=value;video.playbackRate=value}
  sync();
});
// Scrubbing: the picture follows the thumb while it moves, and playback continues from
// wherever it is released. The clock never drags the thumb back during a drag.
const beginScrub=()=>{if(seekable())scrubbing=true};
const endScrub=()=>{if(!scrubbing)return;scrubbing=false;seekTo(Number(seek.value))};
seek.addEventListener("pointerdown",beginScrub);
seek.addEventListener("input",()=>{
  if(!seekable())return;
  const target=Number(seek.value);
  if(Number.isFinite(target)){try{video.currentTime=Math.max(0,Math.min(video.duration,target))}catch(_){}}
  sync();
});
seek.addEventListener("change",()=>{scrubbing=false;seekTo(Number(seek.value))});
for(const name of ["pointerup","pointercancel","blur"])seek.addEventListener(name,endScrub);
for(const name of ["play","playing","pause","ended","timeupdate","durationchange","seeked","volumechange","ratechange","loadedmetadata","emptied"])
  video.addEventListener(name,sync);
video.addEventListener("timeupdate",()=>saveResume(false));
video.addEventListener("pause",()=>saveResume(true));
video.addEventListener("loadedmetadata",()=>{
  if(!file||resumed)return;
  resumed=true;
  if(kind==="video"&&!(video.videoWidth>0)){kind="audio";stage.dataset.kind="audio"}
  const at=H.resumeAt(Number(readResume()[H.resumeKey(file)]),video.duration);
  if(at){seekTo(at);note("Resumed at "+H.clock(at)+" · on this device only. Drag the bar to start again from anywhere.")}
  else note(kind==="audio"?"Playing on this device only · nothing is uploaded.":"Playing on this device only · nothing is uploaded and the TV is unchanged.");
  sync();
});
video.addEventListener("ended",()=>{saveResume(true);note("Finished. Press Replay, or open another file.")});
video.addEventListener("error",()=>{
  if(!file||!video.hasAttribute("src"))return;
  failed=true;
  note("This browser cannot play “"+(file.name||"this file")+"” on this device. Use “Choose a file to cast” to play it on the TV instead.","error");
  sync();
});
for(const name of ["fullscreenchange","webkitfullscreenchange"])document.addEventListener(name,sync);
if(video.textTracks){for(const name of ["addtrack","removetrack","change"])video.textTracks.addEventListener(name,()=>{enforceSubtitles();sync()})}
// One local player at a time: starting the queue's own local preview pauses this one.
const preview=$("localPreviewVideo");
if(preview)preview.addEventListener("play",()=>{if(loaded()&&!video.paused)video.pause()});
root.addEventListener("keydown",event=>{
  if(!loaded()||subDialog.open||event.defaultPrevented||event.isComposing||event.ctrlKey||event.metaKey||event.altKey)return;
  const target=event.target,tag=target&&target.tagName,key=event.key.length===1?event.key.toLowerCase():event.key;
  if(tag==="SELECT"||tag==="INPUT"&&target!==seek)return;
  if(tag==="INPUT"&&["ArrowLeft","ArrowRight","ArrowUp","ArrowDown","Home","End","PageUp","PageDown"].includes(key))return;
  if(tag==="BUTTON"&&(key===" "||key==="Enter"))return;
  if(key===" "||key==="k"){if(!event.repeat)togglePlay()}
  else if(key==="ArrowLeft")seekTo(video.currentTime-10);
  else if(key==="ArrowRight")seekTo(video.currentTime+10);
  else if(key==="f"){if(!event.repeat)toggleFullscreen()}
  else if(key==="m"){if(!event.repeat){video.muted=!video.muted;sync()}}
  else if(key==="c"){if(!event.repeat)cycleSubtitles()}
  else if(/^[0-9]$/.test(key)&&!event.shiftKey){if(seekable())seekTo(video.duration*Number(key)/10)}
  else return;
  event.preventDefault();
});
window.addEventListener("pagehide",()=>{saveResume(true)});
sync();
})();
"""


def panel_html() -> str:
    return (f"<style>{CSS}</style>{HTML}"
            f'<script type="text/javascript">{HELPERS}{portal_caption_tools.JS}{SCRIPT}</script>')
