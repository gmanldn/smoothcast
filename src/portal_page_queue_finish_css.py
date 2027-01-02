"""Final compact Queue row, artwork and contribution-dialog styling."""

# Owner P0 #7780: accepted rows only. Keep pinned transfers, inspection and
# classic entry tokens independent of this layout. Two text lines on desktop;
# narrow containers and enlarged text retain a wrapping action rail.
CSS = r"""
#queuePanel #queue>.queue-item[data-queue-id]:not(.pinned){
  grid-template-columns:minmax(0,1fr);padding:var(--sc-space-xs) var(--sc-space-xs);
  gap:var(--sc-space-xs) var(--sc-space-sm);border-color:var(--info);
  background:color-mix(in srgb,var(--info) 34%,var(--input));
}
#queuePanel #queue>.queue-item[data-queue-id]:not(.pinned)[data-expanded="true"]{
  background:color-mix(in srgb,var(--info) 38%,var(--input));
}
#queuePanel #queue>.queue-item[data-queue-id]:not(.pinned):has(.queue-select:checked){
  border-color:var(--accent);
}
#queuePanel #queue>.queue-item[data-queue-id]:not(.pinned)[aria-current="true"]{
  border-left:3px solid var(--accent);
}
#queuePanel #queue>.queue-item[data-queue-id]:not(.pinned) :is(.muted,.queue-position,.queue-facts dt){
  color:var(--text);
}
#queuePanel #queue>.queue-item[data-queue-id]:not(.pinned)>div:first-child{
  min-width:0;row-gap:0;
}
#queuePanel #queue>.queue-item[data-queue-id]:not(.pinned) .chip{margin-top:0}
#queuePanel #queue>.queue-item[data-queue-id]:not(.pinned)>.queue-actions{
  max-width:none;min-width:0;padding:0;gap:var(--sc-space-xs);flex-wrap:wrap;justify-content:flex-start;
}
#dashboard #queuePanel #queue>[data-queue-id]:not(.pinned) .queue-actions>[data-queue-action]{
  box-sizing:border-box;min-width:44px;min-height:44px;padding:var(--sc-space-xs) var(--sc-space-xs);
  margin:0;white-space:normal;overflow-wrap:anywhere;
}
@container queue-pane (min-width:820px) and (min-width:52rem){
  #queuePanel #queue>.queue-item[data-queue-id]:not(.pinned){grid-template-columns:minmax(0,1fr) auto}
  #queuePanel #queue>.queue-item[data-queue-id]:not(.pinned)>div:first-child{
    grid-template-columns:44px 2.4rem minmax(0,1fr) auto;
  }
  #queuePanel #queue>.queue-item[data-queue-id]:not(.pinned)>div:first-child>strong{
    grid-column:3;grid-row:1;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;
  }
  #queuePanel #queue>.queue-item[data-queue-id]:not(.pinned)>div:first-child>.chip{
    grid-column:4;grid-row:1;
  }
  #queuePanel #queue>.queue-item[data-queue-id]:not(.pinned)>div:first-child>.muted{
    grid-column:3/5;grid-row:2;overflow-wrap:anywhere;
  }
  #queuePanel #queue>.queue-item[data-queue-id]:not(.pinned)>.queue-actions{
    flex-wrap:nowrap;justify-content:flex-end;
  }
  #dashboard #queuePanel #queue>[data-queue-id]:not(.pinned) .queue-actions>[data-queue-action]{
    white-space:nowrap;
  }
}
@media(forced-colors:active){
  #queuePanel #queue>.queue-item[data-queue-id]:not(.pinned),
  #queuePanel #queue>.queue-item[data-queue-id]:not(.pinned)[data-expanded="true"]{
    background:Canvas;border-color:CanvasText;
  }
}
"""

