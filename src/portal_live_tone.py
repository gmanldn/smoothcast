"""Compact Live master-tone presentation; no independent DSP or save API."""
from html import escape

import settings_catalog


def _knob(key, label, prefix, why):
    item = settings_catalog.HOST_CONTROLS[key]
    tip = escape(f'{item["description"]} {why(key)} {item["apply_timing"]} Drag up/down, double-click to reset, or use the arrow keys.')
    ident = f"{prefix}-{key}"
    return (
        f'<span class="live-tone-band" title="{tip}"><label for="{ident}">{label}</label>'
        f'<svg class="live-tone-knob" viewBox="0 0 64 64" aria-hidden="true" data-tone-knob="{key}">'
        '<path class="live-tone-scale" d="M11 53 A29.7 29.7 0 1 1 53 53"/>'
        '<path class="live-tone-zero" d="M32 2V8"/>'
        '<circle class="live-tone-rim" cx="32" cy="32" r="22"/>'
        '<circle class="live-tone-face" cx="32" cy="32" r="18"/>'
        '<path class="live-tone-pointer" d="M32 24V13"/></svg>'
        f'<input id="{ident}" data-tone-input="{key}" type="range" min="-12" max="12" step="0.5" value="0" disabled aria-label="{label} gain in decibels" title="{tip}">'
        f'<output for="{ident}" data-tone-value="{key}">—</output></span>')


def trim_html(why) -> str:
    return ('<span id="audioMasterTrim" hidden title="Master Trim: applies on the next filtered cast or encoder restart.">'
            + _knob("strip_trim", "Trim · next cast", "audioTone", why) + '</span>')


def panel_html(why) -> str:
    """Everyday master strip; advanced precision entry uses the same host inputs."""
    knobs = [_knob(key, label, "liveTone", why)
             for key, label in (("strip_bass", "Bass"), ("strip_mid", "Mid"),
                                ("strip_top", "Treble"), ("strip_trim", "Trim"))]
    return (
        '<section id="liveToneStrip" hidden aria-labelledby="liveToneHeading">'
        '<div class="live-tone-head"><strong id="liveToneHeading">Master EQ</strong>'
        '<span class="live-tone-timing">Next cast / restart</span></div>'
        '<div class="live-tone-bands">' + "".join(knobs) + '</div>'
        '<div class="live-tone-mode"><label for="liveToneMode">Tone mode</label>'
        '<select id="liveToneMode" disabled title="Manual applies the three saved gains on the next filtered cast. Autogain bypasses manual tone until you turn a knob; loudness normalisation is separate.">'
        '<option value="autogain">Autogain</option><option value="manual">Manual</option></select>'
        '<button id="liveToneAdvanced" class="secondary" type="button" title="Open Audio for parametric EQ, trim, compression and precise controls.">Audio…</button></div>'
        '<small id="liveToneStatus" role="status" aria-live="polite">Waiting for the SmoothCast computer\'s audio settings.</small></section>')


