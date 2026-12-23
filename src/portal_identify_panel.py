"""Live pane box: type what an unrecognised stream is, confirm the match (#4241).

Markup, style and script for the small box under the Live timeline. It appears
only while ``status.external.needs_identity`` is true (nothing the receiver or a
paired tab reports identifies the media) and talks to ``/api/external/*``.
"""
from __future__ import annotations

HTML = (
    '<button id="identifySource" type="button" class="secondary" hidden title="Correct or identify the shared tab title without changing playback">Identify / change title</button>'
    '<form id="identifyBox" class="identify" hidden autocomplete="off">'
    '<label for="identifyTitle">Know what is playing?</label> <span id="identifyHint" class="muted" hidden></span>'
    '<input id="identifyTitle" name="identifyTitle" type="text" maxlength="120" enterkeyhint="search" '
    'placeholder="Type the film or show, e.g. Field of Dreams" '
    'title="SmoothCast searches film and TV catalogues for this name, then asks you to confirm the match.">'
    '<button id="identifyFind" type="submit" class="secondary" '
    'title="Search film and TV catalogues for this name">Find it</button></form>\n'
    '<div id="identifyGuess" class="identify" role="group" aria-labelledby="identifyLabel" hidden>'
    '<div id="identifyChoices" role="group" aria-label="Ranked catalogue matches"></div>'
    '<p><strong id="identifyLabel"></strong> <span id="identifyLength" class="muted" '
    'title="Catalogue running time; the version on screen can differ"></span></p>'
    '<label id="identifyAtLabel" for="identifyAt">Now at <span class="muted">(optional)</span></label>'
    '<input id="identifyAt" type="text" inputmode="numeric" maxlength="8" placeholder="1:02:30" '
    'title="Where the film is right now, so the playhead starts in the right place. '
    'Leave empty to count from when the cast started.">'
    '<button id="identifyYes" type="button" title="Use this title, artwork and length">Yes</button>'
    '<button id="identifyNo" type="button" class="secondary" title="Show the next match">No</button></div>\n'
    '<p id="identifyStatus" class="field-hint" role="status" aria-live="polite" hidden></p>\n'
    '<p id="identifyDone" class="identify field-hint" hidden><span>Title confirmed by a room member.</span>'
    '<button id="identifyForget" type="button" class="secondary" '
    'title="Remove this title and search again">Change</button></p>\n')

from portal_identify_css import CSS  # noqa: F401 - re-exported for portal.py

