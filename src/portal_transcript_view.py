"""The full transcript of what is casting, opened from Now Playing (#9948). GTK-free.

The page keeps its own copy of the cues and reads only what is new, only while the
view is open. Caption text is third-party text: it is placed with ``textContent``,
never as markup. A cue may carry an optional 0-based ``speaker``; the colour is
never the only signal, every section is also labelled.
"""
from __future__ import annotations

from portal_transcript_fix_js import FIX_JS
from portal_transcript_style import SPEAKER_COLOURS, STYLE
import portal_speech_model
import speech_models
import transcript_words

BUTTON = ('<button id="transcriptOpen" data-entry-action="true" type="button" class="secondary" '
          'aria-haspopup="dialog" aria-controls="transcriptDialog" '
          'title="Estimate and prepare the full transcript of this cast" hidden>Transcribe…</button>')

_SCRIPT = r"""(()=>{
__SC_INSTALL_TEXT__
const get=id=>document.getElementById(id);
const el=(tag,text,name)=>{const n=document.createElement(tag);if(text)n.textContent=text;if(name)n.className=name;return n};
const PAUSE=2,LONG_PAUSE=30;  // a section ends at a clear pause (speaker unknown) or a very long one
const dialog=get("transcriptDialog"),list=get("transcriptList"),search=get("transcriptSearch");
let token=0,cues=[],rows=[],sections=[],talk=new Map(),info={},title="",begins=0,covered=0,complete=false;
let following=true,asking=false,again=false,refusal="",current=null,names={},editing="",starting=false;
let film="",filmTitle="";  // a film of the queue instead of what is playing
let got=0,fixes=0,gone=[],fixing=false,undo=null,able=false;  // lines and corrections received; lines removed; correcting now
const clock=(s,ms)=>{const t=Math.max(0,Math.round(s*1000)),p=(n,w)=>String(n).padStart(w||2,"0");
  const base=p(Math.floor(t/3600000))+":"+p(Math.floor(t/60000)%60)+":"+p(Math.floor(t/1000)%60);
  return ms?base+","+p(t%1000,3):base};
const span=s=>{if(s<59.95)return s.toFixed(1)+" s";const t=Math.round(s);
  return t<3600?Math.floor(t/60)+" min "+String(t%60).padStart(2,"0")+" s"
    :Math.floor(t/3600)+" h "+String(Math.floor(t/60)%60).padStart(2,"0")+" min"};
const who=key=>key===null?"Unknown speaker":names[key]||"Speaker "+(key+1);
const heading=s=>who(s.key)+" · "+clock(s.start)+" – "+clock(s.end)+" · "+span(s.end-s.start);
function reset(){
  cues=[];rows=[];sections=[];talk=new Map();current=null;complete=false;covered=0;following=true;got=fixes=0;gone=[];undo=null;
  list.replaceChildren(get("transcriptRollup"));
}
// An earlier part arrives after later lines: lay the sections out again, holding the reader's place.
function redraw(more){
  const top=list.scrollTop,held=rows.find(row=>!row.node.hidden&&row.node.offsetTop>=top);
  const offset=held?held.node.offsetTop-top:0,every=cues.concat(gone,more).sort((a,b)=>a.start-b.start),all=every.filter(cue=>cue.text);
  gone=every.filter(cue=>!cue.text);
  cues=[];rows=[];sections=[];talk=new Map();current=null;
  list.replaceChildren(get("transcriptRollup"));all.forEach(add);
  const again=held&&rows.find(row=>row.cue===held.cue);
  if(again&&!following)list.scrollTop=again.node.offsetTop-offset;
}
function append(more){
  let last=cues.length?cues[cues.length-1].start:0;
  if(more.every(cue=>cue.text&&cue.start>=last&&(last=cue.start)>=0))more.forEach(add);else redraw(more);
}
function mark(row){
  const q=search.value.trim().toLowerCase(),text=row.cue.text,low=text.toLowerCase();
  const parts=[];let at=0,hit=q&&low.length===text.length?low.indexOf(q):-1;
  while(hit>=0){parts.push(text.slice(at,hit),el("mark",text.slice(hit,hit+q.length)));at=hit+q.length;hit=low.indexOf(q,at)}
  parts.push(text.slice(at));row.words.replaceChildren(...parts);
  row.node.hidden=Boolean(q)&&!low.includes(q);
}
function add(cue){
  const key=Number.isInteger(cue.speaker)&&cue.speaker>=0?cue.speaker:null;
  let s=sections[sections.length-1];
  const total=talk.get(key)||{seconds:0,count:0,estimated:false};talk.set(key,total);
  if(!s||s.key!==key||cue.start-s.end>=(key===null?PAUSE:LONG_PAUSE)){
    s={key,start:cue.start,end:cue.end,rows:[],node:el("section","",key===null?"section":"section sp"+key%__COLOURS__),head:el("h3")};
    s.node.append(s.head);list.insertBefore(s.node,get("transcriptRollup"));sections.push(s);total.count++;
  }
  s.end=Math.max(s.end,cue.end);s.head.textContent=heading(s);
  const span=Math.max(0,cue.end-cue.start),measured=cue.speech_seconds;
  const valid=Number.isFinite(measured)&&measured>=0&&measured<=span+0.001;
  total.seconds+=valid?Math.min(span,measured):span;total.estimated||=!valid;
  const row={cue,node:el("div","","cue"),words:el("span"),at:el("button","","at"),section:s};
  row.at.type="button";row.at.disabled=!able;row.at.append(el("time",clock(cue.start)));row.at.addEventListener("click",()=>jump(cue));
  row.words.dir="auto";row.node.append(row.at,row.words);  // Arabic and Hebrew lines run from the right
  if(fixing)offerFix(row);s.node.append(row.node);
  cues.push(cue);rows.push(row);s.rows.push(row);mark(row);
  if(!row.node.hidden)s.node.hidden=false;else if(s.rows.length===1)s.node.hidden=true;
}
function coverage(){
  if(!cues.length)return "";
  const to=Math.max(covered,cues[cues.length-1].end);
  if(complete)return begins<1?"Covers the whole film.":"Covers "+clock(begins)+" to the end of the film.";
  return (info.token===token&&token?"Covers only what has been transcribed so far: ":"Covers only what had been transcribed when it stopped: ")+clock(begins)+" to "+clock(to)+(cues[0].start<begins?", and part of the film before that.":".");
}
function rollup(){
  const all=[...talk].sort((a,b)=>(a[0]===null)-(b[0]===null)||a[0]-b[0]);
  const speech=all.reduce((n,[,t])=>n+t.seconds,0);
  const lines=all.map(([key,t])=>who(key)+": "+span(t.seconds)+", "+(speech?100*t.seconds/speech:0).toFixed(1)+"%, "+t.count+(t.count===1?" section":" sections"));
  return {lines,keys:all.map(([key])=>key),total:"All speech: "+span(speech)+" in "+sections.length+(sections.length===1?" section":" sections")+".",
    note:(all.some(([,t])=>t.estimated)?"Talk time includes estimates from caption spans where word timing is unavailable. ":"Talk time uses recognised word intervals, excluding gaps. ")+"Section lengths include pauses; overlapping voices are not measured separately."};
}
function drawRollup(){
  const box=get("transcriptRollup");box.hidden=!cues.length;
  if(!cues.length)return;
  const r=rollup(),items=el("ul");items.append(...r.lines.map((line,i)=>el("li",line,r.keys[i]===null?"":"sp"+r.keys[i]%__COLOURS__)));
  box.replaceChildren(el("h3","Time by speaker"),items,el("p",r.total),el("p",coverage()),el("p",r.note,"field-hint"));
}
function asText(){
  const out=["Transcript"+(title?": "+title:""),coverage(),""];
  for(const s of sections){
    out.push("["+heading(s)+"]");
    for(const row of s.rows)out.push(clock(row.cue.start)+"  "+row.cue.text);
    out.push("");
  }
  const r=rollup();
  return out.concat("Time by speaker",r.lines,r.total,r.note).join("\n")+"\n";
}
function asSrt(){
  return rows.map((row,n)=>(n+1)+"\n"+clock(row.cue.start,true)+" --> "+clock(row.cue.end,true)+"\n"
    +(row.section.key===null?"":who(row.section.key)+": ")+row.cue.text.replace(/[<>{}\\]/g,"")+"\n\n").join("");
}
const vttTime=s=>clock(s,true).replace(",",".");
function asVtt(){
  const safe=text=>text.replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;");
  return "WEBVTT\n\n"+rows.map(row=>vttTime(row.cue.start)+" --> "+vttTime(row.cue.end)+"\n"
    +(row.section.key===null?"":"<v "+safe(who(row.section.key))+">")+safe(row.cue.text)+"\n\n").join("");
}
// The page's own slider sends the jump, so whoever may move that may press a line, and nobody else.
function jumps(){
  const slider=get("seek"),now=typeof info.position==="number"&&info.token===token&&Boolean(slider)&&!slider.hidden&&!slider.disabled;
  if(now!==able){able=now;for(const row of rows)row.at.disabled=!able}
  get("transcriptJump").hidden=!able||!rows.length;
}
function jump(cue){
  const slider=get("seek");jumps();if(!able)return;
  following=true;slider.value=String(Math.max(0,cue.start));slider.dispatchEvent(new Event("change"));
}
__FIX__
function follow(){
  const at=info.token===token&&token?info.position:null;
  let row=null;
  if(typeof at==="number"&&Number.isFinite(at))for(let i=rows.length-1;i>=0;i--)if(cues[i].start<=at){if(at<cues[i].end)row=rows[i];break}
  if(current!==row){current?.node.removeAttribute("aria-current");row?.node.setAttribute("aria-current","true");current=row}
  get("transcriptResume").hidden=(following&&!search.value)||!row;
  if(row&&following&&!search.value)list.scrollTop=Math.max(0,row.node.offsetTop-list.clientHeight/3);
}
function statusText(){
  if(refusal||info.error)return refusal||info.error;
  if(token&&info.token!==token&&cues.length)return "Transcription has stopped. This is the copy kept on this page.";
  if(info.doubt)return "People speak here, but hardly anything is clear in "+languageName(info.asked||info.language)+". Perhaps it is another language.";
  if(info.state==="waiting")return "Waiting: "+(info.place===1?"one film is":info.place+" films are")+" read before this one.";
  if(film&&info.state==="running"&&info.live)return "Being transcribed as it plays.";
  if(film&&info.state==="running"&&info.why)return (info.slow?"":cues.length?"Paused. ":"Waiting. ")+info.why;
  if(film&&info.state==="ready"&&!info.can_control)return "No transcript yet. The host can start this.";
  if(info.state==="running"&&info.earlier)return "Transcribing the earlier part of the film.";
  if(info.state==="running")return info.whole?"Transcribing the full recording.":"Transcribing ahead of playback.";
  if(info.state==="finished")return info.ending||"Transcript complete.";
  if(info.state==="fetching")return "Fetching YouTube captions.";
  if(info.state==="installing")return "Installing the speech engine."+installText(info.install);
  if(info.state==="missing")return "The speech engine is not installed."+(info.can_control
    ?" __SC_SPEECH_SIZE__"
    :" The host can install it.");
  if(info.state==="unavailable")return "Speech recognition is not available here.";
  if(token&&cues.length)return "Transcription has stopped.";
  return info.state==="ready"?"No transcript yet.":"";
}
function upgradeText(){
  if(info.installing)return info.state==="installing"?"":" Installing the speech engine."+installText(info.install);
  return info.can_control&&info.upgrade?" __SC_SPEECH_UPGRADE__":"";
}
function estimateText(){
  if(info.state==="fetching"||info.youtube)return "Online captions are retrieved rather than transcribed; timing varies.";
  const duration=info.source_duration,a=info.analysis;
  if(info.state==="waiting"||(film&&info.state==="running"&&(info.why||info.live)))return "";
  if(info.state==="running"){
    const eta=a?.eta_seconds;
    const progress=Number.isFinite(a?.fraction)&&a.fraction>=0&&a.fraction<=1?Math.floor(a.fraction*100)+"% of audio analysed. ":"";
    if(!info.whole)return progress+"Start full transcription to analyse the entire recording.";
    return progress+(Array.isArray(eta)&&eta.length===2&&eta.every(n=>Number.isFinite(n)&&n>=0)&&eta[0]<=eta[1]
      ?"Estimated remaining: "+span(eta[0])+" – "+span(eta[1])+".":"Measuring processing speed; remaining time not yet known.");
  }
  if(info.state==="finished"||!info.can_control)return "";  // only the host can start, so only they plan
  if(!Number.isFinite(duration)||duration<=0)return "Full-file estimate unavailable until the recording duration is known.";
  return "Recording: "+span(duration)+". Planning estimate: "+span(duration/2)+" – "+span(duration*2)+" at 2×–0.5× real-time speed (not benchmarked on this computer). It may take longer.";
}
// Choosing another soundtrack than the one read makes Start mean "read that one instead".
let picked=null,spoken=null,offered="",told=false;
const otherLanguage=()=>spoken!==null&&spoken!==(info.asked||"");
const otherSound=()=>picked!==null&&picked!==info.sound||otherLanguage();
const languageName=code=>{if(written[code])return written[code];try{return new Intl.DisplayNames(["en"],{type:"language"}).of(code==="jw"?"jv":code)}catch{return code}};
const written={"zh-Hans":"Chinese, simplified","zh-Hant":"Chinese, traditional"};
const languages="__LANGUAGES__".split(" ").map(code=>[code,languageName(code)]).sort((a,b)=>a[1].localeCompare(b[1]));
function drawLanguage(host){
  const select=get("transcriptLanguage");
  get("transcriptLanguageRow").hidden=!host||Boolean(info.youtube)||["missing","unavailable","installing"].includes(info.state);
  if(!drawLanguage.done){drawLanguage.done=true;select.append(...[["","Recognise it"],...languages].map(([code,name])=>{const o=el("option",name);o.value=code;return o}))}
  if(spoken===null){const now=info.asked||"";if(now==="zh"&&!select.plain){select.plain=true;const o=el("option",languageName(now));o.value=now;select.append(o)}select.value=now}
  get("transcriptOneLanguage").hidden=!info.language||!cues.length||Boolean(info.asked);
  get("transcriptSpoken").textContent=info.language&&cues.length?"Language: "+languageName(info.language)+(info.asked?", chosen by the host.":", recognised.")+readWith(info.model):"";drawModel(host);
}
const startable=()=>info.state==="ready"||(info.state==="finished"&&(info.youtube||otherSound()))||(info.state==="running"&&!film&&(!info.whole||otherSound()))||(Boolean(film)&&!info.live&&["running","waiting"].includes(info.state)&&otherLanguage());
function drawSounds(host){
  const rows=Array.isArray(info.sounds)?info.sounds:[],select=get("transcriptSound"),now=JSON.stringify([title,rows]);
  get("transcriptSoundRow").hidden=!host||rows.length<2;
  if(offered!==now){
    offered=now;picked=null;
    select.replaceChildren(...rows.map(row=>{const o=el("option",row.label);o.value=String(row.index);return o}));
  }
  if(picked===null&&rows.length)select.value=String(info.sound);
}
function draw(){
  const host=Boolean(info.can_control),running=(info.state==="running"&&!(film&&info.live))||info.state==="fetching"||info.state==="waiting";
  const canStart=startable();
  drawSounds(host);drawLanguage(host);get("transcriptViewAbout").hidden=!host||info.state==="unavailable"||Boolean(info.youtube);
  get("transcriptViewStart").hidden=!host||!canStart;
  get("transcriptViewStart").disabled=starting||!film&&(!casting()||!Number.isInteger(info.cast_session));
  get("transcriptViewEstimate").textContent=estimateText();
  get("transcriptViewStop").hidden=!host||!running;get("transcriptRecognise").hidden=!host||!info.doubt||!info.asked;
  get("transcriptViewStop").textContent=info.state==="waiting"?"Cancel":"Stop transcription";
  get("transcriptForget").hidden=!host||!info.keeps||!(running||cues.length);
  get("transcriptKept").textContent=info.keeps?info.unkept?"This transcript could not be written to the SmoothCast computer's disk. It is here until this film leaves the room or SmoothCast closes.":"Kept on this computer until the host deletes it."
    :film&&(info.state==="running"||info.state==="finished")?"Kept in memory until this film leaves Up Next or SmoothCast closes. Then it is gone.":"";
  get("transcriptViewInstall").hidden=!host||!(info.state==="missing"||info.upgrade||info.installing);
  if(!told&&!get("transcriptViewInstall").hidden)told=get("transcriptViewAbout").open=true;  // read before the press, not after it
  get("transcriptViewInstall").textContent=info.installing?"Cancel the install":info.upgrade?"Install better speech models":"Install speech engine";
  get("transcriptViewStatus").textContent=statusText()+upgradeText();
  get("transcriptTitle").textContent=film?filmTitle:title||get("title").textContent;
  get("transcriptBegins").textContent=cues.length&&begins>=1?"Transcription started at "+clock(begins)+(info.state==="running"?"; the earlier part is read after the rest.":".")
    :cues.length&&info.joined?"SmoothCast was restarted at "+clock(info.joined)+" of this film. After that the same person can have another speaker number.":"";
  for(const id of ["transcriptCopy","transcriptText","transcriptSrt","transcriptVtt"])get(id).disabled=!cues.length;
  const q=search.value.trim();
  get("transcriptMatches").textContent=q?rows.filter(row=>!row.node.hidden).length+" matching lines":"";
  get("transcriptFix").hidden=!host||!cues.length;get("transcriptFix").textContent=fixing?"Stop correcting":"Correct lines";
  get("transcriptFixHint").hidden=!host||!fixing;get("transcriptUndo").hidden=!undo||undo.of!==token;
  drawNames();drawRollup();jumps();follow();
}
function take(r){
  info=r;
  if(r.token){
    if(r.token!==token){reset();token=r.token;title=film?filmTitle:get("title").textContent;names={};editing=""}
    rename(r.names||{});
    if(r.from===got){r.cues.forEach((cue,n)=>{cue.line=r.from+n});got+=r.cues.length;append(r.cues)}
    if(r.fixes!==fixes){fixes=r.fixes||0;amend(r.fixed||[])}
    begins=r.begins;covered=r.covered;complete=r.state==="finished";
  }
}
const casting=()=>{const s=typeof shortcutState==="undefined"?null:shortcutState;return Boolean(s&&s.active&&!s.external_view)};
// Rows are rebuilt only when the set of speakers changes, so a name being typed is left alone.
function drawNames(){
  const keys=[...talk.keys()].filter(key=>key!==null).sort((a,b)=>a-b);
  get("transcriptNames").hidden=film||!info.can_control||!token||info.token!==token||!keys.length;
  if(editing===String(keys))return;
  editing=String(keys);
  get("transcriptNameRows").replaceChildren(...keys.map(key=>{
    const label=el("label","Speaker "+(key+1)),input=el("input");
    input.type="text";input.maxLength=40;input.autocomplete="off";input.value=names[key]||"";
    input.addEventListener("change",()=>control("rename",{speaker:key,name:input.value}));
    label.append(input);return label;
  }));
}
function rename(next){
  if(JSON.stringify(next)===JSON.stringify(names))return;
  names=next;editing="";
  for(const s of sections)s.head.textContent=heading(s);
}
async function poll(){
  if(!dialog.open||document.hidden||typeof csrf==="undefined"||!csrf)return;
  if(asking){again=true;return}
  asking=true;
  try{
    do{
      again=false;
      const asked=film,answer=await post("/api/transcript",{op:"cues",token,since:got,fixes,...(asked?{film:asked}:{})});
      if(asked===film)take(answer);else again=true;  // the view was opened for another film meanwhile
    }while(dialog.open&&(again||info.token&&got<info.total&&info.cues.length));
    draw();
  }catch(error){get("transcriptViewStatus").textContent=error.message||"The transcript request failed."}
  finally{asking=false}
}
async function control(op,extra){
  refusal="";
  try{await post("/api/transcript",{op,...extra,...(film&&!op.startsWith("install")?{film}:{})})}
  catch(error){refusal=error.message||"The transcript request failed."}
  draw();await poll();
}
function save(data,kind){
  const link=el("a"),url=URL.createObjectURL(new Blob([data],{type:"text/plain;charset=utf-8"}));
  link.href=url;link.download=(title.replace(/[^\p{L}\p{N} ._-]+/gu," ").trim().slice(0,80)||"transcript")+"."+kind;
  dialog.append(link);link.click();link.remove();setTimeout(()=>URL.revokeObjectURL(url),10000);
}
function open(id,name){
  if(id!==film){film=id;filmTitle=name;reset();token=0;info={};title="";names={};begins=0;picked=spoken=null;fixing=false;search.value=""}
  refusal="";following=true;editing="";get("transcriptCopyStatus").textContent="";get("transcriptFull").hidden=true;
  dialog.closest?.("#dashboard")?.after(dialog);  // the dashboard shows one panel at a time, and Up Next is another
  if(!dialog.open)get("transcriptMore").open=globalThis.innerWidth>=700;  // on a phone the first line comes first
  dialog.showModal();draw();return poll();
}
get("transcriptOpen").addEventListener("click",()=>open("",""));
globalThis.scTranscript=open;
const begin=async()=>{
  if(starting||!info.can_control||!film&&(!casting()||!Number.isInteger(info.cast_session))||!startable())return;
  starting=true;draw();try{await control("start_full",{...(film?{}:{cast_session:info.cast_session}),...(picked!==null&&picked!==info.sound?{sound:picked}:{}),...(otherLanguage()?{language:spoken}:{})})}finally{starting=false;draw()}
};
get("transcriptViewStart").addEventListener("click",begin);
get("transcriptSound").addEventListener("change",()=>{picked=Number(get("transcriptSound").value);draw()});
get("transcriptLanguage").addEventListener("change",()=>{spoken=get("transcriptLanguage").value;draw()});
get("transcriptRecognise").addEventListener("click",()=>{spoken="";return begin()});
__MODEL__
get("transcriptFix").addEventListener("click",()=>{fixing=!fixing;redraw([]);draw()});
get("transcriptUndo").addEventListener("click",()=>{const back=undo;undo=null;return correct(back.cue,back.text)});
get("transcriptViewStop").addEventListener("click",()=>control("stop"));
get("transcriptForget").addEventListener("click",()=>{if(globalThis.confirm("Delete this transcript for everyone in the room?")){reset();token=0;return control("forget")}});
get("transcriptViewInstall").addEventListener("click",()=>control(info.installing?"install_cancel":"install"));
get("transcriptText").addEventListener("click",()=>save(asText(),"txt"));
get("transcriptSrt").addEventListener("click",()=>save(asSrt(),"srt"));
get("transcriptVtt").addEventListener("click",()=>save(asVtt(),"vtt"));
get("transcriptCopy").addEventListener("click",async()=>{
  const field=get("transcriptFull");field.value=asText();
  const done=await copyField(field);
  field.hidden=done;
  get("transcriptCopyStatus").textContent=done?"Transcript copied.":"Transcript selected. Copy it manually.";
});
search.addEventListener("input",()=>{
  rows.forEach(mark);
  for(const s of sections)s.node.hidden=s.rows.every(row=>row.node.hidden);
  if(search.value)list.scrollTop=0;
  draw();
});
// Only a person's own scrolling stops following; the page's scrolling raises none of these.
const hold=()=>{if(following){following=false;follow()}};
list.addEventListener("wheel",hold,{passive:true});
list.addEventListener("touchmove",hold,{passive:true});
list.addEventListener("pointerdown",event=>{if(event.target===list)hold()});  // the scrollbar
list.addEventListener("keydown",event=>{if(/^(Arrow|Page|Home|End| )/.test(event.key))hold()});
get("transcriptResume").addEventListener("click",()=>{
  following=true;
  if(search.value){search.value="";search.dispatchEvent(new Event("input"))}else follow();
});
setInterval(()=>{
  // The last known picture keeps the button's place until the first status arrives (#9787).
  if(!get("playback")?.dataset?.stale){const open=get("transcriptOpen");open.hidden=!casting()&&(film!==""||!cues.length);open.disabled=false}
  return poll();
},1000);
})();""".replace("__FIX__", FIX_JS).replace("__MODEL__", portal_speech_model.TRANSCRIPT_JS).replace("__COLOURS__", str(len(SPEAKER_COLOURS))).replace("__LANGUAGES__", " ".join((*(code for code in transcript_words.LANGUAGES if code != "zh"), *transcript_words.WRITTEN))).replace("__SC_SPEECH_SIZE__", speech_models.SUMMARY).replace(
    "__SC_SPEECH_UPGRADE__", speech_models.UPGRADE).replace("__SC_INSTALL_TEXT__", speech_models.INSTALL_TEXT)