LIVE_TONE_STYLE = r"""<style>
#playback #liveToneStrip[hidden]{display:none!important}
#playback #liveToneStrip{display:grid;grid-template-columns:minmax(0,1fr) auto;gap:var(--sc-space-xs) var(--sc-space-md);align-items:center;padding:var(--sc-space-sm);margin:var(--sc-space-xs) 0;border:1px solid var(--line);border-radius:var(--sc-radius-md);background:linear-gradient(145deg,color-mix(in srgb,var(--entry-outline) 8%,var(--card)),var(--card) 65%);min-width:0;grid-column:1/-1}
#playback .live-tone-head{grid-column:1/-1;display:flex;flex-wrap:wrap;align-items:baseline;justify-content:space-between;gap:var(--sc-space-xs);font-size:.85rem}
#playback .live-tone-timing,#playback #liveToneStatus{font-size:.74rem;color:var(--muted)}
#playback .live-tone-bands{display:grid;grid-template-columns:repeat(4,minmax(44px,1fr));gap:var(--sc-space-xs);min-width:0}
:is(#playback,#audioMasterTrim) .live-tone-band{display:grid;justify-items:center;align-content:center;gap:2px;position:relative;min-width:0;text-align:center;font-size:.78rem}
:is(#playback,#audioMasterTrim) .live-tone-band label{margin:0;font-weight:650}
:is(#playback,#audioMasterTrim) .live-tone-band output{font-variant-numeric:tabular-nums;font-weight:650;white-space:nowrap}
:is(#playback,#audioMasterTrim) .live-tone-knob{width:clamp(44px,6vw,60px);height:clamp(44px,6vw,60px);touch-action:none;cursor:ns-resize;color:var(--entry-outline);overflow:visible}
:is(#playback,#audioMasterTrim) .live-tone-scale{fill:none;stroke:var(--line);stroke-width:3;stroke-linecap:round}
:is(#playback,#audioMasterTrim) .live-tone-zero{stroke:var(--muted);stroke-width:2}
:is(#playback,#audioMasterTrim) .live-tone-rim{fill:var(--media-surface);stroke:var(--line);stroke-width:2}
:is(#playback,#audioMasterTrim) .live-tone-face{fill:var(--input);stroke:var(--border);stroke-width:1}
:is(#playback,#audioMasterTrim) .live-tone-pointer{stroke:currentColor;stroke-width:4;stroke-linecap:round;transform-origin:32px 32px;transform:rotate(var(--tone-angle,0deg))}
:is(#playback,#audioMasterTrim) .live-tone-knob[data-disabled=true]{opacity:.45;cursor:default}
:is(#playback,#audioMasterTrim) .live-tone-band input{position:absolute;left:50%;top:1.25rem;transform:translateX(-50%);width:44px;height:44px;min-height:44px;padding:0;margin:0;opacity:0;pointer-events:none}
:is(#playback,#audioMasterTrim) .live-tone-band:focus-within .live-tone-knob{outline:2px solid var(--focus);outline-offset:2px;border-radius:50%}
#playback .live-tone-mode{display:grid;grid-template-columns:minmax(0,1fr);gap:var(--sc-space-xs);min-width:0}
#playback .live-tone-mode label{font-size:.75rem;color:var(--muted);margin:0}
#playback .live-tone-mode select,#playback .live-tone-mode button{min-height:44px;margin:0;min-width:0;width:100%}
#playback #liveToneStatus{grid-column:1/-1;overflow-wrap:anywhere}
@media(max-width:480px){#playback #liveToneStatus{line-height:1.35;min-height:2.7em}}
#audioPanel #audioMasterTrim[hidden]{display:none!important}
#audioPanel #audioMasterTrim{margin-inline-start:auto;display:inline-flex;align-items:center;min-width:0}
#audioMasterTrim .live-tone-band{grid-template-columns:auto auto;gap:0 var(--sc-space-xs);font-size:.72rem;text-align:right}
#audioMasterTrim .live-tone-band label{grid-column:1;grid-row:1;align-self:end}
#audioMasterTrim .live-tone-band output{grid-column:1;grid-row:2;align-self:start}
#audioMasterTrim .live-tone-knob{grid-column:2;grid-row:1/span 2;width:44px;height:44px}
#audioMasterTrim .live-tone-band input{left:auto;right:0;top:0;transform:none}
#audioMasterTrim .live-tone-band[data-active=true] output{color:var(--entry-outline)}
@media(max-width:480px){#playback #liveToneStrip{grid-template-columns:minmax(0,1fr)}#playback .live-tone-mode{grid-template-columns:auto minmax(0,1fr) auto;align-items:center}}
/* At 320px the label, list and button cannot share a row: the list showed only "Autog". */
@media(max-width:379px){#playback .live-tone-mode{grid-template-columns:minmax(0,1fr) auto}#playback .live-tone-mode label{grid-column:1/-1}}
/* Live is a compact console strip, not an Audio card; retain the full hit targets. */
#dashboard #homePanel #playback #liveToneStrip{padding:var(--sc-space-xs) var(--sc-space-sm)}
#playback .live-tone-knob{width:44px;height:44px}
@media(min-width:768px){
#playback .live-tone-mode{grid-template-columns:minmax(0,1fr) auto;align-items:center}
#playback .live-tone-mode label{grid-column:1/-1}
#playback .live-tone-mode select,#playback .live-tone-mode button{width:auto}
}
@media(min-width:1200px){
#playback #liveToneStrip{display:flex;flex-wrap:wrap;column-gap:var(--sc-space-md)}
#playback .live-tone-head{flex-direction:column;align-items:flex-start;gap:2px;flex:0 0 auto}
#playback .live-tone-bands{flex:1 1 auto;min-width:max-content;grid-template-columns:repeat(4,max-content);justify-content:space-evenly}
#playback .live-tone-band{grid-template-columns:44px max-content;gap:0 var(--sc-space-xs);justify-items:start;text-align:left}
#playback .live-tone-band label{grid-column:2;grid-row:1;align-self:end}
#playback .live-tone-band output{grid-column:2;grid-row:2;align-self:start}
#playback .live-tone-knob{grid-column:1;grid-row:1/span 2}
#playback .live-tone-band input{left:0;top:50%;transform:translateY(-50%)}
#playback .live-tone-mode{grid-template-columns:auto auto auto;flex:0 0 auto}
#playback .live-tone-mode label{grid-column:auto}
#playback #liveToneStatus{flex-basis:100%}
}
@media(forced-colors:active){:is(#playback,#audioMasterTrim) .live-tone-pointer{stroke:Highlight}:is(#playback,#audioMasterTrim) .live-tone-rim,:is(#playback,#audioMasterTrim) .live-tone-face{stroke:CanvasText}}
</style>"""


