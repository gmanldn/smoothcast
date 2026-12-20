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
#queueAddDialog{box-sizing:border-box;width:min(92vw,36rem);max-width:calc(100% - 24px);max-height:calc(100dvh - 24px);overflow:auto;background:var(--card);color:var(--text);border:var(--hair);border-radius:var(--sc-radius-md);padding:var(--sc-space-lg);margin:auto}
#queueAddDialog::backdrop{background:var(--scrim)}
#queueAddDialog h3{margin:0 0 var(--sc-space-sm);font-size:1.15rem;color:var(--info)}
#queueAddDialog p{line-height:1.5;overflow-wrap:anywhere}
#queueAddDialog .queue-add-options{display:grid;gap:var(--sc-space-sm);margin:var(--sc-space-md) 0}
#queueAddDialog .queue-add-option{display:grid;min-width:0;gap:var(--sc-space-xs);padding:var(--sc-space-sm);border:var(--hair);border-radius:var(--sc-radius-sm);background:var(--input)}
#queueAddDialog .queue-add-options a{display:flex;align-items:center;justify-content:center;min-height:44px;text-decoration:none;padding:var(--sc-space-sm);white-space:normal;text-align:center}
#queueAddDialog .queue-add-options p{margin:0;color:var(--text)}
#queueAddCancel{min-height:44px;width:100%}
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
#dashboard #queuePanel #queue>[data-queue-id]:not(.pinned) .queue-actions>button[data-queue-action="remove"]:not(:disabled){
  background:var(--card);color:var(--danger);border:1px solid var(--danger);
}
"""
