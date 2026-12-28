"""Live scope on the Audio tab: real meters, spectrum, spectrogram and stereo field for this device (#9518).

Measured in the browser from the film playing on this device. Analysis only:
- the sound is tapped with the standard ``captureStream`` and fed to analysers whose output is
  silenced; the element is never re-routed, so playback and the local Listening controls are
  untouched. Browsers that can only capture by taking the sound away (Firefox) or cannot capture
  (Safari) are told so and left alone;
- an audio context is made only on a press of "Listen in" and is suspended while the Audio tab
  is hidden; nothing is sent anywhere and no setting is read or written.

It measures what this device plays, not the Cast's processed output; the Master meters on the
tab remain the Cast's. The section is carried in a ``<template>`` and placed into the Audio tab
by its script, so the audio panel module itself is not edited.
"""
from __future__ import annotations

from html import escape


def _tip(what: str, use: str) -> str:
    return escape(f"{what} Use it when {use}", quote=True)


STYLE = r"""<style>
#audioScope{display:block;min-width:0;margin-top:var(--sc-space-md);padding:var(--sc-space-sm) var(--sc-space-md);border:1px solid color-mix(in srgb,var(--accent) 44%,var(--line));border-radius:var(--sc-radius-md);background:var(--card)}
#audioPanel .audio-workspace>#audioScope{grid-area:scope;margin-top:0}
/* Not listening: no empty plots, so the closed tab stays compact (issue 8362). */
#audioScope:has(#audioScopeListen[aria-pressed="false"]) :is(.scope-grid,dl){display:none}
#audioScope h3{display:flex;flex-wrap:wrap;align-items:center;gap:var(--sc-space-sm);margin:0 0 var(--sc-space-xs);font-size:1rem}
#audioScope .scope-bar{display:flex;flex-wrap:wrap;gap:var(--sc-space-xs);align-items:center;margin:var(--sc-space-xs) 0}
#audioScope .scope-bar button,#audioScope .scope-bar select{min-height:44px;margin:0}
#audioScope .scope-bar label{display:flex;align-items:center;gap:var(--sc-space-xs);font-size:.8rem;font-weight:650}
#audioScope .scope-bar button[aria-pressed="true"]{border-color:var(--accent);color:var(--accent)}
#audioScope .scope-grid{display:grid;grid-template-columns:5.5rem minmax(0,2fr) minmax(0,1fr);gap:var(--sc-space-sm);align-items:stretch}
#audioScope .scope-grid figure{margin:0;min-width:0;display:grid;grid-template-rows:auto 1fr;gap:2px}
#audioScope figcaption{font-size:.72rem;font-weight:650;color:var(--muted);letter-spacing:.04em;text-transform:uppercase}
#audioScope canvas{display:block;width:100%;height:11rem;border:1px solid var(--line);border-radius:var(--sc-radius-sm);background:var(--bg)}
#audioScope .scope-history canvas{height:5rem}
#audioScope .scope-history{grid-column:1/-1}
#audioScope dl{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,7.5rem),1fr));gap:var(--sc-space-xs) var(--sc-space-sm);margin:var(--sc-space-sm) 0 0}
#audioScope dl div{min-width:0}
#audioScope dt{font-size:.72rem;color:var(--muted)}
#audioScope dd{margin:0;font-weight:700;font-variant-numeric:tabular-nums}
#audioScope .scope-clip{color:var(--danger,#e5534b)}
#audioScopeStatus{margin:0;color:var(--muted);font-size:.8rem}
@media(max-width:44rem){#audioScope .scope-grid{grid-template-columns:4.5rem minmax(0,1fr)}#audioScope .scope-field{grid-column:1/-1}#audioScope canvas{height:9rem}}
</style>"""

READOUTS = (
    ("audioScopePeak", "Peak, left and right", "The loudest instant in each channel, in decibels below full scale.",
     "you want to know how close the sound gets to the limit: 0 is the limit and anything hitting it can distort."),
    ("audioScopeRms", "Average level", "The steady level of the sound over the last moment.",
     "two films feel different in loudness and you want a number for it."),
    ("audioScopeLoudness", "Loudness, approximate", "A loudness figure weighted the way hearing works, over about a third of a second.",
     "you are comparing against the usual targets: about −23 for broadcast, −16 for streaming music."),
    ("audioScopeCrest", "Punch", "The gap between the peaks and the average level.",
     "you wonder whether a film is heavily squashed (small gap) or very dynamic (large gap, quiet talk and loud bangs)."),
    ("audioScopeWidth", "Stereo width", "How alike the left and right channels are, from +1 (identical, mono) through 0 (wide) to −1 (out of phase).",
     "voices sound hollow or vanish on a single speaker: a reading below zero means the channels cancel each other."),
    ("audioScopeBalance", "Balance", "Which side is louder, and by how much.",
     "the sound seems to lean to one side and you want to know if it is the film or the room."),
    ("audioScopePitch", "Strongest pitch", "The strongest single frequency right now, with the nearest musical note.",
     "you are hunting a hum or a whistle: mains hum sits near 50 or 60 Hz, a whistle much higher."),
)


