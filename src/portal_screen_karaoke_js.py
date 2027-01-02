"""The singing screen of ``/screen``: lyric look, tools panel, lyric parsing, timing, cadence guide and pitch tuner.

The script runs inside the page's one inline script, after the player code it reads from
(``$``, ``video``, ``current``, ``csrf`` and ``position``).
"""
from __future__ import annotations

# The lyrics lie on their own dark ground in both themes, so the two colours that carry
# meaning are ones the shared palette keeps the same in light and dark.
CSS = r"""#karaokeView{--lyric-size:clamp(1.55rem,min(7.4vw,11.5vh),5.6rem);--lyric-sung:var(--negative-fill);position:absolute;inset:auto 4% max(20%,120px);display:grid;justify-items:center;gap:var(--sc-space-sm);pointer-events:none;text-align:center;color:var(--media-text)}
#karaokeView p{margin:0;max-width:100%;overflow-wrap:anywhere;color:inherit;background:var(--media-surface);border-radius:var(--sc-radius-sm);padding:.12em .45em;text-wrap:balance}
#karaokeLine{font-size:var(--lyric-size);font-weight:800;line-height:1.22;letter-spacing:-.01em}
@media(min-width:700px){#karaokeView[data-long] #karaokeLine{font-size:calc(var(--lyric-size)*.74)}}
/* A phone on its side: a long line wraps in a wide typeface, and must stay clear of the tools above. */
@media(max-height:480px){#karaokeView{--lyric-size:clamp(1.3rem,min(7.4vw,9.5vh),5.6rem)}}
#karaokeNext{font-size:calc(var(--lyric-size)*.6);font-weight:600;line-height:1.25}
#karaokeBreak{font-size:calc(var(--lyric-size)*.45);font-variant-numeric:tabular-nums}
#karaokeLine.over{opacity:.45}
#karaokeLine .sung{color:var(--lyric-sung);text-decoration:underline;text-decoration-thickness:.07em;text-underline-offset:.13em}
#karaokeLine .now{text-decoration:none;color:transparent;background:linear-gradient(var(--lyric-sung),var(--lyric-sung)) 0 0/0% 100% no-repeat,var(--media-text);-webkit-background-clip:text;background-clip:text;animation:lyricFill var(--for,0s) linear var(--from,0s) both}
#karaokeView[data-paused] .now{animation-play-state:paused}
@keyframes lyricFill{from{background-size:0% 100%,auto}to{background-size:100% 100%,auto}}
@media(prefers-reduced-motion:reduce){#karaokeLine .now{animation:none;background-size:100% 100%,auto}}
html[__SC_MOTION_ATTR__] #karaokeLine .now{animation:none;background-size:100% 100%,auto}
@media(forced-colors:active){#karaokeLine .now{animation:none;background:none;color:CanvasText;text-decoration:underline}}
/* The ball bounces on the words themselves; the rail is for a browser that cannot measure them. */
#karaokeCadence{width:min(100%,42rem);background:var(--media-surface);border-radius:var(--sc-radius-sm);padding:var(--sc-space-xs) var(--sc-space-lg)}
#karaokeCadenceRail{height:34px;position:relative;margin:0 10px 2px;border-bottom:2px solid var(--media-text)}
#karaokeBall{position:absolute;left:var(--cadence-x,0%);bottom:0;width:18px;height:18px;border:2px solid var(--media-text);border-radius:50%;background:var(--lyric-sung);transform:translate(-50%,var(--cadence-y,0px))}
#karaokeCadenceLabel{font-size:clamp(.8rem,2.2vh,1.3rem);font-variant-numeric:tabular-nums}
#karaokeCadence[data-over]{position:absolute;inset:0;width:auto;background:none;padding:0}
[data-over] #karaokeCadenceRail{position:absolute;inset:0;height:auto;margin:0;border:0}
[data-over] #karaokeBall{left:var(--ball-x);top:var(--ball-y);bottom:auto;width:clamp(16px,3vh,30px);height:clamp(16px,3vh,30px);border-color:var(--media-surface);transform:translate(-50%,calc(-85% + var(--cadence-y,0px)*var(--ball-lift,2)))}
[data-over] #karaokeCadenceLabel{position:absolute;left:50%;bottom:calc(100% + 2.4vh);transform:translateX(-50%);white-space:nowrap;background:var(--media-surface);border-radius:var(--sc-radius-sm);padding:.1em .6em}
[data-over]:is([data-kind=word-timed],[data-kind=word-onset]) #karaokeCadenceLabel{display:none}
@media(prefers-reduced-motion:reduce){#karaokeBall{transform:translate(-50%,0)}[data-over] #karaokeBall{transform:translate(-50%,-85%)}}
html[__SC_MOTION_ATTR__] #karaokeBall{transform:translate(-50%,0)}
html[__SC_MOTION_ATTR__] [data-over] #karaokeBall{transform:translate(-50%,-85%)}
/* A song without a picture: a dark stage, its name above the words instead of behind them. */
html[data-sc-lyrics] #audioArt{place-items:center;align-content:start;padding-top:max(72px,calc(env(safe-area-inset-top) + 60px));gap:0;background:var(--media-surface);color:var(--media-text)}
html[data-sc-lyrics] #audioArt .bars{display:none}
html[data-sc-lyrics] #audioTitle{font-size:clamp(1rem,2.6vh,1.6rem);font-weight:600;letter-spacing:0;max-width:92vw;margin-top:44px;color:inherit}
@media(max-height:480px),(max-width:699px){html[data-sc-lyrics] #audioTitle{display:none}}
#karaokePanel{position:absolute;z-index:41;right:max(14px,env(safe-area-inset-right));bottom:max(14px,env(safe-area-inset-bottom));width:min(24rem,calc(100% - 28px));max-height:calc(100% - 28px);overflow:auto;overscroll-behavior:contain;background:var(--card);color:var(--text);border:1px solid var(--line);border-radius:var(--sc-radius-lg);padding:var(--sc-space-lg)}
#karaokePanel :is(h2,h3){margin:0;font-size:1.1rem}
#karaokePanel h3{margin:var(--sc-space-lg) 0 var(--sc-space-xs);font-size:.95rem}
#songPanel .row+.row{margin-top:var(--sc-space-xs)}
#karaokePanel .row{display:flex;flex-wrap:wrap;align-items:center;gap:var(--sc-space-xs)}
#karaokePanel .foot{display:flex;justify-content:flex-end;margin-top:var(--sc-space-lg)}
#karaokePanel label{margin:var(--sc-space-sm) 0 4px}
#karaokePitchGuide{width:7rem;max-width:100%}
#karaokeStatus{display:block;font-size:.9rem;color:var(--text);margin:var(--sc-space-xs) 0 var(--sc-space-sm);overflow-wrap:anywhere}
#karaokePitchStatus{display:block;font-size:.9rem;margin-top:var(--sc-space-xs)}
#karaokePitchView{margin-top:var(--sc-space-sm)}
#karaokePitchView output{font-size:1.15rem;font-weight:650;font-variant-numeric:tabular-nums}
/* While the panel is open the words stay in sight: beside it, or above it on an upright phone. */
@media(min-width:700px){html[data-sc-karaoke-panel] #karaokeView{right:calc(min(24rem,100%) + 40px);--lyric-size:clamp(1.3rem,min(4vw,11vh),4.4rem)}}
@media(max-width:699px){#karaokePanel{max-height:52%}html[data-sc-karaoke-panel] #karaokeView{bottom:calc(52% + 30px)}}
"""

