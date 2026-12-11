"""Audio tab for the room page (#5522): every audio control in one place.

One source of truth. The tab owns no state and sends nothing itself:
- Sound shaping rows are mirrors of the host settings inputs that Settings
  already renders (``hostSetting-<key>``). A change here is written to that
  input and announced with its ``change`` event, so the existing save path,
  validation and status copy apply unchanged.
- Playing-now rows are mirrors of the Live transport controls (volume, mute,
  soundtrack, lip-sync, master levels). They press or set the real control.
A mirror whose real control is missing or disabled is disabled too, with the
reason in words. Built features that the browser cannot drive yet are listed
as not available here, never drawn as working controls.
"""
from __future__ import annotations

from html import escape
from typing import cast

import settings_catalog

# Built on the SmoothCast computer; no browser control exists yet.
NOT_YET = (
    ("10-band equaliser", "Built for the encoder; no browser control yet."),
    ("Dialogue and input/output level monitor",
     "Shows how hard the dialogue compressor is working; desktop only so far."),
    ("Dialogue-first surround mix-down",
     "Automatic with the Dialogue and Night sound profiles; there is nothing to set."),
)

STYLE = r"""<style>
#audioPanel .audio-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,19rem),1fr));gap:var(--sc-space-md);align-items:start;margin:var(--sc-space-md) 0 0}
#audioPanel .audio-card{margin:0;padding:var(--sc-space-md);border:1px solid var(--line);border-radius:var(--sc-radius-md);background:var(--card);min-width:0}
#audioPanel .audio-card h3{margin:0 0 var(--sc-space-xs);font-size:1rem}
#audioPanel .audio-card>p{margin:0 0 var(--sc-space-sm);color:var(--muted);font-size:.84rem;line-height:1.45}
#audioPanel .audio-row{display:grid;gap:var(--sc-space-xs);margin:0 0 var(--sc-space-md)}
#audioPanel .audio-row:last-child{margin-bottom:0}
#audioPanel .audio-row>strong{font-size:.9rem;font-weight:650}
#audioPanel .audio-row small{color:var(--muted);font-size:.78rem;line-height:1.4;overflow-wrap:anywhere}
#audioPanel .audio-row input[type=range]{width:100%;min-height:44px;margin:0;accent-color:var(--accent)}
#audioPanel .audio-row select,#audioPanel .audio-row input[type=number],#audioPanel .audio-row input[type=text]{width:100%;min-height:44px;box-sizing:border-box}
#audioPanel .audio-row input[type=checkbox]{width:1.4rem;height:1.4rem;min-height:0;margin:0}
#audioPanel .audio-check{display:flex;align-items:center;gap:var(--sc-space-sm);min-height:44px}
#audioPanel .audio-buttons{display:flex;flex-wrap:wrap;gap:var(--sc-space-sm)}
#audioPanel .audio-buttons button{min-width:44px;min-height:44px;margin:0}
#audioPanel .audio-levels{font-variant-numeric:tabular-nums}
#audioPanel .audio-later{margin:0;padding:0;list-style:none;display:grid;gap:var(--sc-space-sm)}
#audioPanel .audio-later li{padding:0}
#audioPanel .audio-later strong{display:block;font-size:.88rem}
#audioPanel .audio-later span{color:var(--muted);font-size:.8rem}
#audioPanel [hidden]{display:none!important}
#audioPanel :focus-visible{outline:2px solid var(--focus);outline-offset:2px}
@media(forced-colors:active){#audioPanel .audio-card{border:2px solid CanvasText}}
</style>"""


def shaping_keys() -> tuple[str, ...]:
    """Host settings in the catalogue's Audio group, in catalogue order."""
    return tuple(key for key, item in settings_catalog.HOST_CONTROLS.items()
                 if item["group"] == "Audio")


