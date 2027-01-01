"""Independent native browser preview; no room transport actions (#4420)."""
from __future__ import annotations

import portal_caption_tools
import portal_local_audio

CSS = """
/* Local queue selection changes presentation, not room or receiver authority. */
#localPreviewViewSwitch{justify-self:start;min-height:44px}
#localPreviewViewSwitch[hidden],#localPreview[data-view=room],#localPreviewTitle[hidden],#localPreviewAudioCard[hidden]{display:none!important}
#playback:has(#localPreview[data-view=local]:not([hidden]))>:is(.np-overview,.np-timeline,.np-control-deck,#liveToneStrip,#transcriptLine,#transcriptProgress){display:none!important}
#playback:has(#localPreview[data-view=local]:not([hidden]))>.room-heading>:not(h2){display:none!important}
#playback:has(#localPreview[data-view=local]:not([hidden])) #livePlaybackExtras>:is(#npFine,#nowMore){display:none!important}
#localPreviewTitle{margin:0;overflow-wrap:anywhere}
#localPreviewAudioCard{display:grid;place-content:center;justify-items:center;gap:var(--sc-space-sm);min-height:clamp(100px,24vw,240px);background:var(--media-surface);color:var(--text);border-radius:var(--sc-radius-sm);text-align:center}
#localPreviewAudioCard strong{font-size:1.15rem}
#localPreview[data-kind=audio] #localPreviewVideo{aspect-ratio:auto;height:72px}
#localPreview{grid-column:1/-1;min-width:0;display:grid;gap:8px}
#localPreview[hidden],#localPreviewVideo[hidden],#localPreviewStop[hidden],#localPreviewPlay[hidden]{display:none}
#localPreview:not([open])>:is(.local-preview-status,#localPreviewControls,#localPreviewStage,#localPreviewTitle,#localPreviewAudioCard){display:none}
#localPreview>summary{display:list-item;cursor:pointer;font-weight:650;padding:var(--sc-space-xs) 0;min-height:44px;align-content:center;list-style:revert}
#localPreview:not([open]){gap:0}
#localPreview>summary:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
#localPreview .local-preview-status{display:flex;flex-wrap:wrap;align-items:center;gap:var(--sc-space-xs)}
#localPreview .local-preview-status button,#localPreviewChooser button,#localPreviewChooser select{min-height:44px}
#localPreviewChooser:not([open]){display:none!important}
#localPreviewChooser{width:min(92vw,38rem);max-width:calc(100% - 2rem);max-height:calc(100dvh - 2rem);overflow:auto;padding:var(--sc-space-lg);box-sizing:border-box;background:var(--card);color:var(--text);border:var(--hair);border-radius:var(--sc-radius-md)}
#localPreviewChooser::backdrop{background:var(--scrim)}
#localPreviewChooser h3{margin:0 0 var(--sc-space-sm)}
#localPreviewChooser select{width:100%;min-width:0;margin:0}
#localPreviewChooser .local-choice-actions{display:flex;flex-wrap:wrap;gap:var(--sc-space-sm);margin-top:var(--sc-space-sm)}
#localPreviewChooser .local-choice-actions button{flex:1 1 8rem;min-width:0;white-space:normal}
#localPreviewChooser .local-choice-actions button[hidden]{display:none}
#localPreviewChooser #localPreviewChooserCancel{flex:0 1 auto}

#localPreviewControls{display:flex;flex-wrap:wrap;align-items:center;gap:var(--sc-space-sm);padding:8px;border:1px solid var(--border);border-radius:var(--sc-radius-sm)}
#localPreviewControls[hidden]{display:none}
#localPreviewSmartSubs{margin-inline-start:auto}
#localPreviewVideo::cue{font-size:clamp(1rem,2.6vw,1.6rem);background:rgba(0,0,0,.72);color:white}
#localPreviewVideo[data-sub-size="small"]::cue{font-size:clamp(.8rem,1.8vw,1.2rem)}
#localPreviewVideo[data-sub-size="large"]::cue{font-size:clamp(1.2rem,3.5vw,2.2rem)}
#localPreviewVideo[data-sub-background="transparent"]::cue{background:transparent;text-shadow:0 1px 3px black,0 0 2px black}
#localPreviewSubtitleDialog .subtitle-style-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,10rem),1fr));gap:var(--sc-space-sm)}
#localPreviewSubtitleDialog .subtitle-style-grid label{display:grid;gap:var(--sc-space-xs)}
#localPreviewAudioRow[hidden]{display:none}
#localPreviewAudio{max-width:min(100%,20rem);min-width:0}
#localPreviewControls button,#localPreviewControls select,#localPreviewControls input{min-height:44px}
#localPreviewControls label{display:flex;align-items:center;gap:6px;min-width:0}
#localPreviewControls input[type=range]{width:clamp(80px,22vw,150px)}
#localPreviewControls output{min-width:3ch;font-variant-numeric:tabular-nums}
#localPreviewControls .local-preview-hint{flex-basis:100%;margin:0;font-size:.8rem}
#localPreviewPlaylist{flex:0 1 auto;display:flex;flex-wrap:wrap;align-items:center;gap:8px;min-width:0}
#localPreviewControls label{margin:0;max-width:100%}
#localPlaybackOptions{flex:1 1 100%;min-width:0;border-top:1px solid var(--border)}
#localPlaybackOptions>summary{cursor:pointer;min-height:44px;font-weight:650;line-height:28px;padding:8px 0}
#localPlaybackOptions .local-options-grid{display:flex;flex-wrap:wrap;align-items:center;gap:8px;min-width:0}
#localPlaybackOptions input[type=checkbox]{min-height:0;width:18px;height:18px}
#localPlaybackOptions label{min-height:44px}
#localPicture{flex-basis:100%;min-width:0}
#localPicture[hidden]{display:none}
#localPicture summary{cursor:pointer;font-weight:700;padding:8px 0;min-height:44px;line-height:28px;display:list-item}
#localPicture .picture-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,220px),1fr));gap:8px;align-items:center}
#localPicture .picture-grid label{display:grid;grid-template-columns:minmax(0,1fr) auto;gap:4px;align-items:center}
#localPicture .picture-grid input[type=range]{grid-column:1/-1;width:100%;margin:0}
#localPicture .picture-grid select{max-width:100%;min-width:0;grid-column:1/-1}
#localPicture .picture-grid output{text-align:right}
#localPictureReset{justify-self:start}
#localPreviewVideo[data-fit="cover"]{object-fit:cover}
#localPreviewVideo[data-fit="fill"]{object-fit:fill}
#localPreviewVideo[data-aspect="4:3"]{aspect-ratio:4/3}
#localPreviewVideo[data-aspect="21:9"]{aspect-ratio:21/9}
#localPreviewStage{position:relative;min-width:0}
#localPreviewStage:has(>video[hidden]){display:none}
#localPreviewStage:fullscreen{background:var(--media-surface)}
:is(#localPreviewVideo:fullscreen,#localPreviewStage:fullscreen>video){width:100%;height:100%;max-height:none;aspect-ratio:auto}

#localPreviewStatus{flex:1 1 10rem;min-width:0;margin:0;overflow-wrap:anywhere}
#localPreviewPath{flex:0 0 auto;padding:2px var(--sc-space-sm);border:1px solid var(--border);border-radius:var(--sc-radius-pill);font-size:.8rem;font-weight:650;white-space:nowrap}
#localPreviewPath[hidden]{display:none}
#localPreviewVideo{display:block;width:100%;max-height:min(55vh,480px);aspect-ratio:16/9;background:var(--media-surface);border-radius:var(--sc-radius-sm);object-fit:contain}
#dashboard #homePanel #playback #localPreview{margin:var(--sc-space-xs) 0 var(--sc-space-sm)}
#dashboard #homePanel #playback #localPreview .local-preview-status button{width:auto;min-height:44px}
#dashboard #homePanel #playback .np-timeline{padding:var(--sc-space-sm);gap:var(--sc-space-xs)}
#dashboard #homePanel #playback .np-timeline[hidden]{display:none}
#dashboard #homePanel #playback #progress{height:6px;margin:var(--sc-space-xs) 0}
#dashboard #homePanel #playback .np-description{padding:var(--sc-space-sm);gap:2px}
#dashboard #homePanel #playback .np-description #title.big{margin:0;font-size:clamp(1.15rem,1.8vw,1.5rem);line-height:1.18}
#dashboard #homePanel #playback .np-description p{margin-block:2px}
#dashboard #homePanel #playback .np-description #nowFilename{font-size:.7rem}
@media(forced-colors:none){
 #dashboard #homePanel #playback #seek::-webkit-slider-runnable-track{height:6px;border-radius:3px}
 #dashboard #homePanel #playback #seek::-webkit-slider-thumb{width:16px;height:16px;margin-top:-5px}
 #dashboard #homePanel #playback #seek::-moz-range-track,#dashboard #homePanel #playback #seek::-moz-range-progress{height:6px}
}

"""