JS = r"""
// Typed title for an unrecognised external stream (#4241). Shown only while status.external.needs_identity.
let identifyRows=[],identifyIndex=0,identifyBusy=false,identifyRendered=null,identifyManual=false,identifySession=null,identifySourceTitle="",identifyAutoSession=null;
function identifySay(text){const n=$("identifyStatus");n.textContent=text||"";n.hidden=!text}
// "1:02:30", "62:30" or whole minutes; null when empty, NaN when unreadable.
function identifyClock(text){const t=String(text||"").trim();if(!t)return null;if(!/^\d{1,3}(:[0-5]?\d){0,2}$/.test(t))return NaN;const p=t.split(":").map(Number);return p.length===1?p[0]*60:p.reduce((a,b)=>a*60+b,0)}
function identifyShow(){const row=identifyRows[identifyIndex];$("identifyGuess").hidden=!row;$("identifyBox").hidden=!!row;
  const choices=$("identifyChoices");if(identifyRendered!==identifyRows){identifyRendered=identifyRows;
    choices.replaceChildren(...identifyRows.map((candidate,i)=>{const button=document.createElement("button");
    button.type="button";button.className="secondary";const text=document.createElement("span");
    text.textContent=String(candidate.label||"")+(candidate.runtime>0?" · "+clock(candidate.runtime):"")+(candidate.remembered?" · Previously confirmed":"");
    if(typeof candidate.artwork==="string"&&/^\/api\/external\/artwork\?token=[0-9a-f]{32}$/.test(candidate.artwork)){
      const image=document.createElement("img");image.alt="";image.loading="lazy";image.src=candidate.artwork;
      image.addEventListener("error",()=>image.remove(),{once:true});button.append(image)}
    button.append(text);button.disabled=identifyBusy;
    button.addEventListener("click",()=>{identifyIndex=i;identifyShow()});return button}))}
  Array.from(choices.children).forEach((button,i)=>button.setAttribute("aria-pressed",String(i===identifyIndex)));
  if(row){$("identifyLabel").textContent=String(row.label||"")+"?";$("identifyLength").textContent=row.runtime>0?clock(row.runtime):""}}
function identifyRender(d){const s=d&&d.state&&typeof d.state==="object"?d.state:d,x=s&&s.external&&typeof s.external==="object"?s.external:null;
  const session=x&&x.identity_session||null,paired=!!(x&&x.sender_identification_available),confirmed=!!(x&&x.manual_identified);
  if(session!==identifySession){identifySession=session;identifyManual=false;identifyRows=[]}
  identifySourceTitle=paired?String(x.title||""):"";
  const need=!!(x&&x.needs_identity)||(paired&&identifyManual&&!confirmed);
  $("identifySource").hidden=!paired||identifyManual||confirmed;
  $("identifyAt").hidden=paired;$("identifyAtLabel").hidden=paired;
  if(!need){identifyRows=[];$("identifyGuess").hidden=true;$("identifyBox").hidden=true;if(!identifyBusy)identifySay("")}
  else if(!identifyRows.length){$("identifyGuess").hidden=true;$("identifyBox").hidden=false}
  const h=x&&x.identity_hint,hint=h?[h.provider,h.length].filter(Boolean).join(" · "):"";
  $("identifyHint").textContent=hint;$("identifyHint").hidden=!hint||!need;
  $("identifyDone").hidden=!confirmed;
  // One automatic guess per stream: search the title the stream itself reports, then ask "Is this X?".
  // The "Title unavailable" placeholder is not a reported title (#8918).
  const raw=x&&typeof x.title==="string"?x.title.trim():"",reported=/^(?:media )?title unavailable$/i.test(raw)?"":raw;
  if(need&&session&&!identifyBusy&&!identifyRows.length&&reported.length>=2&&identifyAutoSession!==session){
    identifyAutoSession=session;$("identifyTitle").value=reported.slice(0,120);$("identifyBox").requestSubmit()}}
$("identifySource").addEventListener("click",()=>{identifyManual=true;$("identifySource").hidden=true;$("identifyTitle").value=identifySourceTitle;$("identifyBox").hidden=false;$("identifyTitle").focus()});
function identifyWorking(on){identifyBusy=on;for(const id of ["identifyFind","identifyYes","identifyNo"])$(id).disabled=on;for(const button of $("identifyChoices").children)button.disabled=on}
$("identifyBox").addEventListener("submit",async event=>{event.preventDefault();if(identifyBusy)return;
  const query=$("identifyTitle").value.trim();if(query.length<2){identifySay("Type the name of the film or show.");return}
  identifyWorking(true);identifySay("Searching film and TV catalogues…");
  try{const r=await post("/api/external/identify",{query});identifyRows=Array.isArray(r.candidates)?r.candidates:[];identifyIndex=0;identifySay("");identifyShow()}
  catch(error){identifySay(error.message)}finally{identifyWorking(false)}});
$("identifyYes").addEventListener("click",async()=>{if(identifyBusy)return;const position=$("identifyAt").hidden?null:identifyClock($("identifyAt").value);
  if(Number.isNaN(position)){identifySay("Write the time like 1:02:30.");return}
  identifyWorking(true);
  try{await post("/api/external/confirm",{choice:identifyIndex,position});identifyManual=false;identifyRows=[];identifyShow();$("identifyBox").hidden=true;$("identifyTitle").value="";$("identifyAt").value="";identifySay("");await refresh()}
  catch(error){identifyRows=[];identifyShow();identifySay(error.message)}finally{identifyWorking(false)}});
$("identifyNo").addEventListener("click",()=>{identifyIndex++;if(identifyIndex<identifyRows.length)return identifyShow();
  identifyRows=[];identifyShow();identifySay("No other match. Check the spelling, or add the year.");$("identifyTitle").focus()});
$("identifyForget").addEventListener("click",async()=>{try{await post("/api/external/forget",{});identifyManual=false;await refresh()}catch(error){identifySay(error.message)}});
{const base=applyStatus;applyStatus=function(d){const result=base(d);try{identifyRender(d)}catch(_){}return result}}
"""
