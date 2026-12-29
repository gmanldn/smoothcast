"""Karaoke script of the ``/screen`` page: lyric parsing, timing, cadence guide and pitch tuner.

Served inside the page's one inline script, after the player code it reads from
(``$``, ``video``, ``current``, ``csrf`` and ``position``).
"""
from __future__ import annotations

KARAOKE_JS = r"""// #9594: screen-local timed lyrics. Never upload, fetch or guess vocal timing.
function parseKaraokeLrc(text){
  if(typeof text!=="string"||text.length>524288)return [];
  const stamp=/^(\d{1,3}):([0-5]\d)(?:[.:](\d{1,3}))?$/;
  const seconds=value=>{const m=stamp.exec(value);return m?60*Number(m[1])+Number(m[2])+Number("0."+(m[3]||"0")):null};
  const rawLines=text.replace(/^\uFEFF/,"").split(/\r\n|\r|\n/),lines=[];
  let offset=0,wordBudget=20000;
  for(const raw of rawLines){
    const m=/^\[offset:([+-]?\d{1,6})\]$/i.exec(raw.trim());
    if(m)offset=Math.max(-60,Math.min(60,Number(m[1])/1000));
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
function karaokePitch(samples,rate){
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
  if(Math.sqrt(energy/n)<0.006)return null;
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
// A timing guide, not beat detection: only authored lyric onsets are evidence.
// Positions are word slots; elapsed time between them follows the source clock.
function karaokeCadence(lines,pos,delay){
  if(!Number.isFinite(pos)||!Number.isFinite(delay)||pos<0||!lines.length)return null;
  const t=pos-Math.max(-5,Math.min(5,delay)),at=karaokeAt(lines,pos,delay);
  const row=lines[at.line],next=lines[at.line+1];
  const entry=(when,kind,progress=0)=>{
    const remaining=when-t;
    if(remaining<0||remaining>1.5)return null;
    return {kind,progress,lift:Math.sin(Math.PI*(1-remaining/1.5)),remaining};
  };
  if(!row)return next?.text?entry(next.t,"line-entry"):null;
  const words=row.words;
  if(words.length&&row.text){
    const first=words[at.word],following=words[at.word+1];
    const last=words.length-1,slot=i=>last?i/last:0.5;
    if(!first&&following)return entry(following.t,"word-entry",slot(0));
    if(first&&following&&(!next||following.t<next.t)){
      const interval=following.t-first.t;
      if(interval>0&&interval<=2.5){
        const phase=Math.max(0,Math.min(1,(t-first.t)/interval));
        return {kind:"word-timed",anchor:slot(at.word),progress:slot(at.word)+phase*(slot(at.word+1)-slot(at.word)),
          lift:Math.sin(Math.PI*phase),remaining:following.t-t};
      }
      if(interval>2.5)return entry(following.t,"word-entry",slot(at.word+1));
    }
    // No fabricated end time for the final word. Mark its onset briefly.
    if(first&&t-first.t<0.25)return {kind:"word-onset",progress:slot(at.word),lift:0,remaining:0};
  }
  // Plain LRC provides only a line onset. Do not interpolate fictional words.
  if(!words.length&&row.text&&t-row.t<0.25)return {kind:"line-onset",progress:0.5,lift:0,remaining:0};
  return next?.text?entry(next.t,"line-entry"):null;
}
(()=>{
  const picker=$("karaokeFile"),load=$("karaokeLoad"),view=$("karaokeView"),controls=$("karaokeControls"),
        line=$("karaokeLine"),next=$("karaokeNext"),note=$("karaokeStatus");
  if(!picker||!load||!view||!controls||!line||!next||!note)return;
  let owner=null,session="",lines=[],delay=0,revision=0,painted="",guideEnabled=true,frame=null,finding=false;
  const find=$("karaokeFind");
  function findingState(value){finding=value;if(find)find.textContent=value?"Cancel lookup":"Find lyrics"}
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
    ball.style.setProperty("--cadence-x",(100*(still?(state.anchor??state.progress):state.progress)).toFixed(2)+"%");
    ball.style.setProperty("--cadence-y",still?"0px":(-14*state.lift).toFixed(2)+"px");
    const label=state.kind.endsWith("entry")?(state.kind==="word-entry"?"Next word":"Next line")+" · "+state.remaining.toFixed(1)+" s"
      :state.kind==="line-onset"?"Line entry · line timing only":"Word-timed guide";
    if(cadenceLabel.textContent!==label)cadenceLabel.textContent=label;
  }
  function scheduleCadence(){
    drawCadence();
    if(!guideEnabled||!owner||!session||owner!==current||session!==csrf||!lines.length||video.paused||video.ended||document.hidden||reduced()){stopFrame();return}
    if(frame===null&&typeof requestAnimationFrame==="function")frame=requestAnimationFrame(()=>{frame=null;scheduleCadence()});
  }
  function message(text){note.textContent=text;note.hidden=!text}
  function clear(){
    revision++;findingState(false);lines=[];delay=0;painted="";picker.value="";
    stopFrame();if(cadence)cadence.hidden=true;
    controls.hidden=true;view.hidden=true;line.textContent="";next.textContent="";message("");
  }
  function sync(){
    globalThis.scKaraokePitchSync?.();
    if(owner!==current||session!==csrf){clear();owner=current;session=csrf}
    scheduleCadence();
    if(!owner||!session||!lines.length||video.ended){view.hidden=true;return}
    const at=karaokeAt(lines,position(),delay),key=at.line+":"+at.word;
    view.hidden=false;
    if(key===painted)return;
    painted=key;
    const row=lines[at.line];
    line.textContent=row?row.text:"";
    if(row&&row.words.length){
      line.textContent="";
      row.words.forEach((w,i)=>{const span=document.createElement("span");span.textContent=w.text;
        if(i<=at.word)span.className="sung";line.append(span)});
    }
    line.hidden=!row||!row.text;
    next.textContent=lines[at.line+1]?.text||"";next.hidden=!next.textContent;
  }
  globalThis.scKaraokeSync=sync;
  load.addEventListener("click",event=>{event.stopPropagation();sync();if(owner&&session)picker.click()});
  find?.addEventListener("click",async event=>{
    event.stopPropagation();sync();
    if(finding){revision++;findingState(false);message("Lyric lookup cancelled.");return}
    if(!owner||!session)return;
    const track=owner,token=session,ticket=++revision;
    findingState(true);message("Checking for a local lyric file…");
    const owns=()=>ticket===revision&&current===track&&csrf===token;
    try{
      const result=await api("GET",`/api/screens/${encodeURIComponent(screenId)}/lyrics?item=${encodeURIComponent(track.item)}&play_seq=${encodeURIComponent(track.seq)}`);
      if(!owns())return;
      if(result.item!==track.item||result.play_seq!==track.seq){message("Playback changed; find lyrics again.");return}
      if(result.state!=="candidate"){message(result.state==="missing"?"No local lyrics found. Choose an LRC file.":"Local lyric file is unusable. Choose another LRC file.");return}
      const parsed=parseKaraokeLrc(result.text);
      if(!parsed.some(row=>row.text.trim())){message("Local lyrics have no usable timing. Choose a timed LRC file.");return}
      lines=parsed;delay=0;painted="";controls.hidden=false;
      message("Local lyric timing loaded · not independently verified.");sync();
    }catch(_){if(owns())message("Lyric lookup failed. Try again or choose an LRC file.")}
    finally{if(owns())findingState(false)}
  });
  picker.addEventListener("change",async()=>{
    sync();const file=picker.files?.[0],ticket=++revision,track=owner,token=session;
    picker.value="";findingState(false);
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
  for(const event of ["timeupdate","seeking","seeked","loadedmetadata","playing","pause","ended","emptied"])video.addEventListener(event,sync);
  sync();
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
