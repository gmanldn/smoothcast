"""The Live card's subtitle line: what this film has, and the next step (GTK-free).

The room status carries the facts; an unknown is never shown as "no subtitles".
Its first button opens the existing Smart Subtitles or Transcribe dialog, so those
changes keep that dialog's own session fence and permissions. The second opens a
subtitle file for the film that was playing when it was pressed (#8528).
"""
from __future__ import annotations

CSS = """
#dashboard #playback #liveSubtitles{grid-column:1/-1;display:flex;flex-wrap:wrap;align-items:center;gap:var(--sc-space-sm);margin:0}
#dashboard #playback #liveSubtitles[hidden]{display:none}
#liveSubtitlesText{flex:1 1 12rem;min-width:0;margin:0;overflow-wrap:anywhere}
#liveSubtitlesNote{flex:1 1 100%;margin:0;overflow-wrap:anywhere}
#dashboard #playback :is(#liveSubtitlesGo,#liveSubtitlesOpen){flex:0 0 auto;min-height:44px;max-width:100%;white-space:normal}
"""

_SCRIPT = r"""(()=>{
const get=id=>document.getElementById(id);
const MAX_BYTES=5*1024*1024;
let target="",current=null,picked="",sending=false;
// {text,label,target} for a room status, or null when nothing true can be said.
function line(s){
  if(!s||!s.active||s.external_view)return null;
  if(s.can_set_captions)return {text:"YouTube captions can be turned on or off.",label:"Captions…",target:"subtitlesOpen"};
  const info=s.subtitle_info;
  if(!info||typeof info!=="object"){
    const tracks=Array.isArray(s.subtitle_tracks)?s.subtitle_tracks.filter(t=>t&&t.available):[];
    if(!tracks.length)return null;
    return {text:tracks.length===1?"This film has 1 subtitle track.":"This film has "+tracks.length+" subtitle tracks.",
      label:"Choose subtitles…",target:"subtitlesOpen"};
  }
  if(info.state==="elsewhere")return {text:info.text,label:"",target:""};
  if(info.state==="on")return {text:"Subtitles on: "+info.showing,label:"Change subtitles…",target:"subtitlesOpen"};
  if(info.state==="available"){
    const found=info.count===1?"1 subtitle choice":info.count+" subtitle choices";
    return {text:info.failed?"The subtitles could not be added to the picture. "+found+" available.":"Subtitles off. "+found+" available.",
      label:"Choose subtitles…",target:"subtitlesOpen"};
  }
  if(info.state==="none")return {text:info.unsupported?"This film’s subtitles are in a format SmoothCast cannot show.":"No usable subtitles found for this film.",
    label:"Transcribe speech…",target:"transcriptOpen"};
  return null;
}
function paint(view,stale){
  const row=get("liveSubtitles"),text=get("liveSubtitlesText"),go=get("liveSubtitlesGo");
  if(!row||!text||!go)return;
  row.hidden=!view;go.hidden=!view?.label;go.disabled=Boolean(stale);
  target=view&&view.target||"";
  // Written only on a change: the text is a live region.
  if(view&&text.textContent!==view.text)text.textContent=view.text;
  if(view&&go.textContent!==view.label)go.textContent=view.label;
}
get("liveSubtitlesGo").addEventListener("click",()=>{
  if(!target)return;
  get(target)?.click();
  const pick=get("subtitleTrackJump");
  if(target==="subtitlesOpen"&&get("subtitlesDialog")?.open&&pick&&!pick.disabled&&!get("subtitleTrackRow").hidden)pick.focus();
});
// Only the background room's own film publishes subtitle facts, and only it can take a file.
function openers(s){
  const can=Boolean(s&&s.active&&!s.external_view&&s.session_id&&["none","available","on"].includes(s.subtitle_info?.state));
  get("liveSubtitlesOpen").hidden=!can;
  get("subtitleFileOpen").hidden=!can;
  for(const id of ["liveSubtitlesOpen","subtitleFileOpen"])get(id).disabled=sending||!can||Boolean(s.starting);
  // Clear only this row's own note: the dialog's message may be the captions answer.
  if(!can&&get("liveSubtitlesNote").textContent)say("");
}
function say(text){
  const note=get("liveSubtitlesNote");note.textContent=text;note.hidden=!text;
  if(get("subtitlesDialog")?.open)get("subtitleFeedback").textContent=text;
}
// The dialog comes before this row in the page, so both buttons exist here.
function wire(){
  for(const id of ["liveSubtitlesOpen","subtitleFileOpen"])get(id).addEventListener("click",()=>{
    if(sending||!current)return;
    picked=current.session_id;get("subtitleFile").value="";get("subtitleFile").click();  // fenced to this film
  });
  get("subtitleFile").addEventListener("change",async()=>{
    const file=get("subtitleFile").files[0];
    if(!file||sending)return;
    if(!/\.(srt|vtt)$/i.test(file.name))return say("Choose an .srt or .vtt subtitle file.");
    if(!file.size||file.size>MAX_BYTES)return say("Choose a subtitle file up to 5 MB that is not empty.");
    sending=true;openers(current);say("Opening "+file.name+"…");
    try{
      const url=await new Promise((done,failed)=>{const r=new FileReader();r.onload=()=>done(r.result);r.onerror=()=>failed(Error("The file could not be read."));r.readAsDataURL(file)});
      const reply=await post("/api/subtitles/open",{name:file.name,data:url.slice(url.indexOf(",")+1),expected_session_id:picked});
      say(reply.message||"Subtitle file opened.");
    }catch(error){say(error.message||"The subtitle file could not be opened.")}
    finally{sending=false;openers(current)}
  });
}
wire();
window.scLiveSubtitles={line,update:s=>{current=s;paint(line(s));openers(s)},
  stale:s=>{current=null;paint(s.active&&s.subtitle_line&&s.subtitle_button?{text:s.subtitle_line,label:s.subtitle_button}:null,true);openers(null)}};
})();"""


def line_html() -> str:
    """The row under Now Playing. Typed script: the page script stays the first plain one."""
    return ('<div id="liveSubtitles" role="group" aria-label="Subtitles for what is playing" hidden>'
            '<p id="liveSubtitlesText" role="status"></p>'
            '<button id="liveSubtitlesGo" type="button" class="secondary" data-entry-action="true" '
            'aria-haspopup="dialog" title="Open the subtitle or transcript controls for this film"></button>'
            '<button id="liveSubtitlesOpen" type="button" class="secondary" data-entry-action="true" '
            'title="Show an .srt or .vtt file from this device on the TV" hidden>Open subtitle file…</button>'
            '<input id="subtitleFile" type="file" accept=".srt,.vtt" aria-label="Subtitle file" hidden>'
            '<p id="liveSubtitlesNote" class="field-hint" role="status" hidden></p>'
            '<script type="text/javascript">' + _SCRIPT + '</script></div>')
