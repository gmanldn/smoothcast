"""Live front page stylesheet (#3983, #3985, #709): appended last to ``portal_page_css.CSS``.

Split out of portal_page_css.py (#4123) to keep that module within its complexity budget.
"""
from __future__ import annotations

# Compact Live layout: playback is the primary action, not a giant title or onboarding.
LIVE_CSS = r"""
#dashboard>#homePanel{gap:var(--sc-space-sm)}
#homePanel>.room-heading{margin:2px 0 0;gap:6px}
#dashboard #homePanel #glance .glance-tile{padding:7px var(--sc-space-md)}
#dashboard #homePanel #playback{padding:14px;min-width:0}
#playback .room-heading{margin-bottom:var(--sc-space-sm)}
#playback .np-overview{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,40%);gap:10px;align-items:center}
#playback .np-description{min-width:0}
#playback #nowLinks{display:flex;flex-wrap:wrap;gap:var(--sc-space-xs) var(--sc-space-md);margin:0;font-size:.78rem;line-height:1.25}
#playback #nowLinks a{color:var(--accent);font-weight:650;text-decoration:none}
#playback #nowLinks a:hover{text-decoration:underline}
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

LIVE_CSS += r"""
/* Global transfer badge: existing status feed; no extra polling or extra row. */
#barTransfers{order:2;display:inline-flex;align-items:center;gap:6px;flex:none;min-height:44px;padding:0 9px;border:var(--hair);border-radius:var(--sc-radius-pill);font-size:.78rem;font-weight:700;color:var(--text);background:var(--card);text-decoration:none;font-variant-numeric:tabular-nums}
#barTransfers:hover{border-color:var(--accent)}
#barTransferCount{color:var(--accent)}
body:has(#dashboard[hidden]) #barTransfers{display:none}
@media(max-width:560px){#barTransfers{gap:var(--sc-space-xs);padding:0 7px;font-size:.72rem}#appBar:has(#barTransfers:not([hidden])) .bar-now{display:none}#barTransferProgress{max-width:48px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}}
@media(max-width:360px){#barTransferProgress{display:none}}
"""

LIVE_CSS += r"""
#dashboard>section{grid-column:1/-1;min-width:0}
"""

LIVE_CSS += r"""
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
#dashboard #homePanel #playback #title.big{font-size:clamp(1.1rem,1.5vw,1.45rem);line-height:1.25;letter-spacing:-.018em}
#playback .np-timeline{margin:10px 0 var(--sc-space-sm);padding:var(--sc-space-sm) 10px;border:var(--hair);border-radius:var(--r-md);background:color-mix(in srgb,var(--media-surface) 16%,transparent)}
#playback .np-time-labels{font-size:.9rem;color:var(--text)}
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
"""


LIVE_CSS += r"""
/* Live player arrangement; workspace width is shared by every room pane. */
@media(min-width:1100px){
  #homePanel .home-player-column{grid-template-columns:minmax(0,1fr)}
}
"""


LIVE_CSS += r"""
/* Shared cinematic scene: decoration only, no external assets or loading delay. */
#scBoot{overflow:hidden;isolation:isolate;background:var(--scene-bg)}
#scBoot>.sc-cityscape{position:absolute;inset:0;width:100%;height:100%;margin:0;z-index:-2;pointer-events:none}
#scBoot::before{content:"";position:absolute;inset:0;z-index:-1;background:radial-gradient(ellipse at 50% 43%,color-mix(in srgb,var(--scene-ink) 82%,transparent),color-mix(in srgb,var(--scene-ink) 28%,transparent) 48%,color-mix(in srgb,var(--scene-ink) 14%,transparent) 70%);pointer-events:none}
#scBoot>strong,#scBoot>span,#scBootHint{position:relative;color:var(--scene-text);text-shadow:0 2px 16px var(--scene-ink)}
#scBoot>svg:not(.sc-cityscape){filter:drop-shadow(0 0 18px color-mix(in srgb,var(--scene-glow) 40%,transparent))}
#scBoot>span{font-size:clamp(.86rem,2.5vw,1.12rem);letter-spacing:.08em}
#scBoot #scBootHint{color:var(--scene-muted)}
#livePoster .lp-card>.sc-cityscape,#livePoster .lp-brand-mark{display:none}
#livePoster[data-idle="true"] .lp-card{isolation:isolate;gap:3px;background:var(--scene-card);padding:var(--sc-space-sm);color:var(--scene-text)}
#livePoster[data-idle="true"] .lp-card>.sc-cityscape{display:block;position:absolute;inset:0;width:100%;height:100%;z-index:-2;pointer-events:none}
#livePoster[data-idle="true"] .lp-card::before{content:"";position:absolute;inset:0;z-index:-1;background:radial-gradient(ellipse at center,color-mix(in srgb,var(--scene-ink) 74%,transparent),transparent 90%)}
#livePoster[data-idle="true"] .lp-brand-mark{display:block;width:clamp(28px,5vw,44px);line-height:0;filter:drop-shadow(0 0 8px color-mix(in srgb,var(--scene-glow) 40%,transparent))}
#livePoster .lp-brand-mark svg{width:100%;height:auto}
#livePoster[data-idle="true"] .lp-card strong{font-size:clamp(.85rem,1.4vw,1.1rem);letter-spacing:-.02em}
#livePoster[data-idle="true"] .lp-card span{color:var(--scene-muted);font-size:.72rem}
#playback #livePoster[data-idle="true"]{border:1px solid color-mix(in srgb,var(--accent) 65%,var(--line));box-shadow:0 4px 18px color-mix(in srgb,var(--scene-ink) 20%,transparent)}
#dashboard #homePanel #playback,#dashboard #homePanel #quickCastCard{padding:var(--sc-space-md) 14px;border-radius:var(--r-md)}
#dashboard #homePanel #quickCastCard .actions{gap:6px}
#dashboard #homePanel #quickCastCard [data-entry-action]{min-height:44px;text-wrap:balance}
#dashboard #homePanel #quickCastCard .primary-action{min-height:44px}
#playback .np-timeline{padding:6px 9px;margin:var(--sc-space-sm) 0}
#playback .np-audio{margin-top:6px;padding-top:6px}
#playback .np-fine{margin-top:6px}
"""


LIVE_CSS += r"""
/* Restrained cinematic refinement (issue 4305): geometry and light, not another theme. */
#appBar .home-btn,#appBar #barTransfers{border-radius:var(--sc-radius-sm)}
#dashboard nav{border-radius:var(--sc-radius-sm);gap:3px;padding:3px;background:var(--card);backdrop-filter:none;-webkit-backdrop-filter:none}
#dashboard nav a{border-radius:var(--sc-radius-sm);border:1px solid transparent}
#dashboard nav a[aria-current="page"]{background:color-mix(in srgb,var(--accent) 13%,var(--card));color:var(--accent);border-color:color-mix(in srgb,var(--accent) 40%,var(--line))}
#dashboard #homePanel #playback,#dashboard #homePanel #quickCastCard{
  border-radius:var(--sc-radius-sm);background:var(--card);border-color:var(--line);box-shadow:none
}
#dashboard #homePanel #quickCastCard .actions button,
#dashboard #homePanel #quickCastCard .actions a,
#dashboard #homePanel .home-actions .home-action,
#playback .np-timeline,#playback .np-fine{border-radius:var(--sc-radius-sm);box-shadow:none}
#dashboard #homePanel #quickCastCard .primary-action{box-shadow:none}
#playback .np-timeline{background:var(--input)}
#playback #livePoster,#playback #livePoster[data-idle="true"],
#playback .np-overview #livePoster[data-external="true"],#playback .np-overview #nowArt{
  border-radius:var(--sc-radius-sm);box-shadow:none
}
#playback #livePoster[data-idle="true"]{border-color:color-mix(in srgb,var(--accent) 28%,var(--line))}
#scBoot>.sc-cityscape,#livePoster[data-idle="true"] .sc-cityscape{filter:saturate(.76) brightness(.9)}
#scBoot>svg:not(.sc-cityscape),#livePoster[data-idle="true"] .lp-brand-mark{filter:none}
#scBoot>strong,#scBoot>span,#scBootHint{text-shadow:0 2px 8px var(--scene-ink)}
/* Reconnection is a normal lifecycle state; diagnostic controls are secondary. */
#scBoot{overflow:auto;padding:24px var(--sc-space-lg)}
#scBoot>strong{font-weight:680;letter-spacing:-.045em}
#scBoot>.sc-boot-status{width:min(78vw,22rem);margin:30px auto 0;display:grid;gap:10px;text-align:center}
#scBoot .sc-boot-track{height:3px;overflow:hidden;background:color-mix(in srgb,var(--scene-track) 19%,transparent);border-radius:2px}
#scBoot .sc-boot-track i{display:block;width:38%;height:100%;background:linear-gradient(90deg,transparent,var(--scene-accent),var(--scene-accent-end),transparent);animation:sc-boot-flow 1.65s ease-in-out infinite}
@keyframes sc-boot-flow{from{transform:translateX(-100%)}to{transform:translateX(365%)}}
#scBootState{margin:0;color:var(--scene-status);font-size:clamp(.95rem,2.5vw,1.12rem);font-weight:600;letter-spacing:.01em}
#scBoot #scBootHint{margin:0;color:var(--scene-hint);font-size:.82rem;font-variant-numeric:tabular-nums;line-height:1.5}
#scBoot #scBootRetry{background:var(--scene-button);color:var(--scene-button-text);border:1px solid color-mix(in srgb,var(--scene-border) 53%,transparent);border-radius:var(--sc-radius-sm);padding:0 18px;min-height:44px;font-size:.85rem}
#scBoot:not(.sc-boot-late) .recovery-strip{display:none}
#scBoot .recovery-strip{width:min(88vw,26rem);border:1px solid color-mix(in srgb,var(--scene-panel-border) 27%,transparent);border-radius:var(--sc-radius-sm);background:color-mix(in srgb,var(--scene-panel) 91%,transparent);color:var(--scene-panel-text);margin:var(--sc-space-md) auto 0;padding:10px 14px}
#scBoot .recovery-strip p,#scBoot .recovery-strip summary{color:var(--scene-panel-text)}
#scBoot .recovery-strip button,#scBoot .recovery-strip a{color:var(--scene-link)}
@media(prefers-reduced-motion:reduce){#scBoot .sc-boot-track i{animation:none;transform:translateX(82%)}}
@media(prefers-contrast:more){
  #dashboard nav a[aria-current="page"]{border-width:2px;color:var(--text)}
}
"""

LIVE_CSS += r"""
@media(prefers-contrast:more),(forced-colors:active){
  #scBoot>.sc-cityscape,#scBoot::before,#livePoster[data-idle="true"] .lp-card>.sc-cityscape,#livePoster[data-idle="true"] .lp-card::before{display:none}
  #scBoot>strong,#scBoot>span,#scBootHint{text-shadow:none}
  #scBoot .sc-boot-track{background:var(--scene-track)}
  #scBoot .sc-boot-track i{background:var(--scene-accent)}
  #scBoot .recovery-strip{background:var(--scene-panel);border-color:var(--scene-panel-border)}
  #scBoot #scBootRetry{border-color:var(--scene-border)}
}
"""


LIVE_CSS += r"""
/* One Live console: transport, receiver volume, contribution and diagnostics share the player. */
#homePanel .home-player-column{grid-template-columns:minmax(0,1fr);grid-template-rows:auto;align-items:stretch}
#dashboard #homePanel #playback{grid-row:auto;width:auto;min-width:0}
#dashboard #homePanel #playback .np-overview{grid-template-columns:minmax(0,1fr) minmax(0,clamp(120px,26%,320px));gap:var(--sc-space-md)}
#dashboard #homePanel #playback .np-overview:not(:has(#livePoster:not([hidden]),#nowArt:not([hidden]))){grid-template-columns:minmax(0,1fr)}
#dashboard #homePanel #playback .np-overview #livePoster,#dashboard #homePanel #playback .np-overview #nowArt{max-width:320px;max-height:180px}
#playback .np-control-deck{display:grid;grid-template-columns:minmax(0,1.8fr) minmax(0,1fr);gap:var(--sc-space-md);align-items:center}
#playback .np-control-deck .np-audio{margin:0;padding:0;border:0}
#playback .np-control-deck .np-transport{margin:0}
/* Cast & add spans the card: equal-width actions at the pane button height. */
#dashboard #homePanel #playback #quickCastCard{display:grid;grid-template-columns:minmax(0,1fr);align-items:center;row-gap:var(--sc-space-xs);margin:0 0 var(--sc-space-sm);padding:0 0 var(--sc-space-sm);border:0;border-bottom:var(--hair);border-radius:0;background:transparent;box-shadow:none}
#dashboard #homePanel #playback #quickCastCard .actions{grid-template-columns:repeat(5,minmax(0,1fr));gap:var(--sc-space-sm);margin:0}
#dashboard #homePanel #playback #quickCastCard>p{grid-column:1/-1;font-size:.76rem}
/* Phones: the paste box stays above the preview (#10652); the other choices follow the transport, so play/pause keeps the first screen. */
@media(max-width:760px){#dashboard #homePanel #playback{display:flex;flex-direction:column}#dashboard #homePanel #playback>#recoverCast{align-self:flex-start}#dashboard #homePanel #playback #quickCastCard>*,#dashboard #homePanel #playback>#homeActions{order:1}#dashboard #homePanel #playback #quickCastCard>#liveLinkForm{order:0;margin-bottom:var(--sc-space-xs)}#dashboard #homePanel #playback>#livePlaybackExtras{order:2}#dashboard #homePanel #playback #quickCastCard{display:contents}#dashboard #homePanel #playback #quickCastCard .actions{grid-template-columns:repeat(2,minmax(0,1fr));margin:var(--sc-space-md) 0 0;padding:var(--sc-space-sm) 0 0;border-top:var(--hair)}#dashboard #homePanel #playback>#homeActions{margin:var(--sc-space-xs) 0 0}}
/* #5490: the first-open Companion offer is a slim strip under the player, not a second hero card. */
#dashboard #homePanel #companionOffer{display:grid;grid-template-columns:minmax(0,1fr) max-content;align-items:center;gap:var(--sc-space-xs) var(--sc-space-lg);margin:0;padding:var(--sc-space-sm) var(--sc-space-md);border-radius:var(--sc-radius-sm);background:var(--card);border-color:var(--line);box-shadow:none}
#dashboard #homePanel #companionOffer h2{grid-column:1;margin:0;font-size:1rem;font-weight:700;line-height:1.3;letter-spacing:0;text-transform:none}
#dashboard #homePanel #companionOffer p{grid-column:1;margin:0;max-width:92ch;font-size:.84rem;line-height:1.4;color:var(--muted)}
#dashboard #homePanel #companionOffer .actions{grid-column:2;grid-row:1/span 2;display:flex;flex-wrap:nowrap;gap:var(--sc-space-xs);margin:0}
#dashboard #homePanel #companionOffer .actions button{width:auto;min-height:44px;padding:0 var(--sc-space-lg);font-size:.88rem;white-space:nowrap;box-shadow:none}
@media(max-width:760px){#dashboard #homePanel #companionOffer{grid-template-columns:minmax(0,1fr)}#dashboard #homePanel #companionOffer .actions{grid-column:1;grid-row:auto}#dashboard #homePanel #companionOffer .actions button{flex:1 1 0;min-width:0;padding:0 var(--sc-space-sm);white-space:normal}}
#dashboard #homePanel #playback #quickCastCard .primary-action,#dashboard #homePanel #playback #quickCastCard [data-entry-action]{grid-column:auto;min-width:0;min-height:44px;font-size:.85rem;white-space:normal;overflow-wrap:anywhere}
#dashboard #homePanel #playback #quickCastCard .actions a,#dashboard #homePanel #playback #quickCastCard .actions button{min-width:0;font-size:.85rem;white-space:normal}
#playback #quickCastStatus,#playback #externalAcquireStatus{margin:var(--sc-space-xs) 0 0}
#playback #quickCastLive{grid-column:1/-1;margin:var(--sc-space-xs) 0 0;padding:var(--sc-space-xs) var(--sc-space-sm);border-left:3px solid var(--nav-outline);border-radius:var(--sc-radius-sm);background:color-mix(in srgb,var(--info) 9%,var(--card));color:var(--text);font-size:.86rem;font-weight:600;overflow-wrap:anywhere}
#playback #quickCastLive[hidden]{display:none}
dialog#castConfirm{background:var(--card);color:var(--text);border:1px solid var(--nav-outline);border-radius:var(--sc-radius-md);max-width:min(92vw,440px);width:100%;padding:var(--sc-space-lg)}
dialog#castConfirm::backdrop{background:var(--scrim)}
dialog#castConfirm h2{margin:0 0 var(--sc-space-sm);font-size:1.15rem;color:var(--info);overflow-wrap:anywhere}
dialog#castConfirm p{margin:0 0 var(--sc-space-md);color:var(--muted);overflow-wrap:anywhere}
dialog#castConfirm .actions{display:grid;grid-template-columns:1fr 1fr;gap:var(--sc-space-sm);margin:0}
dialog#castConfirm .actions button{min-height:48px;min-width:0}
#dashboard #homePanel #playback .home-actions{grid-template-columns:repeat(4,minmax(0,1fr));margin:0 0 var(--sc-space-sm);gap:var(--sc-space-xs)}
#dashboard #homePanel #playback .home-actions[hidden]{display:none}
#dashboard #homePanel #playback .home-actions .home-action{min-width:0;background:var(--input);padding:var(--sc-space-xs) var(--sc-space-sm);box-shadow:none}
#playback #npFine,#playback #nowMore{margin-top:var(--sc-space-sm)}
@media(max-width:760px){
  #playback .np-control-deck{grid-template-columns:minmax(0,1fr);gap:var(--sc-space-sm)}
  #dashboard #homePanel #playback #quickCastCard .actions,#dashboard #homePanel #playback .home-actions{grid-template-columns:repeat(2,minmax(0,1fr))}
}
@media(max-width:480px){
  #dashboard #homePanel #playback .np-overview{grid-template-columns:minmax(0,1fr) minmax(0,clamp(88px,29%,112px))}
  #dashboard #homePanel #playback .np-overview #livePoster,#dashboard #homePanel #playback .np-overview #nowArt{max-width:112px}
  #dashboard #homePanel #playback .home-actions .home-action{overflow-wrap:anywhere}
  #dashboard #homePanel #playback{padding:var(--sc-space-sm) 14px}#playback .room-heading{margin-bottom:var(--sc-space-xs)}#playback .np-timeline{margin:var(--sc-space-xs) 0;padding:var(--sc-space-xs) 9px}
}
@media(max-width:360px){#dashboard #homePanel #playback .home-actions{grid-template-columns:minmax(0,1fr)}}
"""

# #5042: compact master output meter for the Live pane. Advisory: an unavailable
# level reads "Metering unavailable", never 0 dB, and a clip is called out.
LIVE_CSS += r"""
#playback .np-levels{display:flex;flex-wrap:wrap;align-items:center;gap:var(--sc-space-sm);margin-top:6px}
#playback .np-levels-label{font-size:.85rem;color:var(--muted)}
#playback .np-levels-pair{display:flex;flex-direction:column;gap:3px;flex:0 1 220px;min-width:96px}
#playback .np-levels.unmeasurable .np-levels-pair{display:none}
#playback .np-levels-track{position:relative;height:9px;border-radius:var(--sc-radius-pill);background:color-mix(in srgb,var(--media-surface) 30%,transparent);overflow:hidden}
#playback .np-levels-fill{display:block;height:100%;width:var(--level,0%);border-radius:inherit;background:linear-gradient(90deg,var(--accent),color-mix(in srgb,var(--accent) 55%,var(--text)));transition:width 120ms linear}
#playback .np-levels-fill:not(.live){background:var(--line)}
#playback .np-levels-peak{position:absolute;inset-block:0;left:calc(var(--peak,0%) - 2px);width:2px;border-radius:1px;background:var(--text);opacity:0}
#playback .np-levels-peak.live{opacity:.85}
#playback .np-levels-clip{font-size:.72rem;font-weight:700;letter-spacing:.04em;text-transform:uppercase;color:var(--danger)}
#playback .np-levels.clipping .np-levels-fill{background:var(--danger)}
#playback .np-levels-text{margin:0;font-size:.78rem;color:var(--muted);font-variant-numeric:tabular-nums}
@media(prefers-reduced-motion:reduce){#playback .np-levels-fill{transition:none}}
@media(max-width:480px){#playback .np-levels-pair{flex:1 1 140px}}
/* Splash wordmark: fixed green fill, blue halo; the room palette is independent. */
#scBoot>strong{color:var(--scene-wordmark);font-weight:850;
  text-shadow:0 0 1px var(--scene-wordmark-halo),0 0 8px var(--scene-wordmark-halo),0 0 22px color-mix(in srgb,var(--scene-wordmark-halo) 55%,transparent);
  animation:sc-splash-breathe 3.2s ease-in-out infinite}
#scBoot>span{color:var(--scene-wordmark)}
@supports(-webkit-background-clip:text) or (background-clip:text){
#scBoot>strong{background:linear-gradient(100deg,var(--scene-wordmark) 40%,color-mix(in srgb,var(--scene-wordmark) 70%,var(--scene-text)) 50%,var(--scene-wordmark) 60%) 120%/250% 100% no-repeat;
  -webkit-background-clip:text;background-clip:text;-webkit-text-fill-color:transparent;text-shadow:none;
  filter:drop-shadow(0 0 2px var(--scene-wordmark-halo)) drop-shadow(0 0 10px var(--scene-wordmark-halo));
  animation:sc-splash-sweep 2.8s ease-in-out infinite}}
@keyframes sc-splash-breathe{50%{text-shadow:0 0 2px var(--scene-wordmark-halo),0 0 14px var(--scene-wordmark-halo),0 0 34px color-mix(in srgb,var(--scene-wordmark-halo) 70%,transparent)}}
@keyframes sc-splash-sweep{0%{background-position:120% 0}60%,100%{background-position:-20% 0}}
@media(prefers-reduced-motion:reduce){#scBoot>strong{animation:none;background:none;-webkit-text-fill-color:currentColor;filter:none;
  text-shadow:0 0 1px var(--scene-wordmark-halo),0 0 8px var(--scene-wordmark-halo),0 0 22px color-mix(in srgb,var(--scene-wordmark-halo) 55%,transparent)}}
html[data-sc-reduce-motion] #scBoot>strong{animation:none;background:none;-webkit-text-fill-color:currentColor;filter:none;
  text-shadow:0 0 1px var(--scene-wordmark-halo),0 0 8px var(--scene-wordmark-halo),0 0 22px color-mix(in srgb,var(--scene-wordmark-halo) 55%,transparent)}
@media(prefers-contrast:more),(forced-colors:active){
  #scBoot>strong,#scBoot>span,html[data-sc-reduce-motion] #scBoot>strong{color:var(--scene-text);animation:none;background:none;-webkit-text-fill-color:currentColor;filter:none;text-shadow:none}}
#dashboard #homePanel #playback #liveLinkForm{display:grid;grid-template-columns:minmax(0,1fr) auto;align-items:center;column-gap:var(--sc-space-sm);min-width:0;margin:0}
#dashboard #homePanel #playback #liveLinkInput{min-width:0;width:100%;min-height:44px;margin:0;border:var(--hair);border-radius:var(--sc-radius-sm);background:var(--input);color:var(--text);font-size:.9rem}
#dashboard #homePanel #playback #liveLinkInput[aria-invalid="true"]{border-color:var(--danger)}
#dashboard #homePanel #playback #liveLinkForm #liveLinkGo{width:auto;min-width:88px;min-height:56px;margin:0}
#dashboard #homePanel #playback #subtitlesOpen.secondary[data-entry-action]{min-width:max-content;overflow-wrap:normal}
#dashboard #homePanel #playback #liveLinkFeedback{grid-column:1/-1;display:flex;align-items:baseline;flex-wrap:wrap;gap:0 var(--sc-space-sm);min-width:0;margin:var(--sc-space-xs) 0 0;font-size:.8rem}
#dashboard #homePanel #playback #liveLinkFeedback[hidden],#dashboard #homePanel #playback #liveLinkDetails[hidden],#dashboard #homePanel #playback #liveLinkStatus[hidden]{display:none}
#dashboard #homePanel #playback #liveLinkStatus{margin:0;min-width:0;overflow-wrap:anywhere}
#dashboard #homePanel #playback #liveLinkStatus[data-tone="error"]{color:var(--danger);font-weight:550}
#dashboard #homePanel #playback #liveLinkDetails{margin:0;padding:0;border:0;background:transparent;box-shadow:none;min-width:0;color:var(--text)}
#dashboard #homePanel #playback #liveLinkDetails>summary{cursor:pointer;min-height:24px;padding:0;color:inherit;text-decoration:underline;text-underline-offset:2px;font-size:inherit}
#dashboard #homePanel #playback #liveLinkDetails[open]{flex-basis:100%}
#dashboard #homePanel #playback #liveLinkDetails>p{margin:var(--sc-space-xs) 0 0;overflow-wrap:anywhere}
#dashboard #homePanel #playback #quickCastCard>#liveLinkForm{grid-column:1/-1}
#dashboard #homePanel #playback #quickCastCard>#quickCastStatus{margin:0}
#dashboard #homePanel #playback #liveLinkForm #liveLinkInput{min-height:56px;border:2px solid var(--info);background:var(--card);font-size:1.1rem}
#dashboard #homePanel #playback #liveLinkForm #liveLinkInput[aria-invalid="true"]{border-color:var(--danger)}
/* Phones: the room name and "Joined as" share one line and the paste box is slightly lower, so Play stays on the first screen. */
@media(max-width:760px){#dashboard #homePanel #playback #liveLinkForm :is(#liveLinkInput,#liveLinkGo){min-height:48px}
#dashboard #homePanel>.room-heading{flex-wrap:nowrap}#dashboard #homePanel #roomIdentityBox{flex:0 1 auto}#dashboard #homePanel>.room-heading>.home-lead{flex:1 1 8rem;min-width:0;margin:0;font-size:.75rem;line-height:1.3;text-align:end}#dashboard #homePanel>.room-heading>.home-lead a{display:inline;min-height:0;padding:0}}
@media(max-width:360px){#dashboard #homePanel #playback #liveLinkForm :is(#liveLinkInput,#liveLinkGo){min-height:44px}#dashboard #homePanel>.room-heading>.home-lead{line-height:1.2}}
#dashboard #homePanel #playback #quickCastCard#quickCastCard>.actions>:is(button,a)[data-entry-action]{background:var(--card);color:var(--text);border:2px solid var(--border);box-shadow:none;text-shadow:none}
#dashboard #homePanel #playback #quickCastCard#quickCastCard>.actions>:is(button,a)[data-entry-action]:is(:disabled,[aria-disabled="true"]){background:transparent;color:var(--muted);border-style:dashed}
#dashboard #homePanel #playback #quickCastCard#quickCastCard>.actions>:is(button,a)[data-entry-action]:is(:hover,:focus-visible){border-color:var(--info)}

#playback .np-control-deck .np-move{display:grid;gap:6px;min-width:0}#playback .np-control-deck .np-skip{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:var(--sc-space-sm);margin:0}
#dashboard #homePanel #playback .np-skip button{min-width:0;min-height:44px;margin:0}
#dashboard #homePanel #playback .np-timeline{padding:var(--sc-space-sm) var(--sc-space-md);border:2px solid var(--accent);border-radius:var(--r-md);box-shadow:0 0 0 3px color-mix(in srgb,var(--accent) 28%,transparent)}
#playback .np-fine .help-body{display:grid;gap:6px;padding-bottom:6px}#playback .np-fine .help-body>*,#playback .np-fine #abRepeatRow:not([hidden]){margin:0}
"""

# Compact lower Live disclosures; keep a single column on narrow displays.
LIVE_CSS += r"""
#dashboard #homePanel #homeFooter{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,15rem),1fr));gap:var(--sc-space-xs);align-items:start;margin:0}
#dashboard #homePanel #homeFooter>details{margin:0;padding:0 var(--sc-space-md);min-width:0}
#dashboard #homePanel #homeFooter>details[open]{padding-bottom:var(--sc-space-sm)}
#dashboard #homePanel #homeFooter>details>summary{min-height:44px;overflow-wrap:anywhere}
#dashboard #meshStreamDiagnostics .mesh-stream-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,18rem),1fr));gap:var(--sc-space-sm);align-items:start}
#dashboard #meshStreamDiagnostics .mesh-stream-grid>details{margin:0;min-width:0}
#dashboard #meshStreamDiagnostics .mesh-stream-grid dd{overflow-wrap:anywhere}
"""

# Compact additional playback controls; expand only the disclosure in use.
LIVE_CSS += r"""
#dashboard #homePanel #playback>#livePlaybackExtras{
  display:flex;flex-wrap:wrap;align-items:flex-start;gap:var(--sc-space-xs);
  min-width:0;grid-column:1/-1;margin:var(--sc-space-xs) 0 0;
}
#dashboard #homePanel #playback #livePlaybackExtras>details{
  flex:1 1 10rem;min-width:0;max-width:100%;box-sizing:border-box;
  margin:0;padding:0 var(--sc-space-sm);border:var(--hair);
  border-radius:var(--sc-radius-sm);background:var(--card);
}
#dashboard #homePanel #playback #livePlaybackExtras>details[hidden]{display:none}
#dashboard #homePanel #playback #livePlaybackExtras>details[open]{
  flex:1 0 100%;padding-bottom:var(--sc-space-sm);
}
#dashboard #homePanel #playback #livePlaybackExtras>details>summary{
  min-height:44px;padding:var(--sc-space-xs) 0;align-content:center;
  font-size:.85rem;line-height:1.3;overflow-wrap:anywhere;cursor:pointer;
}
#dashboard #homePanel #playback #livePlaybackExtras>details:not([open]){gap:0}
#dashboard #homePanel #glance{margin:0}
#dashboard #homePanel #glance .glance-tile{padding:var(--sc-space-xs) var(--sc-space-sm)}
#dashboard #homePanel #homeFooter{
  display:flex;flex-wrap:wrap;align-items:flex-start;gap:var(--sc-space-xs);margin:0;
}
#dashboard #homePanel #homeFooter>details{
  flex:1 1 9rem;min-width:0;max-width:100%;padding:0 var(--sc-space-sm);
}
#dashboard #homePanel #homeFooter>details[open]{
  flex:1 0 100%;padding-bottom:var(--sc-space-sm);
}
#dashboard #homePanel #homeFooter>details>summary{
  min-height:44px;align-content:center;font-size:.85rem;line-height:1.3;
}
@media(max-width:480px){
  #dashboard #homePanel #playback #livePlaybackExtras>details:not([open]){flex-basis:8rem}
  #dashboard #homePanel #playback #livePlaybackExtras>#localPreview{flex-basis:100%}
}
@media(forced-colors:active){
  #dashboard #homePanel #playback #livePlaybackExtras>details{border-color:CanvasText}
}
"""