HTML = """
<button id="localPreviewViewSwitch" type="button" class="secondary" aria-controls="localPreview" title="Switch visible controls without stopping either device" hidden>Show TV / speaker</button>
<details id="localPreview" hidden aria-label="Independent queued media playback">
<summary id="localPreviewDisclosure" aria-haspopup="dialog" aria-controls="localPreviewChooser" title="Choose queued media to play here or on a device">Queued media…</summary>
<p id="localPreviewTitle" class="big" hidden></p>
<div id="localPreviewAudioCard" role="img" aria-label="SmoothCast local audio preview" hidden><strong>SmoothCast</strong><span>Local audio · this device</span></div>
<div id="localPreviewStage"><video id="localPreviewVideo" controls playsinline disableremoteplayback preload="none" tabindex="0" aria-label="Local media player, not the television" hidden></video></div>
<div class="local-preview-status">
<button id="localPreviewStop" data-entry-action="true" type="button" class="secondary" title="Stop only the local browser player" hidden>Stop local</button>
<span id="localPreviewPath" role="note" hidden></span>
<p id="localPreviewStatus" class="field-hint" role="status"></p>
</div>
<div id="localPreviewControls" role="group" aria-label="Local playback controls, TV unchanged" hidden>
<div id="localPreviewPlaylist" role="group" aria-label="Independent local playlist">
<button id="localPreviewPrevious" data-entry-action="true" type="button" class="secondary" title="Play the previous available queue item here, without changing the room queue">Previous</button>
<button id="localPreviewNext" data-entry-action="true" type="button" class="secondary" title="Play the next available queue item here, without changing the room queue">Next</button>
</div>
<button id="localPreviewBack" data-entry-action="true" type="button" class="secondary" title="Seek back 10 seconds locally (Left arrow)" aria-label="Local seek back 10 seconds">−10s</button>
<button id="localPreviewForward" data-entry-action="true" type="button" class="secondary" title="Seek forward 10 seconds locally (Right arrow)" aria-label="Local seek forward 10 seconds">+10s</button>
<button id="localPreviewFramePrev" data-entry-action="true" type="button" class="secondary" title="Seek back 33 milliseconds on this device (comma). Exact frame timing is unavailable." aria-label="Local fine seek backward" disabled>−33 ms</button>
<button id="localPreviewFrameNext" data-entry-action="true" type="button" class="secondary" title="Seek forward 33 milliseconds on this device (period). Exact frame timing is unavailable." aria-label="Local fine seek forward" disabled>+33 ms</button>
<button id="localDialogueReplay" data-entry-action="true" type="button" class="secondary" title="Rewind missed dialogue here (R); temporarily show an available subtitle track, without changing playback or the TV" disabled>Replay dialogue</button>
<button id="localPreviewMute" data-entry-action="true" type="button" class="secondary" aria-pressed="false" title="Mute only this device (M)">Mute</button>
<label for="localPreviewVolume">Volume <input id="localPreviewVolume" type="range" min="0" max="100" step="1" value="100" title="Local volume only"><output id="localPreviewVolumeText" for="localPreviewVolume">100%</output></label>
<label for="localPreviewAudio" id="localPreviewAudioRow" hidden>Soundtrack <select id="localPreviewAudio" title="Choose which soundtrack plays on this device; the TV and the room queue are unchanged"></select></label>
<button id="localPreviewSmartSubs" data-entry-action="true" type="button" class="secondary" aria-haspopup="dialog" aria-controls="localPreviewSubtitleDialog" title="Manage captions on this device only" hidden disabled>Smart Subtitles…</button>
<dialog id="localPreviewSubtitleDialog" aria-labelledby="localPreviewSubtitleHeading">
<h3 id="localPreviewSubtitleHeading">Smart Subtitles</h3>
<p class="field-hint">This device only. A subtitle file in an old writing, or an .ass file, is read by the SmoothCast computer and not kept there; others never leave your browser.</p>
<input id="localPreviewSubFile" type="file" accept=".srt,.vtt,.ass,.ssa,text/vtt" multiple hidden tabindex="-1" aria-hidden="true">
<label for="localPreviewSubTrack">Caption track</label><select id="localPreviewSubTrack"><option value="-1">Off</option></select>
<div class="actions"><button id="localPreviewSubAdd" data-entry-action="true" type="button" class="secondary">Load subtitle files…</button></div>
<div class="subtitle-style-grid"><label for="localPreviewSubPosition">Position<select id="localPreviewSubPosition"><option value="original">Original</option><option value="top">Top</option><option value="bottom">Bottom</option></select></label>
<label for="localPreviewSubSize">Size<select id="localPreviewSubSize"><option value="small">Small</option><option value="normal" selected>Normal</option><option value="large">Large</option></select></label>
<label for="localPreviewSubBackground">Background<select id="localPreviewSubBackground"><option value="shaded">Shaded</option><option value="transparent">Transparent</option></select></label></div>
__SC_CAPTION_TOOLS__
<p id="localPreviewSubStatus" role="status" class="field-hint" aria-live="polite"></p>
<p class="field-hint">Appearance changes are live on this device and do not alter the media. Burn-in and automatic transcription are not available here yet.</p>
<form method="dialog"><button type="submit" class="secondary">Done</button></form>
</dialog>
<details id="localPlaybackOptions"><summary>Playback options</summary>
<div class="local-options-grid">
<label for="localPreviewAutoplay"><input id="localPreviewAutoplay" type="checkbox" checked title="Continue to the next item on this device only">Autoplay here</label>
<label for="localDialogueLength">Replay <select id="localDialogueLength" title="Local dialogue replay interval"><option value="5">5s</option><option value="10" selected>10s</option><option value="15">15s</option><option value="20">20s</option></select></label>
<label for="localPreviewRate">Speed <select id="localPreviewRate" title="Change playback speed on this device only">
<option value="0.25">0.25×</option><option value="0.5">0.5×</option><option value="0.75">0.75×</option><option value="1" selected>1×</option><option value="1.25">1.25×</option><option value="1.5">1.5×</option><option value="1.75">1.75×</option><option value="2">2×</option>
</select></label>
</div>
<details id="localPicture" hidden><summary>Picture · this device only</summary>
<div class="picture-grid">
<label for="localPictureFit">Image fit <select id="localPictureFit" title="Fit the complete image, crop to fill the frame, or stretch"><option value="contain">Fit entire picture</option><option value="cover">Crop / zoom to fill</option><option value="fill">Stretch to frame</option></select></label>
<label for="localPictureAspect">Frame shape <select id="localPictureAspect" title="Change the local video viewport"><option value="16:9">16:9 widescreen</option><option value="4:3">4:3 classic</option><option value="21:9">21:9 cinema</option></select></label>
<label for="localPictureBrightness">Brightness <output id="localPictureBrightnessText" for="localPictureBrightness">0%</output><input type="range" id="localPictureBrightness" min="-0.5" max="0.5" step="0.05" value="0"></label>
<label for="localPictureContrast">Contrast <output id="localPictureContrastText" for="localPictureContrast">100%</output><input type="range" id="localPictureContrast" min="0.5" max="1.5" step="0.05" value="1"></label>
<label for="localPictureSaturation">Saturation <output id="localPictureSaturationText" for="localPictureSaturation">100%</output><input type="range" id="localPictureSaturation" min="0" max="2" step="0.05" value="1"></label>
<label for="localPictureHue">Hue <output id="localPictureHueText" for="localPictureHue">0°</output><input type="range" id="localPictureHue" min="-180" max="180" step="5" value="0"></label>
<button id="localPictureReset" type="button" class="secondary" title="Restore neutral local picture settings">Reset picture</button>
</div>
<p class="field-hint">Display adjustments only; the original file and TV picture are unchanged.</p>
</details>
__SC_LOCAL_LISTENING__
<p class="field-hint local-preview-hint">Local only · focus the video for Space/K, ←/→, M, F, R (replay dialogue) and 0–9 shortcuts.</p>
</details>
</div></details>
<dialog id="localPreviewChooser" aria-labelledby="localPreviewChooserHeading">
<h3 id="localPreviewChooserHeading">Play queued media</h3>
<label for="localPreviewItem">Choose media</label>
<select id="localPreviewItem" aria-label="Choose an item to play locally" title="Choose a local playlist item"></select>
<div class="local-choice-actions">
<button id="localPreviewPlay" data-entry-action="true" type="button" class="secondary" title="Play this queued media in your browser, independently of the TV">Play Locally</button>
<button id="localPreviewDevice" data-entry-action="true" type="button" class="secondary" title="Ask before playing this item on the selected TV or speaker" disabled>Play to Device</button>
<button id="localPreviewChooserCancel" type="button" class="secondary">Cancel</button>
</div>
</dialog>
"""

