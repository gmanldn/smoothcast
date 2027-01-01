"""Beside the setting that keeps transcripts: how many there are, and the button that deletes them (#8530)."""
from __future__ import annotations

_PANEL = """<div id="keptTranscripts"><p id="keptTranscriptsCount" class="field-hint" role="status"></p>
<div class="actions"><button type="button" data-entry-action="true" id="keptTranscriptsDelete" class="secondary" hidden>Delete all kept transcripts</button></div>
<script type="text/javascript">
(()=>{
const get=id=>document.getElementById(id),box=get("keptTranscripts"),status=get("keptTranscriptsCount"),button=get("keptTranscriptsDelete");
get("hostSetting-keep_transcripts")?.closest("label").after(box);
async function ask(op){
  if(typeof csrf==="undefined"||!csrf)return;
  try{
    const {count,stuck}=await post("/api/transcript",{op});
    status.textContent=count?count+(count===1?" transcript is":" transcripts are")+" kept on this computer.":"No transcript is kept on this computer.";
    if(stuck)status.textContent=stuck+(stuck===1?" file":" files")+" could not be deleted. SmoothCast can no longer read "+(stuck===1?"it":"them")+" and tries again when it starts next.";
    button.hidden=!count;
  }catch(error){status.textContent=error.message||"The kept transcripts could not be counted."}
}
button.addEventListener("click",()=>{
  if(window.confirm("Delete every transcript, on the disk and in this room? Films being transcribed now stop too."))return ask("forget_all");
});
// Before the page's own listener, which saves the change.
document.addEventListener("change",event=>{
  const input=event.target;
  if(input.id!=="hostSetting-keep_transcripts")return;
  if(!input.checked&&!window.confirm("Switching this off deletes every kept transcript from this computer. Switch it off?")){
    input.checked=true;event.stopPropagation();return;
  }
  setTimeout(()=>ask("kept"),1500);  // once it is saved
},true);
new IntersectionObserver(rows=>{if(rows.some(row=>row.isIntersecting))ask("kept")}).observe(box);
})();
</script></div>"""


def panel_html() -> str:
    return _PANEL
