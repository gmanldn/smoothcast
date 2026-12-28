"""Local-only listening EQ, trim, balance and peak meter for the browser preview (#6382).

Web Audio on the preview ``<video>`` element only. It sends nothing, never touches the
room, Cast or the host chain, and uses the same preset curves and headroom as the host
EQ (``parametric_eq``): the RBJ biquads are computed in the page and run as IIR filters,
so Q on shelves matches the host exactly. Neutral state wires the element straight to
the output. A context is made only from a user gesture and only once it is running,
before the element is re-routed, so a blocked context can never silence playback.
"""
from __future__ import annotations

import json

import parametric_eq

CSS = """
#localListening{flex:1 1 100%;min-width:0;border-top:1px solid var(--sc-border,#364454)}
#localListening>summary{cursor:pointer;min-height:44px;font-weight:650;line-height:28px;padding:8px 0}
#localListening .listen-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,13rem),1fr));gap:8px;align-items:center}
#localListening label{display:grid;grid-template-columns:minmax(0,1fr) auto;gap:4px;align-items:center;margin:0}
#localListening input[type=range],#localListening select{grid-column:1/-1;width:100%;max-width:100%;min-width:0;min-height:44px;margin:0}
#localListening input[type=checkbox]{min-height:0;width:18px;height:18px}
#localListening .listen-meter{grid-column:1/-1;display:grid;gap:4px}
#localListening meter{width:100%;height:14px}
#localListening .listen-clip{font-weight:700;color:var(--danger,#e5534b)}
#localListening .listen-clip[hidden]{display:none}
"""

_SELECT = "".join('<option value="%s">%s</option>' % (key, label) for key, (label, _) in parametric_eq.PRESETS.items())

HTML = """
<details id="localListening"><summary>Listening · this device only</summary>
<div class="listen-grid">
<label for="localListenPreset">Equaliser <select id="localListenPreset" title="Local tone preset. Default: Flat (no change)">__OPTIONS__</select></label>
<label for="localListenTrim">Trim <output id="localListenTrimText" for="localListenTrim">0 dB</output><input id="localListenTrim" type="range" min="-12" max="12" step="0.5" value="0" title="Local level trim in dB. Default 0"></label>
<label for="localListenBalance">Balance <output id="localListenBalanceText" for="localListenBalance">Centre</output><input id="localListenBalance" type="range" min="-1" max="1" step="0.05" value="0" title="Local left/right balance. Default centre"></label>
<label for="localListenBypass"><span>Bypass all</span><input id="localListenBypass" type="checkbox" title="Hear the original sound on this device"></label>
<button id="localListenReset" type="button" class="secondary" title="Back to Flat, 0 dB, centre">Reset listening</button>
<div class="listen-meter"><meter id="localListenMeter" min="-60" max="0" value="-60" aria-label="Local output peak level"></meter>
<span id="localListenReadout" role="status">Open to start the meter · it stops when closed, paused or hidden.</span>
<span id="localListenClip" class="listen-clip" hidden>Clipping: lower Trim</span></div>
</div>
<p id="localListenStatus" class="field-hint" role="status">Applies as you move a control (well under a second). Only this browser changes: the TV and room settings stay as they are.</p>
</details>
"""


def _presets_json() -> str:
    table = {}
    for key, (label, _) in parametric_eq.PRESETS.items():
        bands = [{k: b[k] for k in ("type", "freq", "gain", "q")} for b in parametric_eq._emitted_bands(key, None)]
        table[key] = {"label": label, "preamp": -round(max(0.0, parametric_eq._peak_boost_db(parametric_eq._emitted_bands(key, None))), 1), "bands": bands}
    return json.dumps(table, separators=(",", ":")).replace("</", "<\\/")