LIVE_TONE_SCRIPT = r"""<script>
(()=>{
  const get=id=>document.getElementById(id),root=get("liveToneStrip"),dash=get("dashboard");
  if(!root||!dash)return;
  const gate=get("hostSettingsControls"),mode=get("liveToneMode"),status=get("liveToneStatus"),trim=get("audioMasterTrim");
  const source=key=>get("hostSetting-"+key),shown=(scope=root)=>dash.getAttribute("data-room-blade")===(scope===root?"homePanel":"audioPanel")&&!dash.hidden;
  // Guests share the sound controls: the settings gate stays hidden for them and flags guest audio.
  const host=()=>!!gate&&(!gate.hidden||gate.dataset?.guestAudio==="1");
  const keys=["strip_mode","strip_bass","strip_mid","strip_top","strip_trim"];
  const ready=(key,scope=root)=>shown(scope)&&host()&&keys.every(k=>source(k)&&!source(k).disabled)&&!!source(key);
  const bands=[root,trim].filter(Boolean).flatMap(scope=>[...scope.querySelectorAll("[data-tone-input]")].map(input=>{
    const key=input.dataset.toneInput;
    return {key,input,scope,knob:scope.querySelector('[data-tone-knob="'+key+'"]'),out:scope.querySelector('[data-tone-value="'+key+'"]'),drag:null};
  }));
  const finite=value=>value!==""&&Number.isFinite(Number(value));
  const bounded=value=>Math.min(12,Math.max(-12,Math.round(value*2)/2));
  // Usable in either mode: saving a non-zero gain switches the host to Manual.
  const allowed=b=>ready("strip_mode",b.scope)&&ready(b.key,b.scope)&&finite(source(b.key).value);
  function paint(b, value){
    const valid=finite(value),n=valid?bounded(Number(value)):0,disabled=!allowed(b);
    b.input.disabled=disabled;
    b.knob.dataset.disabled=String(disabled);
    if(b.input.parentElement)b.input.parentElement.dataset.active=String(valid&&n!==0&&!disabled);
    b.knob.style.setProperty("--tone-angle",(n*11.25)+"deg");
    const label=valid?(n>0?"+":"")+n.toFixed(1)+" dB":"—";
    if(b.out.textContent!==label)b.out.textContent=label;
    if(b.input.getAttribute("aria-valuetext")!==label)b.input.setAttribute("aria-valuetext",label);
  }
  // Session admission says who is host before the settings load: hold the strip's
  // space (controls stay disabled) so the Live card does not grow on reconcile.
  let expected=false;
  window.scExpectLiveTone=value=>{expected=value===true;root.hidden=!(host()||expected)};
  function sync(){
    if(host())expected=false; // the hold ends once the gate has shown: revocation still hides
    root.hidden=!(host()||expected);
    if(trim)trim.hidden=!host();
    if(!host()) {mode.disabled=true;for(const b of bands){b.drag=null;b.input.disabled=true;b.knob.dataset.disabled="true"}return}
    const realMode=source("strip_mode");
    mode.disabled=!ready("strip_mode");
    if(realMode&&mode.value!==realMode.value)mode.value=realMode.value;
    for(const b of bands){
      if(!shown(b.scope)){b.drag=null;b.input.disabled=true;continue}
      const value=source(b.key)?.value??"";
      if(b.drag&&(!allowed(b)||value!==b.drag.saved))b.drag=null;
      if(!b.drag&&finite(value)&&b.input.value!==value)b.input.value=value;
      paint(b,b.drag?b.input.value:value);
    }
    const message=mode.disabled?"Waiting for the SmoothCast computer's audio settings.":mode.value!=="manual"?
      "Autogain: saved tone is off. Turn a knob to switch to Manual.":"Drag knobs or use arrow keys · double-click resets.";
    const saved=(get("hostSettingsStatus")?.textContent||"").trim();
    // A failed load repeats its long reason in Settings; one short line here keeps the card still.
    const next=saved.endsWith("Retrying shortly…")?"Audio settings unavailable · retrying…":
      message+(saved&&!saved.startsWith("Saved on this computer")?" · "+saved:"");
    if(status.title!==saved)status.title=saved;
    if(status.textContent!==next)status.textContent=next;
  }
  function write(key,value,scope=root){
    if(!ready(key,scope))return;
    const real=source(key);
    if(String(value)===real.value)return;
    real.value=String(value);
    real.dispatchEvent(new Event("change",{bubbles:true}));
    original?.();sync();
  }
  mode.addEventListener("change",()=>{if(["manual","autogain"].includes(mode.value))write("strip_mode",mode.value)});
  get("liveToneAdvanced").addEventListener("click",()=>document.querySelector('nav a[href="#audioPanel"]')?.click());
  for(const b of bands){
    b.input.addEventListener("input",()=>paint(b,b.input.value));
    b.input.addEventListener("change",()=>{if(allowed(b))write(b.key,bounded(Number(b.input.value)),b.scope);else sync()});
    b.knob.addEventListener("pointerdown",e=>{
      if(e.button!==0||b.drag||!allowed(b))return;
      const saved=source(b.key).value;b.drag={id:e.pointerId,y:e.clientY,start:Number(saved),saved};
      b.input.focus({preventScroll:true});b.knob.setPointerCapture(e.pointerId);e.preventDefault();
    });
    b.knob.addEventListener("pointermove",e=>{
      if(!b.drag||e.pointerId!==b.drag.id)return;
      if(!allowed(b)||source(b.key).value!==b.drag.saved){b.drag=null;sync();return}
      b.input.value=String(bounded(b.drag.start+(b.drag.y-e.clientY)*24/180));paint(b,b.input.value);
    });
    b.knob.addEventListener("pointerup",e=>{
      const d=b.drag;if(!d||e.pointerId!==d.id)return;b.drag=null;
      if(allowed(b)&&source(b.key).value===d.saved&&Number(b.input.value)!==d.start)write(b.key,Number(b.input.value),b.scope);
      sync();
    });
    const cancel=e=>{if(b.drag?.id===e.pointerId){b.drag=null;sync()}};
    b.knob.addEventListener("pointercancel",cancel);b.knob.addEventListener("lostpointercapture",cancel);
    b.knob.addEventListener("dblclick",()=>{if(allowed(b))write(b.key,0,b.scope)});
  }
  let queued=false;
  function request(){if(queued)return;queued=true;requestAnimationFrame(()=>{queued=false;sync()})}
  const original=window.scAudioTabSync;
  window.scLiveToneSync=request;
  window.scAudioTabSync=()=>{original?.();request()};
  const watch=new MutationObserver(request);
  watch.observe(dash,{attributes:true,attributeFilter:["data-room-blade","hidden"]});
  if(gate)watch.observe(gate,{subtree:true,attributes:true,attributeFilter:["hidden","disabled","data-guest-audio"]});
  request();
})();
</script>"""
