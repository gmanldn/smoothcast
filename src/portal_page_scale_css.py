"""Card, heading and small-text contract shared by every pane of the room page.

``ui_scale`` puts every literal length on one scale; this sheet makes the same
*role* use the same step everywhere: one card padding and radius, one size and
weight per heading level, one size for unstyled small print. It is appended to
the page stylesheet last. ``:not(#sc)`` matches every element (no element has
that id) and only lifts a rule above the older per-pane overrides it replaces.
"""
from __future__ import annotations

CSS = r"""
:root{--sc-card-pad:var(--sc-space-md);--sc-card-radius:var(--sc-radius-md)}
@media(max-width:560px){:root{--sc-card-pad:var(--sc-space-sm)}}
h3{margin:0 0 var(--sc-space-sm)}h4{margin:var(--sc-space-sm) 0 var(--sc-space-xs)}
small{font-size:.75rem}textarea{font:inherit}
#dashboard :is(#audioPanel .audio-card,#audioPanel .audio-console,#audioScope,#videoPanel .video-group,#netPanel .net-card,#netPanel .net-inspector-detail,.room-card,#homePanel #companionOffer,#homePanel #getStarted,#playback #liveToneStrip){padding:var(--sc-card-pad);border-radius:var(--sc-card-radius)}
#dashboard #homePanel #playback{padding:var(--sc-card-pad)}
#dashboard :is(h2:not(.pane-title),h3):not(#sc){font-size:1rem;font-weight:700;line-height:1.3}
/* The idle title sits on the dark scene in both themes: take the scene ink, not page text. */
#playback .np-description #title{color:inherit}
#dashboard h4:not(#sc){font-size:.875rem;font-weight:700;line-height:1.3}
/* Owner 26 Dec (issue 9984): less dead space in every pane. Touch targets stay 44px. */
#dashboard>section:not(#homePanel):not(#sc){padding:var(--sc-space-md)}
@media(max-width:560px){#dashboard>section:not(#homePanel):not(#sc){padding:var(--sc-space-sm)}}
#dashboard :is(.pane-title,.section-desc):not(#sc){margin-block:0 var(--sc-space-xs)}
#dashboard>section:not(#homePanel) label:not(#sc){margin-block:var(--sc-space-sm) var(--sc-space-xs)}
@media(min-width:1200px){#videoPanel{columns:2;column-gap:var(--sc-space-sm)}
#videoPanel>:not(.video-group){column-span:all}
#videoPanel .video-group{break-inside:avoid}}
/* Owner 27 Dec (issue 9992): Live is one column at every width; the idle artwork stays short on wide screens. */
@media(min-width:1300px){
#dashboard #homePanel #playback .np-overview:has(>#livePoster[data-idle="true"]:not([hidden])):not(:has(#localPreviewVideo:not([hidden])))>#livePoster{height:144px}
#playback #livePoster[data-idle="true"] .lp-brand-mark{width:48px}
#playback #livePoster[data-idle="true"] .lp-card strong{font-size:1.35rem}
}
/* issue 4155: a short wide window keeps Play on screen (it had slipped 1px below an 850px viewport). */
@media(min-width:768px) and (max-height:880px){#dashboard #homePanel #playback .np-timeline{margin-block:var(--sc-space-xs)}}
"""