SCRIPT = r"""
(function(){
"use strict";
const video=document.getElementById("localPreviewVideo"),box=document.getElementById("localListening");
if(!video||!box)return;
const PRESETS=__PRESETS__;
const $=id=>document.getElementById(id);
const presetSel=$("localListenPreset"),trimIn=$("localListenTrim"),balIn=$("localListenBalance"),bypassIn=$("localListenBypass"),
      resetBtn=$("localListenReset"),trimOut=$("localListenTrimText"),balOut=$("localListenBalanceText"),
      meter=$("localListenMeter"),readout=$("localListenReadout"),clipLamp=$("localListenClip"),status=$("localListenStatus");
const IDLE=readout.textContent,HELP=status.textContent;
const NEUTRAL=Object.freeze({preset:"flat",trim:0,balance:0,bypass:false});
const num=(v,lo,hi,d)=>{const n=typeof v==="number"?v:typeof v==="string"&&v.trim()!==""?Number(v):NaN;return Number.isFinite(n)?Math.max(lo,Math.min(hi,n)):d};
function clampState(raw){
  const r=raw&&typeof raw==="object"?raw:{};
  return {preset:typeof r.preset==="string"&&Object.hasOwn(PRESETS,r.preset)?r.preset:"flat",
    trim:num(r.trim,-12,12,0),balance:num(r.balance,-1,1,0),bypass:r.bypass===true};
}
const serialize=s=>JSON.stringify(clampState(s));
function parse(text){try{return clampState(JSON.parse(text))}catch(_){return {...NEUTRAL}}}
function processing(s){
  if(s.bypass)return false;
  return PRESETS[s.preset].bands.length>0||s.trim!==0||s.balance!==0;
}
// RBJ cookbook biquads, identical to parametric_eq._band_sections; returns a list of IIR [feedforward, feedback].
// Pass filters are a first-order plus Q=1 second-order cascade: a fixed 18 dB/oct slope.
function coefficients(b,rate){
  const w0=2*Math.PI*Math.min(b.freq,rate*0.499)/rate,cos=Math.cos(w0);
  const norm=c=>[[c[0]/c[3],c[1]/c[3],c[2]/c[3]],[1,c[4]/c[3],c[5]/c[3]]];
  const pass=b.type==="highpass"||b.type==="lowpass";
  const alpha=Math.sin(w0)/(2*(pass?1:b.q));
  let c;
  if(b.type==="peak"){const a=10**(b.gain/40);c=[1+alpha*a,-2*cos,1-alpha*a,1+alpha/a,-2*cos,1-alpha/a]}
  else if(b.type==="lowshelf"||b.type==="highshelf"){
    const a=10**(b.gain/40),beta=2*Math.sqrt(a)*alpha;
    c=b.type==="lowshelf"?
      [a*((a+1)-(a-1)*cos+beta),2*a*((a-1)-(a+1)*cos),a*((a+1)-(a-1)*cos-beta),(a+1)+(a-1)*cos+beta,-2*((a-1)+(a+1)*cos),(a+1)+(a-1)*cos-beta]:
      [a*((a+1)+(a-1)*cos+beta),-2*a*((a-1)+(a+1)*cos),a*((a+1)+(a-1)*cos-beta),(a+1)-(a-1)*cos+beta,2*((a-1)-(a+1)*cos),(a+1)-(a-1)*cos-beta];
  }else if(b.type==="highpass")c=[(1+cos)/2,-(1+cos),(1+cos)/2,1+alpha,-2*cos,1-alpha];
  else c=[(1-cos)/2,1-cos,(1-cos)/2,1+alpha,-2*cos,1-alpha];
  if(!pass)return [norm(c)];
  const pole=Math.exp(-w0),first=b.type==="highpass"?[(1+pole)/2,-(1+pole)/2,0,1,-pole,0]:[1-pole,0,0,1,-pole,0];
  return [norm(first),norm(c)];
}
// Chain for one state: gain(headroom+trim) -> IIR bands -> pan. Returns {input,output}.
function build(ctx,s){
  const p=PRESETS[s.preset],db=(s.bypass?0:p.preamp+s.trim);
  const input=ctx.createGain();input.gain.value=s.bypass?1:10**(db/20);
  let tail=input;
  if(!s.bypass)for(const band of p.bands){
    for(const [ff,fb] of coefficients(band,ctx.sampleRate)){const f=ctx.createIIRFilter(ff,fb);tail.connect(f);tail=f}
  }
  if(!s.bypass&&s.balance!==0&&ctx.createStereoPanner){
    const pan=ctx.createStereoPanner();pan.pan.value=s.balance;tail.connect(pan);tail=pan;
  }
  return {input,output:tail};
}
let state={...NEUTRAL},ctx=null,src=null,tap=null,chain=null,timer=0,failed="";
let starting=null,sourceEpoch=0,editRevision=0;
function sourceIdentity(){return video.currentSrc||video.getAttribute("src")||""}
function sameOrigin(){
  try{const u=sourceIdentity();return !!u&&new URL(u,location.href).origin===location.origin}catch(_){return false}
}
function note(text){if(status.textContent!==text)status.textContent=text}
function stopMeter(text){
  if(timer){clearInterval(timer);timer=0}
  meter.value=-60;clipLamp.hidden=true;readout.textContent=text||IDLE;
}
function wire(){
  if(!ctx||!src)return;
  try{
    src.disconnect();if(chain){chain.output.disconnect();}
    chain=null;
    if(processing(state)){chain=build(ctx,state);src.connect(chain.input);chain.output.connect(ctx.destination);chain.output.connect(tap)}
    else{src.connect(ctx.destination);src.connect(tap)}
  }catch(error){
    failed="processing could not start ("+(error&&error.name||"error")+")";
    try{src.disconnect();src.connect(ctx.destination)}catch(_){}
    chain=null;sync();
  }
}
function ensure(){
  if(src)return Promise.resolve(true);
  if(starting)return starting;
  if(failed)return Promise.resolve(false);
  // One context and one MediaElementSource per element, even when resume
  // yields while sliders, reset, or the details toggle are used repeatedly.
  starting=startContext().finally(()=>{starting=null});
  return starting;
}
async function startContext(){
  const Ctor=window.AudioContext||window.webkitAudioContext;
  if(!Ctor){failed="this browser has no Web Audio";sync();return false}
  if(!video.hasAttribute("src")){return false}
  if(!sameOrigin()){failed="this source is not same-origin, so the browser would mute it";sync();return false}
  let c=null;
  const epoch=sourceEpoch,identity=sourceIdentity();
  try{
    c=new Ctor({latencyHint:"playback"});
    if(c.state!=="running"){
      let deadline;
      try{await Promise.race([c.resume(),new Promise(r=>{deadline=setTimeout(r,800)})])}
      finally{clearTimeout(deadline)}
    }
    // Source replacement or pagehide during resume invalidates this attempt.
    // Check before creating the irreversible media-element source.
    if(epoch!==sourceEpoch||identity!==sourceIdentity()||!sameOrigin()||!video.hasAttribute("src")){
      await c.close();return false;
    }
    if(c.state!=="running")throw new Error("blocked");
    // Allocate the analyser first; a failure must not leave the video captured.
    const a=c.createAnalyser();a.fftSize=2048;
    const s=c.createMediaElementSource(video);
    ctx=c;src=s;tap=a;
  }catch(error){
    try{if(c)await c.close()}catch(_){}
    if(epoch===sourceEpoch&&identity===sourceIdentity()){
      failed="the browser would not start audio processing here";sync();
    }
    return false;
  }
  ctx.addEventListener("statechange",()=>{if(ctx&&ctx.state==="suspended"&&!video.paused)ctx.resume().catch(()=>{})});
  wire();return true;
}
function meterTick(){
  if(!tap||!box.open||document.hidden||video.paused||!ctx||ctx.state!=="running"){return stopMeter(box.open&&ctx?"Paused · meter idle":IDLE)}
  const buf=new Float32Array(tap.fftSize);tap.getFloatTimeDomainData(buf);
  let peak=0,sum=0;for(const v of buf){const a=Math.abs(v);if(a>peak)peak=a;sum+=v*v}
  const pdb=peak>0?20*Math.log10(peak):-Infinity,rdb=sum>0?10*Math.log10(sum/buf.length):-Infinity;
  const f=v=>Number.isFinite(v)?v.toFixed(1):"−∞";
  meter.value=Number.isFinite(pdb)?Math.max(-60,pdb):-60;
  readout.textContent="Peak "+f(pdb)+" dBFS · RMS "+f(rdb)+" dBFS (short-term)";
  clipLamp.hidden=!(peak>=1);
}
function startMeter(){
  if(!timer&&tap&&box.open&&!document.hidden&&!video.paused&&ctx?.state==="running")timer=setInterval(meterTick,100);
}
function sync(){
  const hasSrc=video.hasAttribute("src"),blocked=!!failed;
  for(const n of [presetSel,trimIn,balIn,bypassIn,resetBtn])n.disabled=blocked||!hasSrc;
  presetSel.value=state.preset;trimIn.value=String(state.trim);balIn.value=String(state.balance);bypassIn.checked=state.bypass;
  trimOut.textContent=(state.trim>0?"+":"")+state.trim+" dB";
  balOut.textContent=state.balance===0?"Centre":(state.balance<0?"Left ":"Right ")+Math.round(Math.abs(state.balance)*100)+"%";
  if(blocked)note("Listening controls unavailable: "+failed+". Playback is unchanged.");
  else if(!hasSrc)note("Start local playback to use these controls.");
  else note(HELP);
}
async function apply(next){
  const revision=++editRevision,epoch=sourceEpoch;
  state=clampState(next);sync();
  const alreadyAttached=!!src;
  if(await ensure()&&revision===editRevision&&epoch===sourceEpoch){
    // startContext already wired the newest state after resume.
    if(alreadyAttached)wire();
    startMeter();
  }
}
presetSel.addEventListener("change",()=>void apply({...state,preset:presetSel.value}));
trimIn.addEventListener("input",()=>void apply({...state,trim:trimIn.value}));
balIn.addEventListener("input",()=>void apply({...state,balance:balIn.value}));
bypassIn.addEventListener("change",()=>void apply({...state,bypass:bypassIn.checked}));
resetBtn.addEventListener("click",()=>void apply({...NEUTRAL}));
box.addEventListener("toggle",()=>{
  if(!box.open){stopMeter();return}
  void ensure().then(ok=>{if(ok)startMeter()});
});
document.addEventListener("visibilitychange",()=>{if(document.hidden)stopMeter();else startMeter()});
// Source replaced or removed: no source, nothing to process; the graph stays for the element.
video.addEventListener("emptied",()=>{sourceEpoch++;stopMeter();if(ctx&&ctx.state==="running")ctx.suspend().catch(()=>{});sync()});
video.addEventListener("loadstart",()=>{
  sourceEpoch++;sync();
  if(ctx&&ctx.state==="suspended")ctx.resume().then(startMeter).catch(()=>{failed="audio could not resume; reload the page to restore sound";sync()});
  else startMeter();
});
video.addEventListener("pause",()=>stopMeter(box.open&&ctx?"Paused · meter idle":IDLE));
video.addEventListener("playing",startMeter);
window.addEventListener("pagehide",()=>{sourceEpoch++;stopMeter();if(ctx&&ctx.state==="running")ctx.suspend().catch(()=>{})});
window.scLocalListening={state:()=>({...state}),serialize,parse,clampState,coefficients,build,processing,apply,
  graph:()=>({ctx:!!ctx,processing:!!chain,failed})};
sync();
})();
"""


def html() -> str:
    """The details block, mounted inside the local controls."""
    return HTML.replace("__OPTIONS__", _SELECT)


def assets() -> str:
    """Style and script; must follow the preview markup (the script needs the video element)."""
    return f'<style>{CSS}</style><script type="text/javascript">{SCRIPT.replace("__PRESETS__", _presets_json())}</script>'