# YouTube queue artwork: one 16:9 thumbnail, no added action row or colour.
CSS += r"""
#queuePanel #queue>.queue-item[data-has-thumbnail="true"]:not(.pinned)>div:first-child{
  grid-template-columns:44px 2.4rem 64px minmax(0,1fr);
}
#queuePanel #queue>.queue-item[data-has-thumbnail="true"]:not(.pinned)>div:first-child>:is(strong,.chip,.muted){grid-column:4}
#queuePanel #queue .queue-thumbnail{
  grid-column:3;grid-row:1/4;align-self:center;display:block;
  width:64px;height:36px;object-fit:cover;border-radius:var(--sc-radius-sm);
  background:var(--media-surface);
}
#queuePanel #queue .queue-thumbnail[hidden]{display:none}
@container queue-pane (min-width:820px) and (min-width:52rem){
  #queuePanel #queue>.queue-item[data-has-thumbnail="true"]:not(.pinned)>div:first-child{
    grid-template-columns:44px 2.4rem 64px minmax(0,1fr) auto;
  }
  #queuePanel #queue>.queue-item[data-has-thumbnail="true"]:not(.pinned)>div:first-child>strong{grid-column:4}
  #queuePanel #queue>.queue-item[data-has-thumbnail="true"]:not(.pinned)>div:first-child>.chip{grid-column:5}
  #queuePanel #queue>.queue-item[data-has-thumbnail="true"]:not(.pinned)>div:first-child>.muted{grid-column:4/6}
  #queuePanel #queue .queue-thumbnail{grid-row:1/3}
}
@container queue-pane (max-width:360px){
  #queuePanel #queue>.queue-item[data-has-thumbnail="true"]:not(.pinned)>div:first-child{
    grid-template-columns:44px 2.4rem 48px minmax(0,1fr);
  }
  #queuePanel #queue .queue-thumbnail{width:48px;height:27px}
}
"""

# Owner #7794: modal choices reuse the existing contribution actions and theme roles.
CSS += r"""
#queuePanel #clearUploadSelection[hidden]{display:none}
"""


# Source URL is revealed on demand inside the existing row inspector, not in the compact row.
CSS += r"""
#queuePanel #queue .queue-watch-links{display:flex;flex-wrap:wrap;align-items:center;gap:var(--sc-space-xs);min-width:0;overflow:hidden}
#queuePanel #queue .queue-watch-link{min-width:0;max-width:100%;white-space:normal;overflow-wrap:anywhere}
"""

# Keep semantic actions independent of the primary paint; row layout is action-based.
CSS += r"""
#dashboard #queuePanel #queue>[data-queue-id]:not(.pinned) .queue-actions>[data-queue-action]:not([data-entry-action]){
  border-radius:var(--sc-radius-button,var(--sc-radius-sm));
}
#dashboard #queuePanel #queue>[data-queue-id]:not(.pinned) .queue-actions>button[data-queue-action="remove"]:not(:disabled),
#dashboard #queuePanel #queue>.queue-item.pinned .queue-actions>button.queue-remove-action:not(:disabled),
#dashboard #queuePanel :is(#removeSelectedQueue,#clearQueue):not(:disabled){
  background:linear-gradient(135deg,var(--negative-fill),var(--negative-fill-end));
  color:var(--negative-text);border:1px solid var(--negative-line);box-shadow:none;
}
@media(prefers-contrast:more),(forced-colors:active){
#dashboard #queuePanel #queue>[data-queue-id]:not(.pinned) .queue-actions>button[data-queue-action="remove"]:not(:disabled),
#dashboard #queuePanel #queue>.queue-item.pinned .queue-actions>button.queue-remove-action:not(:disabled),
#dashboard #queuePanel :is(#removeSelectedQueue,#clearQueue):not(:disabled){
  background:var(--negative-fill);color:var(--negative-text);
  border-color:var(--negative-line);box-shadow:none;
}
}
"""