def _mirror(key: str) -> str:
    item = settings_catalog.HOST_CONTROLS[key]
    ident, source, hint = f"audioSetting-{key}", f"hostSetting-{key}", f"audioSetting-{key}-help"
    common = f'id="{ident}" data-audio-mirror="{source}" aria-describedby="{hint}" disabled'
    title = escape(cast(str, item["title"]))
    help_text = escape(f'{item["description"]} {item["apply_timing"]}')
    kind = item["kind"]
    if kind == "boolean":
        return (f'<div class="audio-row"><label class="audio-check" for="{ident}">'
                f'<input {common} type="checkbox"><strong>{title}</strong></label>'
                f'<small id="{hint}">{help_text}</small></div>')
    if kind == "number":
        low = float(cast(float, item.get("min", 0.0)))
        high = float(cast(float, item.get("max", 24.0)))
        step = float(cast(float, item.get("step", 1.0)))
        unit = cast(str, item.get("unit", ""))
        control = (f'<input {common} type="number" inputmode="decimal" min="{low:g}" max="{high:g}" '
                   f'step="{step:g}">')
        if unit:
            title += f" ({escape(unit)})"
    elif kind in ("languages", "overrides"):
        limit = 200 if kind == "languages" else 2000
        control = f'<input {common} type="text" maxlength="{limit}" autocomplete="off" spellcheck="false">'
    else:
        options = "".join(
            f'<option value="{escape(str(value), quote=True)}">{escape(label)}</option>'
            for label, value in settings_catalog._choices_for(key, item))
        control = f"<select {common}>{options}</select>"
    return (f'<div class="audio-row"><label for="{ident}"><strong>{title}</strong></label>{control}'
            f'<small id="{hint}">{help_text}</small></div>')


def panel_html() -> str:
    shaping = "".join(_mirror(key) for key in shaping_keys())
    later = "".join(f"<li><strong>{escape(name)}</strong><span>{escape(why)}</span></li>"
                    for name, why in NOT_YET)
    return STYLE + (
        '<section id="audioPanel" aria-labelledby="audioHeading">'
        '<div class="room-heading"><h2 id="audioHeading" tabindex="-1">Audio</h2></div>'
        '<p class="section-desc">Everything that changes how the room sounds, in one place.</p>'
        '<div class="audio-grid">'
        '<section class="audio-card" aria-labelledby="audioNowHeading"><h3 id="audioNowHeading">Playing now</h3>'
        '<p id="audioNowHint">These act on the TV or speaker straight away.</p>'
        '<div class="audio-row"><label for="audioVolume"><strong>Volume</strong></label>'
        '<input id="audioVolume" type="range" min="0" max="100" value="0" disabled aria-describedby="audioVolumeText">'
        '<small id="audioVolumeText" role="status" aria-live="polite">Volume unavailable</small></div>'
        '<div class="audio-row"><div class="audio-buttons">'
        '<button id="audioMute" type="button" class="secondary" disabled>Mute</button></div></div>'
        '<div class="audio-row" id="audioTrackMirrorRow" hidden><label for="audioTrack"><strong>Soundtrack</strong></label>'
        '<select id="audioTrack" disabled aria-describedby="audioTrackHelp"></select>'
        '<small id="audioTrackHelp">Switch language or commentary on the current film.</small></div>'
        '<div class="audio-row" id="audioSyncRow" hidden role="group" aria-labelledby="audioSyncLabel">'
        '<strong id="audioSyncLabel">Lip-sync</strong><div class="audio-buttons">'
        '<button type="button" class="secondary" data-audio-press="audioDelayEarlier">Sound earlier</button>'
        '<button type="button" class="secondary" data-audio-press="audioDelayLater">Sound later</button>'
        '<button type="button" class="secondary" data-audio-press="audioDelayReset">Reset</button></div>'
        '<small>Moves the sound 50 ms at a time until voices match lips.</small></div>'
        '<div class="audio-row" id="audioLevelsRow" hidden><strong>Output level</strong>'
        '<small id="audioLevels" class="audio-levels" role="status" aria-live="off"></small></div>'
        '</section>'
        '<section class="audio-card" aria-labelledby="audioShapingHeading"><h3 id="audioShapingHeading">Sound shaping</h3>'
        '<p id="audioShapingGuest">These are set on the SmoothCast computer. Open this page there to change them.</p>'
        f'<div id="audioShaping" hidden>{shaping}'
        '<small id="audioShapingStatus" role="status" aria-live="polite"></small></div>'
        '</section>'
        '<section class="audio-card" aria-labelledby="audioLaterHeading"><h3 id="audioLaterHeading">Not in the browser yet</h3>'
        '<p>Built into SmoothCast, but without a control on this page so far.</p>'
        f'<ul class="audio-later">{later}</ul></section>'
        '</div></section>' + SCRIPT)


