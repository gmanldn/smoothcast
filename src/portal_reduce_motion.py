"""Explicit per-browser "Reduce motion" preference for the web room (#4445).

The room already follows the operating system's ``prefers-reduced-motion``
setting: ``portal_page_css`` replaces every animation and transition with a
static state. Not everyone can change an OS setting, so Settings → "This
browser only" also offers one explicit toggle.

The stored choice is the single source of truth on ``<html>``: the boot script
in ``portal.py`` reads ``localStorage[PREFERENCE_KEY]`` and sets ``ATTRIBUTE``
before the page paints, ``portal_page_css`` mirrors the media query for that
attribute, and the script below reflects and updates the attribute, including changes made
in another same-origin tab. The
toggle is client-side only: it never reaches the host and changes no playback,
ownership or receiver state.
"""
from __future__ import annotations

PREFERENCE_KEY = "sc_reduce_motion"
ATTRIBUTE = "data-sc-reduce-motion"

# Loaded at the end of <body>, so the Settings checkbox exists by then. It never
# re-decides the initial preference from storage: the attribute set by the boot script is
# the one source of truth, which also keeps the checkbox honest if storage is
# unavailable (private mode) and the write below fails silently.
SCRIPT = """(function(){
  const box=document.getElementById("__SC_REDUCE_MOTION_ID__"),root=document.documentElement;
  if(!box||!root)return;
  const apply=on=>{if(on)root.setAttribute("__SC_REDUCE_MOTION_ATTR__","1");else root.removeAttribute("__SC_REDUCE_MOTION_ATTR__")};
  box.checked=root.hasAttribute("__SC_REDUCE_MOTION_ATTR__");
  box.addEventListener("change",()=>{
    try{localStorage.setItem("__SC_REDUCE_MOTION_KEY__",box.checked?"1":"0")}catch(_){}
    apply(box.checked);
  });
  window.addEventListener("storage",event=>{
    try{
      if(event.storageArea!==localStorage||(event.key!=="__SC_REDUCE_MOTION_KEY__"&&event.key!==null))return;
      box.checked=localStorage.getItem("__SC_REDUCE_MOTION_KEY__")==="1";
      apply(box.checked);
    }catch(_){}
  });
})();
"""
# The checkbox id lives in the portal markup; keep one literal for both.
CHECKBOX_ID = "reduceMotion"


def script() -> str:
    """The toggle wiring, with the one preference identity substituted in."""
    return (SCRIPT.replace("__SC_REDUCE_MOTION_ID__", CHECKBOX_ID)
            .replace("__SC_REDUCE_MOTION_ATTR__", ATTRIBUTE)
            .replace("__SC_REDUCE_MOTION_KEY__", PREFERENCE_KEY))


def panel_html() -> str:
    """Script for the Settings toggle; style and stored value are applied elsewhere."""
    return f'<script type="text/javascript">{script()}</script>'