VIEW = (
    '<div id="karaokeView" hidden aria-label="Karaoke lyrics"><div id="karaokeCadence" hidden>'
    '<div id="karaokeCadenceRail" aria-hidden="true"><i id="karaokeBall"></i></div>'
    '<span id="karaokeCadenceLabel">Lyric timing guide</span></div>'
    '<!--SING_LANE--><p id="karaokeBreak" hidden></p><p id="karaokeLine"></p><p id="karaokeNext"></p></div>')

OPEN = ('<button class="ghost" id="karaokeOpen" type="button" aria-expanded="false" '
        'aria-controls="karaokePanel">Karaoke…</button>')

PANEL = r"""<section id="karaokePanel" aria-labelledby="karaokeHeading" hidden><h2 id="karaokeHeading">Karaoke</h2>
<span id="karaokeStatus" role="status" hidden></span>
<div class="row"><button class="ghost" id="karaokeFind" type="button" title="Look beside this song and inside its file for lyrics; playback continues">Find lyrics</button><button class="ghost" id="karaokeLoad" type="button" title="Load a timed LRC lyric file on this screen only">Choose a lyrics file…</button></div>
<!--PREPARE_PANEL--><input type="file" id="karaokeFile" accept=".lrc,text/plain" hidden>
<div id="karaokeControls" hidden><h3>When the words show</h3><div class="row"><button class="ghost" id="karaokeEarlier" type="button" title="Show lyrics 0.25 seconds earlier">−¼ s</button><button class="ghost" id="karaokeLater" type="button" title="Show lyrics 0.25 seconds later">+¼ s</button><button class="ghost" id="karaokeAlign" type="button" title="Align the next displayed lyric to this exact playback position (within five seconds)">Align next line</button><button class="ghost" id="karaokeReset" type="button" title="Restore the timing from the lyric file">Reset timing</button><button class="ghost" id="karaokeSave" type="button" title="Download a separate LRC copy with the corrected line and word timings">Save timing…</button></div>
<h3>On the screen</h3><div class="row"><button class="ghost" id="karaokeCadenceToggle" type="button" aria-pressed="true" title="Show or hide the lyric timing ball; word timing is used only when supplied in the lyric file">Timing ball</button><button class="ghost" id="karaokeClear" type="button">Close lyrics</button></div></div>
<!--SONG_PANEL--><!--SING_PANEL--><h3>Practise one note</h3><div class="row"><button class="ghost" id="karaokePitchToggle" type="button" title="Use this browser’s microphone for local pitch analysis only; no recording or monitoring">Pitch tuner…</button></div><label id="karaokePitchReference" hidden>Guide Hz <input id="karaokePitchGuide" type="number" min="75" max="1000" step="0.1" placeholder="Auto note" title="Optional fixed reference frequency, not the song melody"></label><div id="karaokePitchView" hidden><output id="karaokePitchReadout" aria-label="Estimated live vocal pitch"></output></div><span id="karaokePitchStatus" role="status" hidden></span>
<div class="foot"><button class="ghost" id="karaokeDone" type="button">Done</button></div></section>"""

