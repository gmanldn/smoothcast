"""Small floating Previous / Stop / Next bar on every room pane (#9360).

The buttons show only while this room's session is playing, paused or buffering, and
only to people who may change playback. While this room is idle and another room on
the network says it is playing, the bar instead names it and links to its own page:
no control, no session details, and that room's PIN still applies. Each button presses the matching Live card button,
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
    '</div><div data-float-peer hidden><span></span>'
    '<a target="_blank" rel="noopener noreferrer" title="Opens the other room page. It asks for its own PIN."></a>'
    '</div></div>'
)

# ":not(#_)" matches everything and adds the weight of one id, so these offsets still beat
# the settings sections' own two-id scroll margin (#10333).
_SHOWN = ":root[data-sc-float]:not(#_)"

CSS = (
    r"""
#floatBar{position:sticky;top:var(--bar-h,64px);z-index:25;display:flex;justify-content:center;align-items:center;box-sizing:border-box;height:60px;background:var(--bg)}
#floatBar[hidden],#floatBar>[hidden]{display:none}
#floatBar>div{display:flex;gap:6px;padding:4px;border-radius:var(--sc-radius-pill);border:1px solid var(--line);background:var(--card);box-shadow:0 6px 18px var(--shadow)}
#floatBar button{min-width:68px;min-height:44px;margin:0;padding:0 var(--sc-space-md)}
#floatBar>[data-float-peer]{align-items:center;box-sizing:border-box;max-width:calc(100% - 16px);padding-inline-start:var(--sc-space-md)}
#floatBar [data-float-peer]>*{overflow:hidden;white-space:nowrap;text-overflow:ellipsis;min-width:0}
#floatBar a{display:inline-block;box-sizing:border-box;min-height:44px;line-height:44px;padding:0 var(--sc-space-md);flex:0 1 auto}
:root:not([data-sc-room]) #floatBar{display:none}
@media(min-width:1100px){#floatBar{margin-inline-start:136px}}
@media print{#floatBar{display:none}}
"""
    + f"""
@media(max-width:1099.98px){{#floatBar,#dashboard nav{{box-shadow:0 0 0 100vmax var(--bg);clip-path:inset(0 -100vmax)}}#dashboard nav{{border-radius:0}}{_SHOWN} #dashboard nav{{top:calc(var(--bar-h) + 59px)}}}}
{_SHOWN} #updateNotice{{top:calc(var(--bar-h) + 60px + var(--sc-space-sm))}}
{_SHOWN} :is(#dashboard section,#advancedPanel,#dashboard :target){{scroll-margin-top:calc(var(--bar-h) + 140px)}}
{_SHOWN} #dashboard :is(a,button,input,select,summary,textarea){{scroll-margin-top:calc(var(--bar-h) + 140px)}}
@media(max-width:760px){{#dashboard nav{{top:var(--bar-h);padding:var(--sc-space-xs)}}{_SHOWN} #floatBar{{height:48px}}{_SHOWN} #floatBar>[role=group]{{padding:0;border:0;background:none;box-shadow:none}}{_SHOWN} #floatBar>[data-float-peer]{{padding-block:0}}{_SHOWN} #dashboard nav{{top:calc(var(--bar-h) + 47px)}}{_SHOWN} :is(#dashboard section,#advancedPanel,#dashboard :target),{_SHOWN} #dashboard :is(a,button,input,select,summary,textarea){{scroll-margin-top:calc(var(--bar-h) + 112px)}}}}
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
  const controls=bar.querySelector('[role="group"]'),remote=bar.querySelector("[data-float-peer]");
  const label=remote.querySelector("span"),link=remote.querySelector("a");
  window.scFloatBar=s=>{
    const playing=!!s&&s.active===true&&["PLAYING","PAUSED","BUFFERING"].includes(String(s.state).toUpperCase());
    const local=playing&&s.room?.can_manage_receivers!==false;
    const peer=!playing&&s?.peer_discovery_available&&Array.isArray(s.peers)
      ?s.peers.find(p=>p.compatible===true&&p.playing===true):null;
    const lost=bar.contains(document.activeElement)&&(local?remote:peer?controls:bar).contains(document.activeElement);
    if(lost)document.getElementById("roomTop")?.focus({preventScroll:true});
    bar.hidden=!local&&!peer;
    controls.hidden=!local;
    remote.hidden=!peer;
    if(peer){
      const text="Playing in "+peer.name,action="Open "+peer.name;
      if(label.textContent!==text)label.textContent=text;
      if(link.textContent!==action)link.textContent=action;
      if(link.getAttribute("href")!==peer.url)link.href=peer.url;
    }
    mirror();
  };
})();
"""