SCRIPT = r"""<script>
// #5522: the Audio tab mirrors existing controls. It keeps no state, sends no
// request and starts no timer; every action goes through the real control.
(()=>{
  const get=id=>document.getElementById(id),panel=get("audioPanel"),dash=get("dashboard");
  if(!panel||!dash||typeof MutationObserver!=="function")return;
  const mirrors=[...panel.querySelectorAll("[data-audio-mirror]")];
  const presses=[...panel.querySelectorAll("[data-audio-press]")];
  const volume=get("audioVolume"),volumeText=get("audioVolumeText"),mute=get("audioMute");
  const track=get("audioTrack"),trackRow=get("audioTrackMirrorRow"),syncRow=get("audioSyncRow");
  const levels=get("audioLevels"),levelsRow=get("audioLevelsRow");
  const shaping=get("audioShaping"),guest=get("audioShapingGuest"),status=get("audioShapingStatus");
  const text=(node,value)=>{if(node&&node.textContent!==value)node.textContent=value};
  const flag=(node,name,value)=>{if(node&&node[name]!==value)node[name]=value};
  const usable=node=>!!node&&!node.disabled&&!node.closest("[hidden]");
  function fire(node,type){node.dispatchEvent(new Event(type,{bubbles:true}))}
  function sync(){
    const real={volume:get("volume"),mute:get("toggleMute"),track:get("audioTrackJump")};
    if(real.volume){
      if(document.activeElement!==volume&&volume.value!==real.volume.value)volume.value=real.volume.value;
      flag(volume,"disabled",real.volume.disabled);
      text(volumeText,(get("volumeText")?.textContent||"").trim()||"Volume unavailable");
    }
    if(real.mute){flag(mute,"disabled",real.mute.disabled);text(mute,(real.mute.textContent||"").trim()||"Mute")}
    const tracks=!!real.track&&!real.track.closest("[hidden]")&&real.track.options.length>0;
    flag(trackRow,"hidden",!tracks);
    if(tracks){
      const want=[...real.track.options].map(o=>o.value+"\u0000"+o.textContent).join("\u0001");
      if(track.dataset.options!==want){
        track.dataset.options=want;
        track.replaceChildren(...[...real.track.options].map(o=>{const c=document.createElement("option");c.value=o.value;c.textContent=o.textContent;return c}));
      }
      if(document.activeElement!==track&&track.value!==real.track.value)track.value=real.track.value;
      flag(track,"disabled",real.track.disabled);
    }
    let anyPress=false;
    for(const button of presses){const target=get(button.dataset.audioPress),ok=usable(target);flag(button,"disabled",!ok);anyPress=anyPress||!!target}
    flag(syncRow,"hidden",!anyPress);
    const meter=get("masterLevels"),reading=(get("levelsText")?.textContent||"").trim();
    flag(levelsRow,"hidden",!meter||meter.hidden||!reading);text(levels,reading);
    const host=get("hostSettingsControls"),open=!!host&&!host.hidden;
    flag(shaping,"hidden",!open);flag(guest,"hidden",open);
    if(open){
      for(const mine of mirrors){
        const theirs=get(mine.dataset.audioMirror);if(!theirs){flag(mine,"disabled",true);continue}
        if(document.activeElement!==mine){
          if(mine.type==="checkbox")flag(mine,"checked",theirs.checked);
          else if(mine.value!==theirs.value)mine.value=theirs.value;
        }
        flag(mine,"disabled",theirs.disabled);
      }
      text(status,(get("hostSettingsStatus")?.textContent||"").trim());
    }
  }
  let queued=false;
  const shown=()=>dash.getAttribute("data-room-blade")==="audioPanel";
  function request(){
    if(queued||!shown())return;queued=true;
    requestAnimationFrame(()=>{queued=false;try{sync()}catch(_){}});
  }
  window.scAudioTabSync=request;
  volume.addEventListener("input",()=>{const real=get("volume");if(!usable(real))return;real.value=volume.value;fire(real,"input")});
  volume.addEventListener("change",()=>{const real=get("volume");if(!usable(real))return;real.value=volume.value;fire(real,"change")});
  mute.addEventListener("click",()=>{const real=get("toggleMute");if(usable(real))real.click()});
  track.addEventListener("change",()=>{const real=get("audioTrackJump");if(!usable(real))return;real.value=track.value;fire(real,"change")});
  for(const button of presses)button.addEventListener("click",()=>{const real=get(button.dataset.audioPress);if(usable(real))real.click()});
  for(const mine of mirrors)mine.addEventListener("change",()=>{
    const theirs=get(mine.dataset.audioMirror);if(!theirs||theirs.disabled)return;
    if(mine.type==="checkbox")theirs.checked=mine.checked;else theirs.value=mine.value;
    fire(theirs,"change");request();
  });
  // The real controls change by text, attributes and child nodes; watch only
  // those subtrees, and only repaint while this tab is the one on screen.
  const watch=new MutationObserver(request);
  for(const id of ["playback","hostSettingsControls"]){
    const node=get(id);
    if(node)watch.observe(node,{subtree:true,childList:true,characterData:true,attributes:true,attributeFilter:["hidden","disabled"]});
  }
  new MutationObserver(request).observe(dash,{attributes:true,attributeFilter:["data-room-blade","hidden"]});
  request();
})();
</script>"""
