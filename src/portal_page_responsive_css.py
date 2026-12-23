"""Responsive panes, status controls and Live layout rules for the room page."""

CSS = ""

# Phone widths (#3442): every control in the room's main views is at least a
# 44 px touch target. Links keep their look; only their hit area grows.
CSS += r"""
@media(max-width:480px){
#roomRenameLink,.home-lead a,#glanceQueue,.get-started-links a{display:inline-flex;align-items:center;min-height:44px;min-width:44px}
#hostSettingsControls .host-setting>select,#hostSettingsControls .host-setting>input:not([type="checkbox"]),#hostMaintenance select,#hostTransfer select{min-height:44px}
#advancedPanel#advancedPanel :is(#hostMaintenance,#hostTransfer) button,#advancedPanel#advancedPanel :is(#hostMaintenance,#hostTransfer) input:not([type="checkbox"],[type="radio"]){min-height:44px}
#advancedPanel#advancedPanel .preference-map :is(.queue-actions,p,.tracker-row-actions)>button,#advancedPanel#advancedPanel .preference-map .host-setting>:is(select,input:not([type="checkbox"],[type="radio"])),#advancedPanel#advancedPanel .preference-map .queue-actions>input:not([type="checkbox"],[type="radio"]){min-height:44px;min-width:44px}
#queuePanel [data-queue-id] .queue-select{appearance:none;-webkit-appearance:none;position:relative;width:44px;height:44px;margin:0;border:0;background:none;cursor:pointer}
#queuePanel [data-queue-id] .queue-select::before{content:"";position:absolute;inset:12px;box-sizing:border-box;border:2px solid var(--muted);border-radius:var(--r-sm);background:var(--input)}
#queuePanel [data-queue-id] .queue-select:checked::before{border-color:var(--accent);background:var(--accent)}
#queuePanel [data-queue-id] .queue-select:checked::after{content:"";position:absolute;left:18px;top:14px;width:6px;height:11px;border:solid var(--on-accent);border-width:0 2px 2px 0;transform:rotate(45deg)}
#queuePanel [data-queue-id] .queue-select:focus-visible{outline:2px solid var(--accent);outline-offset:-8px}
/* The Media type tabs wrap instead of hiding the last tab past a scrollbar-less edge. */
#dashboard #mediaPanel .media-tabs{flex-wrap:wrap}
}
@media(max-width:480px) and (forced-colors:active){
#queuePanel [data-queue-id] .queue-select{appearance:auto;-webkit-appearance:auto;width:24px;height:24px;margin:10px}
#queuePanel [data-queue-id] .queue-select::before,#queuePanel [data-queue-id] .queue-select::after{content:none}
}
"""

