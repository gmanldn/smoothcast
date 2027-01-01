"""The transcript controls in the Smart Subtitles dialog, and the live line under Now Playing (#8530)."""
from __future__ import annotations

import speech_models


def panel_html() -> str:
    """Controls inside the Smart Subtitles dialog."""
    return (_PANEL.replace("__SC_SPEECH_ABOUT__", speech_models.about_html("transcriptAbout"))
            .replace("__SC_SPEECH_SIZE__", speech_models.SUMMARY).replace("__SC_SPEECH_UPGRADE__", speech_models.UPGRADE)
            .replace("__SC_INSTALL_TEXT__", speech_models.INSTALL_TEXT))


def line_html() -> str:
    """The live line under Now Playing, outside the modal dialog."""
    return ('<p id="transcriptLine" class="transcript-line" aria-live="polite" style="grid-column:1/-1;text-align:center;overflow-wrap:anywhere;margin:0" hidden></p>'
            '<p id="transcriptProgress" class="field-hint" style="grid-column:1/-1;text-align:center;margin:0" hidden></p>')


_PANEL = r"""<section id="transcriptPanel" aria-labelledby="transcriptHeading">
<h3 id="transcriptHeading">Live transcript</h3>
<p class="field-hint">For a film file, speech recognition runs on the SmoothCast computer and shows its text on this page; only whoever runs SmoothCast can start it or put it on the TV. Recognition can be wrong or late. <strong>Show on TV</strong> burns the captions into the picture for everyone watching: it first transcribes further ahead, then restarts the picture at the current point. Captions on the TV start where the transcript started, and the picture may restart again later if they run out. The part of the film before that is read after the rest, for the transcript. Keep this page open so that can happen. For a YouTube video, Start fetches YouTube's own caption text instead (no audio or video download) when external video lookup is on in Settings; it is shown on this page only, is unofficial and may stop working.</p>
<div class="actions"><button type="button" data-entry-action="true" id="transcriptInstall" hidden>Install speech engine</button>
<button type="button" data-entry-action="true" id="transcriptStart" hidden disabled>Start transcript</button>
<button type="button" data-entry-action="true" id="transcriptStop" hidden>Stop transcript</button>
<button type="button" data-entry-action="true" id="transcriptTvOn" hidden>Show on TV</button>
<button type="button" data-entry-action="true" id="transcriptTvOff" hidden>Stop updating TV captions</button></div>
<label id="transcriptAutoRow" class="toggle" hidden><input type="checkbox" id="transcriptAuto"><span>Transcribe film files automatically when they play</span></label>
<p id="transcriptStatus" role="status"></p>
__SC_SPEECH_ABOUT__
<p id="transcriptTvStatus" role="status"></p>
<script type="text/javascript">
(()=>{
const get=id=>document.getElementById(id);
let saving=false,running=false,asking=false,follow=false,probed=false,refusal="",state="",idle=0,told=false,installing=false;
const words={missing:"The speech engine is not installed. __SC_SPEECH_SIZE__",
  unavailable:"Speech recognition cannot be installed into this copy of SmoothCast.",
  installing:"Installing the speech engine.",ready:"Ready.",
  running:"Transcribing from the current position.",finished:"Transcript complete.",
  upgrade:"__SC_SPEECH_UPGRADE__"};
function analysisText(a){
  if(!a||!Number.isFinite(a.processed_seconds)||a.processed_seconds<0)return "";
  const elapsed=Math.floor(a.processed_seconds);
  const clock=s=>Math.floor(s/60)+":"+String(Math.floor(s%60)).padStart(2,"0");
  let text="Audio analysed: "+clock(elapsed);
  if(Number.isFinite(a.fraction)&&a.fraction>=0&&a.fraction<=1)text+=" · "+Math.floor(a.fraction*100)+"%";
  const eta=a.eta_seconds;
  if(Array.isArray(eta)&&eta.length===2&&eta.every(n=>Number.isFinite(n)&&n>=0)&&eta[1]>=eta[0])
    text+=" · transcription ETA "+clock(eta[0])+"–"+clock(eta[1]);
  return text;
}
__SC_INSTALL_TEXT__
function show(d){
  running=d.state==="running";follow=!!d.follow;
  if(d.state!==state)refusal="";  // a refusal holds until the state moves or another press
  state=d.state;
  const line=get("transcriptLine");
  const yt=!!d.youtube;
  line.textContent=d.line||(running&&!d.cues?"Listening…":"");line.hidden=!line.textContent;
  const progress=get("transcriptProgress");
  if(progress){const text=running?analysisText(d.analysis):"";if(progress.textContent!==text)progress.textContent=text;progress.hidden=!text;}
  const host=!!d.can_control,offer=host&&!!d.upgrade;
  installing=!!d.installing;
  get("transcriptInstall").hidden=!(offer||host&&(installing||d.state==="missing"));
  get("transcriptInstall").textContent=installing?"Cancel the install":offer?"Install better speech models":"Install speech engine";
  get("transcriptAbout").hidden=!host||d.state==="unavailable"||yt;
  if(!told&&!get("transcriptInstall").hidden)told=get("transcriptAbout").open=true;  // read before the press, not after it
  get("transcriptStart").hidden=!host||running||(d.state==="finished"&&!yt);  // all of it has been read
  get("transcriptAutoRow").hidden=!host;
  if(!saving)get("transcriptAuto").checked=!!d.auto;
  get("transcriptStart").disabled=!(d.state==="ready"||d.state==="finished");
  get("transcriptStop").hidden=!host||!(running||(yt&&d.state!=="ready"));
  get("transcriptStatus").textContent=refusal||d.error||(d.state==="fetching"?"Fetching YouTube captions.":d.label||d.ending)||(words[d.state]||"")+(offer?" "+words.upgrade:"")+(d.installing&&d.state!=="installing"?" "+words.installing:"")+installText(d.install);
  get("transcriptTvOn").hidden=!host||yt||!!d.tv_wanted||!(running||d.state==="finished");
  get("transcriptTvOff").hidden=!host||!d.tv_wanted;
  get("transcriptTvStatus").textContent=d.tv_note||"";
}
async function ask(op){
  try{show(await post("/api/transcript",{op}))}
  catch(error){
    const text=error.message||"The transcript request failed.";
    if(op!=="status")refusal=text;
    get("transcriptStatus").textContent=text;
  }
}
for(const [id,op] of [["transcriptInstall","install"],["transcriptStart","start"],["transcriptStop","stop"],["transcriptTvOn","tv_on"],["transcriptTvOff","tv_off"]])
  get(id).addEventListener("click",()=>{refusal="";return ask(op==="install"&&installing?"install_cancel":op)});
get("transcriptAuto").addEventListener("change",async()=>{
  const box=get("transcriptAuto");refusal="";saving=box.disabled=true;
  try{await post("/api/settings",{key:"auto_transcript",value:box.checked})}
  catch(error){box.checked=!box.checked;refusal=error.message||"The setting could not be saved.";get("transcriptStatus").textContent=refusal}
  finally{saving=box.disabled=false}
});
// Every second while the dialog is open or text is ahead of playback. Otherwise every fifth
// while the room casts or a line is up, so someone already here sees a transcript start and end.
setInterval(async()=>{
  if(asking||document.hidden||typeof csrf==="undefined"||!csrf)return;
  if(!(!probed||running||follow||get("subtitlesDialog").open)){
    const s=typeof shortcutState==="undefined"?null:shortcutState;  // the page's last status
    if(!(!get("transcriptLine").hidden||s&&s.active&&!s.external_view)||++idle<5)return;
  }
  idle=0;asking=true;try{await ask("status")}finally{asking=false;probed=true}
},1000);
})();
</script></section>"""