KARAOKE_JS = r"""// #9594: timed lyrics on this screen. Never guess vocal timing.
function parseKaraokeLrc(text){
  if(typeof text!=="string"||text.length>524288)return [];
  const stamp=/^(\d{1,3}):([0-5]\d)(?:[.:](\d{1,3}))?$/;
  const seconds=value=>{const m=stamp.exec(value);return m?60*Number(m[1])+Number(m[2])+Number("0."+(m[3]||"0")):null};
  const rawLines=text.replace(/^\uFEFF/,"").split(/\r\n|\r|\n/),lines=[];
  let offset=0,wordBudget=20000;
  for(const raw of rawLines){
    const m=/^\[offset:([+-]?\d{1,6})\]$/i.exec(raw.trim());
    if(m)offset=-Math.max(-60,Math.min(60,Number(m[1])/1000)); // LRC: + makes lyrics appear sooner
  }
  for(const raw of rawLines){
    let body=raw.trim(),times=[];
    while(body.startsWith("[")){
      const m=/^\[([^\]]+)\]/.exec(body);if(!m)break;
      const t=seconds(m[1]);if(t===null)break;
      times.push(t);body=body.slice(m[0].length);
      if(times.length>=5000)break;
    }
    if(!times.length)continue;
    body=body.trim();
    const parts=body.split(/<(\d{1,3}:[0-5]\d(?:[.:]\d{1,3})?)>/),words=[];
    if(parts[0])words.push({t:times[0],text:parts[0]});
    for(let i=1;i+1<parts.length;i+=2)if(parts[i+1])words.push({t:seconds(parts[i]),text:parts[i+1]});
    const timed=parts.length>1&&words.every((w,i)=>w.t>=times[0]&&(!i||w.t>=words[i-1].t));
    const plain=parts.filter((_,i)=>i%2===0).join("").slice(0,500);
    const eligible=timed&&words.reduce((n,w)=>n+w.text.length,0)<=500;
    for(const t of times){
      if(lines.length>=5000)break;
      const useWords=eligible&&words.length<=wordBudget;
      if(useWords)wordBudget-=words.length;
      lines.push({t:Math.max(0,t+offset),text:plain,words:useWords?words.map(w=>({t:Math.max(0,w.t+t-times[0]+offset),text:w.text})):[]});
    }
    if(lines.length>=5000)break;
  }
  return lines.sort((a,b)=>a.t-b.t);
}
// The next displayed line is the only target: never guess which lyric was sung.
function karaokeAlign(lines,pos,delay){
  if(!Number.isFinite(pos)||pos<0||!Number.isFinite(delay))return null;
  const next=lines[karaokeAt(lines,pos,delay).line+1];
  if(!next)return null;
  const correction=pos-next.t;
  return Math.abs(correction)<=5?correction:null;
}
// Save a separate, portable copy. Refuse timing the LRC parser cannot round-trip.
function karaokeExport(lines,delay){
  if(!lines.length||!Number.isFinite(delay)||Math.abs(delay)>5)return null;
  const stamp=t=>{
    const ms=Math.round((t+delay)*1000);
    if(!Number.isSafeInteger(ms)||ms<0||ms>=60000000)return null;
    const pad=(n,w)=>String(n).padStart(w,"0");
    return pad(Math.floor(ms/60000),2)+":"+pad(Math.floor(ms/1000)%60,2)+"."+pad(ms%1000,3);
  };
  const output=[];
  for(const row of lines){
    const first=stamp(row.t);if(first===null)return null;
    let body=row.text;
    if(row.words.length){
      const words=[];
      for(const word of row.words){
        const at=stamp(word.t);if(at===null)return null;
        words.push("<"+at+">"+word.text);
      }
      body=words.join("");
    }
    output.push("["+first+"]"+body);
  }
  const text=output.join("\n")+"\n";
  if(new TextEncoder().encode(text).length>524288)return null;
  // Literal lyric text can resemble LRC syntax after word timing is downgraded.
  // Prove the portable copy preserves every row and word before offering it.
  const restored=parseKaraokeLrc(text),ms=t=>Math.round(t*1000);
  if(restored.length!==lines.length)return null;
  for(let i=0;i<lines.length;i++){
    const original=lines[i],copy=restored[i];
    if(copy.text!==original.text||ms(copy.t)!==ms(original.t+delay)||
       copy.words.length!==original.words.length)return null;
    for(let j=0;j<original.words.length;j++){
      const word=original.words[j],saved=copy.words[j];
      if(saved.text!==word.text||ms(saved.t)!==ms(word.t+delay))return null;
    }
  }
  return text;
}
// Bounded monophonic fundamental estimator (YIN-style cumulative difference).
// A low periodicity error is evidence of a periodic signal, not a singer identity.
function karaokePitch(samples,rate){return karaokeVoice(samples,rate,0.006)}
// The floor is the quietest sound that is looked at; the singing screen lowers it to the room it is in.
function karaokeVoice(samples,rate,floor){
  if(!samples||samples.length>4096||samples.length<256||!Number.isFinite(rate)||rate<8000||rate>96000)return null;
  const stride=Math.max(1,Math.floor(rate/12000)),hz=rate/stride;
  const n=Math.floor(samples.length/stride),x=new Float64Array(n);
  let mean=0;
  for(let i=0;i<n;i++){
    let sum=0;for(let j=0;j<stride;j++){const v=samples[i*stride+j];if(!Number.isFinite(v))return null;sum+=v}
    x[i]=sum/stride;mean+=x[i];
  }
  mean/=n;let energy=0;
  for(let i=0;i<n;i++){x[i]-=mean;energy+=x[i]*x[i]}
  if(Math.sqrt(energy/n)<floor)return null;
  const lo=Math.max(2,Math.floor(hz/1000)),hi=Math.min(Math.ceil(hz/75),Math.floor(n/2)-1);
  if(hi<=lo+2)return null;
  const span=n-hi,d=new Float64Array(hi+1);let running=0;
  d[0]=1;
  for(let lag=1;lag<=hi;lag++){
    let diff=0;for(let j=0;j<span;j++){const delta=x[j]-x[j+lag];diff+=delta*delta}
    running+=diff;d[lag]=running>0?diff*lag/running:1;
  }
  let best=-1;
  for(let lag=lo;lag<hi;lag++)if(d[lag]<0.15){
    while(lag+1<hi&&d[lag+1]<d[lag])lag++;
    best=lag;break;
  }
  if(best<=1||best>=hi)return null;
  const a=d[best-1],b=d[best],c=d[best+1],curve=a-2*b+c;
  const delta=curve>1e-12?Math.max(-0.5,Math.min(0.5,0.5*(a-c)/curve)):0;
  const frequency=hz/(best+delta);
  return frequency>=75&&frequency<=1000?{hz:frequency,periodicity:1-b}:null;
}
function karaokePitchNote(hz,reference){
  if(!Number.isFinite(hz)||hz<75||hz>1000)return null;
  const midi=Math.round(69+12*Math.log2(hz/440)),names=["C","C♯","D","D♯","E","F","F♯","G","G♯","A","A♯","B"];
  const target=Number.isFinite(reference)&&reference>=75&&reference<=1000?reference:440*2**((midi-69)/12);
  return {note:names[midi%12]+(Math.floor(midi/12)-1),cents:1200*Math.log2(hz/target)};
}
function karaokeAt(lines,pos,delay=0){
  if(!Number.isFinite(pos)||!Number.isFinite(delay))return {line:-1,word:-1};
  const t=pos-Math.max(-5,Math.min(5,delay));
  function last(items){let lo=0,hi=items.length;while(lo<hi){const mid=(lo+hi)>>>1;if(items[mid].t<=t)lo=mid+1;else hi=mid}return lo-1}
  const line=last(lines);return {line,word:line<0?-1:last(lines[line].words)};
}
// How long the word being sung lasts, or 0 when the lyrics do not say: it is then filled at once.
function karaokeWordLasts(row,index){
  const word=row.words[index],after=row.words[index+1];
  const lasts=Number.isFinite(word?.end)?word.end-word.t:after?after.t-word.t:0;
  return lasts>0&&(lasts<=2.5||Number.isFinite(word.end))?lasts:0;
}
// Seconds of music before the next words, known only from an end time or before the first line.
function karaokeBreak(lines,t){
  const at=karaokeAt(lines,t),row=lines[at.line],next=lines.slice(at.line+1,at.line+20).find(one=>one.text);
  const quiet=!row||!row.text||Number.isFinite(row.end)&&t>row.end+0.4;
  if(!quiet)return {quiet:false,wait:0};
  return {quiet,wait:next?Math.max(0,next.t-t):0};
}
// A timing guide, not beat detection: only authored lyric onsets are evidence.
// Positions are word slots; elapsed time between them follows the source clock.
function karaokeCadence(lines,pos,delay){
  if(!Number.isFinite(pos)||!Number.isFinite(delay)||pos<0||!lines.length)return null;
  const t=pos-Math.max(-5,Math.min(5,delay)),at=karaokeAt(lines,pos,delay);
  const row=lines[at.line],next=lines[at.line+1];
  const entry=(when,kind,progress=0,to=-1)=>{
    const remaining=when-t;
    if(remaining<0||remaining>1.5)return null;
    return {kind,progress,to,lift:Math.sin(Math.PI*(1-remaining/1.5)),remaining};
  };
  if(!row)return next?.text?entry(next.t,"line-entry"):null;
  const words=row.words;
  if(words.length&&row.text){
    const first=words[at.word],following=words[at.word+1];
    const last=words.length-1,slot=i=>last?i/last:0.5;
    if(!first&&following)return entry(following.t,"word-entry",slot(0),0);
    if(first&&following&&(!next||following.t<next.t)){
      const interval=following.t-first.t;
      if(interval>0&&interval<=2.5){
        const phase=Math.max(0,Math.min(1,(t-first.t)/interval));
        return {kind:"word-timed",from:at.word,to:at.word+1,phase,anchor:slot(at.word),progress:slot(at.word)+phase*(slot(at.word+1)-slot(at.word)),
          lift:Math.sin(Math.PI*phase),remaining:following.t-t};
      }
      if(interval>2.5)return entry(following.t,"word-entry",slot(at.word+1),at.word+1);
    }
    // No fabricated end time for the final word. Mark its onset briefly.
    if(first&&t-first.t<0.25)return {kind:"word-onset",to:at.word,progress:slot(at.word),lift:0,remaining:0};
  }
  // Plain LRC provides only a line onset. Do not interpolate fictional words.
  if(!words.length&&row.text&&t-row.t<0.25)return {kind:"line-onset",progress:0.5,lift:0,remaining:0};
  return next?.text?entry(next.t,"line-entry"):null;
}
(()=>{
  const picker=$("karaokeFile"),load=$("karaokeLoad"),view=$("karaokeView"),controls=$("karaokeControls"),
        line=$("karaokeLine"),next=$("karaokeNext"),note=$("karaokeStatus"),pause=$("karaokeBreak");
  if(!picker||!load||!view||!controls||!line||!next||!note)return;
  let owner=null,session="",lines=[],melody=null,delay=0,revision=0,painted="",shownRow=null,spans=[],due=null,guideEnabled=true,frame=null;
  const cadence=$("karaokeCadence"),ball=$("karaokeBall"),cadenceLabel=$("karaokeCadenceLabel"),guideToggle=$("karaokeCadenceToggle");
  function stopFrame(){if(frame!==null){cancelAnimationFrame(frame);frame=null}}
  const reduced=()=>Boolean(document.documentElement?.hasAttribute("data-sc-reduce-motion")||
    (typeof matchMedia==="function"&&matchMedia("(prefers-reduced-motion: reduce)").matches));
  function drawCadence(){
    if(!cadence||!ball||!cadenceLabel)return;
    const visible=guideEnabled&&owner===current&&session===csrf&&lines.length&&!video.ended&&!document.hidden;
    const state=visible?karaokeCadence(lines,position(),delay):null;
    cadence.hidden=!state;
    if(!state)return;
    const still=reduced();
    cadence.setAttribute("data-kind",state.kind);place(state);
    ball.style.setProperty("--cadence-x",(100*(still?(state.anchor??state.progress):state.progress)).toFixed(2)+"%");
    ball.style.setProperty("--cadence-y",still?"0px":(-14*state.lift).toFixed(2)+"px");
    const label=state.kind.endsWith("entry")?(state.kind==="word-entry"?"Next word":"Next line")+" · "+state.remaining.toFixed(1)+" s"
      :state.kind==="line-onset"?"Line entry · line timing only":"Word-timed guide";
    if(cadenceLabel.textContent!==label)cadenceLabel.textContent=label;
  }
  // Put the ball on the words themselves. Without measured words it stays on the rail.
  function place(state){
    const box=view.getBoundingClientRect?.(),first=next.firstChild;
    let from=null,to=null;
    if(box&&state.kind.startsWith("word")){
      to=spans[state.to]?.getClientRects()[0];from=spans[state.from]?.getClientRects()[0]||to;
    }else if(box&&state.kind==="line-onset")to=from=line.getClientRects()[0];
    else if(box&&first&&!next.hidden){
      // The first word of the next line when words have times, else only the line itself.
      const range=document.createRange(),word=lines[karaokeAt(lines,position(),delay).line+1]?.words[0];
      range.selectNodeContents(next);
      if(word)range.setEnd(first,Math.min(first.length,word.text.trimEnd().length||1));
      to=from=range.getClientRects()[0];
    }
    cadence.toggleAttribute?.("data-over",Boolean(to));
    if(!to)return;
    const phase=reduced()?0:state.phase||0,middle=r=>(r.left+r.right)/2-box.left;
    ball.style.setProperty("--ball-x",(middle(from)+(middle(to)-middle(from))*phase).toFixed(1)+"px");
    ball.style.setProperty("--ball-y",(from.top+(to.top-from.top)*phase-box.top).toFixed(1)+"px");
  }
  function scheduleCadence(){
    drawCadence();
    if(!guideEnabled||!owner||!session||owner!==current||session!==csrf||!lines.length||video.paused||video.ended||document.hidden||reduced()){stopFrame();return}
    if(frame===null&&typeof requestAnimationFrame==="function")frame=requestAnimationFrame(()=>{frame=null;scheduleCadence()});
  }
  function message(text){note.textContent=text;note.hidden=!text}
  function clear(){
    revision++;globalThis.scKaraokeReplaced?.();lines=[];delay=0;painted="";picker.value="";
    stopFrame();if(cadence)cadence.hidden=true;
    controls.hidden=true;hide();line.textContent="";next.textContent="";shownRow=null;spans=[];message("");
  }
  function hide(){view.hidden=true;clearTimeout(due);document.documentElement?.removeAttribute?.("data-sc-lyrics")}
  // The browser reports the time only about four times a second: be back when the next word starts.
  function plan(t){
    clearTimeout(due);
    if(video.paused||video.ended||document.hidden)return;
    const at=karaokeAt(lines,t),row=lines[at.line],times=[row?.words[at.word+1]?.t,row&&row.end+0.41,lines[at.line+1]?.t];
    const wait=Math.min(...times.filter(when=>when>t))-t;
    if(wait<60)due=setTimeout(sync,Math.max(10,1000*wait/(video.playbackRate||1)+4));
  }
  function build(row){
    shownRow=row;spans=[];
    line.textContent=row?row.text:"";
    view.toggleAttribute?.("data-long",Boolean(row)&&row.text.length>44);
    if(row&&row.words.length){
      line.textContent="";
      spans=row.words.map(w=>{const span=document.createElement("span");span.textContent=w.text;line.append(span);return span});
    }
    line.hidden=!row||!row.text;
  }
  function sync(event){
    globalThis.scKaraokePitchSync?.();
    if(owner!==current||session!==csrf){clear();melody=null;owner=current;session=csrf}
    scheduleCadence();
    if(!owner||!session||!lines.length||video.ended){hide();return}
    const t=position()-delay,at=karaokeAt(lines,position(),delay),rest=karaokeBreak(lines,t);
    const key=at.line+":"+at.word+":"+rest.quiet;
    view.hidden=false;document.documentElement?.setAttribute?.("data-sc-lyrics","");
    view.toggleAttribute?.("data-paused",Boolean(video.paused));
    const music=rest.wait>3?"♪ Music · "+Math.round(rest.wait)+" s":"";
    if(pause&&pause.textContent!==music){pause.textContent=music;pause.hidden=!music}
    plan(t);
    if(key===painted&&!["seeked","playing","ratechange"].includes(event?.type))return;
    painted=key;
    const row=lines[at.line];
    if(row!==shownRow)build(row);
    line.classList?.toggle("over",rest.quiet&&Boolean(row));
    spans.forEach((span,i)=>{
      const lasts=i===at.word?karaokeWordLasts(row,i):0,passed=t-row.words[i].t;
      span.className=i>at.word?"":lasts>passed?"sung now":"sung";
      if(lasts>passed){
        const rate=video.playbackRate||1;
        // A new name starts the fill again, so a seek inside a word is followed too.
        span.style.setProperty("animation","none");span.getClientRects?.();span.style.setProperty("animation","");
        span.style.setProperty("--for",(lasts/rate).toFixed(3)+"s");
        span.style.setProperty("--from",(-passed/rate).toFixed(3)+"s");
      }
    });
    next.textContent=lines[at.line+1]?.text||"";next.hidden=!next.textContent;
  }
  globalThis.scKaraokeSync=sync;
  globalThis.scKaraokeSay=message;
  // The melody belongs to the recording, so it stays when somebody chooses other words for the same song.
  globalThis.scSinging=()=>({lines,delay,melody});
  // Show a timed-lyrics document (karaoke_document.py), moved by this many seconds.
  globalThis.scKaraokeLoad=(doc,seconds,text)=>{
    sync();revision++;
    lines=doc.lines.map(row=>({t:row.t,end:row.end,text:row.text,words:row.words,loose:row.loose===true}));
    if(doc.reference?.hop>0&&Array.isArray(doc.reference.hz))melody=doc.reference;
    delay=Math.max(-5,Math.min(5,seconds||0));painted="";controls.hidden=false;message(text||"");sync();
  };
  load.addEventListener("click",event=>{event.stopPropagation();sync();if(owner&&session)picker.click()});
  picker.addEventListener("change",async()=>{
    sync();const file=picker.files?.[0],ticket=++revision,track=owner,token=session;
    picker.value="";globalThis.scKaraokeReplaced?.();
    if(!file||!track||!token)return;
    if(file.size>524288){message("Choose a timed LRC file under 512 KiB.");return}
    try{
      const parsed=parseKaraokeLrc(await file.text());
      if(ticket!==revision||current!==track||csrf!==token)return;
      if(!parsed.length){message("No timed lyrics found. Choose a timestamped LRC file.");return}
      lines=parsed;delay=0;painted="";controls.hidden=false;message("Lyrics timing: 0.00 s");sync();
    }catch(_){if(ticket===revision&&current===track&&csrf===token)message("Could not read the lyric file.")}
  });
  function setDelay(value){sync();if(!lines.length)return;delay=Math.max(-5,Math.min(5,value));message("Lyrics timing: "+(delay>0?"+":"")+delay.toFixed(2)+" s");sync()}
  globalThis.scKaraokeDelay=setDelay;
  function nudge(delta){setDelay(delay+delta)}
  $("karaokeEarlier").addEventListener("click",e=>{e.stopPropagation();nudge(-0.25)});
  $("karaokeLater").addEventListener("click",e=>{e.stopPropagation();nudge(0.25)});
  $("karaokeAlign").addEventListener("click",e=>{
    e.stopPropagation();sync();if(!lines.length)return;
    const corrected=karaokeAlign(lines,position(),delay);
    if(corrected===null){message("No next lyric within five seconds of its original timing.");return}
    setDelay(corrected);
  });
  $("karaokeSave").addEventListener("click",e=>{
    e.stopPropagation();sync();if(!lines.length)return;
    const data=karaokeExport(lines,delay);
    if(data===null){message("Cannot save without losing lyric text or timing. Try a smaller correction or edit the original LRC file.");return}
    const link=document.createElement("a"),url=URL.createObjectURL(new Blob([data],{type:"text/plain;charset=utf-8"}));
    link.href=url;link.download="karaoke-adjusted.lrc";
    document.body.append(link);link.click();link.remove();setTimeout(()=>URL.revokeObjectURL(url),10000);
  });
  guideToggle?.addEventListener("click",e=>{
    e.stopPropagation();guideEnabled=!guideEnabled;guideToggle.setAttribute("aria-pressed",String(guideEnabled));scheduleCadence();
  });
  document.addEventListener?.("visibilitychange",sync);
  $("karaokeReset").addEventListener("click",e=>{e.stopPropagation();setDelay(0)});
  $("karaokeClear").addEventListener("click",e=>{e.stopPropagation();clear()});
  for(const event of ["timeupdate","seeking","seeked","loadedmetadata","playing","pause","ended","emptied","ratechange"])video.addEventListener(event,sync);
  sync();
})();
// One panel for every karaoke tool, so that a song leaves the screen to the words.
(()=>{
  const open=$("karaokeOpen"),panel=$("karaokePanel"),done=$("karaokeDone"),root=document.documentElement;
  if(!root||!open||!panel||!done)return;
  function show(on){
    panel.hidden=!on;open.setAttribute("aria-expanded",String(on));root.toggleAttribute("data-sc-karaoke-panel",on);
  }
  open.addEventListener("click",event=>{event.stopPropagation();show(panel.hidden);if(!panel.hidden)$("karaokeFind").focus()});
  // Another tool was chosen: two panels would lie on each other.
  $("tools").addEventListener("click",event=>{if(!open.contains(event.target))show(false)},true);
  const close=()=>{show(false);wake();open.focus()};
  done.addEventListener("click",event=>{event.stopPropagation();close()});
  panel.addEventListener("click",event=>event.stopPropagation());
  panel.addEventListener("keydown",event=>{if(event.key==="Escape"){event.preventDefault();event.stopPropagation();close()}});
})();
// Explicit opt-in pitch practice, independent of playback and the lyric file.
(()=>{
  if(typeof navigator==="undefined"||typeof window==="undefined")return;
  const toggle=$("karaokePitchToggle"),view=$("karaokePitchView"),readout=$("karaokePitchReadout"),
    guide=$("karaokePitchGuide"),reference=$("karaokePitchReference"),status=$("karaokePitchStatus");
  if(!toggle||!view||!readout||!guide||!reference||!status)return;
  let active=null;
  const message=text=>{status.textContent=text;status.hidden=!text};
  const stopTracks=stream=>{for(const track of stream?.getTracks()||[])track.stop()};
  function stop(text=""){
    const run=active;active=null;
    if(run){clearInterval(run.timer);stopTracks(run.stream);if(run.context)void run.context.close().catch(()=>{})}
    toggle.textContent="Pitch tuner…";reference.hidden=true;view.hidden=true;readout.textContent="";message(text);
  }
  function owns(run){return active===run&&run.item===current&&run.session===csrf&&!document.hidden&&!video.ended}
  function sync(){if(active&&!owns(active))stop()}
  globalThis.scKaraokePitchSync=sync;
  function sample(run){
    if(!owns(run)){sync();return}
    try{
      const track=run.stream.getAudioTracks()[0];
      if(!track||track.readyState!=="live"){stop("Audio input ended.");return}
      if(track.muted||run.context.state!=="running"){readout.textContent="Input unavailable";return}
      run.analyser.getFloatTimeDomainData(run.samples);
      const pitch=karaokePitch(run.samples,run.context.sampleRate);
      if(!pitch){readout.textContent="No clear note";return}
      const target=guide.valueAsNumber, note=karaokePitchNote(pitch.hz,target);
      const fixed=Number.isFinite(target)&&target>=75&&target<=1000;
      if(!note)return;
      const cents=Math.round(note.cents);
      readout.textContent=note.note+" · "+pitch.hz.toFixed(1)+" Hz · "+(cents>0?"+":"")+cents+" cents "+(fixed?"to guide":"to nearest note");
    }catch(_){stop("Pitch analysis stopped.")}
  }
  toggle.addEventListener("click",async event=>{
    event.stopPropagation();sync();
    if(active){stop("Pitch tuner stopped.");return}
    if(!current||!csrf||document.hidden||video.ended)return;
    const Audio=window.AudioContext||window.webkitAudioContext;
    if(!window.isSecureContext||!navigator.mediaDevices?.getUserMedia||!Audio){
      message("Pitch tuner needs a secure browser with microphone access.");return;
    }
    const run={item:current,session:csrf};active=run;toggle.textContent="Cancel pitch tuner";
    message("Waiting for microphone permission. Audio stays on this device.");
    try{
      const stream=await navigator.mediaDevices.getUserMedia({audio:{echoCancellation:false,noiseSuppression:false,autoGainControl:false},video:false});
      if(!owns(run)){stopTracks(stream);if(active===run)stop();return}
      run.stream=stream;run.context=new Audio();
      await run.context.resume();
      if(!owns(run)){if(active===run)stop();return}
      const analyser=run.analyser=run.context.createAnalyser();
      analyser.fftSize=run.context.sampleRate>48000?4096:2048;
      run.samples=new Float32Array(analyser.fftSize);
      run.source=run.context.createMediaStreamSource(stream);run.source.connect(analyser); // never connect to destination
      for(const track of stream.getAudioTracks())track.addEventListener("ended",()=>{if(active===run)stop("Audio input ended.")});
      toggle.textContent="Stop pitch tuner";reference.hidden=false;view.hidden=false;
      message("Local pitch only. Choose a fixed guide or use the nearest note.");
      sample(run);if(active===run)run.timer=setInterval(()=>sample(run),100);
    }catch(_){if(active===run)stop("Microphone unavailable or permission declined.")}
  });
  document.addEventListener("visibilitychange",sync);
  window.addEventListener("pagehide",()=>stop());
  for(const event of ["ended","emptied"])video.addEventListener(event,sync);
})();
"""
