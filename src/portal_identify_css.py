"""Stylesheet for the Live pane identify box (#4241); see ``portal_identify_panel``."""
from __future__ import annotations

CSS = (
    "#playback .identify{display:flex;flex-wrap:wrap;align-items:center;gap:var(--sc-space-sm);margin:var(--sc-space-sm) 0 0}"
    "#playback .identify[hidden]{display:none}"
    "#playback .identify label{font-size:.85rem;font-weight:600;margin:0}"
    "#playback .identify p{margin:0;flex:1 1 100%}"
    "#playback .identify input{flex:1 1 12rem;min-width:0;width:auto;margin:0}"
    "#playback .identify #identifyAt{flex:0 1 6.5rem}"
    "#playback .identify button{flex:0 0 auto;width:auto;min-height:36px;margin:0;padding:.3rem .9rem}"
    "#playback #identifyStatus,#playback #identifyDone{font-size:.78rem}"
    "#playback #identifyDone span{flex:1 1 12rem}"
    "#playback #identifyChoices{display:flex;flex-wrap:wrap;gap:var(--sc-space-xs);flex:1 1 100%}"
    "#playback #identifyChoices button{flex:1 1 10rem;text-align:left;white-space:normal;display:flex;align-items:center;gap:var(--sc-space-xs)}"
    "#playback #identifyChoices img{width:40px;height:56px;object-fit:contain;flex:none;border-radius:var(--sc-radius-sm)}"
    "#playback #identifyChoices button[aria-pressed=true]{border-color:var(--accent)}"
)