# Room panel (#708): card roster beside Up Next on wide screens, its own tab on
# phones (no horizontal scroll, 44 px rows). #roomSurvey is lane T's empty slot.
CSS += r"""
.room-cards,.room-recent{list-style:none;margin:var(--sc-space-sm) 0 0;padding:0;display:grid;gap:var(--sc-space-sm)}
.room-card{display:grid;grid-template-columns:auto minmax(0,1fr) auto auto;align-items:center;gap:var(--sc-space-sm);min-height:44px;padding:var(--sc-space-sm) var(--sc-space-md);border:1px solid var(--border);border-radius:var(--sc-radius-md);background:var(--input);transition:opacity .2s}
.room-card.offline{opacity:.6}
.room-card .avatar{width:32px;height:32px;font-size:.8rem}
.room-card-body{display:flex;flex-direction:column;min-width:0}
.room-card-name{font-weight:650;overflow-wrap:anywhere}
.room-card-hint{font-size:.78rem}
.room-card-hint[hidden]{display:none}
.room-role.chip{margin:0;font-size:.72rem}
.presence{width:10px;height:10px;border-radius:50%;background:var(--muted);box-shadow:0 0 0 2px var(--input)}
.presence.online{background:var(--ok)}
.sr-only{position:absolute;width:1px;height:1px;margin:-1px;padding:0;overflow:hidden;clip:rect(0 0 0 0);white-space:nowrap;border:0}
.room-live{font-size:.8rem}
#peoplePanel.is-stale .room-live{color:var(--warn);font-weight:650}
#peoplePanel.is-stale .room-cards{opacity:.7}
#roomRecentBox{margin-top:var(--sc-space-lg)}
#roomRecentBox h3{margin:0;font-size:1rem}
.room-recent{gap:2px;font-size:.84rem}
.room-recent li{display:flex;justify-content:space-between;gap:var(--sc-space-sm);min-width:0}
.room-recent li>span{overflow-wrap:anywhere}
.room-recent time{color:var(--muted);white-space:nowrap}
#roomRecentBox>a{display:inline-flex;align-items:center;min-height:44px}
.room-survey:empty{display:none}
.room-survey{margin-top:var(--sc-space-lg)}
/* issue 3999: Queue and Room remain separate at all widths. */
@media(prefers-reduced-motion:reduce){.room-card{transition:none}}
/* Compact media-list hierarchy: retain the complete queue, not a grid of cards. */
#appBar .brand{flex:1 1 auto;gap:10px}
#appBar .brand .site-mark{width:50px;height:50px;flex:none}
#appBar .brand .site-mark svg{width:34px;height:34px}
#appBar .brand h1{font-size:1.35rem}
#appBar .brand .sc-version{font-size:.82rem;color:var(--muted);overflow-wrap:anywhere}
#appBar #updateBtn{order:4;flex:0 1 auto;margin:0;min-width:44px;max-width:12rem;min-height:44px;padding:var(--sc-space-xs) 10px;font-size:.76rem;font-weight:650;line-height:1.2;white-space:normal;overflow-wrap:anywhere;border:1px solid var(--line);border-radius:var(--sc-radius-sm);background:transparent;color:var(--muted)}
/* issue 3987: small top-right control; a downloaded update glows orange (--warn). */
#appBar #updateBtn[data-update-ready]:not(:disabled){border-color:var(--warn);color:var(--warn);box-shadow:0 0 0 1px var(--warn),0 0 10px color-mix(in srgb,var(--warn) 45%,transparent);animation:scUpdateGlow 2.4s ease-in-out infinite alternate}
@keyframes scUpdateGlow{from{box-shadow:0 0 0 1px var(--warn),0 0 4px color-mix(in srgb,var(--warn) 25%,transparent)}to{box-shadow:0 0 0 1px var(--warn),0 0 14px color-mix(in srgb,var(--warn) 60%,transparent)}}
@media(prefers-reduced-motion:reduce){#appBar #updateBtn[data-update-ready]{animation:none}}
@media(prefers-contrast:more){#appBar #updateBtn[data-update-ready]:not(:disabled){animation:none;box-shadow:none;border-width:2px;color:var(--text)}}
#appBar #updateBtn:focus-visible{outline:2px solid var(--focus);outline-offset:2px}
#appBar .home-btn{flex:none}
@media(max-width:560px){
  #appBar .brand{gap:6px;min-width:0}
  #appBar .brand .site-mark{width:38px;height:38px}
  #appBar .brand .site-mark svg{width:28px;height:28px}
  #appBar .brand h1{font-size:1.12rem}
  #appBar .brand .sc-version{font-size:.69rem;line-height:1.2}
  #appBar #updateBtn{max-width:34%;padding-inline:7px;font-size:.72rem}
  #appBar:has(#updateBtn:not([hidden])) .bar-now{display:none}
}
#queuePanel #queue{gap:0;border-block:var(--hair)}
#queuePanel #queue>.queue-item{padding:var(--sc-space-sm) var(--sc-space-xs);gap:6px;border:0;border-bottom:var(--hair);border-radius:0;background:transparent}
#queuePanel #queue>.queue-item:first-child{border-top:0}
#queuePanel #queue>.queue-item:last-child{border-bottom:0}
#queuePanel #queue>.queue-item.now,#queuePanel #queue>.queue-item[aria-current="true"]{border-left:3px solid var(--accent);padding-left:10px;background:color-mix(in srgb,var(--accent) 7%,transparent)}
#queuePanel #queue>.queue-item.incoming{border-style:solid}
#queuePanel [data-queue-id]>div:first-child{grid-template-columns:44px minmax(0,1fr);align-items:center}
#queuePanel [data-queue-id] .queue-select{grid-row:1/3}
#queuePanel [data-queue-id] .muted{line-height:1.4}
#queuePanel #queue>.queue-item:not(.pinned) .queue-actions{padding:0 0 0 44px;gap:3px}
#queuePanel .queue-actions button{padding:var(--sc-space-xs) var(--sc-space-sm);font-size:.76rem}
#queuePanel .queue-actions button[data-queue-action="remove"]{margin-left:0}
#queuePanel .queue-actions button[data-queue-action="play"]{background:transparent;color:var(--accent);border:1px solid var(--line)}
#queuePanel .queue-toolbar{gap:var(--sc-space-xs)}
#queuePanel #queueSelectionCount{flex:0 1 auto}
#queuePanel{container-type:inline-size;container-name:queue-pane}
@container queue-pane (min-width:650px){
  #queuePanel #queue>.queue-item:not(.pinned){grid-template-columns:minmax(0,1fr) auto;align-items:center}
  #queuePanel #queue>.queue-item:not(.pinned) .queue-actions{padding:0;max-width:350px;justify-content:flex-end}
}
@media(max-width:480px){#queuePanel #queue>.queue-item:not(.pinned) .queue-actions{padding-left:0}}
/* issue 2076 Live is home: preview and transport lead the card; room glance, quick cast and
   diagnostics follow, compact or collapsed. The preview keeps a fixed 16:9 box once shown. */
#homePanel>.room-heading{margin:0 0 var(--sc-space-sm)}
#dashboard #homePanel #glance{margin:var(--sc-space-sm) 0 0}
#playback #livePoster,#playback .np-art{display:block;margin:0 auto var(--sc-space-md);width:100%;max-width:360px}
#playback #livePoster[hidden],#playback .np-art[hidden],#playback .np-app[hidden]{display:none}
#playback .np-art{aspect-ratio:16/9;height:auto;object-fit:contain;border-radius:var(--sc-radius-md);background:var(--media-surface)}
#playback #title.big{margin-top:0}
#playback .np-app{margin:0 0 var(--sc-space-xs);font-size:.9rem;font-weight:650;color:var(--accent);overflow-wrap:anywhere}
#playback .np-timeline{margin:var(--sc-space-md) 0}
#playback .np-more>.help-body{display:grid;gap:var(--sc-space-xs)}
#playback .np-more .np-diagnostics{margin-top:0}
/* issue 3932: while the room is unreachable the splash covers it; this strip on the splash says
   why (update restart or unreachable), for how long, and offers retry and the direct address. */
.recovery-strip{width:min(90vw,30rem);margin:var(--sc-space-lg) auto 0;padding:var(--sc-space-xs) var(--sc-space-md);border:1px solid var(--warn);border-radius:var(--r-md);background:var(--card);color:var(--text);text-align:left}
.recovery-strip[hidden]{display:none}
.recovery-strip .recovery-row{display:flex;flex-wrap:wrap;align-items:center;gap:var(--sc-space-sm);justify-content:space-between}
.recovery-strip #recoveryLine{flex:1 1 12rem;margin:0;font-size:.88rem;font-weight:650}
.recovery-strip button,.recovery-strip a{min-height:44px;display:inline-flex;align-items:center}
.recovery-strip details{margin:0}
"""

