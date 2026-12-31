"""The Live card's subtitle line: what this film has, and the next step (GTK-free).

The room status carries the facts; an unknown is never shown as "no subtitles".
The one button opens the existing Smart Subtitles or Transcribe dialog, so every
change keeps that dialog's own session fence and permissions.
"""
from __future__ import annotations

CSS = """
#dashboard #playback #liveSubtitles{grid-column:1/-1;display:flex;flex-wrap:wrap;align-items:center;gap:8px;margin:0}
#dashboard #playback #liveSubtitles[hidden]{display:none}
#liveSubtitlesText{flex:1 1 12rem;min-width:0;margin:0;overflow-wrap:anywhere}
#dashboard #playback #liveSubtitlesGo{flex:0 0 auto;min-height:44px;max-width:100%;white-space:normal}
"""

_SCRIPT = r"""(()=>{
const get=id=>document.getElementById(id);
let target="";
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
  row.hidden=!view;go.disabled=Boolean(stale);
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
window.scLiveSubtitles={line,update:s=>paint(line(s)),
  stale:s=>paint(s.active&&s.subtitle_line&&s.subtitle_button?{text:s.subtitle_line,label:s.subtitle_button}:null,true)};
})();"""


def line_html() -> str:
    """The row under Now Playing. Typed script: the page script stays the first plain one."""
    return ('<div id="liveSubtitles" role="group" aria-label="Subtitles for what is playing" hidden>'
            '<p id="liveSubtitlesText" role="status"></p>'
            '<button id="liveSubtitlesGo" type="button" class="secondary" data-entry-action="true" '
            'aria-haspopup="dialog" title="Open the subtitle or transcript controls for this film"></button>'
            '<script type="text/javascript">' + _SCRIPT + '</script></div>')