SCRIPT = r"""
(function(){
"use strict";
const root=document.getElementById("localPreview"),video=document.getElementById("localPreviewVideo"),
      device=document.getElementById("localPreviewDevice"),play=document.getElementById("localPreviewPlay"),stop=document.getElementById("localPreviewStop"),
      status=document.getElementById("localPreviewStatus"),
      controls=document.getElementById("localPreviewControls"),rate=document.getElementById("localPreviewRate"),
      mute=document.getElementById("localPreviewMute"),volume=document.getElementById("localPreviewVolume"),
      volumeText=document.getElementById("localPreviewVolumeText"),
      back=document.getElementById("localPreviewBack"),forward=document.getElementById("localPreviewForward"),
      framePrev=document.getElementById("localPreviewFramePrev"),frameNext=document.getElementById("localPreviewFrameNext"),
      previous=document.getElementById("localPreviewPrevious"),nextItem=document.getElementById("localPreviewNext"),
      picker=document.getElementById("localPreviewItem"),autoplay=document.getElementById("localPreviewAutoplay"),
      audioRow=document.getElementById("localPreviewAudioRow"),audioPick=document.getElementById("localPreviewAudio");
const rates=new Set([.25,.5,.75,1,1.25,1.5,1.75,2]);
const picture=document.getElementById("localPicture"),fit=document.getElementById("localPictureFit"),
      aspect=document.getElementById("localPictureAspect"),pictureReset=document.getElementById("localPictureReset");
const pictureFields=[
  ["Brightness",-.5,.5,0],["Contrast",.5,1.5,1],["Saturation",0,2,1],["Hue",-180,180,0]
].map(([name,min,max,neutral])=>({input:document.getElementById("localPicture"+name),
  output:document.getElementById("localPicture"+name+"Text"),min,max,neutral,name}));
function applyPicture(){
  const values=pictureFields.map(({input,output,min,max,neutral,name})=>{
    const raw=Number(input.value),value=Number.isFinite(raw)&&input.value!==""&&raw>=min&&raw<=max?raw:neutral;
    input.value=String(value);
    output.textContent=name==="Hue"?value+"°":Math.round(value*100)+"%";
    return value;
  });
  if(!["contain","cover","fill"].includes(fit.value))fit.value="contain";
  if(!["16:9","4:3","21:9"].includes(aspect.value))aspect.value="16:9";
  const [b,c,s,h]=values;
  const visual=source?.kind==="video"&&metadataReady&&video.videoWidth>0;
  video.setAttribute("data-fit",visual?fit.value:"contain");
  video.setAttribute("data-aspect",visual?aspect.value:"16:9");
  video.style.filter=visual&&(b!==0||c!==1||s!==1||h!==0)?
    `brightness(${1+b}) contrast(${c}) saturate(${s}) hue-rotate(${h}deg)`:"";
}
function resetPicture(){
  fit.value="contain";aspect.value="16:9";
  for(const field of pictureFields)field.input.value=String(field.neutral);
  applyPicture();
}
for(const field of pictureFields)field.input.addEventListener("input",applyPicture);
fit.addEventListener("change",applyPicture);aspect.addEventListener("change",applyPicture);
pictureReset.addEventListener("click",resetPicture);
function localReady(){return running&&video.hasAttribute("src")&&!video.hidden}
const queueViewSwitch=document.getElementById("localPreviewViewSwitch"),
      queueTitle=document.getElementById("localPreviewTitle"),queueAudioCard=document.getElementById("localPreviewAudioCard");
function syncControls(){
  const set=(element,property,value)=>{if(element[property]!==value)element[property]=value};
  const active=localReady(),seekable=active&&metadataReady&&Number.isFinite(video.duration)&&video.duration>0;
  if(queueTitle){set(queueTitle,"hidden",!running);set(queueTitle,"textContent",running?source?.title||"Queued media":"")}
  if(queueAudioCard)set(queueAudioCard,"hidden",!running||source?.kind!=="audio");
  if(running&&source){if(root.dataset.kind!==source.kind)root.dataset.kind=source.kind}else delete root.dataset.kind;
  set(controls,"hidden",!active);set(back,"disabled",!seekable);set(forward,"disabled",!seekable);
  syncPreviewSubtitleEntry(active);
  const stepable=seekable&&source?.kind==="video"&&video.videoWidth>0&&!video.error&&Number.isFinite(video.currentTime);
  set(framePrev,"disabled",!stepable);set(frameNext,"disabled",!stepable);
  set(replay,"disabled",!seekable||video.ended||!!video.error);
  set(picture,"hidden",!active||source?.kind!=="video"||!metadataReady||!(video.videoWidth>0));
  const index=playlist.findIndex(row=>row.id===source?.id);
  set(previous,"disabled",!active||index<=0);
  set(nextItem,"disabled",!active||index<0||index>=playlist.length-1);
  set(picker,"disabled",!(session&&playlist.length&&(!running||active)));
  if(index>=0)set(picker,"value",source.id);
  const speed=String(video.playbackRate);
  set(rate,"value",rates.has(video.playbackRate)?speed:"");
  if(audioChoice!==null&&!audioTracks.some(row=>row.index===audioChoice))audioChoice=null;
  set(audioRow,"hidden",!active||audioTracks.length<2);
  set(audioPick,"disabled",!active);
  set(audioPick,"value",audioChoice===null?"":String(audioChoice));
  set(volume,"value",String(Math.round(video.volume*100)));
  set(volumeText,"textContent",volume.value+"%");
  const muted=String(video.muted);
  if(mute.getAttribute("aria-pressed")!==muted)mute.setAttribute("aria-pressed",muted);
  set(mute,"textContent",video.muted?"Unmute":"Mute");
}
function seekLocal(seconds){
  if(!localReady()||!metadataReady||!Number.isFinite(video.duration)||video.duration<=0||!Number.isFinite(seconds))return;
  endDialogue();
  try{video.currentTime=Math.max(0,Math.min(video.duration,seconds))}catch(_){}
}
// The browser does not expose a verified per-frame timestamp index. A
// fixed time seek is useful for inspection, but is not exact frame stepping.
const FINE_SEEK_SECONDS=0.033;
function stepFrame(direction){
  if(direction!==-1&&direction!==1)return;
  if(!localReady()||!metadataReady||source?.kind!=="video"||!(video.videoWidth>0)||video.error||
      !Number.isFinite(video.currentTime)||!Number.isFinite(video.duration)||video.duration<=0)return;
  wantsPlayback=false;if(!video.paused)video.pause();
  seekLocal(video.currentTime+direction*FINE_SEEK_SECONDS);
}
framePrev.addEventListener("click",()=>{stepFrame(-1);syncControls()});
frameNext.addEventListener("click",()=>{stepFrame(1);syncControls()});
rate.addEventListener("change",()=>{
  const value=Number(rate.value);
  if(localReady()&&rates.has(value)){try{video.defaultPlaybackRate=value;video.playbackRate=value}catch(_){}}
  syncControls();
});
volume.addEventListener("input",()=>{
  const value=Number(volume.value);
  if(localReady()&&Number.isFinite(value)&&value>=0&&value<=100){
    try{video.volume=value/100}catch(_){}
  }
  syncControls();
});
mute.addEventListener("click",()=>{if(localReady())video.muted=!video.muted;syncControls()});
back.addEventListener("click",()=>seekLocal(video.currentTime-10));
forward.addEventListener("click",()=>seekLocal(video.currentTime+10));
for(const event of ["volumechange","ratechange","durationchange","ended","seeked","playing"])video.addEventListener(event,syncControls);
root.addEventListener("keydown",event=>{
  if(!localReady()||event.target!==video||event.defaultPrevented||event.isComposing||
      event.ctrlKey||event.metaKey||event.altKey||event.shiftKey)return;
  const key=event.key.toLowerCase();
  if(![" ","k","arrowleft","arrowright","m","f","r",",","."].includes(key)&&!/^[0-9]$/.test(key))return;
  event.preventDefault();event.stopPropagation();
  if(key===" "||key==="k"){if(!event.repeat){if(video.paused)void video.play().catch(()=>{});else video.pause()}}
  else if(key==="r"){if(!event.repeat)replayDialogue()}
  else if(key===","||key===".")stepFrame(key==="."?1:-1);
  else if(key==="arrowleft")seekLocal(video.currentTime-10);
  else if(key==="arrowright")seekLocal(video.currentTime+10);
  else if(key==="m"){if(!event.repeat)video.muted=!video.muted}
  else if(key==="f"){if(!event.repeat){const screen=previewSubs?.fullscreen()||video;if(document.fullscreenElement===screen)void document.exitFullscreen?.().catch(()=>{});else if(screen.requestFullscreen)void screen.requestFullscreen().catch(()=>{})}}
  else seekLocal(video.duration*Number(key)/10);
  syncControls();
},true);
let source=null,session=null,request=null,epoch=0,running=false,startAt=0;
let playlist=[],playlistKey="",removed=false,chosenLocal=null;
let nativeGeneration=null,preparedAttempted=false,wantsPlayback=false,metadataReady=false;
function rowSource(row){
  if(!row||typeof row.id!=="string"||!/^[A-Za-z0-9_-]{1,64}$/.test(row.id)
      ||!["video","audio"].includes(row.media_kind))return null;
  return {id:row.id,title:String(row.title||"Queued media"),kind:row.media_kind,key:row.id,position:0,server:row.source_kind==="server"};
}
function updatePlaylist(s){
  const seen=new Set();
  playlist=[];
  for(const row of Array.isArray(s?.queue)?s.queue:[]){
    const item=rowSource(row);
    if(item&&!seen.has(item.id)){seen.add(item.id);playlist.push(item)}
  }
  if(chosenLocal&&!seen.has(chosenLocal))chosenLocal=null;
  const key=JSON.stringify(playlist.map(item=>[item.id,item.title]));
  if(key!==playlistKey){
    playlistKey=key;picker.replaceChildren();
    for(const item of playlist){
      const option=document.createElement("option");
      option.value=item.id;option.textContent=item.title;picker.append(option);
    }
  }
}
function chooseLocal(id){
  const item=playlist.find(row=>row.id===id);
  if(!session||!item||running&&(!localReady()||item.id===source?.id))return;
  chosenLocal=item.id;
  const wasRunning=running,view=root.dataset.view==="room"?"room":"local";
  if(wasRunning)clear();
  source={...item,key:JSON.stringify([item.id,"local"]),position:0};removed=false;
  if(wasRunning)void begin(view);
  else{play.disabled=false;ready();syncControls()}

}
function moveLocal(delta){
  const index=playlist.findIndex(row=>row.id===source?.id);
  if(index>=0&&playlist[index+delta])chooseLocal(playlist[index+delta].id);
}
previous.addEventListener("click",()=>moveLocal(-1));
nextItem.addEventListener("click",()=>moveLocal(1));
picker.addEventListener("change",()=>chooseLocal(picker.value));
function note(text){if(status.textContent!==text)status.textContent=text}
function changed(){window.dispatchEvent(new Event("sc-local-preview-change"))}
function ready(){note(source?"Ready to play selected queued item":"")}
// A film on the home's media server (#493): this device opens it by itself or not at all, and says how far it is.
const ELSEWHERE="This device cannot open this film. Play it on a screen.";
let viewing=0,toldAt=0;
async function tell(state){
  if(!viewing||!source?.server||!session)return "";
  const play=viewing;toldAt=performance.now();
  if(state==="idle"||state==="error")viewing=0;
  try{
    const reply=await fetch("/api/servers/progress",{method:"POST",credentials:"same-origin",keepalive:true,
      headers:{"Content-Type":"application/json","X-CSRF-Token":session},
      body:JSON.stringify({item:source.id,play,state,position:Math.max(0,video.currentTime||0)})});
    return (await reply.json()).lost||"";
  }catch(_){return ""}
}
video.addEventListener("timeupdate",()=>{if(viewing&&localReady()&&!video.paused&&performance.now()-toldAt>5000)void tell("playing")});
for(const [event,state] of [["playing","playing"],["pause","paused"],["ended","ended"]])
  video.addEventListener(event,()=>{if(viewing&&localReady()&&(state!=="paused"||!video.ended))void tell(state)});
let audioTracks=[],audioKey="",audioChoice=null,playingAudio=null,audioLoadedFor="",preparedGeneration=null;
let trackRequest=null;
function validAudioRow(row){
  return !!row&&Number.isInteger(row.index)&&row.index>=0&&row.index<=65535
      &&typeof row.label==="string"&&row.label.length>0&&row.label.length<=120;
}
function updateAudio(rows){
  audioTracks=(Array.isArray(rows)?rows:[]).filter(validAudioRow);
  const key=JSON.stringify(audioTracks.map(row=>[row.index,row.label,!!row.available,row.reason||""]));
  if(key!==audioKey){
    audioKey=key;
    audioPick.replaceChildren();
    const own=document.createElement("option");
    own.value="";own.textContent="Default soundtrack";audioPick.append(own);
    for(const row of audioTracks){
      const option=document.createElement("option");
      option.value=String(row.index);
      option.textContent=row.label+(row.available?"":" · "+(row.reason||"Unavailable"));
      option.disabled=!row.available;option.dataset.available=row.available?"1":"0";
      audioPick.append(option);
    }
  }
  syncControls();
}
function cancelTrackDiscovery(){
  if(trackRequest){trackRequest.abort();trackRequest=null;audioLoadedFor=""}
}
async function loadTracks(generation,token){
  if(token!==epoch||!running||!validGeneration(generation)||!source||source.server
      ||audioLoadedFor===generation||trackRequest)return;
  const base="/api/media/"+source.id+"?preview=1",credential=session;
  const controller=new AbortController();trackRequest=controller;audioLoadedFor=generation;
  try{
    for(let attempt=0;attempt<8;attempt++){
      if(token!==epoch||!running||controller.signal.aborted)return;
      const reply=await descriptor(base+"&tracks=1&generation="+generation,controller,credential);
      if(token!==epoch||!running||controller.signal.aborted)return;
      if(!reply.data?.ok||reply.data.generation!==generation)return;
      if(reply.status===200){
        if(Array.isArray(reply.data.audio_tracks)){
          updateAudio(reply.data.audio_tracks);
        }
        return;
      }
      if(reply.status!==202)return;
      await waitPoll(1500,controller.signal);
    }
  }catch(_){/* optional track discovery never stops or alters playback */}
  finally{if(trackRequest===controller)trackRequest=null}
}
function chooseAudio(value){
  if(!running||!source)return;
  const index=value===""?null:Number(value);
  if(index!==null&&(!Number.isInteger(index)||index<0))return;
  if(index===audioChoice){syncControls();return}
  const position=metadataReady&&Number.isFinite(video.currentTime)?Math.max(0,video.currentTime):startAt;
  note(index===null?"Restoring this file's own soundtrack · TV unchanged"
                   :"Switching soundtrack on this device · TV unchanged");
  preparedAttempted=false;
  audioChoice=index;
  syncControls();
  // The alternative is prepared first; what plays here is untouched until it is ready.
  void prepareLocal(nativeGeneration||preparedGeneration,position,index,true);
}
audioPick.addEventListener("change",()=>chooseAudio(audioPick.value));
// The room timeline (Start / Position / End, seek) describes the TV or speaker.
// While a file plays in this window and nothing is casting it describes nothing,
// and the video's own controls already scrub: hide it rather than show dashes (#5599).
let roomBusy=false;
function syncRoomTimeline(){
  const timeline=document.querySelector?.("#playback .np-timeline");
  const own=running&&!roomBusy&&root.dataset.view==="local";
  if(timeline&&timeline.hidden!==own)timeline.hidden=own;
}
function selectQueueView(view){
  if(running)root.dataset.view=view==="room"?"room":"local";else delete root.dataset.view;
  if(queueViewSwitch){queueViewSwitch.hidden=!running;queueViewSwitch.textContent=root.dataset.view==="room"?"Show queued local media":"Show TV / speaker"}
  syncRoomTimeline();
}
queueViewSwitch?.addEventListener("click",()=>{if(running)selectQueueView(root.dataset.view==="local"?"room":"local")});
function clear(){
  void tell("idle");
  endDialogue();epoch++;clearPreviewSubtitles();if(request)request.abort();request=null;cancelTrackDiscovery();
  wantsPlayback=false;metadataReady=false;
  const was=running;running=false;nativeGeneration=null;preparedGeneration=null;preparedAttempted=false;
  audioChoice=null;playingAudio=null;audioLoadedFor="";updateAudio([]);audioRow.hidden=true;audioPick.disabled=true;
  pathPending=null;showPath(null);
  if(video.hasAttribute("src")){video.pause();video.removeAttribute("src");video.load()}
  video.hidden=true;stop.hidden=true;play.hidden=false;play.disabled=false;syncControls();selectQueueView("room");
  if(was)changed();
}
// Delivery path chip (#5153): what this device actually plays, never a plan.
const pathChip=document.getElementById("localPreviewPath");
const PATH_REASONS={Direct:"This device plays the original file as it is.",
  Preparing:"A compatible copy is being prepared for this device.",
  Unknown:"How this is reaching this device is not known."};
let pathPending=null;
function showPath(chip,reason=""){
  const text=chip||"",why=chip?reason||PATH_REASONS[chip]||"":"";
  pathChip.hidden=!chip;
  if(pathChip.textContent!==text)pathChip.textContent=text;
  pathChip.title=why;
  if(chip)pathChip.setAttribute("aria-label","Delivery to this device: "+chip+(why?". "+why:""));
  else pathChip.removeAttribute("aria-label");
}
// Only a prepared copy is described by the server; anything else is Unknown.
function servedPath(d){
  const chip=d&&["Remux","Transcode"].includes(d.chip)?d.chip:"Unknown";
  return [chip,chip!=="Unknown"&&typeof d.reason==="string"?d.reason.slice(0,160):""];
}
// Shown only once this device has really loaded the media it was given.
video.addEventListener("loadedmetadata",()=>{
  if(localReady()&&video.readyState>=1)showPath(...(nativeGeneration?["Direct"]:pathPending||["Unknown"]));
});
function select(s){
  if(!s)return null;
  const chosen=playlist.find(x=>x.id===chosenLocal);
  if(chosen)return {...chosen,key:JSON.stringify([chosen.id,"local"]),position:0};
  // An unrelated receiver must never supply the local source or its position.
  const owned=s.active&&!s.external_view&&!s.external&&s.state!=="EXTERNAL"&&!s.preparing;
  const current=owned?playlist.find(x=>x.id===s.queue_playing_id):null;
  const row=current||playlist[0];
  if(!row)return null;
  return {...row,key:JSON.stringify([row.id,current?s.session_id||"active":"idle"]),
          position:current&&Number.isFinite(s.position)?Math.max(0,s.position):0};
}
const validGeneration=value=>typeof value==="string"&&/^[0-9a-f]{64}$/.test(value);
async function descriptor(url,controller,credential){
  const timer=setTimeout(()=>controller.abort(),8000);
  try{
    const reply=await fetch(url,{credentials:"same-origin",cache:"no-store",
      signal:controller.signal,headers:credential?{"X-CSRF-Token":credential}:{}});
    return {status:reply.status,data:await reply.json().catch(()=>null)};
  }finally{clearTimeout(timer)}
}
function preparationFailure(status,data){
  const message=data&&typeof data.error==="string"?data.error:"";
  if(status===507)return message||"Not enough space on the SmoothCast computer. Free some space and try again.";
  return status===409?"Local source changed. Retry.":"Could not prepare local media. Retry or choose another item.";
}
function waitPoll(ms,signal){
  return new Promise((resolve,reject)=>{
    if(signal.aborted){reject(new DOMException("Cancelled","AbortError"));return}
    const finish=()=>{signal.removeEventListener("abort",abort);resolve()};
    const timer=setTimeout(finish,ms);
    const abort=()=>{clearTimeout(timer);reject(new DOMException("Cancelled","AbortError"))};
    signal.addEventListener("abort",abort,{once:true});
  });
}
function failLocal(err,token){
  if(token!==epoch)return;
  clear();note(err.name==="AbortError"?"Local playback request timed out. Retry.":err.message||"Local playback failed.");
}
let firstFrameStart=0;
async function attachMedia(url,position,token){
  if(token!==epoch)return;
  startAt=position;metadataReady=false;
  video.preload=wantsPlayback?"auto":"metadata";
  firstFrameStart=performance.now();delete video.dataset.firstFrameMs;
  video.hidden=false;video.src=url;syncControls();
  note("Loading on this device…");
  if(!wantsPlayback)return;
  try{await video.play()}catch(err){
    if(token===epoch&&localTransportLive()&&wantsPlayback&&video.paused)note("Press play in the local player to begin.");
  }
}
async function prepareLocal(generation,position,audio=null,switchTrack=false){
  if(!source||!session||!running||preparedAttempted)return;
  if(source.server){failLocal(new Error(ELSEWHERE),epoch);return}
  endDialogue();preparedAttempted=true;
  const token=++epoch,selected=source,credential=session,chosen=audio===null?null:audio;
  cancelTrackDiscovery();
  if(request)request.abort();
  const controller=new AbortController();request=controller;
  const live=!!switchTrack&&localReady()&&!video.error;
  if(!live){
    nativeGeneration=null;metadataReady=false;
    if(video.hasAttribute("src")){video.pause();video.removeAttribute("src");video.load()}
    video.hidden=true;syncControls();
    showPath("Preparing");
  }
  const base="/api/media/"+selected.id+"?preview=1";
  const pick=chosen===null?"":"&audio="+chosen;
  const mime=selected.kind==="audio"?"audio/mp4":"video/mp4";
  const deadline=performance.now()+17*60*1000;
  let first=true;
  try{
    if(!video.canPlayType(mime))throw new Error("This browser cannot decode the available prepared format.");
    note("Preparing compatible media · TV unchanged");
    while(performance.now()<deadline){
      const url=base+"&prepare=1"+pick+(generation?"&generation="+generation:"")+(first?"&retry=1":"");
      first=false;
      const {status,data}=await descriptor(url,controller,credential);
      if(token!==epoch)return;
      if(controller.signal.aborted)throw new DOMException("Timed out","AbortError");
      if(status!==200&&status!==202)throw new Error(preparationFailure(status,data));
      if(!data?.ok||!validGeneration(data.generation)||(generation&&generation!==data.generation))
        throw new Error("Local source changed. Retry.");
      generation=data.generation;preparedGeneration=generation;
      void loadTracks(generation,token);
      if(status===200){
        if(!validGeneration(data.rendition)||data.mime!==mime||!video.canPlayType(data.mime))
          throw new Error("Invalid prepared media response.");
        // Sample the old element at handover, not when preparation began.
        if(live&&localReady()&&metadataReady&&Number.isFinite(video.currentTime))
          position=Math.max(0,video.currentTime);
        if(live&&(video.paused||video.ended))wantsPlayback=false;
        nativeGeneration=null;pathPending=servedPath(data.delivery);showPath("Preparing");
        audioChoice=chosen===null?(data.audio??null):Number.isInteger(data.audio)?data.audio:chosen;
        playingAudio=audioChoice;
        await attachMedia(base+"&generation="+generation+"&rendition="+data.rendition+pick,position,token);
        syncControls();
        return;
      }
      if(!["verifying","pending","busy"].includes(data.state))throw new Error("Invalid preparation status.");
      note(data.state==="verifying"?"Verifying media · TV unchanged":data.state==="busy"?"Waiting for a conversion slot · TV unchanged":"Preparing compatible media · TV unchanged");
      await waitPoll(1500,controller.signal);
    }
    throw new Error("Local preparation timed out. Retry.");
  }catch(err){
    if(live&&token===epoch){
      // The alternative failed: this device keeps the track it is already playing.
      preparedAttempted=false;
      audioChoice=playingAudio;
      syncControls();
      const reason=err.name==="AbortError"?"Soundtrack switch timed out":err.message||"That soundtrack is unavailable here";
      note(reason+(video.paused||video.ended?"":" · still playing here"));
    }else failLocal(err,token);
  }
  finally{if(request===controller)request=null}
}
async function begin(view="local"){
  if(!source||!session||running)return;
  root.open=true;
  removed=false;preparedAttempted=false;nativeGeneration=null;wantsPlayback=true;metadataReady=false;
  const selected=source,token=++epoch,controller=new AbortController();
  request=controller;running=true;play.hidden=true;stop.hidden=false;syncControls();selectQueueView(view);changed();
  note("Opening local preview…");
  const url="/api/media/"+selected.id+"?preview=1";
  try{
    const {status,data}=await descriptor(url,controller);
    if(token!==epoch)return;
    if(controller.signal.aborted)throw new DOMException("Timed out","AbortError");
    if(selected.server&&status!==200)throw new Error(data?.error||"Local media unavailable. Check the queue.");
    if(status===415){void prepareLocal(null,selected.position);return}
    if(status!==200)throw new Error("Local media unavailable. Check the queue.");
    if(!data?.ok||!validGeneration(data.generation)||typeof data.mime!=="string")
      throw new Error("Invalid local media response.");
    if(!video.canPlayType(data.mime)){void prepareLocal(data.generation,selected.position);return}
    nativeGeneration=data.generation;preparedGeneration=data.generation;
    void loadTracks(data.generation,token);
    if(selected.server)viewing=1+Math.floor(Math.random()*2147483646);
    await attachMedia(url+"&generation="+data.generation,selected.server&&data.start>0?data.start:selected.position,token);
  }catch(err){failLocal(err,token)}
  finally{if(request===controller)request=null}
}
video.addEventListener("loadedmetadata",()=>{
  if(!localReady()||video.readyState<1)return;
  metadataReady=true;
  if(startAt>0&&Number.isFinite(video.duration)){
    try{video.currentTime=Math.min(startAt,Math.max(0,video.duration-.05))}catch(_){}
  }
  startAt=0;applyPicture();syncControls();
  if(!wantsPlayback)note("Paused here · drag the local timeline to inspect a frame");
});
video.addEventListener("play",()=>{if(localReady()&&!video.paused)wantsPlayback=true});
function localTransportLive(){return localReady()&&!video.ended&&!video.error}
// Dialogue replay is scoped to this media element and the source clock.
const replay=document.getElementById("localDialogueReplay"),replayLength=document.getElementById("localDialogueLength");
let dialogue=null;
const captionTracks=()=>Array.from(video.textTracks||[]).filter(t=>["captions","subtitles"].includes(t.kind));
const subH=typeof OpenLocalHelpers!=="undefined"?OpenLocalHelpers:null,
      subButton=document.getElementById("localPreviewSmartSubs"),subDialog=document.getElementById("localPreviewSubtitleDialog"),
      subFile=document.getElementById("localPreviewSubFile"),subAdd=document.getElementById("localPreviewSubAdd"),
      subPick=document.getElementById("localPreviewSubTrack"),subPosition=document.getElementById("localPreviewSubPosition"),
      subSize=document.getElementById("localPreviewSubSize"),subBackground=document.getElementById("localPreviewSubBackground"),
      subStatus=document.getElementById("localPreviewSubStatus");
const previewSubReady=Boolean(subH&&subButton&&subDialog&&subFile&&subAdd&&subPick&&subPosition&&subSize&&subBackground&&subStatus);
let previewSubToken=0,previewSubPending=false,previewSubTracks=[],previewSubFilm=null;
const previewSubs=previewSubReady&&typeof CaptionTools!=="undefined"?CaptionTools.create(video,"localPreview",text=>{subStatus.textContent=text},document.getElementById("localPreviewStage")):null;
if(previewSubs)video.addEventListener("loadedmetadata",()=>{
  if(source?.kind!=="video"||previewSubFilm===source.id)return;
  previewSubFilm=source.id;void previewSubs.film(source.id,session,()=>Math.max(0,audioTracks.findIndex(row=>row.index===audioChoice)));
});
const previewCueOriginals=new WeakMap(),previewStyledTracks=new WeakSet();
function syncPreviewSubtitleEntry(active){
  if(!previewSubReady)return;
  if(subButton.hidden!==!active)subButton.hidden=!active;
  if(subButton.disabled!==!active)subButton.disabled=!active;
  if(!active&&subDialog.open)subDialog.close();
}
function applyPreviewCaptionAppearance(){
  if(!previewSubReady)return;
  const style=subH.captionAppearance(subPosition.value,subSize.value,subBackground.value);
  video.dataset.subSize=style.size;video.dataset.subBackground=style.background;
  for(const track of captionTracks()){
    if(!previewStyledTracks.has(track)){
      previewStyledTracks.add(track);
      track.addEventListener("cuechange",applyPreviewCaptionAppearance);
    }
    if(track.mode==="showing")for(const cue of Array.from(track.activeCues||[])){
      subH.positionCue(cue,style.position,previewCueOriginals);
    }
  }
}
function syncPreviewSubtitleTracks(){
  if(!previewSubReady)return;
  const tracks=captionTracks();
  if(tracks.length!==previewSubTracks.length||tracks.some((track,i)=>track!==previewSubTracks[i])){
    previewSubTracks=tracks;
    subPick.replaceChildren();
    const off=document.createElement("option");off.value="-1";off.textContent="Off";subPick.append(off);
    for(const [i,track] of tracks.entries()){
      const option=document.createElement("option");option.value=String(i);
      option.textContent=track.label||"Subtitles "+(i+1);subPick.append(option);
    }
  }
  subPick.value=String(tracks.findIndex(track=>track.mode==="showing"));
  subPick.disabled=!localReady()||!tracks.length;
  subAdd.disabled=!localReady()||previewSubPending||previewSubs?.loaded()>=subH.MAX_SUBS;
  applyPreviewCaptionAppearance();
}
function clearPreviewSubtitles(){
  if(!previewSubReady)return;
  previewSubToken++;previewSubPending=false;
  if(subDialog.open)subDialog.close();
  previewSubs?.clear();previewSubFilm=null;
  subStatus.textContent="";subFile.value="";
}
async function loadPreviewSubtitles(files){
  if(!previewSubReady||!previewSubs||!localReady()||previewSubPending)return;
  const token=previewSubToken,owner=source?.id;
  previewSubPending=true;syncPreviewSubtitleTracks();
  let added=0,refused=0,last=null,why="";
  try{
    for(const file of Array.from(files||[]).slice(0,subH.MAX_SUBS)){
      if(!localReady()||token!==previewSubToken||owner!==source?.id)return;
      if(previewSubs.loaded()>=subH.MAX_SUBS||!subH.isSubtitle(file)||file.size>subH.MAX_SUB_BYTES){refused++;continue}
      let text=null;
      try{text=await CaptionTools.read(file,session)}catch(err){why=err.message}
      if(!localReady()||token!==previewSubToken||owner!==source?.id)return;
      if(!text){refused++;continue}
      last=previewSubs.add({label:subH.subtitleLabel(file.name,source.title||"",previewSubs.loaded()),
        language:subH.languageOf(file.name,source.title||""),text,lettered:true,load:code=>CaptionTools.read(file,session,code)});
      added++;
    }
    if(last){
      endDialogue();
      for(const track of captionTracks())track.mode=track===last?"showing":"disabled";
    }
    subStatus.textContent=added?"Loaded "+added+" subtitle file"+(added===1?"":"s")+(refused?" · "+refused+" refused.":"."):
      why||"No readable subtitle files. Choose .srt, .vtt or .ass files under 5 MB.";
  }finally{
    if(token===previewSubToken){previewSubPending=false;syncPreviewSubtitleTracks()}
  }
}
if(previewSubReady){
  subButton.addEventListener("click",()=>{if(localReady()){syncPreviewSubtitleTracks();subDialog.showModal()}});
  subAdd.addEventListener("click",()=>{if(localReady()&&!subAdd.disabled){subFile.value="";subFile.click()}});
  subFile.addEventListener("change",()=>{void loadPreviewSubtitles(subFile.files)});
  subPick.addEventListener("change",()=>{
    if(!localReady())return;
    const tracks=captionTracks(),choice=Number(subPick.value);
    if(!Number.isInteger(choice)||choice< -1||choice>=tracks.length)return;
    endDialogue();
    for(const [i,track] of tracks.entries())track.mode=i===choice?"showing":"disabled";
    previewSubs?.picked(tracks[choice]||null);
    syncPreviewSubtitleTracks();
  });
  for(const control of [subPosition,subSize,subBackground])control.addEventListener("change",applyPreviewCaptionAppearance);
  for(const event of ["addtrack","removetrack","change"])video.textTracks?.addEventListener(event,syncPreviewSubtitleTracks);
}
function dialogueOwns(d){return d&&d.token===epoch&&video.getAttribute("src")===d.src}
function dialogueModes(d){return d.modes.every(([track,mode])=>track.mode===mode)}
function endDialogue(){
  const d=dialogue;dialogue=null;
  if(!d)return;
  // Release only the temporary mode we still own; preserve user changes to every track.
  if(dialogueOwns(d)&&d.track&&d.track.mode==="showing"&&captionTracks().includes(d.track))d.track.mode=d.before;
}
function replayDialogue(){
  if(!localTransportLive()||!metadataReady||video.seeking||!Number.isFinite(video.duration)||video.duration<=0||!Number.isFinite(video.currentTime)||video.currentTime<=0)return;
  const seconds=Number(replayLength.value);
  if(![5,10,15,20].includes(seconds))return;
  endDialogue();
  const end=Math.min(video.currentTime,video.duration),target=Math.max(0,end-seconds);
  const tracks=captionTracks();
  // Use only tracks the browser already exposes. Never acquire subtitles here.
  const track=tracks.some(t=>t.mode==="showing")?null:tracks.find(t=>t.mode==="hidden")||(tracks.length===1?tracks[0]:null);
  const before=track?.mode;
  if(track)track.mode="showing";
  dialogue={token:epoch,src:video.getAttribute("src"),track,before,end,target,pending:true,modes:tracks.map(t=>[t,t.mode])};
  try{video.currentTime=target}catch(_){endDialogue();return}
  note(track||tracks.some(t=>t.mode==="showing")?"Replaying dialogue · captions here · TV unchanged":"Replaying dialogue · no caption track selected · TV unchanged");
}
replay.addEventListener("click",replayDialogue);
video.addEventListener("seeking",()=>{
  if(dialogue&&(!dialogueOwns(dialogue)||!dialogue.pending||Math.abs(video.currentTime-dialogue.target)>.25))endDialogue();
});
video.addEventListener("seeked",()=>{
  if(!dialogue)return;
  if(!dialogueOwns(dialogue)||Math.abs(video.currentTime-dialogue.target)>.25)endDialogue();
  else dialogue.pending=false;
});
video.addEventListener("timeupdate",()=>{
  if(dialogue&&(!dialogueOwns(dialogue)||!dialogue.pending&&video.currentTime>=dialogue.end))endDialogue();
});
video.addEventListener("ended",()=>endDialogue());
video.textTracks?.addEventListener("change",()=>{if(dialogue&&!dialogueModes(dialogue))endDialogue()});
video.textTracks?.addEventListener("addtrack",()=>endDialogue());
video.textTracks?.addEventListener("removetrack",()=>endDialogue());
video.addEventListener("loadeddata",()=>{
  if(firstFrameStart>0){video.dataset.firstFrameMs=String(Math.round(performance.now()-firstFrameStart));firstFrameStart=0}
});
video.addEventListener("playing",()=>{
  if(localTransportLive()&&!video.paused&&!video.seeking)note("Playing here · TV unchanged");
});
video.addEventListener("pause",()=>{
  if(localTransportLive()&&video.paused){
    wantsPlayback=false;note("Paused here · drag the local timeline to inspect a frame");
  }
});
for(const event of ["waiting","stalled"])video.addEventListener(event,()=>{
  if(localTransportLive()&&!video.paused&&!video.seeking&&video.readyState<3)
    note("Buffering here · TV unchanged");
});
video.addEventListener("seeking",()=>{
  if(localTransportLive()&&metadataReady&&video.seeking)note("Seeking here · TV unchanged");
});
video.addEventListener("seeked",()=>{
  if(!localTransportLive()||!metadataReady||video.seeking)return;
  if(video.paused)note("Paused here · drag the local timeline to inspect a frame");
  else if(video.readyState<3)note("Buffering here · TV unchanged");
  else note("Playing here · TV unchanged");
});
video.addEventListener("ended",()=>{
  if(!localReady()||!video.ended)return;
  const index=playlist.findIndex(row=>row.id===source?.id);
  if(autoplay.checked&&index>=0&&playlist[index+1])moveLocal(1);
  else note("Finished here · TV unchanged");
});
video.addEventListener("error",()=>{
  if(!running||!video.error||!video.hasAttribute("src"))return;
  if(source?.server){
    const text=video.error.code===2?"Local playback unavailable. Retry or choose another item.":ELSEWHERE,told=tell("error");
    clear();note(text);void told.then(lost=>{if(lost&&!running)note(lost)});return;
  }
  if(!preparedAttempted&&nativeGeneration&&[3,4].includes(video.error.code)){
    const position=metadataReady&&Number.isFinite(video.currentTime)?Math.max(0,video.currentTime):startAt;
    void prepareLocal(nativeGeneration,position);return;
  }
  clear();note("Local playback unavailable. Retry or choose another item.");
});
// The chooser is a separate modal, never part of the inline player layout.
const chooser=document.getElementById("localPreviewChooser");
const disclosure=document.getElementById("localPreviewDisclosure");
function closeQueueChooser(){
  if(chooser?.open)chooser.close();
}
disclosure?.addEventListener("click",event=>{
  event.preventDefault();
  if(session&&source&&!root.hidden&&chooser&&!chooser.open)chooser.showModal();
});
document.getElementById("localPreviewChooserCancel")?.addEventListener("click",closeQueueChooser);
// Keyboard activity in the modal must not bubble to room transport shortcuts.
chooser?.addEventListener("keydown",event=>event.stopPropagation());
play.addEventListener("click",()=>{
  if(!chooser?.open||!session||!source||running)return;
  closeQueueChooser();void begin();
});
device?.addEventListener("click",()=>{
  if(chooser?.open&&session&&source&&playlist.some(row=>row.id===source.id)){
    closeQueueChooser();
    window.dispatchEvent(new CustomEvent("sc-play-to-device",{detail:{id:source.id}}));
  }
});
stop.addEventListener("click",()=>{clear();removed=false;ready();root.open=false;document.getElementById("localPreviewDisclosure")?.focus()});
root.addEventListener("toggle",()=>{if(running&&!root.open)root.open=true});
window.addEventListener("pagehide",()=>clear());
window.scLocalPreview={
  update(s,credential){
    // Placement is static below the room transport. Receiver status never
    // opens the independent queued-media disclosure or moves its video.
    const external=!!(s&&(s.external_view||s.external||s.state==="EXTERNAL"));
    root.dataset.external=String(external);
    roomBusy=!!(s&&(s.active||s.preparing));
    const changedSession=session!==credential;
    if(changedSession){closeQueueChooser();clear();source=null;session=credential;removed=false;chosenLocal=null;root.open=false;picture.open=false;resetPicture()}
    updatePlaylist(credential?s:null);
    syncRoomTimeline();
    if(running){
      const current=playlist.find(row=>row.id===source?.id);
      if(current){source={...source,title:current.title};root.hidden=false;root.open=true;if(device)device.disabled=false;syncControls();return}
      closeQueueChooser();clear();removed=true;
    }
    const next=credential?select(s):null;
    if(source?.key!==next?.key){source=next;if(!removed)ready()}
    else source=next;
    root.hidden=!source&&!removed;
    if(!source)closeQueueChooser();
    if(root.hidden)root.open=false;
    play.disabled=!source;if(device)device.disabled=!source;syncControls();
    if(removed){root.open=true;note("Local playback stopped: the current item was removed from the room queue.")}
  },
  reset(){roomBusy=false;clear();closeQueueChooser();source=session=null;removed=false;chosenLocal=null;picture.open=false;resetPicture();updatePlaylist(null);root.hidden=true;root.open=false;delete root.dataset.external;note("")},
  active(){return running}
};
})();
"""


def panel_html() -> str:
    # Like the other inline components, retain an explicit script type.
    # The bare script tag is reserved for the room controller's test boundary.
    markup = (HTML.replace("__SC_LOCAL_LISTENING__", portal_local_audio.html())
              .replace("__SC_CAPTION_TOOLS__", portal_caption_tools.html("localPreview", drawn=True)))
    return f'<style>{CSS}{portal_caption_tools.CSS}</style>{markup}<script type="text/javascript">{SCRIPT}</script>{portal_local_audio.assets()}'