def _section() -> str:
    readouts = "".join(
        f'<div title="{_tip(what, use)}"><dt>{escape(label)}</dt><dd id="{rid}">–</dd></div>'
        for rid, label, what, use in READOUTS)
    return (
        '<section id="audioScope" aria-labelledby="audioScopeHeading">'
        '<h3 id="audioScopeHeading">Live scope <span class="audio-when now">This device</span></h3>'
        '<p id="audioScopeStatus" role="status" aria-live="polite">Play a film on this device (Play Locally in Live), then press Listen in.</p>'
        '<div class="scope-bar">'
        f'<button id="audioScopeListen" type="button" aria-pressed="false" title="{_tip("Starts or stops measuring the sound this device is playing. Nothing about the sound is changed and nothing is sent anywhere.", "you want to see what you are hearing: levels, tone and stereo spread.")}">Listen in</button>'
        f'<button id="audioScopeHold" type="button" class="secondary" aria-pressed="false" disabled title="{_tip("Freezes every display at this instant; the film keeps playing.", "something flashed past, a loud bang or a burst of hiss, and you want to study it.")}">Hold</button>'
        f'<button id="audioScopeReset" type="button" class="secondary" disabled title="{_tip("Clears the peak marks, the clip lamps and the history strip.", "you have changed film or volume and want fresh readings.")}">Reset peaks</button>'
        f'<label for="audioScopeRange">Range<select id="audioScopeRange" title="{_tip("How far down the spectrum and meters reach.", "you are looking for quiet problems such as hiss or hum (choose 90 dB), or only care about the loud part (60 dB).")}">'
        '<option value="60">60 dB</option><option value="90" selected>90 dB</option></select></label>'
        f'<label for="audioScopeSpeed">Response<select id="audioScopeSpeed" title="{_tip("How quickly the spectrum follows the sound.", "you want to catch single drum hits (Fast) or read the overall tone of a scene (Slow).")}">'
        '<option value="0.5">Fast</option><option value="0.8" selected>Medium</option><option value="0.93">Slow</option></select></label>'
        '</div><div class="scope-grid">'
        f'<figure title="{_tip("Left and right level, rising at once and falling slowly, with a line that holds the recent peak and a lamp that stays lit after the limit is hit.", "you want to see how loud a film really is and whether it ever hits the limit.")}">'
        '<figcaption>Level</figcaption><canvas id="audioScopeMeters" width="110" height="220" role="img" aria-label="Left and right level meters"></canvas></figure>'
        f'<figure title="{_tip("Every pitch from deep bass on the left to the highest treble on the right; the thin line holds recent peaks.", "speech is hard to follow (look for weak middle, around 1 to 4 kHz), bass booms, or you are choosing an equaliser setting and want to see what it should fix.")}">'
        '<figcaption>Spectrum</figcaption><canvas id="audioScopeSpectrum" width="640" height="220" role="img" aria-label="Spectrum from 20 hertz to 20 kilohertz"></canvas></figure>'
        f'<figure class="scope-field" title="{_tip("The stereo picture: a thin upright line is mono, a round cloud is wide stereo, a line lying flat means left and right cancel.", "you want to check that a film is really in stereo, or why voices vanish on one speaker.")}">'
        '<figcaption>Stereo field</figcaption><canvas id="audioScopeField" width="220" height="220" role="img" aria-label="Stereo field"></canvas></figure>'
        f'<figure class="scope-history" title="{_tip("The spectrum over the last few seconds, newest on the right; brighter means louder.", "you want to see a steady hum (a level line), a siren (a moving line) or where speech sits against music.")}">'
        '<figcaption>History</figcaption><canvas id="audioScopeHistory" width="900" height="110" role="img" aria-label="Spectrum history"></canvas></figure>'
        f'</div><dl>{readouts}</dl></section>')


