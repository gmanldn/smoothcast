"""Live front page stylesheet (#3983, #3985, #709): appended last to ``portal_page_css.CSS``.

Split out of portal_page_css.py (#4123) to keep that module within its complexity budget.
"""
from __future__ import annotations

# Compact Live layout: playback is the primary action, not a giant title or onboarding.
LIVE_CSS = r"""
#dashboard>#homePanel{gap:8px}
#homePanel>.room-heading{margin:2px 0 0;gap:6px}
#dashboard #homePanel #homeHeading{font-size:clamp(1.15rem,2.4vw,1.55rem);line-height:1.2}
#dashboard #homePanel #glance .glance-tile{padding:7px 12px}
#dashboard #homePanel #playback{padding:14px;min-width:0}
#playback .room-heading{margin-bottom:8px}
#playback .np-description{min-width:0}
#dashboard #homePanel #playback #title.big{font-size:clamp(1.2rem,2.4vw,1.7rem);line-height:1.2;margin:0 0 6px}
#playback .np-timeline{margin:9px 0 8px}
#dashboard #homePanel #playback .np-transport button{min-height:44px}
#playback .np-audio{margin-top:8px;padding-top:8px}
#homePanel #getStarted{margin:0;padding:10px 14px}
#homePanel .get-started-steps{margin:4px 0;gap:8px}
"""

LIVE_CSS += r"""
/* Global transfer badge: existing status feed; no extra polling or extra row. */
#barTransfers{order:2;display:inline-flex;align-items:center;gap:6px;flex:none;min-height:44px;padding:0 9px;border:var(--hair);border-radius:var(--sc-radius-pill);font-size:.78rem;font-weight:700;color:var(--text);background:var(--card);text-decoration:none;font-variant-numeric:tabular-nums}
#barTransfers:hover{border-color:var(--accent)}
#barTransferCount{color:var(--accent)}
body:has(#dashboard[hidden]) #barTransfers{display:none}
@media(max-width:560px){#barTransfers{gap:4px;padding:0 7px;font-size:.72rem}#appBar:has(#barTransfers:not([hidden])) .bar-now{display:none}#barTransferProgress{max-width:48px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}}
@media(max-width:360px){#barTransferProgress{display:none}}
"""

LIVE_CSS += r"""
#dashboard>section{grid-column:1/-1;min-width:0}
"""

LIVE_CSS += r"""
/* Live front page: the existing room colours carry through the player, timeline and cast rail. */
#dashboard>#homePanel{gap:clamp(8px,1vw,14px)}
#homePanel .home-player-column{gap:clamp(8px,1vw,14px)}
#dashboard #homePanel #playback{
  padding:clamp(12px,1.5vw,20px);
  background:radial-gradient(ellipse at 95% 0%,color-mix(in srgb,var(--accent) 15%,transparent),transparent 65%),var(--card);
  border-color:color-mix(in srgb,var(--accent) 30%,var(--line));
  box-shadow:0 16px 38px color-mix(in srgb,var(--media-surface) 22%,transparent);
}
#playback .np-overview{gap:clamp(10px,2vw,20px);align-items:center}
#dashboard #homePanel #playback #title.big{font-size:clamp(1.35rem,2.75vw,2.05rem);line-height:1.12;letter-spacing:-.026em}
#playback .np-timeline{margin:10px 0 8px;padding:8px 10px;border:var(--hair);border-radius:var(--r-md);background:color-mix(in srgb,var(--media-surface) 16%,transparent)}
#playback .np-time-labels{font-size:.9rem}
#playback #progress{margin:8px 0 4px}
#playback .np-fine{margin-top:10px;border:var(--hair);border-radius:var(--r-md);padding:0 10px;background:var(--tint)}
#playback .np-fine>summary{min-height:44px;align-content:center;color:var(--text)}
#playback .np-fine .help-body{padding-bottom:8px}
#dashboard #homePanel #quickCastCard{
  padding:clamp(12px,1.3vw,18px);
  background:linear-gradient(150deg,color-mix(in srgb,var(--accent) 10%,var(--card)),var(--card) 72%);
  border-color:color-mix(in srgb,var(--accent) 23%,var(--line));
}
#dashboard #homePanel #quickCastCard .primary-action{box-shadow:0 6px 15px color-mix(in srgb,var(--accent) 23%,transparent)}
#appBar #updateBtn[data-update-ready="queued"]:disabled{opacity:1;color:var(--warn);border-color:color-mix(in srgb,var(--warn) 52%,var(--line))}
#playback #livePoster[data-external="true"][data-kind="placeholder"]{
  border:var(--hair);box-shadow:none;
}
#dashboard #homePanel .home-actions .home-action{min-height:44px;padding-block:6px}
#dashboard #homePanel #quickCastCard .primary-action{min-height:46px}
@media(max-width:480px){
  #playback #livePoster[data-external="true"] .lp-card{padding:4px}
  #playback .np-timeline{padding:8px}
  #dashboard #homePanel #playback .np-transport button{padding-inline:6px;gap:4px}
}
"""

LIVE_CSS += r"""
/* OWNER RULE (#4155, docs/WEB_DESKTOP_PARITY.md "Live pane"): the preview window and the
   transport are front and centre. The preview is a SMALL window (R1: 100-400px wide, 16:9)
   at the top centre of Now Playing, never a side thumbnail; title, timeline and transport
   follow directly below it. Compaction applies to chrome, onboarding and title, not to it. */
#playback .np-overview{display:flex;flex-direction:column;align-items:center;gap:clamp(8px,1.2vw,12px);text-align:center}
#playback .np-overview>#livePoster,#playback .np-overview>#nowArt{order:-1;width:min(100%,360px);max-width:360px;
  aspect-ratio:16/9;height:auto;margin:0 auto;object-fit:contain}
#playback .np-overview>.np-description{width:100%}
#dashboard #homePanel #playback #title.big{font-size:clamp(1.15rem,2.2vw,1.5rem);line-height:1.2;
  display:-webkit-box;-webkit-box-orient:vertical;-webkit-line-clamp:2;line-clamp:2;overflow:hidden;overflow-wrap:anywhere}
"""