# Owner #9367: the playback identity, not a pinned transfer or selection, owns
# the current tint. When playback is absent, distinguish the first accepted
# waiting item without changing its truthful "Up next" label.
CSS += r"""
#queuePanel #queue>.queue-item[data-queue-id]:not(.pinned)[aria-current="true"],
#queuePanel #queue>.queue-item.pinned[aria-current="true"],
#queuePanel #queue:not(:has(>.queue-item[aria-current="true"]))>.queue-item[data-queue-id]:not(.pinned):nth-child(1 of .queue-item[data-queue-id]:not(.pinned)){
  background:color-mix(in srgb,var(--info) 16%,var(--input));
  border-color:var(--accent);
  box-shadow:inset 3px 0 var(--accent);
}
@media(forced-colors:active){
  #queuePanel #queue>.queue-item[data-queue-id]:not(.pinned)[aria-current="true"],
  #queuePanel #queue>.queue-item.pinned[aria-current="true"],
  #queuePanel #queue:not(:has(>.queue-item[aria-current="true"]))>.queue-item[data-queue-id]:not(.pinned):nth-child(1 of .queue-item[data-queue-id]:not(.pinned)){
    background:Canvas;border-color:Highlight;box-shadow:none;
    border-inline-start:3px solid Highlight;
  }
}
"""


# Compact resting bars, including active and incoming rows. Keep the progress
# meter and actionable controls visible; long titles and metadata reveal on
# inspection rather than making every row taller. No hidden implicit grid track.
CSS += r"""
#queuePanel #queue>.queue-item.pinned{padding:var(--sc-space-xs) var(--sc-space-sm);gap:var(--sc-space-xs) var(--sc-space-sm)}
#queuePanel #queue>.queue-item.pinned>div:first-child{min-width:0}
#queuePanel #queue>.queue-item>div:first-child>:is(strong,.muted){min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;line-height:1.35}
#queuePanel #queue:not([data-dragging="true"])>.queue-item:is(:hover,:focus-within:not([data-pointer]))>div:first-child>:is(strong,.muted),
#queuePanel #queue>.queue-item[data-expanded="true"]>div:first-child>:is(strong,.muted){white-space:normal;overflow-wrap:anywhere;overflow:visible}
#queuePanel #queue>.queue-item.pinned progress[hidden]{display:none}
@container queue-pane (min-width:300px){
 #queuePanel #queue>.queue-item[data-queue-id]:not(.pinned)>div:first-child:not(:has(.queue-thumbnail:not([hidden]))){grid-template-columns:44px 2.4rem minmax(0,1fr) auto}
 #queuePanel #queue>.queue-item[data-queue-id]:not(.pinned)>div:first-child:not(:has(.queue-thumbnail:not([hidden])))>strong{grid-column:3;grid-row:1}
 #queuePanel #queue>.queue-item[data-queue-id]:not(.pinned)>div:first-child:not(:has(.queue-thumbnail:not([hidden])))>.chip{grid-column:4;grid-row:1}
 #queuePanel #queue>.queue-item[data-queue-id]:not(.pinned)>div:first-child:not(:has(.queue-thumbnail:not([hidden])))>.muted{grid-column:3/5;grid-row:2}
 /* A row with artwork rests on the same two lines as its neighbours (issue 7791). */
 #queuePanel #queue>.queue-item[data-has-thumbnail="true"]:not(.pinned)>div:first-child{grid-template-columns:44px 2.4rem auto minmax(0,1fr) auto}
 #queuePanel #queue>.queue-item[data-has-thumbnail="true"]:not(.pinned)>div:first-child>strong{grid-column:4;grid-row:1}
 #queuePanel #queue>.queue-item[data-has-thumbnail="true"]:not(.pinned)>div:first-child>.chip{grid-column:5;grid-row:1}
 #queuePanel #queue>.queue-item[data-has-thumbnail="true"]:not(.pinned)>div:first-child>.muted{grid-column:4/6;grid-row:2}
 #queuePanel #queue .queue-thumbnail{grid-row:1/3}
}
/* With a wide system font the artwork gives up a few pixels before the title loses its first words (issue 10493). */
@container queue-pane (min-width:345px) and (max-width:819px){
 #queuePanel #queue{--queue-art:48px}
 #queuePanel #queue>.queue-item[data-has-thumbnail="true"]:not(.pinned)>div:first-child:has(.queue-thumbnail:not([hidden])){grid-template-columns:44px 2.4rem minmax(40px,var(--queue-art)) minmax(92px,1fr) auto}
 #queuePanel #queue .queue-thumbnail{width:100%;height:auto;aspect-ratio:16/9}
}
@container queue-pane (min-width:361px) and (max-width:819px){#queuePanel #queue{--queue-art:64px}}
/* Opened in a narrow pane, its title gets the full width again and the label goes below. */
@container queue-pane (min-width:300px) and (max-width:819px){
 #queuePanel #queue>.queue-item[data-has-thumbnail="true"]:not(.pinned):is([data-open],[data-expanded="true"],:focus-within:not([data-pointer]))>div:first-child>strong{grid-column:4/6}
 #queuePanel #queue>.queue-item[data-has-thumbnail="true"]:not(.pinned):is([data-open],[data-expanded="true"],:focus-within:not([data-pointer]))>div:first-child>.chip{grid-column:4/6;grid-row:3;justify-self:start}
 #queuePanel #queue>.queue-item[data-has-thumbnail="true"]:not(.pinned):is([data-open],[data-expanded="true"],:focus-within:not([data-pointer]))>div:first-child>.queue-thumbnail{grid-row:1/4}
}
@media(hover:hover){@container queue-pane (min-width:300px) and (max-width:819px){
 #queuePanel #queue>.queue-item[data-has-thumbnail="true"]:not(.pinned):hover>div:first-child>strong{grid-column:4/6}
 #queuePanel #queue>.queue-item[data-has-thumbnail="true"]:not(.pinned):hover>div:first-child>.chip{grid-column:4/6;grid-row:3;justify-self:start}
 #queuePanel #queue>.queue-item[data-has-thumbnail="true"]:not(.pinned):hover>div:first-child>.queue-thumbnail{grid-row:1/4}
}}
"""