SCRIPT = r"""<script>
(()=>{
  const get=id=>document.getElementById(id),template=get("audioScopeTemplate"),panel=get("audioPanel"),dash=get("dashboard");
  if(!template||!panel||!dash||get("audioScope"))return;
  panel.append(template.content.cloneNode(true));
  // Inside the grid, so the sticky master stays in view while the scope is on screen (#9579).
  panel.querySelector(".audio-workspace")?.append(get("audioScope"));
  const video=get("localPreviewVideo"),status=get("audioScopeStatus");
  const listen=get("audioScopeListen"),hold=get("audioScopeHold"),reset=get("audioScopeReset");
  const rangeSel=get("audioScopeRange"),speedSel=get("audioScopeSpeed");
  const canvases={meters:get("audioScopeMeters"),spectrum:get("audioScopeSpectrum"),field:get("audioScopeField"),history:get("audioScopeHistory")};
  if(!video||!listen||!canvases.meters?.getContext)return;
  const shown=()=>dash.getAttribute("data-room-blade")==="audioPanel"&&!document.hidden;
  const playing=()=>!video.hidden&&video.hasAttribute("src")&&!video.error;
  const say=text=>{if(status.textContent!==text)status.textContent=text};
  /*math*/
  const M={
    db:x=>x>0?20*Math.log10(x):-Infinity,
    stats(left,right){
      let pl=0,pr=0,sl=0,sr=0,cross=0;
      for(let i=0;i<left.length;i++){
        const l=left[i],r=right[i],al=Math.abs(l),ar=Math.abs(r);
        if(al>pl)pl=al;if(ar>pr)pr=ar;sl+=l*l;sr+=r*r;cross+=l*r;
      }
      const n=left.length||1,energy=Math.sqrt(sl*sr);
      return {peakL:pl,peakR:pr,rmsL:Math.sqrt(sl/n),rmsR:Math.sqrt(sr/n),
        width:energy>1e-12?cross/energy:null,balance:sl>1e-12&&sr>1e-12?10*Math.log10(sr/sl):null};
    },
    loudness:meanSquare=>meanSquare>1e-12?-0.691+10*Math.log10(meanSquare):-Infinity,
    note(hz){
      if(!(hz>=16&&hz<=20000))return "";
      const names=["C","C♯","D","D♯","E","F","F♯","G","G♯","A","A♯","B"],n=Math.round(12*Math.log2(hz/440))+69;
      return names[((n%12)+12)%12]+(Math.floor(n/12)-1);
    },
    hz:value=>value>=1000?(value/1000).toFixed(value>=10000?1:2)+" kHz":Math.round(value)+" Hz",
    logX:(hz,width)=>width*Math.log(hz/20)/Math.log(1000),
    fmt:value=>Number.isFinite(value)?value.toFixed(1).replace("-","−"):"−∞",
    fall:(shown,now,step)=>now>=shown?now:Math.max(now,shown-step),
  };
  /*end math*/
  let ctx=null,graph=null,on=false,held=false,raf=0,attached="",unsupported="";
  const peaks={l:-Infinity,r:-Infinity,holdL:-Infinity,holdR:-Infinity,atL:0,atR:0,clipL:false,clipR:false,trace:null};
  const colour=name=>getComputedStyle(panel).getPropertyValue(name).trim();
  let ink={};
  function palette(){ink={accent:colour("--accent")||"#32cfdb",text:colour("--text")||"#f4f7fb",muted:colour("--muted")||"#8796a4",
    line:colour("--line")||"#33404c",bg:colour("--bg")||"#141a21",ok:colour("--ok")||"#7ee0a2",warn:colour("--warn")||"#f5c451",danger:colour("--danger")||"#e5534b"}}
  function detach(){
    if(graph){try{graph.source.disconnect()}catch(_error){/* already gone */}graph=null}
    attached="";
  }
  function attach(){
    if(!ctx||!playing())return false;
    const key=video.currentSrc||video.getAttribute("src")||"";
    if(graph&&attached===key)return true;
    detach();
    if(typeof video.captureStream!=="function"){
      unsupported="This browser cannot measure the sound without changing it, so the scope stays off here. Playback is untouched.";return false}
    let stream;
    try{stream=video.captureStream()}catch(_error){unsupported="This browser would not let the scope listen in. Playback is untouched.";return false}
    if(!stream.getAudioTracks().length)return false;
    const source=ctx.createMediaStreamSource(stream),split=ctx.createChannelSplitter(2),mute=ctx.createGain();
    mute.gain.value=0;mute.connect(ctx.destination);
    const make=size=>{const a=ctx.createAnalyser();a.fftSize=size;a.connect(mute);return a};
    const left=make(2048),right=make(2048),mix=make(4096),weighted=make(16384);
    const high=ctx.createBiquadFilter(),shelf=ctx.createBiquadFilter();
    high.type="highpass";high.frequency.value=38;high.Q.value=0.5;
    shelf.type="highshelf";shelf.frequency.value=1500;shelf.gain.value=4;
    source.connect(split);split.connect(left,0);split.connect(right,1);source.connect(mix);
    source.connect(high);high.connect(shelf);shelf.connect(weighted);
    mix.minDecibels=-100;mix.maxDecibels=0;mix.smoothingTimeConstant=Number(speedSel.value)||0.8;
    graph={source,left,right,mix,weighted,stereo:stream.getAudioTracks()[0].getSettings?.().channelCount!==1,
      l:new Float32Array(2048),r:new Float32Array(2048),bins:new Float32Array(mix.frequencyBinCount),k:new Float32Array(16384)};
    attached=key;peaks.trace=null;
    return true;
  }
  function clear(){
    for(const canvas of Object.values(canvases)){const c=canvas.getContext("2d");c.clearRect(0,0,canvas.width,canvas.height)}
    for(const id of ["audioScopePeak","audioScopeRms","audioScopeLoudness","audioScopeCrest","audioScopeWidth","audioScopeBalance","audioScopePitch"])get(id).textContent="–";
  }
  function resetPeaks(){
    Object.assign(peaks,{l:-Infinity,r:-Infinity,holdL:-Infinity,holdR:-Infinity,atL:0,atR:0,clipL:false,clipR:false,trace:null});
    const h=canvases.history;h.getContext("2d").clearRect(0,0,h.width,h.height);
  }
  function drawMeters(s,floor,now){
    const canvas=canvases.meters,c=canvas.getContext("2d"),W=canvas.width,H=canvas.height,top=18,bottom=H-6,span=bottom-top;
    const y=db=>bottom-span*Math.max(0,Math.min(1,(db+floor)/floor));
    c.clearRect(0,0,W,H);c.font="10px system-ui,sans-serif";c.fillStyle=ink.muted;c.textAlign="right";
    for(let mark=0;mark>=-floor;mark-=12){c.fillText(String(mark),W-2,y(mark)+3);c.fillRect(8,y(mark),W-34,1)}
    const bar=(x,level,holdLevel,clip,label)=>{
      const grad=c.createLinearGradient(0,bottom,0,top);
      grad.addColorStop(0,ink.ok);grad.addColorStop(0.72,ink.ok);grad.addColorStop(0.86,ink.warn);grad.addColorStop(1,ink.danger);
      c.fillStyle=ink.line;c.fillRect(x,top,24,span);
      if(Number.isFinite(level)){c.fillStyle=grad;c.fillRect(x,y(level),24,bottom-y(level))}
      if(Number.isFinite(holdLevel)){c.fillStyle=ink.text;c.fillRect(x,y(holdLevel)-1,24,2)}
      c.fillStyle=clip?ink.danger:ink.line;c.fillRect(x,4,24,8);
      c.fillStyle=ink.muted;c.textAlign="center";c.fillText(label,x+12,H);
    };
    const step=0.45;
    peaks.l=M.fall(peaks.l,M.db(s.peakL),step);peaks.r=M.fall(peaks.r,M.db(s.peakR),step);
    if(M.db(s.peakL)>=peaks.holdL||now-peaks.atL>1500){peaks.holdL=M.db(s.peakL);peaks.atL=now}
    if(M.db(s.peakR)>=peaks.holdR||now-peaks.atR>1500){peaks.holdR=M.db(s.peakR);peaks.atR=now}
    if(s.peakL>=0.999)peaks.clipL=true;if(s.peakR>=0.999)peaks.clipR=true;
    bar(10,peaks.l,peaks.holdL,peaks.clipL,"L");bar(42,peaks.r,peaks.holdR,peaks.clipR,"R");
  }
  function drawSpectrum(floor){
    const canvas=canvases.spectrum,c=canvas.getContext("2d"),W=canvas.width,H=canvas.height,g=graph;
    const nyquist=ctx.sampleRate/2,bins=g.bins,count=bins.length,y=db=>H*Math.max(0,Math.min(1,-db/floor));
    if(!peaks.trace||peaks.trace.length!==W)peaks.trace=new Float32Array(W).fill(-200);
    c.clearRect(0,0,W,H);c.font="10px system-ui,sans-serif";c.fillStyle=ink.muted;c.textAlign="left";
    for(const [hz,label] of [[50,"50"],[100,"100"],[200,"200"],[500,"500"],[1000,"1k"],[2000,"2k"],[5000,"5k"],[10000,"10k"]]){
      const x=M.logX(hz,W);c.fillStyle=ink.line;c.fillRect(x,0,1,H);c.fillStyle=ink.muted;c.fillText(label,x+3,H-3)}
    for(let mark=-12;mark>-floor;mark-=12){c.fillStyle=ink.line;c.fillRect(0,y(mark),W,1);c.fillStyle=ink.muted;c.fillText(String(mark),2,y(mark)-2)}
    let best=-200,bestHz=0;
    c.beginPath();c.moveTo(0,H);
    for(let x=0;x<W;x++){
      const from=20*Math.pow(1000,x/W),to=20*Math.pow(1000,(x+1)/W);
      const a=Math.max(1,Math.floor(from/nyquist*count)),b=Math.min(count-1,Math.max(a,Math.ceil(to/nyquist*count)));
      let level=-200;for(let i=a;i<=b;i++)if(bins[i]>level)level=bins[i];
      for(let i=a;i<=b;i++)if(bins[i]>best){best=bins[i];bestHz=i/count*nyquist}
      peaks.trace[x]=Math.max(level,peaks.trace[x]-0.25);
      c.lineTo(x,y(level));
    }
    c.lineTo(W,H);c.closePath();c.globalAlpha=0.55;c.fillStyle=ink.accent;c.fill();c.globalAlpha=1;
    c.beginPath();for(let x=0;x<W;x++){const py=y(peaks.trace[x]);if(x)c.lineTo(x,py);else c.moveTo(x,py)}
    c.strokeStyle=ink.text;c.lineWidth=1;c.stroke();
    // history: shift left, paint the newest column
    const history=canvases.history,h=history.getContext("2d"),HW=history.width,HH=history.height;
    h.drawImage(history,-2,0);h.clearRect(HW-2,0,2,HH);
    for(let row=0;row<HH;row++){
      const hz=20*Math.pow(1000,1-row/HH),i=Math.min(count-1,Math.max(1,Math.round(hz/nyquist*count)));
      const strength=Math.max(0,Math.min(1,1+bins[i]/floor));
      if(strength>0.02){h.globalAlpha=strength;h.fillStyle=strength>0.85?ink.warn:ink.accent;h.fillRect(HW-2,row,2,1)}
    }
    h.globalAlpha=1;
    return best>-floor+6?bestHz:0;
  }
  function drawField(s){
    const canvas=canvases.field,c=canvas.getContext("2d"),W=canvas.width,H=canvas.height,g=graph,size=Math.min(W,H-22),cx=W/2,cy=size/2;
    c.globalAlpha=0.25;c.fillStyle=ink.bg;c.fillRect(0,0,W,H);c.globalAlpha=1;
    c.strokeStyle=ink.line;c.beginPath();c.moveTo(cx,2);c.lineTo(cx,size-2);c.moveTo(cx-size/2+2,cy);c.lineTo(cx+size/2-2,cy);c.stroke();
    c.fillStyle=ink.accent;
    for(let i=0;i<g.l.length;i+=2){
      const l=g.l[i],r=g.stereo?g.r[i]:l,x=cx+(r-l)*0.7071*size*0.48,y=cy-(l+r)*0.7071*size*0.48;
      c.fillRect(x,y,1.5,1.5);
    }
    const barY=H-14,width=s.width===null?0:s.width;
    c.clearRect(0,H-20,W,20);c.fillStyle=ink.line;c.fillRect(8,barY,W-16,6);
    c.fillStyle=width<0?ink.danger:ink.ok;
    const mid=W/2,reach=(W-16)/2*width;c.fillRect(Math.min(mid,mid+reach),barY,Math.abs(reach),6);
    c.fillStyle=ink.text;c.fillRect(mid-1,barY-2,2,10);
  }
  function frame(now){
    raf=0;
    if(!on||!shown())return;
    if(!playing()){say("Play a film on this device (Play Locally in Live) to measure it.");clear();detach();return wait()}
    if(!attach()){
      say(unsupported||(video.readyState<1?"Waiting for the film to load…":"This film has no sound track to measure."));
      if(unsupported){stop();return}
      return wait();
    }
    if(ctx.state!=="running")void ctx.resume().catch(()=>{});
    const g=graph;
    if(!held){
      g.left.getFloatTimeDomainData(g.l);
      if(g.stereo)g.right.getFloatTimeDomainData(g.r);else g.r.set(g.l);
      g.mix.getFloatFrequencyData(g.bins);g.weighted.getFloatTimeDomainData(g.k);
      const floor=Number(rangeSel.value)===60?60:90,s=M.stats(g.l,g.r);
      let ms=0;for(let i=0;i<g.k.length;i++)ms+=g.k[i]*g.k[i];
      drawMeters(s,floor,now);const pitch=drawSpectrum(floor);drawField(s);
      const rms=Math.sqrt((s.rmsL*s.rmsL+s.rmsR*s.rmsR)/2),peak=Math.max(s.peakL,s.peakR);
      get("audioScopePeak").textContent=M.fmt(M.db(s.peakL))+" / "+M.fmt(M.db(s.peakR))+" dB";
      get("audioScopePeak").className=peaks.clipL||peaks.clipR?"scope-clip":"";
      get("audioScopeRms").textContent=M.fmt(M.db(rms))+" dB";
      get("audioScopeLoudness").textContent=M.fmt(M.loudness(ms/g.k.length*(g.stereo?2:1)))+" LUFS";
      get("audioScopeCrest").textContent=rms>1e-6?M.fmt(M.db(peak)-M.db(rms))+" dB":"–";
      get("audioScopeWidth").textContent=s.width===null?"–":(Math.abs(s.width)<0.005?"":s.width>0?"+":"−")+Math.abs(s.width).toFixed(2)+(s.width<-0.2?" · cancels on one speaker":s.width>0.95?" · mono":"");
      get("audioScopeBalance").textContent=s.balance===null?"–":Math.abs(s.balance)<0.5?"Centred":(s.balance>0?"Right ":"Left ")+Math.abs(s.balance).toFixed(1)+" dB";
      get("audioScopePitch").textContent=pitch?M.hz(pitch)+" · "+M.note(pitch):"–";
      say(video.paused?"Paused. The scope shows the last sound.":"Measuring the sound on this device. Nothing is changed or sent.");
    }
    wait();
  }
  function wait(){if(on&&!raf)raf=requestAnimationFrame(frame)}
  function stop(){
    on=false;held=false;if(raf)cancelAnimationFrame(raf);raf=0;detach();
    if(ctx)void ctx.suspend().catch(()=>{});
    paint();
  }
  function paint(){
    listen.setAttribute("aria-pressed",String(on));listen.textContent=on?"Stop listening":"Listen in";
    hold.disabled=reset.disabled=!on;hold.setAttribute("aria-pressed",String(held));
  }
  listen.addEventListener("click",()=>{
    if(on){stop();say("Stopped. Press Listen in to measure again.");return}
    const Ctor=window.AudioContext||window.webkitAudioContext;
    if(!Ctor){say("This browser cannot measure sound.");return}
    try{ctx=ctx||new Ctor({latencyHint:"playback"})}catch(_error){say("This browser would not start the scope.");return}
    unsupported="";palette();on=true;resetPeaks();paint();
    void ctx.resume().catch(()=>{});wait();
  });
  hold.addEventListener("click",()=>{if(!on)return;held=!held;paint()});
  reset.addEventListener("click",()=>{if(on)resetPeaks()});
  speedSel.addEventListener("change",()=>{if(graph)graph.mix.smoothingTimeConstant=Number(speedSel.value)||0.8});
  for(const name of ["emptied","loadedmetadata"])video.addEventListener(name,()=>{detach();resetPeaks()});
  const visibility=()=>{
    if(!on||!ctx)return;
    if(shown()){palette();void ctx.resume().catch(()=>{});wait()}else void ctx.suspend().catch(()=>{});
  };
  if(typeof MutationObserver==="function")new MutationObserver(visibility).observe(dash,{attributes:true,attributeFilter:["data-room-blade"]});
  document.addEventListener("visibilitychange",visibility);
  addEventListener("pagehide",()=>{if(on)stop()});
  paint();
})();
</script>"""


def panel_html() -> str:
    """Style, the inert section template and the script that places it at the foot of the Audio tab."""
    return STYLE + '<template id="audioScopeTemplate">' + _section() + "</template>" + SCRIPT