# Compact Live layout: playback is the primary action, not a giant title or onboarding.
CSS += r"""
#dashboard>#homePanel{gap:var(--sc-space-sm)}
#homePanel>.room-heading{margin:2px 0 0;gap:6px}
#dashboard #homePanel #glance .glance-tile{padding:7px var(--sc-space-md)}
#dashboard #homePanel #playback{padding:14px;min-width:0}
#playback .room-heading{margin-bottom:var(--sc-space-sm)}
#playback .np-overview{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,40%);gap:10px;align-items:center}
#playback .np-description{min-width:0}
#playback .np-overview #livePoster,#playback .np-overview #nowArt{width:100%;max-width:240px;margin:0;justify-self:end}
#dashboard #homePanel #playback #title.big{font-size:clamp(1.2rem,2.4vw,1.7rem);line-height:1.2;margin:0 0 6px}
#playback .np-timeline{margin:9px 0 var(--sc-space-sm)}
#dashboard #homePanel #playback .np-transport button{min-height:44px}
#playback .np-audio{margin-top:var(--sc-space-sm);padding-top:var(--sc-space-sm)}
#homePanel #getStarted{margin:0;padding:10px 14px}
#homePanel .get-started-steps{margin:var(--sc-space-xs) 0;gap:var(--sc-space-sm)}
@media(max-width:480px){#playback .np-overview{grid-template-columns:minmax(0,1fr)}#playback .np-overview #livePoster,#playback .np-overview #nowArt{justify-self:start;max-width:240px}}
/* Live is the home screen: bounded preview height, and one column while there is no artwork (issue 3983). */
#playback .np-overview:not(:has(#livePoster:not([hidden]),#nowArt:not([hidden]))){grid-template-columns:minmax(0,1fr)}
#playback .np-overview #livePoster,#playback .np-overview #nowArt{max-height:150px;object-fit:contain}
"""

CSS += r"""
/* Global transfer badge: existing status feed; no extra polling or extra row. */
#barTransfers{order:2;display:inline-flex;align-items:center;gap:6px;flex:none;min-height:44px;padding:0 9px;border:var(--hair);border-radius:var(--sc-radius-pill);font-size:.78rem;font-weight:700;color:var(--text);background:var(--card);text-decoration:none;font-variant-numeric:tabular-nums}
#barTransfers:hover{border-color:var(--accent)}
#barTransferCount{color:var(--accent)}
body:has(#dashboard[hidden]) #barTransfers{display:none}
@media(max-width:560px){#barTransfers{gap:var(--sc-space-xs);padding:0 7px;font-size:.72rem}#appBar:has(#barTransfers:not([hidden])) .bar-now{display:none}#barTransferProgress{max-width:48px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}}
@media(max-width:360px){#barTransferProgress{display:none}}
"""