# Owner 26 Dec (#7791): every bar rests thin at every width. Narrow panes keep
# the actions for hover or focus (a tap focuses the row); pinned rows put the
# state chip beside the title instead of on a third line.
CSS += r"""
#queuePanel #queue>.queue-item{cursor:grab}
#queuePanel #queue>.queue-item.pinned{cursor:default}
#queuePanel #queue>.queue-item.pinned{grid-template-columns:minmax(0,1fr) auto}
#queuePanel #queue>.queue-item.pinned>div:first-child{grid-column:1;grid-row:1}
#queuePanel #queue>.queue-item.pinned>.queue-actions{grid-column:2;grid-row:1;align-self:center;margin:0}
#queuePanel #queue>.queue-item.pinned>:is(progress,.queue-row-inspect){grid-column:1/-1}
"""

# Owner 27 Dec (#7791): evenly spaced blocks, and phone bars rest as thin as wide ones.
# A row opens on hover, keyboard focus or a tap (data-open), never from the
# focus a press leaves behind, so the row under a finger does not move mid-tap.
CSS += r"""
#queuePanel #queue{gap:var(--sc-space-xs)}
#queuePanel #queue>.queue-item{margin:0;border-radius:var(--sc-radius-sm)}
#queuePanel #queue:not([data-dragging="true"])>.queue-item[data-open]>.queue-row-inspect{display:grid;grid-template-rows:1fr;opacity:1;visibility:visible}
#queuePanel #queue>.queue-item[data-open]>div:first-child>:is(strong,.muted){white-space:normal;overflow-wrap:anywhere;overflow:visible}
@media(hover:none){
  #queuePanel #queue>.queue-item:hover:not([data-open],[data-expanded="true"],:focus-within:not([data-pointer]))>.queue-row-inspect{display:none}
  #queuePanel #queue>.queue-item:hover:not([data-open],[data-expanded="true"],:focus-within:not([data-pointer]))>div:first-child>:is(strong,.muted){white-space:nowrap;overflow:hidden}
}
/* Touch screens have no hover, so a narrow pane keeps the buttons until a bar is tapped. */
@media(hover:none){@container queue-pane (max-width:649px){
  #queuePanel #queue>.queue-item[data-queue-id]:not(.pinned)>.queue-actions{display:none}
  #queuePanel #queue:not([data-dragging="true"])>.queue-item[data-queue-id]:not(.pinned):is([data-open],[data-expanded="true"],:focus-within:not([data-pointer]))>.queue-actions{display:flex}
}}
"""