DIALOG = ("""<dialog id="transcriptDialog" aria-labelledby="transcriptViewHeading">
<h2 id="transcriptViewHeading">Transcript</h2>
<p id="transcriptTitle"></p>
<p id="transcriptViewStatus" role="status"></p>
<p id="transcriptViewEstimate" class="field-hint"></p>
<p id="transcriptBegins" class="field-hint"></p>
<p id="transcriptKept" class="field-hint"></p>
""" + speech_models.about_html("transcriptViewAbout") + """
<label id="transcriptSoundRow" hidden>Soundtrack to read <select id="transcriptSound"></select></label>
<div class="actions"><button type="button" data-entry-action="true" id="transcriptViewInstall" hidden>Install speech engine</button>
<button type="button" data-entry-action="true" id="transcriptViewStart" hidden>Start full transcription</button>
<button type="button" data-entry-action="true" id="transcriptViewStop" hidden>Stop transcription</button>
<button type="button" data-entry-action="true" id="transcriptRecognise" hidden>Recognise the language instead</button></div>
<details id="transcriptMore"><summary>Language, downloads and corrections</summary>
<label id="transcriptLanguageRow" hidden>Spoken language <select id="transcriptLanguage"></select></label>
<div class="actions"><button type="button" data-entry-action="true" id="transcriptCopy" class="secondary" disabled>Copy</button>
<button type="button" data-entry-action="true" id="transcriptText" class="secondary" disabled>Download text</button>
<button type="button" data-entry-action="true" id="transcriptSrt" class="secondary" disabled>Download SRT</button>
<button type="button" data-entry-action="true" id="transcriptVtt" class="secondary" disabled>Download VTT</button>
<button type="button" data-entry-action="true" id="transcriptFix" class="secondary" hidden>Correct lines</button>
<button type="button" data-entry-action="true" id="transcriptUndo" class="secondary" hidden>Undo last correction</button>
<button type="button" data-entry-action="true" id="transcriptForget" class="secondary" hidden>Delete this transcript</button></div>
<p id="transcriptFixHint" class="field-hint" hidden>Everyone in the room sees a corrected line, and so do downloads. Leave a line empty to remove it. Corrections go when the transcript goes, so download it to keep them.</p>
<p id="transcriptSpoken" class="field-hint"></p>
<p id="transcriptAdvice" class="field-hint"></p>
<button type="button" data-entry-action="true" id="transcriptBetter" class="secondary" hidden>Transcribe again</button>
<p id="transcriptOneLanguage" class="field-hint" hidden>Only one language is read at a time; anything spoken in another may come out wrong.</p>
<p id="transcriptCopyStatus" role="status"></p>
</details>
<textarea id="transcriptFull" readonly aria-label="Transcript text" hidden></textarea>
<details id="transcriptNames" hidden><summary>Rename speakers</summary><p class="field-hint">For this cast only, shown to everyone in the room.</p><div id="transcriptNameRows"></div></details>
<input id="transcriptSearch" type="search" autocomplete="off" aria-label="Search the transcript" placeholder="Search the transcript">
<p id="transcriptMatches" class="field-hint" role="status"></p>
<p id="transcriptJump" class="field-hint" hidden>Press a time to play the film from there.</p>
<div id="transcriptList" tabindex="0" role="region" aria-label="Transcript lines"><div id="transcriptRollup" class="rollup" hidden></div></div>
<div class="actions"><button type="button" data-entry-action="true" id="transcriptResume" class="secondary" hidden>Resume following</button>
<form method="dialog"><button type="submit" class="secondary">Close</button></form></div>
<style>""" + STYLE + """</style>
<script type="text/javascript">
""" + _SCRIPT + """
</script></dialog>""")
