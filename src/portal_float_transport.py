"""Small floating Previous / Stop / Next bar on every room pane (#9360).

Shown only while this room's session is playing, paused or buffering, and only to
people who may change playback. Each button presses the matching Live card button,
so the control route, the receiver fence and the disabled state have one owner.
The bar sticks below the masthead in its own reserved, opaque row (so it never
half-covers a control) and uses the shared button style; section navigation moves down by the same height.
"""
from __future__ import annotations

HTML = (
    '<div id="floatBar" hidden><div role="group" aria-label="Quick playback controls">'
    '<button type="button" data-float="previous" aria-label="Prev, quick control" title="Go to the previous item for everyone">Prev</button>'
    '<button type="button" data-float="stop" aria-label="Stop, quick control" title="Stop playing on the TV or speaker">Stop</button>'
    '<button type="button" data-float="next" aria-label="Next, quick control" title="Skip to the next item for everyone">Next</button>'
    '</div></div>'
)

_SHOWN = ":root:has(#floatBar:not([hidden]))"

CSS = (
    r"""
#floatBar{position:sticky;top:var(--bar-h,64px);z-index:25;display:flex;justify-content:center;align-items:center;box-sizing:border-box;height:60px;background:var(--bg)}
#floatBar[hidden]{display:none}
#floatBar>div{display:flex;gap:6px;padding:4px;border-radius:var(--sc-radius-pill);border:1px solid var(--line);background:var(--card);box-shadow:0 6px 18px var(--shadow)}
#floatBar button{min-width:68px;min-height:44px;margin:0;padding:0 var(--sc-space-md)}
:root:has(#dashboard[hidden]) #floatBar{display:none}
@media(min-width:1100px){#floatBar{margin-inline-start:136px}}
@media print{#floatBar{display:none}}
"""
    + f"""
@media(max-width:1099.98px){{{_SHOWN} #dashboard nav{{top:calc(var(--bar-h) + 66px)}}}}
{_SHOWN} #updateNotice{{top:calc(var(--bar-h) + 60px + var(--sc-space-sm))}}
{_SHOWN} :is(#dashboard section,#advancedPanel,#dashboard :target){{scroll-margin-top:calc(var(--bar-h) + 140px)}}
{_SHOWN} #dashboard :is(a,button,input,select,summary,textarea){{scroll-margin-top:calc(var(--bar-h) + 140px)}}
@media(min-width:761px){{{_SHOWN} #audioPanel .audio-console{{top:calc(var(--bar-h) + 60px + var(--sc-space-md));max-height:calc(100dvh - var(--bar-h) - 60px - 2 * var(--sc-space-md))}}}}
"""
)

JS = r"""
(()=>{
  const bar=document.getElementById("floatBar");
  if(!bar)return;
  const card=name=>document.querySelector('#playback .np-transport [data-action="'+name+'"]');
  const buttons=[...bar.querySelectorAll("[data-float]")];
  const mirror=()=>{for(const b of buttons){const source=card(b.dataset.float);b.disabled=!source||source.disabled}};
  for(const b of buttons){
    b.addEventListener("click",()=>card(b.dataset.float)?.click());
    const source=card(b.dataset.float);
    if(source)new MutationObserver(mirror).observe(source,{attributes:true,attributeFilter:["disabled"]});
  }
  window.scFloatBar=s=>{
    const playing=!!s&&s.active===true&&["PLAYING","PAUSED","BUFFERING"].includes(String(s.state).toUpperCase());
    const show=playing&&s.room?.can_manage_receivers!==false;
    if(bar.hidden!==show)return;
    if(!show&&bar.contains(document.activeElement))document.getElementById("roomTop")?.focus({preventScroll:true});
    bar.hidden=!show;
    mirror();
  };
})();
"""