# Owner, 1 January 2027 (#10652): paste first. One always-open box, then quieter ways to add.
CSS += r"""
#queuePanel #linkAcquisition{margin:0 0 var(--sc-space-sm);padding:var(--sc-space-md);border:var(--hair);border-radius:var(--r-md);background:var(--input);box-shadow:none}
#queuePanel #linkAcquisition :is(#linkHeading,#linkPermission,#linkAvailability,#linkFeedback){margin:0;min-width:0;overflow-wrap:anywhere}
#queuePanel #linkAcquisition #linkHeading{margin-bottom:var(--sc-space-sm);padding:0;border:0;font-size:1.25rem;letter-spacing:normal;text-transform:none;color:var(--text)}
#queuePanel #linkAcquisition #linkForm{display:grid;grid-template-columns:minmax(0,1fr) auto;gap:var(--sc-space-sm);align-items:center;margin:0}
#queuePanel #linkAcquisition #linkForm>#linkInput{grid-column:1;width:100%;min-width:0;min-height:56px;margin:0;border:2px solid var(--info);border-radius:var(--sc-radius-sm);background:var(--card);color:var(--text);font-size:1.1rem}
#queuePanel #linkAcquisition #linkForm>#linkSubmit{grid-column:2;width:auto;min-width:88px;min-height:56px;margin:0}
/* Add keeps its bright paint while the box is empty: it marks where to start. */
#dashboard #queuePanel #linkAcquisition #linkForm>#linkSubmit:disabled{background:linear-gradient(135deg,var(--entry-fill),var(--entry-fill-end));color:var(--entry-text);box-shadow:0 0 0 1px color-mix(in srgb,var(--button-glow) 45%,transparent),0 0 14px 1px color-mix(in srgb,var(--button-glow) 55%,transparent)}
@media(prefers-contrast:more),(forced-colors:active),(prefers-reduced-transparency:reduce){#dashboard #queuePanel #linkAcquisition #linkForm>#linkSubmit:disabled{background:var(--entry-fill);box-shadow:none}}
#queuePanel #linkAcquisition :is(#linkPermission,#linkAvailability,#linkFeedback){margin-top:var(--sc-space-sm)}
#queuePanel #linkAcquisition #linkFeedback:empty{display:none}
#queuePanel #linkAcquisition #linkFeedback{font-weight:650;color:var(--text)}
#dashboard #queuePanel #queueAddToolbar#queueAddToolbar .queue-add-links>:is(button,a)[data-entry-action]:not(:disabled,[aria-disabled="true"]){background:var(--card);color:var(--text);border:2px solid var(--border);box-shadow:none;text-shadow:none}
#dashboard #queuePanel #queueAddToolbar#queueAddToolbar .queue-add-links>:is(button,a)[data-entry-action]:not(:disabled,[aria-disabled="true"]):is(:hover,:focus-visible){border-color:var(--info)}
#pasteNotice{position:fixed;left:50%;bottom:calc(var(--sc-space-lg) + env(safe-area-inset-bottom));transform:translateX(-50%);z-index:45;box-sizing:border-box;width:max-content;max-width:min(calc(100vw - 2*var(--sc-space-md)),40rem);padding:var(--sc-space-sm) var(--sc-space-md);border:2px solid var(--accent);border-radius:var(--r-md);background:var(--card);color:var(--text);font-weight:650;overflow-wrap:anywhere;box-shadow:0 8px 28px rgb(0 0 0/.3)}
#pasteNotice[hidden]{display:none}
#pasteNotice[data-tone="error"]{border-color:var(--danger)}
#pasteNotice a{display:inline-flex;align-items:center;min-height:44px;margin-inline-start:var(--sc-space-sm);color:var(--info)}
"""