CSS += r"""
#dashboard>section{grid-column:1/-1;min-width:0}
"""

CSS += r"""
/* Live front page: the existing room colours carry through the player, timeline and cast rail. */
#dashboard>#homePanel{gap:clamp(var(--sc-space-sm),1vw,14px)}
#homePanel .home-player-column{gap:clamp(var(--sc-space-sm),1vw,14px)}
#dashboard #homePanel #playback{
  padding:clamp(var(--sc-space-md),1.5vw,20px);
  background:radial-gradient(ellipse at 95% 0%,color-mix(in srgb,var(--accent) 15%,transparent),transparent 65%),var(--card);
  border-color:color-mix(in srgb,var(--accent) 30%,var(--line));
  box-shadow:0 16px 38px color-mix(in srgb,var(--media-surface) 22%,transparent);
}
#playback .np-overview{gap:clamp(10px,2vw,20px);align-items:center}
#dashboard #homePanel #playback #title.big{font-size:clamp(1.35rem,2.75vw,2.05rem);line-height:1.12;letter-spacing:-.026em}
#playback .np-timeline{margin:10px 0 var(--sc-space-sm);padding:var(--sc-space-sm) 10px;border:var(--hair);border-radius:var(--r-md);background:color-mix(in srgb,var(--media-surface) 16%,transparent)}
#playback .np-time-labels{font-size:.9rem}
#playback #progress{margin:var(--sc-space-sm) 0 var(--sc-space-xs)}
#playback .np-fine{margin-top:10px;border:var(--hair);border-radius:var(--r-md);padding:0 10px;background:var(--tint)}
#playback .np-fine>summary{min-height:44px;align-content:center;color:var(--text)}
#playback .np-fine .help-body{padding-bottom:var(--sc-space-sm)}
#dashboard #homePanel #quickCastCard{
  padding:clamp(var(--sc-space-md),1.3vw,18px);
  background:linear-gradient(150deg,color-mix(in srgb,var(--accent) 10%,var(--card)),var(--card) 72%);
  border-color:color-mix(in srgb,var(--accent) 23%,var(--line));
}
#dashboard #homePanel #quickCastCard .primary-action{box-shadow:0 6px 15px color-mix(in srgb,var(--accent) 23%,transparent)}
#appBar #updateBtn[data-update-ready="queued"]:disabled{opacity:1;color:var(--warn);border-color:color-mix(in srgb,var(--warn) 52%,var(--line))}
#playback .np-overview:has(#livePoster[data-external="true"]:not([hidden]),#nowArt:not([hidden])){
  grid-template-columns:minmax(0,1fr) minmax(0,clamp(120px,24%,184px));
  gap:clamp(var(--sc-space-sm),1.2vw,var(--sc-space-lg));
}
#playback .np-overview #livePoster[data-external="true"],#playback .np-overview #nowArt{
  max-width:184px;border-radius:var(--sc-radius-sm);
}
#playback #livePoster[data-external="true"][data-kind="placeholder"]{
  border:var(--hair);box-shadow:none;
}
#dashboard #homePanel .home-actions .home-action{min-height:44px;padding-block:6px}
#dashboard #homePanel #quickCastCard .primary-action{min-height:46px}
@media(max-width:480px){
  #playback .np-overview:has(#livePoster[data-external="true"]:not([hidden]),#nowArt:not([hidden])){
    grid-template-columns:minmax(0,1fr) minmax(0,clamp(88px,29%,112px));
  }
  #playback #livePoster[data-external="true"] .lp-card{padding:var(--sc-space-xs)}
  #playback .np-timeline{padding:var(--sc-space-sm)}
  #dashboard #homePanel #playback .np-transport button{padding-inline:6px;gap:var(--sc-space-xs)}
}

/* Left rail (#6850): system colours and no decorative glow where requested. */
@media(min-width:1100px) and (forced-colors:active){
  #dashboard>nav[aria-label]{border-inline-end:1px solid CanvasText;background:Canvas}
  #dashboard>nav[aria-label] a:focus-visible{outline:3px solid Highlight;outline-offset:-3px}
}
@media(min-width:1100px) and (prefers-reduced-motion:reduce){
  #dashboard>nav[aria-label] a{transition:none}
}
"""
