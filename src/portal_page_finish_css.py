"""Final shared branding, queue workspace and update presentation layers."""

from portal_pane_identity_css import CSS as PANE_IDENTITY_CSS
from portal_page_queue_finish_css import CSS as QUEUE_FINISH_CSS

# Owner queue and update refinement (#4167); preserve pinned transfer rows.
CSS = """
#queuePanel #queue{gap:var(--sc-space-xs);border:0;margin:var(--sc-space-sm) 0}
#queuePanel #queue>.queue-item,#queuePanel #queue>.queue-item:first-child,#queuePanel #queue>.queue-item:last-child{border:var(--hair);border-radius:var(--sc-radius-sm);padding:var(--sc-space-sm) var(--sc-space-md);background:var(--input)}
#queuePanel #queue>.queue-item[aria-current="true"],#queuePanel #queue>.queue-item.now{border-color:var(--accent);border-left:3px solid var(--accent);background:color-mix(in srgb,var(--accent) 9%,var(--input))}
#queuePanel #queue>.queue-item.incoming{border-style:dashed}
#queuePanel #queue>.queue-item:not(.pinned):hover{border-color:var(--accent)}
/* A full 44px target: it spreads into the 6px gaps beside its 2.4rem column, so titles keep their width. */
#queuePanel [data-queue-id] .queue-position{cursor:grab;display:grid;place-items:center;align-content:center;min-height:44px;min-width:44px;color:var(--muted)}
#queuePanel [data-queue-id] .queue-position::before{content:"⠿";font-size:1.25rem;color:var(--accent);line-height:1}
#queuePanel [data-queue-id] .queue-position:active{cursor:grabbing}
#queuePanel #queue>.queue-item:not(.pinned) .queue-actions{max-width:none}
#queuePanel #queue>.queue-item:not(.pinned) .chip{justify-self:start}
#queuePanel .queue-actions button[data-queue-action="remove"]{color:var(--danger);border-color:var(--line)}
#queuePanel #queueFeedback{margin:var(--sc-space-xs) 0}
@container queue-pane (min-width:820px){#queuePanel #queue>.queue-item:not(.pinned){grid-template-columns:minmax(0,1fr) auto}#queuePanel #queue>.queue-item:not(.pinned) .queue-actions{max-width:none}}
@container queue-pane (max-width:819px){#queuePanel #queue>.queue-item:not(.pinned){grid-template-columns:minmax(0,1fr)}#queuePanel #queue>.queue-item:not(.pinned) .queue-actions{justify-content:flex-start;padding-left:0}}

#queuePanel .queue-add-meta{display:flex;align-items:baseline;justify-content:space-between;flex-wrap:wrap;gap:var(--sc-space-xs);min-width:0}
#queuePanel #queueCount{font-size:.82rem;font-weight:650;font-variant-numeric:tabular-nums}
#queuePanel #queueCount:empty{display:none}
#queuePanel:has(#queueHeading:focus-visible) #queue{outline:3px solid var(--focus);outline-offset:2px}
#queuePanel [data-queue-id]>div:first-child{grid-template-columns:44px 2.4rem minmax(0,1fr);column-gap:6px}
#queuePanel [data-queue-id]>div:first-child>strong,#queuePanel [data-queue-id]>div:first-child>.muted,#queuePanel [data-queue-id]>div:first-child>.chip{grid-column:3}
#queuePanel [data-queue-id] .queue-position{grid-column:2;grid-row:1/3;align-self:center;justify-self:center;margin:0;padding:2px 3px;background:none;font-weight:650;font-size:.8rem}
#queuePanel [data-queue-id]>div:first-child>strong{cursor:grab}
#queuePanel [data-queue-id]>div:first-child>strong:active{cursor:grabbing}
#queuePanel #queue>.queue-item[aria-current="true"] .queue-position{color:var(--accent)}
#queuePanel #queue>.queue-item:not(.pinned) .queue-actions{padding-left:calc(44px + 2.4rem + var(--sc-space-md))}
#queuePanel .queue-actions button[data-queue-action="play"]{background:var(--accent);color:var(--on-accent);border-color:transparent}
@container queue-pane (min-width:650px){#queuePanel #queue>.queue-item:not(.pinned) .queue-actions{padding-left:0}}
@container queue-pane (max-width:360px){#queuePanel #queue>.queue-item:not(.pinned) .queue-actions{padding-left:0}}
.update-status{border:0;border-radius:var(--sc-radius-sm);padding:5px 9px;margin:0 0 var(--sc-space-xs);background:var(--input);color:var(--muted);font-size:.78rem;line-height:1.45}
.update-status:not([hidden])::before{content:"";display:inline-block;width:7px;height:7px;margin-right:7px;vertical-align:1px;border-radius:50%;background:var(--accent)}
.update-status[data-tone=warn]::before,.update-status[data-tone=bad]::before{background:var(--warn)}
.update-status[data-tone=warn],.update-status[data-tone=bad]{color:var(--text)}
#updateNotice{position:fixed;top:calc(var(--bar-h) + var(--sc-space-sm));right:var(--sc-space-md);z-index:40;box-sizing:border-box;width:min(calc(100vw - 2*var(--sc-space-md)),22rem);margin:0;padding:var(--sc-space-md);background:var(--card);color:var(--text);border:1px solid var(--warn);border-radius:var(--sc-radius-md);box-shadow:0 8px 26px var(--shadow);font-size:.88rem}
#updateNotice[hidden]{display:none}
#updateNotice p{margin:var(--sc-space-xs) 0 var(--sc-space-sm)}
"""


# Canonical premium graphite finish; common to every room pane.
CSS += r"""
body{background-color:var(--bg);background-image:none}
header.app-bar{background:var(--bg);border-bottom:var(--hair);isolation:isolate;backdrop-filter:none;-webkit-backdrop-filter:none}
header.app-bar::after{display:none}
#appBar>.sc-cityscape{position:absolute;inset:0 0 0 auto;width:46%;height:100%;pointer-events:none;z-index:-1;opacity:.34;mask-image:linear-gradient(90deg,transparent,black 34%,black 84%,transparent)}
#appBar .brand .site-mark{background:var(--media-surface);box-shadow:none}
#appBar .brand h1{font-weight:800;letter-spacing:-.035em}
#appBar #barTransfers{border-radius:var(--sc-radius-sm);background:var(--card);box-shadow:none}
#appBar .home-btn{border-radius:var(--sc-radius-button);border:1px solid var(--entry-outline);background:linear-gradient(135deg,var(--button-glass-from),var(--button-glass-to));color:var(--button-glass-text);box-shadow:none;transition:filter 160ms ease,transform 160ms ease,box-shadow 160ms ease}
#appBar .home-btn:hover{border-color:var(--entry-outline);filter:brightness(1.07);box-shadow:0 0 10px color-mix(in srgb,var(--button-glow) 28%,transparent)}
#appBar .home-btn:focus-visible{outline:3px solid var(--button-focus);outline-offset:2px}
@media(prefers-contrast:more),(forced-colors:active),(prefers-reduced-transparency:reduce){
 #appBar .home-btn{background:var(--button-glass-from);box-shadow:none;filter:none}
 #appBar .home-btn:hover,#appBar .home-btn:active{filter:none;box-shadow:none}
}
@media(prefers-reduced-motion:reduce){#appBar .home-btn:active{transform:none}}
html[data-sc-reduce-motion] #appBar .home-btn:active{transform:none}
#dashboard nav{justify-self:stretch;width:100%;max-width:100%;border:var(--hair);border-radius:min(8px,var(--sc-radius-sm));padding:var(--sc-space-sm);gap:var(--sc-space-sm);background:var(--bg);overflow-x:auto;scrollbar-width:thin}
#dashboard nav a{flex:1 0 auto;justify-content:center;gap:var(--sc-space-sm);min-height:44px;padding-inline:var(--sc-space-md);font-size:1.075rem;font-weight:800;letter-spacing:-.015em;line-height:1.2;border:1px solid var(--nav-outline);border-radius:var(--sc-radius-button);background:var(--nav);color:var(--on-nav);box-shadow:0 0 3px var(--nav-outline),0 0 10px color-mix(in srgb,var(--button-glow) 28%,transparent)}
#dashboard nav .sc-nav-icon{width:1.12em;height:1.12em;flex:none}
#dashboard nav a:hover{background:var(--nav-hover);color:var(--on-nav);border-color:var(--nav-active)}
#dashboard nav a:focus-visible{outline:3px solid var(--button-focus);outline-offset:-3px}
#dashboard nav a[aria-current="page"]{background:var(--nav-selected);border-color:var(--nav-active);color:var(--nav-active);box-shadow:inset 0 -2px var(--nav-active),0 0 5px var(--nav-active),0 0 12px color-mix(in srgb,var(--button-glow) 40%,transparent)}
#dashboard>section,#login,.invite,#advancedPanel{border-radius:var(--sc-radius-sm);box-shadow:none}
/* issue 5492: the masthead blue frames every pane and marks its sections; --accent stays on actions and selections. */
:root{--pane-edge:color-mix(in srgb,var(--nav-outline) 58%,var(--line));--pane-rule:color-mix(in srgb,var(--info) 22%,var(--line));--pane-tint:color-mix(in srgb,var(--info) 6%,var(--card))}
#dashboard>section:not(#homePanel){background:linear-gradient(180deg,var(--pane-tint),var(--card) 9rem);border-color:var(--pane-edge);box-shadow:inset 0 2px var(--nav-outline)}
#dashboard>section>h2,#dashboard .room-heading h2,#findPanel .find-intro h2{font-size:1.4rem;font-weight:800;letter-spacing:-.028em;color:var(--info)}
#dashboard section h3{font-size:1.05rem;font-weight:750;color:var(--text)}
#dashboard>section section,#dashboard .room-card,#dashboard .home-action,#dashboard .glance-tile,#dashboard .queue-item{box-shadow:none}
#dashboard details.help>summary,#dashboard details.tech-details>summary{font-weight:750}
#dashboard #homePanel #playback,#dashboard #homePanel #quickCastCard{background-image:none;box-shadow:none}
#dashboard>section>.row>h2{color:var(--info)}
#dashboard #homePanel #playback{border-color:var(--pane-edge);border-top:2px solid var(--nav-outline)}
#dashboard>section:not(#homePanel) section,#queuePanel .contribute,#queuePanel #uploadCard,#queuePanel #linkAcquisition,#findPanel .find-source,#findPanel #findEmpty,.transfer-journey,.preference-map,#advancedPanel .settings-scope-list,#queuePanel .queue-transfer-summary{border-color:var(--pane-rule)}
#dashboard>section:not(#homePanel) section>h3:first-child{padding-left:var(--sc-space-sm);border-left:3px solid var(--nav-outline)}
#dashboard #homePanel #glance,#dashboard #homePanel .invite,#dashboard #homePanel #companionOffer,#dashboard #homePanel .home-grid>details,#dashboard #homePanel details.help:not(.np-fine,.np-more){border-color:var(--pane-rule)}
#dashboard #homePanel #glance .glance-tile{border-color:var(--pane-rule)}
#dashboard .empty{border-color:color-mix(in srgb,var(--nav-outline) 45%,var(--border));background:color-mix(in srgb,var(--info) 4%,transparent)}
#dashboard details.help>summary:hover,#dashboard details.tech-details>summary:hover{color:var(--info)}
#dashboard #homePanel #playback{border-radius:min(8px,var(--sc-radius-sm))}
#dashboard #homePanel #playback #title.big{font-weight:780;letter-spacing:-.035em}
#dashboard #homePanel #playback .np-overview{grid-template-columns:minmax(0,1fr) minmax(0,clamp(120px,32%,440px))}
#dashboard #homePanel #playback .np-overview:not(:has(#livePoster:not([hidden]),#nowArt:not([hidden]))){grid-template-columns:minmax(0,1fr)}
#dashboard #homePanel #playback .np-overview #livePoster,#dashboard #homePanel #playback .np-overview #nowArt{max-width:440px;max-height:248px}
#dashboard #homePanel #playback #quickCastCard .actions button,#dashboard #homePanel #playback #quickCastCard .actions a{font-weight:750;font-size:.9rem}
#livePoster[data-idle="true"] .lp-card>.sc-cityscape,#scBoot>.sc-cityscape{filter:none}
#livePoster[data-idle="true"] .lp-card::before{background:radial-gradient(ellipse at center,color-mix(in srgb,var(--scene-ink) 66%,transparent),transparent 95%)}
#playback #livePoster[data-idle="true"]{border-color:var(--header-line)}
#scBoot{font-family:var(--sc-font-family);background:var(--scene-bg);isolation:isolate}
#scBoot::before{background:radial-gradient(ellipse at 50% 44%,color-mix(in srgb,var(--scene-ink) 86%,transparent),transparent 76%)}
#scBoot>strong{font-weight:800;letter-spacing:-.04em}
#scBoot>span{font-weight:500;font-size:clamp(.92rem,2vw,1.15rem)}
#scBoot .sc-boot-track{height:3px;border-radius:2px}
#scBoot .sc-boot-track i{background:linear-gradient(90deg,transparent,var(--scene-accent),transparent)}
@media(prefers-color-scheme:light){#appBar>.sc-cityscape{display:none}}
@media(max-width:760px){#appBar>.sc-cityscape{display:none}#dashboard nav a{font-size:1rem;padding-inline:var(--sc-space-md)}}
@media(max-width:480px){
 #dashboard #homePanel #playback .np-overview{grid-template-columns:minmax(0,1fr) minmax(0,clamp(88px,29%,112px))}
 #dashboard #homePanel #playback .np-overview:not(:has(#livePoster:not([hidden]),#nowArt:not([hidden]))){grid-template-columns:minmax(0,1fr)}
 #dashboard #homePanel #playback .np-overview #livePoster,#dashboard #homePanel #playback .np-overview #nowArt{max-width:112px}
}
@media(prefers-contrast:more),(forced-colors:active){
 #appBar>.sc-cityscape,#scBoot::before,#livePoster[data-idle="true"] .lp-card::before{display:none}
 #dashboard nav a{border-color:var(--text);box-shadow:none}
 #dashboard>section:not(#homePanel),#dashboard #homePanel #playback{background:var(--card);border-color:var(--text);box-shadow:none}
 #dashboard>section:not(#homePanel) section>h3:first-child{border-left-color:var(--text)}
 #dashboard nav a[aria-current="page"]{border:2px solid var(--nav-active);color:var(--text);box-shadow:none}
 #scBoot .sc-boot-track i{background:var(--scene-accent)}
}
"""


# One joined-room workspace; login retains its existing narrower layout.
CSS += r"""
@media(min-width:1100px){
  main:has(#dashboard:not([hidden])){width:100%;max-width:none;padding-inline:clamp(var(--sc-space-md),2vw,28px)}
}
#dashboard{min-width:0}
/* Queue workspace: one management bar and one contribution surface. */
#queuePanel .queue-management,#queuePanel .queue-contribution{min-width:0;border:var(--hair);border-radius:var(--sc-radius-sm);background:var(--input);padding:var(--sc-space-md);margin:var(--sc-space-sm) 0}
#queuePanel .queue-management-row{display:flex;flex-wrap:wrap;align-items:center;gap:var(--sc-space-sm);justify-content:space-between}
#queuePanel .queue-management .queue-toolbar{flex:1 1 auto;min-width:0;margin:0;padding:0;gap:var(--sc-space-xs)}
#queuePanel .queue-management #queueSelectionCount{flex:0 1 auto;margin-right:var(--sc-space-sm)}
#queuePanel .queue-management .quick-links{margin:0;min-width:0}
#queuePanel .queue-management #queueFeedback{margin:var(--sc-space-xs) 0 0;overflow-wrap:anywhere}
/* Keep the live region mounted for assistive technology, with no idle visual footprint. */
#queuePanel #queueFeedback:empty{position:absolute;width:1px;height:1px;min-height:0;margin:0;padding:0;overflow:hidden;clip-path:inset(50%);white-space:nowrap}
#queuePanel .queue-contribution>#uploadCard,#queuePanel .queue-contribution>.queue-transfer-summary{min-width:0;margin:0;padding:var(--sc-space-sm) 0;border:0;border-radius:0;background:transparent;box-shadow:none}
#queuePanel .queue-contribution>#uploadCard,#queuePanel .queue-contribution>.queue-transfer-summary{border-top:var(--hair)}
#queuePanel .queue-contribution>.queue-transfer-summary{padding-bottom:0}
#queuePanel .queue-contribution .transfer-journey{border:0;border-top:var(--hair);border-radius:0;background:transparent;padding:var(--sc-space-sm) 0;margin:var(--sc-space-sm) 0}
@media(max-width:560px){
  #queuePanel .queue-management-row{align-items:flex-start}
  #queuePanel .queue-management #queueSelectionCount{flex:1 1 100%}
}
"""

# Adaptive detailed queue: one main transfer surface, no extra polling.
CSS += r"""
#queuePanel #queue>.queue-item{min-width:0;margin:2px;border:var(--hair);border-radius:var(--sc-radius-sm);background:var(--input)}
#queuePanel #queue>.queue-item[data-expanded="true"]{border-left:3px solid var(--accent);background:color-mix(in srgb,var(--accent) 5%,var(--input))}
#queuePanel #queue>.queue-item>.queue-row-inspect{grid-column:1/-1;min-width:0;display:none;grid-template-rows:0fr;opacity:0;visibility:hidden}
#queuePanel #queue>.queue-item[data-expanded="true"]>.queue-row-inspect,#queuePanel #queue:not([data-dragging="true"])>.queue-item:hover>.queue-row-inspect,#queuePanel #queue:not([data-dragging="true"])>.queue-item:focus-within:not([data-pointer])>.queue-row-inspect{display:grid;grid-template-rows:1fr;opacity:1;visibility:visible}
#queuePanel #queue[data-dragging="true"]>.queue-item>.queue-row-inspect{transition:none}
#queuePanel .queue-facts{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,8.5rem),1fr));gap:var(--sc-space-sm);margin:0;min-height:0;overflow:hidden}
#queuePanel .queue-facts>div{min-width:0;border-top:var(--hair);padding:var(--sc-space-xs) 0;overflow-wrap:anywhere}
#queuePanel .queue-facts dt{color:var(--muted);font-size:.75rem;font-weight:600}
@media(prefers-color-scheme:light){#queuePanel .queue-facts dt{color:var(--text)}}
#queuePanel .queue-facts dd{margin:0;font-size:.88rem;font-weight:650;font-variant-numeric:tabular-nums}
#queuePanel #queue>.queue-item.pinned progress{height:6px;margin:0}
#queuePanel #queue>.queue-item:focus-visible{outline:2px solid var(--focus)}
#queuePanel #linkJobs>li:is([data-link-job-stage="pending"],[data-link-job-stage="resolving"],[data-link-job-stage="downloading"],[data-link-job-stage="verifying"],[data-link-job-stage="queueing"]){display:none}
@media(max-width:560px){#queuePanel .queue-facts{grid-template-columns:repeat(2,minmax(0,1fr))}}
@media(prefers-reduced-motion:reduce){#queuePanel #queue>.queue-item>.queue-row-inspect{transition:none}}
"""


# Adaptive Live canvas and source timeline (#4412); last in the cascade.
CSS += r"""
#dashboard #homePanel #playback .np-overview:has(#livePoster[data-idle="true"]:not([hidden])){grid-template-columns:minmax(0,1fr) minmax(0,45%);align-items:stretch}
#dashboard #homePanel #playback .np-overview #livePoster[data-idle="true"]{width:100%;max-width:none;max-height:none;aspect-ratio:16/9;justify-self:stretch;margin:0;container-type:inline-size}
#playback .np-description{align-self:stretch;display:flex;flex-direction:column;justify-content:center;padding:var(--sc-space-md);border:var(--hair);border-color:color-mix(in srgb,var(--nav-outline) 55%,var(--line));border-radius:var(--sc-radius-sm);background:linear-gradient(135deg,color-mix(in srgb,var(--nav-selected) 35%,var(--card)),var(--input));overflow:hidden}
#playback .np-description .np-brand{opacity:.26;mask-image:linear-gradient(100deg,transparent 5%,currentColor 72%);border-radius:inherit}
#playback .np-description .np-brand-mark{right:6%;top:10%;bottom:auto;opacity:.42}
@media(prefers-contrast:more),(forced-colors:active){#playback .np-description{background:var(--card);border-color:var(--text)}#playback .np-description .np-brand{display:none}}
#livePoster[data-idle="true"] .lp-brand-mark{width:clamp(44px,17cqi,96px)}
#livePoster[data-idle="true"] .lp-card strong{font-size:clamp(1.05rem,5cqi,2.1rem);font-weight:800;letter-spacing:-.04em}
#livePoster[data-idle="true"] .lp-card span{font-size:clamp(.75rem,2.7cqi,.95rem)}
@media(max-width:640px){#dashboard #homePanel #playback .np-overview:has(#livePoster[data-idle="true"]:not([hidden])){grid-template-columns:minmax(0,1fr)}}
@media(prefers-reduced-motion:no-preference) and (prefers-contrast:no-preference) and (forced-colors:none){
  #livePoster[data-idle="true"] .lp-card>.sc-cityscape{animation:sc-idle-drift 16s ease-in-out 3 alternate;transform-origin:55% 55%}
  #livePoster[data-idle="true"] .lp-brand-mark{animation:sc-idle-mark 8s ease-in-out 6 alternate}
}
@keyframes sc-idle-drift{from{transform:scale(1.04)}to{transform:scale(1.13) translateX(-1.5%)}}
@keyframes sc-idle-mark{from{transform:scale(1)}to{transform:scale(1.035)}}
#playback .np-time-labels{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1fr) minmax(0,1fr);gap:var(--sc-space-sm);align-items:start}
#playback .np-time-labels>span{min-width:0;display:grid;gap:2px;overflow-wrap:anywhere}
#playback .np-time-labels>span:nth-child(2){text-align:center}
#playback .np-time-labels>span:last-child{text-align:right}
#playback .np-time-labels small{font-size:.72rem;color:var(--muted);font-weight:600}
#playback #elapsed,#playback #duration,#playback #timelineStart{font-size:clamp(.9rem,2vw,1.12rem);font-weight:750;color:var(--text);font-variant-numeric:tabular-nums}
#playback #progress{height:10px;margin:var(--sc-space-md) 0 var(--sc-space-sm)}
@media(forced-colors:none){
  #playback #seek{appearance:none;-webkit-appearance:none;width:100%;cursor:pointer;min-height:44px;touch-action:none}
  #playback #seek::-webkit-slider-runnable-track{height:8px;border-radius:4px;background:linear-gradient(to right,var(--accent) 0 var(--sc-seek-fill,0%),var(--border) var(--sc-seek-fill,0%) 100%)}
  #playback #seek::-webkit-slider-thumb{-webkit-appearance:none;width:20px;height:20px;margin-top:-6px;border:2px solid var(--text);border-radius:50%;background:var(--accent)}
  #playback #seek::-moz-range-track{height:8px;border-radius:4px;background:var(--border)}
  #playback #seek::-moz-range-progress{height:8px;border-radius:4px;background:var(--accent)}
  #playback #seek::-moz-range-thumb{width:16px;height:16px;border:2px solid var(--text);border-radius:50%;background:var(--accent)}
  #playback #progress[value]::-webkit-progress-value{border-right:3px solid var(--text)}
  #playback #progress[value]::-moz-progress-bar{border-right:3px solid var(--text)}
}
"""


# Keep the external preview compact; the generic cinematic finish must not
# override this more specific Live layout. A title card is art's fallback,
# not an empty/error panel. Decorative layers never cover a decoded frame.
CSS += r"""
#dashboard #homePanel #playback .np-overview:has(#livePoster[data-external="true"]:not([hidden]),#nowArt:not([hidden])){grid-template-columns:minmax(0,1fr) minmax(0,clamp(88px,24%,184px))}
#dashboard #homePanel #playback .np-overview #livePoster[data-external="true"],#dashboard #homePanel #playback .np-overview #nowArt{max-width:184px;max-height:103.5px;aspect-ratio:16/9}
#livePoster[data-kind="placeholder"]:not([data-idle="true"]) .lp-card{isolation:isolate;overflow:hidden;gap:2px;padding:var(--sc-space-xs)}
#livePoster[data-kind="placeholder"]:not([data-idle="true"]) .lp-card>.sc-cityscape{display:block;position:absolute;inset:0;width:100%;height:100%;z-index:-2;opacity:.22;pointer-events:none}
#livePoster[data-kind="placeholder"]:not([data-idle="true"]) .lp-brand-mark{display:block;position:absolute;bottom:4px;right:4px;width:22%;opacity:.16;z-index:-1;pointer-events:none}
#livePoster[data-kind="placeholder"]:not([data-idle="true"]) .lp-card strong{font-size:clamp(.68rem,1.1vw,1rem);line-height:1.15;display:-webkit-box;-webkit-box-orient:vertical;-webkit-line-clamp:2;overflow:hidden}
#livePoster[data-kind="placeholder"]:not([data-idle="true"]) .lp-card span{font-size:.66rem;line-height:1.15}
@media(max-width:480px){
 #dashboard #homePanel #playback .np-overview:has(#livePoster[data-external="true"]:not([hidden]),#nowArt:not([hidden])){grid-template-columns:minmax(0,1fr) minmax(0,clamp(88px,29%,112px))}
 #dashboard #homePanel #playback .np-overview #livePoster[data-external="true"],#dashboard #homePanel #playback .np-overview #nowArt{max-width:112px;max-height:63px}
 #dashboard #homePanel #playback .np-overview:has(#livePoster[data-external="false"][data-idle="false"]:not([hidden])){grid-template-columns:minmax(0,1fr)}
 #dashboard #homePanel #playback .np-overview #livePoster[data-external="false"][data-idle="false"]{width:min(100%,240px);max-width:240px;max-height:135px;justify-self:start}
}
/* External media without artwork (issue 5498): the SmoothCast logo, not a repeat of the title beside it.
   The title and note stay in the DOM for assistive technology; "Finding artwork" stays visible. */
@media(prefers-contrast:no-preference) and (forced-colors:none){
 #livePoster[data-kind="placeholder"][data-external="true"] .lp-brand-mark{position:relative;inset:auto;z-index:1;width:clamp(40px,30%,112px);opacity:1;filter:drop-shadow(0 6px 18px rgba(0,0,0,.45))}
 #livePoster[data-kind="placeholder"][data-external="true"] .lp-card{gap:6px}
 #livePoster[data-kind="placeholder"][data-external="true"] .lp-card strong,#livePoster[data-kind="placeholder"][data-external="true"]:not([data-pending="true"]) .lp-card span{position:absolute;width:1px;height:1px;margin:-1px;padding:0;overflow:hidden;clip-path:inset(50%);white-space:nowrap}
}
@media(prefers-contrast:more),(forced-colors:active){#livePoster[data-kind="placeholder"]:not([data-idle="true"]) .lp-card>.sc-cityscape,#livePoster[data-kind="placeholder"]:not([data-idle="true"]) .lp-brand-mark{display:none}}
"""


CSS += r"""
/* Cached Live and its first authoritative status occupy the same heading row.
   At narrow widths the longer stale status wraps; reserve that space for both
   states, rather than pushing the timeline and transport down on every refresh. */
@media(max-width:480px){
  #playback .room-heading{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1.65fr);align-items:center}
  #playback #state{justify-self:end;min-width:0;min-block-size:calc(2.6em + 2 * var(--sc-space-xs));line-height:1.3;display:flex;align-items:center;justify-content:flex-end;text-align:right;overflow-wrap:anywhere}
}
"""


# Active media preview leads the card (#4155); retain the later adaptive idle canvas.
CSS += r"""
#dashboard #homePanel #playback .np-overview:has(#livePoster[data-idle="false"]:not([hidden]),#nowArt:not([hidden])){grid-template-columns:minmax(0,1fr);justify-items:center;gap:var(--sc-space-sm)}
#dashboard #homePanel #playback .np-overview #livePoster[data-idle="false"],#dashboard #homePanel #playback .np-overview #nowArt{order:-1;width:min(100%,360px);max-width:360px;max-height:none;aspect-ratio:16/9;height:auto;margin:0 auto;justify-self:center;object-fit:contain}
#dashboard #homePanel #playback .np-overview:has(#livePoster[data-idle="false"]:not([hidden]),#nowArt:not([hidden]))>.np-description{width:100%;text-align:center;min-width:0;box-sizing:border-box}
@media(max-width:480px){
 #dashboard #homePanel #playback .np-overview #livePoster[data-idle="false"],#dashboard #homePanel #playback .np-overview #nowArt{width:min(100%,240px);max-width:240px}
}
/* issue 4155: short wide windows keep the centred lead small enough for Play to stay on screen. */
@media(min-width:768px) and (max-height:880px){
 #dashboard #homePanel #playback .np-overview #livePoster[data-idle="false"],#dashboard #homePanel #playback .np-overview #nowArt{width:min(100%,240px);max-width:240px}
}
"""


# Owner: one compact contribution workspace above the Queue, not a second bottom card.
CSS += r"""
#queuePanel #queueContribution{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1fr);gap:0 var(--sc-space-md);padding:0 0 var(--sc-space-sm);margin:0 0 var(--sc-space-sm);border:0;border-bottom:var(--hair);background:transparent;min-width:0}
#queuePanel #queueContribution>#uploadCard{grid-column:1/-1;display:grid;grid-template-columns:minmax(0,1fr) auto;align-items:center;gap:var(--sc-space-xs) var(--sc-space-md);padding:var(--sc-space-xs) 0;margin:0;border:0;min-width:0}
#queuePanel #uploadCard>#videoFile{grid-column:1;width:100%;min-width:0}
#queuePanel #uploadCard>#musicFolderImport{grid-column:2;min-width:0}
#queuePanel #uploadCard>#musicFolderImport:has(#musicOrderReview:not([hidden])){grid-column:1/-1}
#queuePanel #uploadCard>#uploadSelectionHint,#queuePanel #uploadCard>#uploadSelectionSummary,#queuePanel #uploadCard>#uploadStatus,#queuePanel #uploadCard>#queueTransferDiagnostics{grid-column:1/-1;margin:0;min-width:0}
#queuePanel #uploadCard>#uploadStatus:empty{display:none}
#queuePanel #uploadCard>.toggle{grid-column:1;margin:0;min-width:0}
#queuePanel #uploadCard>.actions{grid-column:2;margin:0;display:flex;flex-wrap:wrap;gap:var(--sc-space-xs);justify-content:flex-end;min-width:0}
#queuePanel #uploadCard>.actions>button{flex:0 1 auto;min-height:44px;width:auto;max-width:100%;white-space:normal}
#queuePanel #queueTransferDiagnostics,#queuePanel #queueAddToolbar #queueHelp{margin:0;padding:0;min-width:0;border:0;background:transparent;box-shadow:none}
#queuePanel #queueTransferDiagnostics>summary,#queuePanel #queueContribution>details>summary{min-height:44px;align-content:center;font-size:.85rem;color:var(--muted)}
#queuePanel #queueContribution details summary{min-height:44px;align-content:center;overflow-wrap:anywhere}
#queuePanel #queueContribution :is(p,dd,li,summary,button){min-width:0;overflow-wrap:anywhere}
#queuePanel #queueHelp #musicFolderPick{min-height:44px;max-width:100%;white-space:normal}
#queuePanel #queueContribution #transferEvents{max-width:100%;overflow:auto}
#queuePanel #queueContribution>details[open],#queuePanel #queueContribution>.queue-transfer-summary{grid-column:1/-1}
@media(max-width:640px){
 #queuePanel #queueContribution,#queuePanel #queueContribution>#uploadCard{grid-template-columns:minmax(0,1fr)}
 #queuePanel #uploadCard>#musicFolderImport,#queuePanel #uploadCard>.actions{grid-column:1/-1}
 #queuePanel #uploadCard>.actions{justify-content:flex-start}
 #queuePanel #uploadCard>.actions>button{flex:1 1 auto}
}
"""

# Owner: hide idle file review; keep the queue visually dominant (#4995).
CSS += r"""
#queuePanel #queueContribution{grid-template-columns:repeat(3,minmax(0,1fr));gap:0 var(--sc-space-sm);padding-bottom:var(--sc-space-xs);margin-bottom:var(--sc-space-md)}
#queuePanel #queueContribution>#uploadCard[data-review="idle"]{grid-column:auto;display:block;padding:0}
#queuePanel #uploadCard[data-review="idle"]>:is(#videoFile,#uploadSelectionHint,#uploadSelectionSummary,.toggle,.actions){display:none}
#queuePanel #uploadCard[data-review="idle"]:has(#queueTransferDiagnostics[open]),#queuePanel #uploadCard[data-review="idle"]:has(#uploadStatus:not(:empty)){grid-column:1/-1}
#queuePanel #queueContribution>#uploadCard[data-review="active"]{grid-template-columns:minmax(0,1fr) auto;border:var(--hair);border-radius:var(--sc-radius-sm);padding:var(--sc-space-sm);margin:var(--sc-space-xs) 0}
#queuePanel #uploadCard[data-review="active"]>#videoFile{grid-column:1/-1}
#queuePanel #uploadCard[data-review="active"]>#uploadSelectionSummary{font-weight:650;color:var(--text)}
#queuePanel #uploadCard[data-review="active"]>.toggle{align-self:center}
#queuePanel #uploadCard>.toggle .field-hint{font-weight:400}
#queuePanel #queue{min-width:0}
#queuePanel #linkForm>label[for="linkInput"]{grid-column:1/-1;margin:0}
#queuePanel #linkForm>#linkInput{grid-column:1/-1;min-width:0;margin:0}
#queuePanel #linkForm>.toggle{margin:0;min-width:0}
#queuePanel #linkForm>#linkSubmit{width:auto;min-height:44px;margin:0}
#queuePanel #queueHelp #musicFolderImport{margin:var(--sc-space-xs) 0;min-width:0}
/* Queue help takes one compact action slot until the user expands it. */
#queuePanel #queueAddToolbar #queueHelp{flex:0 0 auto;max-width:100%;box-sizing:border-box}
#queuePanel #queueAddToolbar #queueHelp>summary{display:flex;justify-content:center;width:max-content;min-width:44px;min-height:44px;box-sizing:border-box;padding:0 var(--sc-space-sm);border:var(--hair);border-radius:var(--sc-radius-sm);background:var(--card);font-size:.8rem;line-height:1.25;color:var(--text)}
#queuePanel #queueAddToolbar #queueHelp>summary:focus-visible{outline:3px solid var(--focus);outline-offset:2px}
#queuePanel #queueAddToolbar #queueHelp[open]{flex-basis:100%}
#queuePanel #queueAddToolbar #queueHelp>.help-body{max-width:100%;box-sizing:border-box;overflow-wrap:anywhere}
#queuePanel #queueContribution:not(:has(>#uploadCard:not([hidden]))){margin:0;padding:0;border:0}
@media(max-width:640px){
 #queuePanel #queueContribution{grid-template-columns:minmax(0,1fr) minmax(0,1fr)}
 #queuePanel #queueContribution>#uploadCard[data-review="active"]{grid-template-columns:minmax(0,1fr)}
 #queuePanel #queueContribution>#uploadCard[data-review="idle"]{grid-column:auto}
 #queuePanel #queueContribution>#uploadCard[data-review="idle"]:has(#queueTransferDiagnostics[open]),#queuePanel #queueContribution>#uploadCard[data-review="idle"]:has(#uploadStatus:not(:empty)){grid-column:1/-1}
 #queuePanel #uploadCard[data-review="active"]>.actions{grid-column:1/-1}
 #queuePanel #linkForm>#linkSubmit{width:100%}
}
"""


# Rich media identity: actual portrait cover art can sit beside the description.
# Landscape artwork, video frames and the branded fallback retain their 16:9 layout.
CSS += r"""
#dashboard #homePanel #playback #title.big{font-weight:800;overflow-wrap:anywhere}
#playback #nowSummary{font-size:.86rem;color:var(--muted);font-weight:600;margin:var(--sc-space-xs) 0;overflow-wrap:anywhere}
#playback #nowTech{display:flex;flex-wrap:wrap;justify-content:center;gap:var(--sc-space-xs);margin:var(--sc-space-xs) 0;letter-spacing:0}
#playback #nowTech>span{border:var(--hair);border-color:var(--nav-outline);border-radius:var(--sc-radius-sm);padding:2px 6px;color:var(--text);background:var(--input);font-size:.72rem;font-weight:650}
#playback #nowSummary[hidden],#playback #nowTech[hidden]{display:none}
#playback #nowFilename{font-size:.7rem;color:var(--muted);opacity:1}
#dashboard #homePanel #playback .np-overview:has(#livePoster[data-kind="art"][data-portrait="true"][data-idle="false"]:not([hidden])){grid-template-columns:minmax(0,clamp(84px,29%,160px)) minmax(0,1fr);align-items:center;justify-items:stretch}
#dashboard #homePanel #playback .np-overview #livePoster[data-kind="art"][data-portrait="true"][data-idle="false"]{width:100%;max-width:160px;aspect-ratio:2/3;max-height:none;margin:0;justify-self:start}
#dashboard #homePanel #playback .np-overview:has(#livePoster[data-kind="art"][data-portrait="true"][data-idle="false"]:not([hidden]))>.np-description{text-align:left;padding:var(--sc-space-sm)}
#playback .np-overview:has(#livePoster[data-kind="art"][data-portrait="true"]) #nowTech{justify-content:flex-start}
@media(forced-colors:active){#playback #nowTech>span{border-color:CanvasText;background:Canvas;color:CanvasText}}
"""

# Stronger owner-approved masthead (#5138). Keep the shared emblem and
# semantic controls; only the room header receives the brighter treatment.
CSS += r"""
#appBar{background:linear-gradient(100deg,color-mix(in srgb,var(--info) 15%,var(--bg)),var(--bg) 55%);border-bottom:2px solid color-mix(in srgb,var(--info) 65%,var(--header-line))}
#appBar .brand{--masthead-brand-gap:var(--sc-space-md);gap:var(--masthead-brand-gap)}
#appBar .brand .site-mark{display:grid;width:58px;height:58px;border-radius:var(--sc-radius-sm);background:linear-gradient(145deg,var(--brand-mark-from),var(--brand-mark-to) 70%);border:1px solid var(--brand-mark-edge);box-shadow:inset 0 0 14px var(--brand-mark-glow)}
#appBar .brand .site-mark svg{width:46px;height:46px}
#appBar .brand h1{color:var(--info);font-size:clamp(1.65rem,2.6vw,2.05rem);font-weight:850;letter-spacing:-.045em;line-height:1.06}
#appBar .brand .sc-version{font-size:.78rem;font-weight:650;line-height:1.25;color:var(--muted)}
#appBar .brand .site-mark:focus-visible{outline:2px solid var(--focus);outline-offset:2px}
@media(max-width:760px){
 #appBar{gap:var(--sc-space-sm)}
 #appBar .brand{--masthead-brand-gap:var(--sc-space-sm)}
 #appBar .brand .site-mark{width:46px;height:46px}
 #appBar .brand .site-mark svg{width:36px;height:36px}
 #appBar .brand h1{font-size:1.28rem}
 #appBar .brand .sc-version{font-size:.72rem}
 #appBar .home-btn{min-height:44px;width:44px;padding:0;justify-content:center}
 #appBar .home-btn span{position:absolute;width:1px;height:1px;overflow:hidden;clip-path:inset(50%)}
 #appBar #barTransfers{max-width:calc(50% - 4px);min-width:0}
 /* A second row only while status controls need space; sticky navigation
    uses the same --bar-h and therefore never overlaps the taller header. */
 #appBar:has(#updateBtn:not([hidden]),#barTransfers:not([hidden])){flex-wrap:wrap;align-content:center;row-gap:4px}
 #appBar:has(#updateBtn:not([hidden]),#barTransfers:not([hidden])) .brand{flex:1 1 calc(100% - 56px);margin-right:0}
 #appBar:has(#updateBtn:not([hidden]),#barTransfers:not([hidden])) .bar-now{display:none}
 #appBar:has(#updateBtn:not([hidden]),#barTransfers:not([hidden])) #barTransfers{order:4}
 #appBar:has(#updateBtn:not([hidden]),#barTransfers:not([hidden])) #updateBtn{order:5}
}
@media(max-width:360px){
 #appBar .brand{--masthead-brand-gap:6px}
 #appBar .brand h1{font-size:1.15rem}
 #appBar .brand .site-mark{width:44px;height:44px}
 #appBar .brand .site-mark svg{width:34px;height:34px}
}
@media(prefers-contrast:more),(forced-colors:active){
 #appBar{background:var(--bg);border-color:var(--text)}
 #appBar .brand h1{color:var(--text)}
 #appBar .brand .site-mark{background:var(--card);border-color:var(--text);box-shadow:none}
 #appBar .brand .site-mark svg g{stroke:var(--text)}
}
@media(prefers-reduced-motion:reduce){#appBar .brand .site-mark{transition:none}#appBar .brand .site-mark:hover{transform:none}}
"""

# Shared, opt-in invitation controls (#5874). The scoped alternative overrides
# legacy quick-cast selectors; new panes need only data-entry-action="true".
CSS += r"""
#dashboard :is([data-entry-action], #homePanel #playback #quickCastCard .actions > [data-entry-action]),#localFileRecovery [data-entry-action]{
  display:inline-flex;align-items:center;justify-content:center;min-height:44px;
  padding:var(--sc-space-sm) var(--sc-space-md);text-align:center;text-decoration:none;
  background:linear-gradient(135deg,var(--entry-fill),var(--entry-fill-end));
  color:var(--entry-text);border:2px solid var(--entry-outline);
  border-radius:var(--sc-radius-button);font-weight:800;font-size:1.0625rem;line-height:1.15;
  white-space:normal;overflow-wrap:anywhere;
  box-shadow:0 0 0 1px color-mix(in srgb,var(--button-glow) 45%,transparent),
             0 0 14px 1px color-mix(in srgb,var(--button-glow) 55%,transparent);
  cursor:pointer;transition:filter 160ms ease,transform 160ms ease,box-shadow 160ms ease;
}
#dashboard :is([data-entry-action], #homePanel #playback #quickCastCard .actions > [data-entry-action]):hover:not(:disabled):not([aria-disabled="true"]),#localFileRecovery [data-entry-action]:hover:not(:disabled):not([aria-disabled="true"]){
  filter:brightness(1.07);border-color:var(--entry-outline);
  box-shadow:0 0 20px 2px color-mix(in srgb,var(--button-glow) 70%,transparent);
}
#dashboard :is([data-entry-action], #homePanel #playback #quickCastCard .actions > [data-entry-action]):active:not(:disabled):not([aria-disabled="true"]),#localFileRecovery [data-entry-action]:active:not(:disabled):not([aria-disabled="true"]){transform:scale(.99);filter:brightness(.98)}
@media(prefers-reduced-motion:reduce){
 #dashboard :is([data-entry-action], #homePanel #playback #quickCastCard .actions > [data-entry-action]):active:not(:disabled):not([aria-disabled="true"]),#localFileRecovery [data-entry-action]:active:not(:disabled):not([aria-disabled="true"]){transform:none}
}
html[data-sc-reduce-motion] #dashboard :is([data-entry-action], #homePanel #playback #quickCastCard .actions > [data-entry-action]):active:not(:disabled):not([aria-disabled="true"]),html[data-sc-reduce-motion] #localFileRecovery [data-entry-action]:active:not(:disabled):not([aria-disabled="true"]){transform:none}
/* Explicitly preserve hidden host-only entry controls despite inline-flex styling. */
#dashboard :is([data-entry-action], #homePanel #playback #quickCastCard .actions > [data-entry-action])[hidden],#localFileRecovery [data-entry-action][hidden]{display:none}
#dashboard :is([data-entry-action], #homePanel #playback #quickCastCard .actions > [data-entry-action]):focus-visible,#localFileRecovery [data-entry-action]:focus-visible{
  outline:3px solid var(--entry-ring,var(--button-focus));outline-offset:2px;
}
#dashboard :is([data-entry-action], #homePanel #playback #quickCastCard .actions > [data-entry-action]):is(:disabled,[aria-disabled="true"]):not([data-entry-paint="persistent"]),#localFileRecovery [data-entry-action]:is(:disabled,[aria-disabled="true"]):not([data-entry-paint="persistent"]){
  background:var(--button-disabled);color:var(--button-disabled-text);
  box-shadow:0 0 9px color-mix(in srgb,var(--button-glow) 30%,transparent);opacity:1;cursor:default;filter:none;
}
/* Persistent primary paint is independent of command availability. Native
   disabled/ARIA semantics and the shared hover/active fences still apply.
   No duplicated colour, border, radius or glow declarations. */
#dashboard :is([data-entry-action], #homePanel #playback #quickCastCard .actions > [data-entry-action])[data-entry-paint="persistent"]:is(:disabled,[aria-disabled="true"]),#localFileRecovery [data-entry-action][data-entry-paint="persistent"]:is(:disabled,[aria-disabled="true"]){
  opacity:1;cursor:default;filter:none;transform:none;
}
@media(prefers-contrast:more),(forced-colors:active),(prefers-reduced-transparency:reduce){
  #dashboard :is([data-entry-action], #homePanel #playback #quickCastCard .actions > [data-entry-action]),#localFileRecovery [data-entry-action]{
    background:var(--entry-fill);box-shadow:none;
  }
  #dashboard :is([data-entry-action], #homePanel #playback #quickCastCard .actions > [data-entry-action]):hover:not(:disabled):not([aria-disabled="true"]),#localFileRecovery [data-entry-action]:hover:not(:disabled):not([aria-disabled="true"]){
    box-shadow:none;filter:none;
  }
  #dashboard :is([data-entry-action], #homePanel #playback #quickCastCard .actions > [data-entry-action]):active:not(:disabled):not([aria-disabled="true"]),#localFileRecovery [data-entry-action]:active:not(:disabled):not([aria-disabled="true"]){filter:none;box-shadow:none}
  #dashboard :is([data-entry-action], #homePanel #playback #quickCastCard .actions > [data-entry-action]):is(:disabled,[aria-disabled="true"]):not([data-entry-paint="persistent"]),#localFileRecovery [data-entry-action]:is(:disabled,[aria-disabled="true"]):not([data-entry-paint="persistent"]){
    background:var(--button-disabled);color:var(--button-disabled-text);box-shadow:none;
  }
}
"""


# Owner typography: +25% over the original .85rem/.8rem sizes, extra bold.
# Compact desktop entry row (#5924): retain wrapping and 44px targets.
CSS += r"""
#dashboard #homePanel #playback #quickCastCard .actions > [data-entry-action]{
  box-sizing:border-box;min-height:44px;padding:0 var(--sc-space-xs);
  font-size:1rem;line-height:1.1;white-space:normal;text-wrap:balance;
}
@media(max-width:480px){
 #dashboard :is([data-entry-action], #homePanel #playback #quickCastCard .actions > [data-entry-action]),#localFileRecovery [data-entry-action]{font-size:1rem;line-height:1.1}
}
"""

# Compact Find actions: shared Signature Sweep for SmartFind.
CSS += r"""
#dashboard #findPanel .find-source{padding:0;border:0;background:transparent;box-shadow:none;min-width:0}
#dashboard #findPanel .find-source button{width:100%;min-height:44px;padding-inline:var(--sc-space-xs);white-space:normal;overflow-wrap:anywhere}
#dashboard #findPanel .find-source p{overflow-wrap:anywhere}
#dashboard #findPanel .find-field{display:flex;align-items:center;gap:var(--sc-space-xs);position:relative;padding:var(--sc-space-xs);padding-inline-start:var(--sc-space-sm);background:var(--card);border:1px solid var(--entry-outline);border-radius:var(--sc-radius-md)}
#dashboard #findPanel .find-field:focus-within{border-color:var(--accent)}
#dashboard #findPanel #findInput{flex:1 1 0;min-width:0;min-height:44px;border:0;background:transparent;box-shadow:none}
#dashboard #findPanel #findInput::-webkit-search-cancel-button{display:none}
#dashboard #findPanel .find-icon{flex:none;display:inline-grid;place-items:center;width:44px;min-width:44px;min-height:44px;padding:0;border:0;background:transparent;color:var(--muted);box-shadow:none}
#dashboard #findPanel .find-icon:hover,#dashboard #findPanel .find-icon[aria-expanded="true"]{color:var(--text)}
#dashboard #findPanel .find-icon[hidden]{display:none}
#dashboard #findPanel #findSubmit{flex:none;min-height:44px;padding-inline:var(--sc-space-md)}
#dashboard #findPanel #findInfoPop{position:absolute;top:100%;right:0;z-index:21;width:min(360px,100%);margin:var(--sc-space-xs) 0 0;padding:var(--sc-space-sm) var(--sc-space-md);background:var(--card);border:1px solid var(--line);border-radius:var(--sc-radius-sm);box-shadow:0 8px 24px rgba(0,0,0,.35);font-size:.8rem}
#dashboard #findPanel #findInfoPop[hidden]{display:none}
#dashboard #findPanel #smartFindHint{margin:0;font-size:.8rem}
#dashboard #findPanel #findSourceChoices{margin:0 0 var(--sc-space-xs);padding:0;border:0;min-width:0}
#dashboard #findPanel #findSourceChoices legend{padding:0;font-weight:700;font-size:.85rem;color:var(--text)}
#dashboard #findPanel #findSourceChoices label{display:flex;align-items:center;gap:var(--sc-space-sm);min-height:44px;margin:0;font-size:.9rem;color:var(--text)}
#dashboard #findPanel #findSourceChoices input{min-height:0;width:20px;height:20px;margin:0;padding:0}
#dashboard #findPanel .find-pills{position:relative;display:flex;flex-wrap:wrap;align-items:center;gap:6px;margin-top:var(--sc-space-sm)}
#dashboard #findPanel #findSourcePills{display:flex;flex-wrap:wrap;gap:var(--sc-space-sm);padding-inline-end:var(--sc-space-sm);border-inline-end:1px solid var(--line)}
#dashboard #findPanel #findSourcePills button{display:inline-flex;align-items:center;gap:6px;min-height:44px;padding:var(--sc-space-sm) 13px;border-radius:var(--sc-radius-pill)}
#dashboard #findPanel #findSourcePills button::before{content:"";flex:none;width:7px;height:7px;border-radius:50%;background:var(--accent);border:1px solid var(--accent)}
#dashboard #findPanel #findSourcePills button[aria-pressed="false"]{color:var(--muted);border-style:dashed;background:transparent}
#dashboard #findPanel #findSourcePills button[aria-pressed="false"]::before{background:transparent;border-color:currentColor}
#dashboard #findPanel #findSourcePills button[data-state="unavailable"]::before{background:var(--warn);border-color:var(--warn)}
#dashboard #findPanel #findSourcePills button[data-note]::after{content:attr(data-note);font-weight:500;font-variant-numeric:tabular-nums}
@media(max-width:400px){#dashboard #findPanel #findSourcePills button[data-state="unavailable"]::after{content:none}}
#dashboard #findPanel #findChips{display:contents}
#dashboard #findPanel #findInfo{margin-inline-start:auto}
@media(max-width:520px){#dashboard #findPanel #findSubmit{padding-inline:var(--sc-space-sm)}}
@media(max-width:400px){#dashboard #findPanel .find-field{padding-inline-start:var(--sc-space-xs);gap:0}#dashboard #findPanel #findInput{padding-inline:var(--sc-space-xs)}}
/* At 360 px the hint in the box needs this room beside SmartFind. */
@media(max-width:380px){#dashboard #findPanel #findSubmit{padding-inline:6px!important}#dashboard #findPanel #findInput{padding-inline-end:0}}
@media(max-width:340px){#dashboard #findPanel .find-field{flex-wrap:wrap;padding-inline:var(--sc-space-xs)}#dashboard #findPanel #findSubmit{flex:1 1 100%}}
#dashboard #findPanel #findEmpty{padding:0;border:0;background:transparent;box-shadow:none}
/* One order of results, each with a short first set (#10772). */
#dashboard #findPanel #findMoreKinds{display:none;min-height:44px;background:transparent;color:var(--text);border:0;box-shadow:none;text-decoration:underline}
@media(max-width:520px){#dashboard #findPanel #findMoreKinds{display:inline-flex;align-items:center}#dashboard #findPanel #findChips:not([data-all]) :is([data-kind=book],[data-kind=audiobook],[data-kind=video],[data-available]):not([aria-pressed="true"]){display:none}}
#dashboard #findPanel .find-later,#dashboard #findPanel .find-list .find-later{display:none!important}
#dashboard #findPanel .find-more{margin:var(--sc-space-xs) 0 var(--sc-space-md)}
#dashboard #findPanel .find-more[hidden],#dashboard #findPanel #findDownloadNote[hidden]{display:none}
#dashboard #findPanel .find-more button,#dashboard #findPanel #youtubeMore{width:100%;min-height:44px}
#dashboard #findPanel .find-more p{margin:0}
#dashboard #findPanel #findDownloadNote{display:flex;align-items:center;gap:var(--sc-space-sm);margin:var(--sc-space-xs) 0 0}
#dashboard #findPanel #findDownloadWhy{min-height:44px;min-width:44px;padding:0 var(--sc-space-sm);border:0;background:transparent;box-shadow:none;color:var(--text);text-decoration:underline}
#dashboard #findPanel #findInfoPop>.field-hint{margin:var(--sc-space-sm) 0 0;font-size:.8rem}
#dashboard #findPanel .find-kind{display:flex;flex-wrap:wrap;align-items:center;gap:var(--sc-space-sm);margin:var(--sc-space-xs) 0;color:var(--text)}
#dashboard #findPanel .find-kind::before{content:"Searched as"}
#dashboard #findPanel .find-kind[hidden],#dashboard #findPanel .find-kind-menu[hidden]{display:none}
#dashboard #findPanel .find-kind-menu{display:flex;flex-wrap:wrap;gap:var(--sc-space-sm)}
#dashboard #findPanel .find-kind button{min-height:44px;border-radius:var(--sc-radius-pill)}
#dashboard #findPanel .find-kind-menu button[aria-pressed=true]{font-weight:700}
#dashboard #findPanel #findChips button:not([aria-pressed="true"]){background:transparent;color:var(--text);border:1px solid var(--line);box-shadow:none}
#dashboard #findPanel:not(:has(#findResults .queue-item)) .find-results-head h3,#dashboard #magnetResultsPanel:not(:has(.queue-item))>h3,#dashboard #youtubeResultsPanel:not(:has(.queue-item))>h3{display:none}
#dashboard #findPanel #magnetResults:empty,#dashboard #findPanel #youtubeResults:empty,#dashboard #findPanel .find-rows:empty,#dashboard #findPanel .find-progress-results:empty{display:none}
#dashboard #magnetResultsPanel:not(:has(.queue-item)),#dashboard #youtubeResultsPanel:not(:has(.queue-item)),#dashboard #findMusicPanel,#dashboard #findBooksPanel{padding:0;border:0;background:transparent;box-shadow:none;margin:var(--sc-space-sm) 0}
#dashboard #findPanel .find-rows,#dashboard #findPanel .find-rows .find-list{grid-template-columns:minmax(0,1fr);gap:0;margin:0;padding:0}
#dashboard #findPanel .find-rows,#dashboard #findPanel .find-titles:has(>:not([hidden])){border:1px solid var(--line);border-radius:var(--sc-radius-sm);overflow:hidden;margin-bottom:var(--sc-space-sm)}
#dashboard #findPanel .find-rows .queue-item{flex-direction:row;flex-wrap:wrap;align-items:center;gap:var(--sc-space-sm);border:0;border-top:1px solid var(--line);border-radius:0;padding:var(--sc-space-xs) var(--sc-space-sm)}
#dashboard #findPanel .find-rows .queue-item>div:first-child{flex:1 1 0;min-width:0}
#dashboard #findPanel .find-rows .queue-item strong{display:block;font-size:.9rem;line-height:1.25;overflow-wrap:break-word}
#dashboard #findPanel .find-rows .queue-actions{flex:0 0 auto;max-width:100%}
#dashboard #findPanel .find-rows .queue-actions button{width:auto;min-height:44px}
#dashboard #findPanel .find-rows .find-group-head,#dashboard #findPanel .find-titles .find-group-head{min-height:44px;margin:0;padding:var(--sc-space-xs) var(--sc-space-sm);color:var(--text)}
/* A phone row is a title beside its tick box, one line of details and one line of buttons. */
@media(max-width:520px){#dashboard #findPanel .find-group .queue-item,#dashboard #findPanel .find-progress-results .queue-item{display:grid;grid-template-columns:auto minmax(0,1fr);align-items:center;gap:var(--sc-space-xs) var(--sc-space-xs);padding:var(--sc-space-xs)}#dashboard #findPanel .find-group .queue-item>.find-pick{grid-area:1/1;margin:0}#dashboard #findPanel .find-group .queue-item>div:first-child{grid-area:1/2}#dashboard #findPanel .find-group .queue-item:not(:has(>.find-pick))>div:first-child,#dashboard #findPanel .find-progress-results .queue-item>div:first-child,#dashboard #findPanel .find-group .queue-actions,#dashboard #findPanel .find-progress-results .queue-actions{grid-column:1/-1}#dashboard #findPanel .find-group .queue-actions{width:100%;flex-wrap:wrap;gap:var(--sc-space-xs)}#dashboard #findPanel .find-group .queue-actions button{flex:1 1 auto;padding:var(--sc-space-xs) 6px;font-size:.75rem}}
/* What the home already holds is one compact line for each title. */
#dashboard #findPanel #findResults .find-list{grid-template-columns:minmax(0,1fr);gap:0;border:1px solid var(--line);border-radius:var(--sc-radius-sm);overflow:hidden;margin:var(--sc-space-xs) 0 var(--sc-space-sm);padding:0}
#dashboard #findPanel #findResults .queue-item{flex-direction:row;align-items:center;gap:var(--sc-space-sm);border:0;border-top:1px solid var(--line);border-radius:0;padding:var(--sc-space-xs) var(--sc-space-sm)}
#dashboard #findPanel #findResults .queue-item:first-child{border-top:0}
#dashboard #findPanel #findResults .queue-item>div:first-child{flex:1 1 0;min-width:0}
#dashboard #findPanel #findResults .queue-actions{flex:0 0 auto;flex-wrap:nowrap;gap:var(--sc-space-xs)}
#dashboard #findPanel #findResults .queue-actions button{width:auto;min-height:44px;padding:var(--sc-space-xs) var(--sc-space-sm)}
@media(max-width:520px){#dashboard #findPanel #findResults .queue-actions button{max-width:6.5em;white-space:normal;font-size:.75rem;line-height:1.15}}
"""


# Live room identity: borderless room name, snapped to measured button edges.
CSS += r"""
#dashboard #homePanel>.room-heading{margin:2px 0 0;align-items:center;gap:var(--sc-space-sm)}
#dashboard #roomIdentityBox{
  position:relative;display:flex;flex:0 0 auto;align-items:center;flex-wrap:nowrap;
  gap:var(--sc-space-sm);box-sizing:border-box;max-width:100%;min-width:0;min-height:44px;
  padding:var(--sc-space-sm) 0;border:0;background:none;box-shadow:none
}
#dashboard #roomIdentityPrefix{flex:none;font-size:1rem;font-weight:400;color:var(--on-nav);white-space:nowrap}
/* Shared title typography applied last. Keep the Live geometry. */
#dashboard #homePanel #homeHeading{margin:0;min-width:0;line-height:1.2;overflow-wrap:anywhere}
/* One pane-title style: the Live room name is the reference. Every pane header and the
   navigation labels (smaller) share this weight, colour and glow; only the size differs. */
:root{--pane-title-glow:0 0 1px var(--room-glow),0 0 6px var(--room-glow),0 0 14px color-mix(in srgb,var(--room-glow) 55%,transparent)}
#dashboard h2.pane-title{margin:0;min-width:0;font-size:clamp(1.15rem,2.4vw,1.55rem);font-weight:850;line-height:1.2;letter-spacing:normal;text-transform:none;overflow-wrap:anywhere;
  color:var(--text);text-shadow:var(--pane-title-glow)}
#dashboard section>.room-heading h2.pane-title{margin:0}
/* Programmatic headings stay unboxed; the rename link keeps its visible keyboard focus. */
#dashboard #homePanel #homeHeading:focus,#dashboard>section h2[tabindex="-1"]:focus,#dashboard h2.pane-title:focus{outline:none}
#dashboard #roomRenameLink{position:absolute;inset:0;display:block;border-radius:inherit;cursor:pointer;text-decoration:none}
#dashboard #roomRenameLink[hidden]{display:none}
#dashboard #roomRenameLink:focus-visible{outline:3px solid var(--focus);outline-offset:2px}
#dashboard #homePanel .home-lead{min-width:0;overflow-wrap:anywhere}
@media(prefers-contrast:more),(forced-colors:active){
 #dashboard h2.pane-title,#dashboard nav a{text-shadow:none}
 #dashboard h2.pane-title{text-decoration:underline;text-underline-offset:.2em}
}
"""


# Reference masthead (#6850): at desktop widths the room header is a single
# 92 px bar with the 75 px mark (#9017, owner 24 Dec; this replaces the 55 px reference).
# Height and mark geometry belong to portal_pane_layout_css; this block styles controls.
CSS += r"""
@media(min-width:761px){
 #appBar{box-sizing:border-box;padding-block:0;border-bottom-width:1px}
 #appBar .brand h1{font-size:clamp(1.8rem,3.2vw,2.9rem)}
 #appBar .brand .sc-version{font-size:.72rem}
 #appBar .home-btn,#appBar #barTransfers{min-height:40px}
}
"""


# Left icon-and-text rail (#6850): from 1100 px the existing section links stand
# as a fixed ~136 px column beside the active pane; narrower widths keep the
# horizontal strip, so no link is lost and nothing scrolls the page sideways.
CSS += r"""
@media(min-width:1100px){
 /* Reserve the rail gutter for every main child, including branding and status. */
 main:has(#dashboard:not([hidden])){padding-inline-start:calc(136px + clamp(var(--sc-space-md),2vw,28px))}
 #dashboard>nav{position:fixed;top:var(--bar-h);inset-inline-start:0;bottom:0;z-index:20;box-sizing:border-box;width:136px;max-width:136px;margin:0;display:flex;flex-direction:column;flex-wrap:nowrap;align-items:stretch;gap:var(--sc-space-xs);padding:var(--sc-space-sm);overflow-x:hidden;overflow-y:auto;border-radius:0;border-width:0 1px 0 0}
 #dashboard>nav a{flex:1 1 48px;justify-content:flex-start;align-items:center;min-height:44px;padding:var(--sc-space-xs) var(--sc-space-sm);font-size:1rem;white-space:normal;overflow-wrap:anywhere}
 #dashboard>nav .sc-rail-toggle{display:flex;flex:none;align-items:center;justify-content:flex-start;gap:var(--sc-space-sm);min-width:0;min-height:44px;padding:var(--sc-space-xs) var(--sc-space-sm);border:1px solid var(--entry-outline);border-radius:var(--sc-radius-button);background:linear-gradient(135deg,var(--button-glass-from),var(--button-glass-to));color:var(--button-glass-text);font:inherit;cursor:pointer}
 #dashboard>nav .sc-rail-toggle:hover{border-color:var(--entry-outline);box-shadow:0 0 10px color-mix(in srgb,var(--button-glow) 28%,transparent)}
 #dashboard>nav .sc-rail-toggle:focus-visible{outline:3px solid var(--button-focus);outline-offset:1px}
 #dashboard>nav .sc-nav-icon{width:1.12em;height:1.12em;flex:none}
 #dashboard[data-room-rail-collapsed="true"]>nav{width:56px;max-width:56px;padding-inline:6px}
 #dashboard[data-room-rail-collapsed="true"]>nav a,#dashboard[data-room-rail-collapsed="true"]>nav .sc-rail-toggle{justify-content:center;padding-inline:0}
 #dashboard[data-room-rail-collapsed="true"]>nav .sc-nav-label{position:absolute;width:1px;height:1px;padding:0;margin:-1px;overflow:hidden;clip:rect(0,0,0,0);white-space:nowrap;border:0}
 main:has(#dashboard[data-room-rail-collapsed="true"]:not([hidden])){padding-inline-start:calc(56px + clamp(var(--sc-space-md),2vw,28px))}
}
@media(max-width:1099px){#dashboard>nav .sc-rail-toggle{display:none}}
@media(prefers-contrast:more),(forced-colors:active),(prefers-reduced-transparency:reduce){
 #dashboard>nav .sc-rail-toggle{background:var(--button-glass-from);box-shadow:none;filter:none}
 #dashboard>nav .sc-rail-toggle:hover,#dashboard>nav .sc-rail-toggle:active{box-shadow:none;filter:none}
}
@media(prefers-reduced-transparency:reduce){
 #dashboard nav a,#dashboard nav a[aria-current="page"]{box-shadow:none}
 #dashboard nav a[aria-current="page"]{outline:2px solid var(--nav-active);outline-offset:-3px}
 #dashboard nav a:focus-visible{outline:3px solid var(--button-focus);outline-offset:-3px}
}
@media(prefers-reduced-motion:reduce){#dashboard>nav .sc-rail-toggle:active:not(:disabled){transform:none}}
html[data-sc-reduce-motion] #dashboard>nav .sc-rail-toggle:active:not(:disabled){transform:none}
"""

# Queue consolidation: shared masthead blue, one framed list, no duplicate monitor.
CSS += r"""
#queuePanel #queue{border:2px solid var(--info);border-radius:var(--sc-radius-md);padding:var(--sc-space-sm);background:color-mix(in srgb,var(--info) 4%,var(--card))}
#queuePanel #queue>.queue-item,#queuePanel #queue>.queue-item:first-child,#queuePanel #queue>.queue-item:last-child{border-color:var(--info);background:color-mix(in srgb,var(--info) 26%,var(--input))}
#queuePanel #queue>.queue-item[data-expanded="true"]{border-left:3px solid var(--info);background:color-mix(in srgb,var(--info) 30%,var(--input))}
#queuePanel #queue>.queue-item[aria-current="true"],#queuePanel #queue>.queue-item.now{border-left:3px solid var(--accent)}
#queuePanel #queue>.queue-item.incoming{border-style:dashed}
#queuePanel #queueTransferDiagnostics[hidden]{display:none!important}
#queuePanel #queueContribution>details>summary{font-weight:750;color:var(--text);border:1px solid var(--pane-rule);border-radius:var(--sc-radius-sm);padding-inline:var(--sc-space-sm)}
#queuePanel #queue .queue-facts dd{white-space:pre-line}
/* The blue-tinted rows lower the backdrop luminance: keep the danger text at AA (4.5:1) in light theme. */
#queuePanel #queue .queue-actions button[data-queue-action="remove"]{color:light-dark(color-mix(in srgb,var(--danger) 72%,black),var(--danger))}
"""

# Shared pane typography after every layout and queue style.
CSS += PANE_IDENTITY_CSS


# Navigation labels wear the same title style, smaller, so every button keeps its size.
CSS += r"""
#dashboard nav a{font-size:1.05rem;font-weight:850;letter-spacing:normal;color:var(--text);text-shadow:var(--pane-title-glow)}
#dashboard nav a:hover,#dashboard nav a[aria-current="page"]{color:var(--text);font-weight:850}
@media(max-width:760px){#dashboard nav a{font-size:1rem}}
@media(prefers-contrast:more){#dashboard nav a{text-shadow:none}}
@media(forced-colors:active){#dashboard nav a{text-shadow:none;color:CanvasText}}
"""

# Compact single-row scrubber (#7892): start | elapsed | bar | length. Start stays visible (R1) as a
# muted figure; the small labels stay available to assistive technology.
CSS += r"""
#playback .np-timeline{display:grid;grid-template-columns:auto auto minmax(0,1fr) auto;column-gap:var(--sc-space-sm);align-items:center;min-height:44px}
#playback .np-timeline>*{grid-column:1/-1}
#playback .np-time-labels{display:contents}
#playback .np-time-labels>span{display:block;min-width:0;font-variant-numeric:tabular-nums}
#playback .np-time-labels>span:first-child{grid-column:1;grid-row:1;font-size:.82em}
#playback .np-time-labels>span:nth-child(2){grid-column:2;grid-row:1;text-align:left}
#playback:not([data-mirror="true"]) .np-time-labels>span:first-child{border-inline-end:1px solid var(--line);padding-inline-end:var(--sc-space-sm)}
#playback:not([data-mirror="true"]) .np-time-labels #timelineStart{color:var(--muted);font-weight:500}
#playback .np-time-labels>span:last-child{grid-column:4;grid-row:1;text-align:right}
#playback .np-time-labels small{position:absolute;width:1px;height:1px;overflow:hidden;clip-path:inset(50%);white-space:nowrap}
#playback .np-timeline>#timelineTrack{grid-column:3;grid-row:1;width:100%;margin:0;min-width:0}
#playback #timelineTrack>:is(#progress,#seek){width:100%;margin:0;min-width:0}
#playback #timelineTrack>:is(#progress,#seek)[hidden]{display:none}
#playback #timelineTrack>#progress:not([hidden])~#timelineResumeMarker{top:50%}
"""

# Short labels stay on one line in the looper's three narrow columns (#9626).
CSS += r"""
#playback #abRepeatRow button{white-space:nowrap;padding-inline:var(--sc-space-xs)}
#playback #abRepeatRow #abNote{grid-column:1/-1;margin:0}
"""

# Final queue layer retains the exact owner-approved cascade order.

# Mirroring: keep the real media card compact, with a fully contained logo.
CSS += r"""
#dashboard #homePanel #playback[data-mirror="true"] .np-overview:has(#livePoster[data-external="true"][data-idle="false"]:not([hidden]),#nowArt:not([hidden])){grid-template-columns:minmax(0,clamp(100px,18%,144px)) minmax(0,1fr);gap:var(--sc-space-sm);align-items:center;justify-items:stretch}
#dashboard #homePanel #playback[data-mirror="true"] .np-overview #livePoster[data-external="true"][data-idle="false"],#dashboard #homePanel #playback[data-mirror="true"] .np-overview #nowArt{width:100%;max-width:144px;max-height:none;height:auto;aspect-ratio:16/10;justify-self:start}
#dashboard #homePanel #playback[data-mirror="true"] #livePoster[data-kind="placeholder"] .lp-card{box-sizing:border-box;padding:var(--sc-space-sm);display:flex;align-items:center;justify-content:center}
#dashboard #homePanel #playback[data-mirror="true"] #livePoster[data-kind="placeholder"] .lp-brand-mark{width:clamp(34px,40%,52px);max-height:52px;flex:none}
#dashboard #homePanel #playback[data-mirror="true"] #livePoster[data-kind="placeholder"] .lp-brand-mark svg{display:block;width:100%;height:auto;max-height:52px}
#dashboard #homePanel #playback[data-mirror="true"] .np-overview>.np-description{padding:var(--sc-space-xs);border:0;background:transparent;text-align:left}
#playback[data-mirror="true"] #title.big{font-size:clamp(1rem,2vw,1.3rem);margin:0}
#playback[data-mirror="true"] .np-timeline{margin:var(--sc-space-xs) 0;padding:var(--sc-space-xs) 9px;grid-template-columns:minmax(0,1fr) minmax(0,1fr) minmax(0,1fr)}
#playback[data-mirror="true"] .np-time-labels{display:contents}
#playback[data-mirror="true"] .np-time-labels>span{display:grid;gap:2px;opacity:1}
#playback[data-mirror="true"] .np-time-labels>span:nth-child(2){text-align:center}
#playback[data-mirror="true"] .np-time-labels>span:last-child{grid-column:3;text-align:right}
#playback[data-mirror="true"] .np-time-labels small{position:static;width:auto;height:auto;clip-path:none;white-space:normal;overflow:visible}
#playback[data-mirror="true"] .np-timeline>#timelineTrack{grid-column:1/-1;grid-row:2}
#playback[data-mirror="true"][data-source-clock="false"] .np-time-labels>span:nth-child(2){display:none}
#playback[data-mirror="true"] #seekHelp,#playback[data-mirror="true"] #sourceTabHint{margin:2px 0}
@media(max-width:480px){
 #dashboard #homePanel #playback[data-mirror="true"] .np-overview:has(#livePoster[data-external="true"][data-idle="false"]:not([hidden]),#nowArt:not([hidden])){grid-template-columns:minmax(0,96px) minmax(0,1fr)}
}
"""

# Settings overhaul (#8122): the magnet panel's rows share the catalogue's compact row grid,
# so the pane reads as one set of sections.
SETTINGS_ROWS_CSS = r"""
#magnetSettingsPanel .host-setting-grid{grid-template-columns:repeat(auto-fit,minmax(min(100%,340px),1fr));gap:0 var(--sc-space-xl);margin-top:var(--sc-space-sm)}
#magnetSettingsPanel .host-setting{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,170px);gap:1px var(--sc-space-md);align-items:center;padding:7px 0;border-top:var(--hair);min-height:44px}
#magnetSettingsPanel .host-setting>strong{font-size:.88rem;font-weight:650;line-height:1.3}
#magnetSettingsPanel .host-setting>:is(input,select){grid-column:2;grid-row:1/3;justify-self:end;width:100%;min-height:36px;margin:0;font-size:.86rem}
#magnetSettingsPanel .host-setting>input[type="checkbox"]{width:20px;height:20px;min-height:20px;padding:0;accent-color:var(--accent)}
#magnetSettingsPanel .host-setting>.field-hint{grid-column:1;grid-row:2;margin:0;font-size:.74rem;line-height:1.35}
#magnetSettingsPanel .host-setting:has(>textarea){grid-template-columns:minmax(0,1fr)}
#magnetSettingsPanel .host-setting>textarea{grid-column:1;width:100%}
#magnetSettingsPanel .tracker-manager{margin-top:var(--sc-space-md);padding-top:var(--sc-space-sm);border-top:var(--hair)}
#magnetSettingsPanel .queue-actions{margin:var(--sc-space-sm) 0}
#hostMaintenance .host-setting,#hostTransfer .host-setting{display:grid;gap:var(--sc-space-xs);padding:10px 0;border-top:var(--hair)}
#hostMaintenance>h4+.host-setting,#hostTransfer>h4+.host-setting{border-top:0}
#hostMaintenance .host-setting>strong,#hostTransfer .host-setting>strong{font-size:.88rem;font-weight:650}
#hostMaintenance .host-setting>.field-hint,#hostTransfer .host-setting>.field-hint{margin:0;font-size:.78rem;line-height:1.4}
#hostMaintenance .host-setting>button,#hostMaintenance .host-setting>span>button,#hostTransfer .host-setting>button,#hostMaintenance .host-setting>span>button{width:auto;min-height:36px;justify-self:start}
#hostMaintenance .host-setting>span:has(>button,>input),#hostTransfer .host-setting>span:has(>button,>input){display:flex;flex-wrap:wrap;gap:var(--sc-space-sm);align-items:center}
#hostMaintenance .host-setting>select,#hostTransfer .host-setting>select{max-width:320px}
#hostMaintenance details.host-setting>summary,#hostTransfer details.host-setting>summary{display:flex;justify-content:space-between;gap:var(--sc-space-md);cursor:pointer}
"""

CSS += SETTINGS_ROWS_CSS


# #8488: a single Live surface, with a wide, shallow branded idle scene.
# Keep the active poster's cover/frame geometry and the independent local player.
CSS += r"""
#dashboard #homePanel #playback .np-overview{
  border:var(--hair);border-color:var(--header-line);border-radius:var(--sc-radius-sm);
  background:var(--card);gap:var(--sc-space-xs);min-width:0
}
#dashboard #homePanel #playback .np-overview>.np-description{
  border:0;border-radius:0;background:transparent;box-shadow:none;min-width:0;
  padding:var(--sc-space-sm);overflow-wrap:anywhere
}
#dashboard #homePanel #playback .np-overview>.np-description .np-brand{display:none}
#dashboard #homePanel #playback .np-overview:has(>#livePoster[data-idle="true"]:not([hidden])):not(:has(#localPreviewVideo:not([hidden]))){
  grid-template-columns:minmax(0,1fr);gap:0;align-items:stretch;justify-items:stretch;
  background:var(--scene-card)
}
#dashboard #homePanel #playback .np-overview:has(>#livePoster[data-idle="true"]:not([hidden])):not(:has(#localPreviewVideo:not([hidden])))>#livePoster{
  order:-1;width:100%;max-width:none;max-height:none;height:clamp(144px,15vw,196px);
  aspect-ratio:auto;border:0;border-radius:var(--sc-radius-sm) var(--sc-radius-sm) 0 0;
  justify-self:stretch;margin:0
}
#dashboard #homePanel #playback .np-overview:has(>#livePoster[data-idle="true"]:not([hidden])):not(:has(#localPreviewVideo:not([hidden])))>.np-description{
  text-align:center;align-items:center;padding:var(--sc-space-xs) var(--sc-space-md) var(--sc-space-md);
  color:var(--scene-text)
}
#dashboard #homePanel #playback .np-overview:has(>#livePoster[data-idle="true"]:not([hidden])):not(:has(#localPreviewVideo:not([hidden])))>.np-description :is(#receiver,#idleHint){
  color:var(--scene-muted)
}
#playback #livePoster[data-idle="true"] .lp-brand-mark{width:clamp(56px,11vw,88px)}
#playback #livePoster[data-idle="true"] .lp-card strong{font-size:clamp(1.35rem,3vw,2.1rem)}
#playback #livePoster[data-idle="true"] .lp-card span{font-size:.86rem}
#dashboard #homePanel #playback .np-overview>#localPreview{padding-inline:var(--sc-space-sm);box-sizing:border-box}
@media(prefers-contrast:more),(forced-colors:active){
  #dashboard #homePanel #playback .np-overview{border-color:var(--text)}
}
"""


CSS += r"""
/* Live transport shares the canonical entry-action tokens; no copied colours. */
#playback .room-heading{flex-wrap:wrap}
#dashboard #playback #subtitlesOpen{margin-inline-start:auto;flex:0 0 auto;min-height:44px;max-width:100%;white-space:normal;font-size:.8rem}
#dashboard #playback #subtitlesOpen[hidden]{display:none}
#dashboard #playback .np-transport [data-entry-action],#dashboard #playback .np-secondary [data-entry-action]{min-width:0;overflow-wrap:anywhere}
"""

# One owner of update-control geometry and connection notice presentation (#8870).
# Status attributes affect text, never the size, radius, border or base fill.
CSS += r"""
#appBar #updateBtn{order:4;flex:0 0 auto;width:11.25rem;max-width:100%;min-width:44px;margin:0;padding:3px var(--sc-space-sm);box-sizing:border-box;border:1px solid var(--entry-outline);border-radius:var(--sc-radius-button);background:linear-gradient(135deg,var(--button-glass-from),var(--button-glass-to));color:var(--button-glass-text);font-size:.76rem;font-weight:650;line-height:14px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;box-shadow:none;animation:none}
/* One border-box height for blue masthead actions; widths follow their content. */
#appBar{--masthead-action-h:48px}
#appBar :is(#homeButton,#projectHeaderEdit,#projectHeaderSelect,#updateBtn){box-sizing:border-box;height:var(--masthead-action-h);min-height:var(--masthead-action-h);max-height:var(--masthead-action-h)}
#appBar #updateBtn:not([hidden]){display:block}
#appBar #updateBtn[hidden]{display:none}
#appBar #updateBtn::before,#appBar #updateBtn::after{display:block;height:11px;line-height:11px;font-size:.67rem;font-weight:500;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
#appBar #updateBtn::before{content:attr(data-build)}
#appBar #updateBtn::after{content:attr(data-status-detail)}
#appBar #updateBtn:disabled{opacity:.74;cursor:default}
#appBar #updateBtn[data-status-tone="warn"]::after,#appBar #updateBtn[data-update-ready]::after{color:var(--warn)}
#appBar #updateBtn:focus-visible{outline:3px solid var(--button-focus);outline-offset:2px}
@media(max-width:760px){#appBar #updateBtn{width:min(11.25rem,calc(50% - 4px));padding-inline:5px;font-size:.72rem}}
@media(prefers-contrast:more),(forced-colors:active),(prefers-reduced-transparency:reduce){
 #appBar #updateBtn{background:var(--button-glass-from);box-shadow:none}
 #appBar #updateBtn:disabled{opacity:1}
}
.recovery-strip{width:100%;max-width:100%;margin:0 0 var(--sc-space-sm);padding:0 var(--sc-space-sm);border:1px solid var(--line);border-inline-start:3px solid var(--warn);border-radius:var(--sc-radius-button);background:var(--card);color:var(--text);text-align:left;box-sizing:border-box}
.recovery-strip[hidden]{display:none}
.recovery-strip .recovery-row{display:flex;flex-wrap:wrap;align-items:center;gap:var(--sc-space-xs) var(--sc-space-sm)}
.recovery-strip #recoveryLine{flex:1 1 12rem;min-width:0;margin:0;font-size:.84rem;font-weight:650;color:inherit;overflow-wrap:anywhere}
.recovery-strip button,.recovery-strip a,.recovery-strip summary{min-height:44px;min-width:44px;align-items:center}
.recovery-strip button,.recovery-strip a{display:inline-flex}
.recovery-strip details{margin:0;flex:0 0 auto}
.recovery-strip details[open]{flex:1 1 100%}
.recovery-strip summary{cursor:pointer;display:flex;font-size:.8rem;font-weight:650}
.recovery-strip summary::before{content:"›";margin-inline-end:6px}
.recovery-strip details[open] summary::before{content:"⌄"}
.recovery-strip .help-body{padding:0 0 var(--sc-space-sm)}
.recovery-strip #recoveryDetail{overflow-wrap:anywhere}
#scBoot .recovery-strip{margin:var(--sc-space-md) auto 0;width:min(88vw,26rem)}
"""

# Shared Settings density: consistent rows, compact group framing, accessible touch sizes.
CSS += r"""
#advancedPanel .preference-catalog{gap:var(--sc-space-sm)}
#advancedPanel .preference-catalog>.preference-map{padding:var(--sc-space-sm) var(--sc-space-md)}
#advancedPanel #hostSettingsControls>section{margin-top:var(--sc-space-xs);padding:var(--sc-space-sm);background:var(--card)}
#advancedPanel #hostSettingsControls>section>section{padding:0 var(--sc-space-sm);margin:var(--sc-space-xs) 0;background:transparent}
#advancedPanel #hostSettingsControls h5{margin:var(--sc-space-sm) 0 var(--sc-space-xs);color:var(--info)}
#advancedPanel .settings-jump-links a{padding:6px var(--sc-space-sm);min-height:32px;display:flex;align-items:center;box-sizing:border-box}
@media(min-width:481px){
 #advancedPanel :is(#hostSettingsControls,#settingsYou,#magnetSettingsPanel) label.host-setting{min-height:36px;padding:3px 0}
 #advancedPanel :is(#hostSettingsControls,#settingsYou,#magnetSettingsPanel) label.host-setting>:is(select,input:not([type="checkbox"],[type="radio"])){min-height:30px;padding:3px var(--sc-space-sm)}
}
#advancedPanel #magnetSettingsPanel .tracker-heading{margin:0;gap:var(--sc-space-xs)}
#advancedPanel #magnetSettingsPanel .tracker-manager{margin-top:var(--sc-space-sm);padding-top:var(--sc-space-sm)}
#advancedPanel .settings-jump{top:calc(var(--bar-h) + var(--sc-space-sm))}
@media(max-width:480px){
 #advancedPanel :is(#hostSettingsControls,#settingsYou,#magnetSettingsPanel) label.host-setting{min-height:44px}
 #advancedPanel :is(#hostSettingsControls,#settingsYou,#magnetSettingsPanel) label.host-setting>:is(select,input:not([type="checkbox"],[type="radio"])){min-height:44px}
}
"""

# Live control deck: use the full width for telemetry, not an orphaned grid cell.
CSS += r"""
#playback .np-control-deck .np-audio{
 display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,8rem),1fr));
 align-items:center;gap:0 var(--sc-space-sm);min-width:0
}
#playback .np-control-deck .np-audio>.row{
 min-width:0;align-items:center;flex-wrap:wrap;gap:var(--sc-space-xs);
}
#playback .np-control-deck .np-audio #volume{
 width:100%;min-width:0;min-height:44px;margin:0
}
#playback .np-control-deck .np-audio #volumeHelp:not([hidden]){grid-column:1/-1}
#playback .np-control-deck #masterLevels{
 grid-column:1/-1;display:flex;flex-wrap:wrap;align-items:center;
 gap:var(--sc-space-xs) var(--sc-space-sm);margin:0;min-width:0;
 padding-block-start:var(--sc-space-xs);border-top:var(--hair)
}
#playback .np-control-deck #masterLevels[hidden],
#playback .np-control-deck #levelsClip[hidden]{display:none}
#playback #masterLevels .np-levels-pair{flex:1 1 8rem;min-width:min(100%,6rem);max-width:none}
#playback #masterLevels .np-levels-label{flex:0 0 auto}
#playback #masterLevels .np-levels-text{
 flex:0 1 auto;min-width:0;overflow-wrap:anywhere;line-height:1.35;
 font-variant-numeric:tabular-nums
}
"""

# Settings: shared visual hierarchy, compact navigation and readable group guidance.
CSS += r"""
#advancedPanel :is(.preference-map>h4,#hostSettingsControls>section>h4){font-size:1rem;font-weight:700;letter-spacing:normal;text-transform:none;color:var(--text);line-height:1.3;margin:0 0 var(--sc-space-sm)}
#advancedPanel #hostSettingsControls .settings-group{padding:var(--sc-space-xs) var(--sc-space-sm);margin:var(--sc-space-sm) 0;border:var(--hair);border-radius:var(--sc-radius-sm);min-width:0}
#advancedPanel #hostSettingsControls .settings-group>h5{font-size:.88rem;letter-spacing:normal;text-transform:none;font-weight:700;line-height:1.3;margin:var(--sc-space-xs) 0}
#advancedPanel .settings-group-description{font-size:.78rem;line-height:1.4;color:var(--muted);margin:0 0 var(--sc-space-sm);overflow-wrap:anywhere}
#advancedPanel .settings-group>.host-setting-grid{margin:0}
#advancedPanel .settings-jump-links{gap:2px}
#advancedPanel .settings-jump-links a{border-color:transparent;background:transparent;border-radius:var(--sc-radius-sm);border-inline-start:3px solid transparent}
#advancedPanel .settings-jump-links a[aria-current="true"]{background:var(--card);border-color:var(--line);border-inline-start-color:var(--accent)}
#advancedPanel .settings-jump-links a:focus-visible{outline:2px solid var(--accent);outline-offset:1px}
#advancedPanel .settings-jump #settingsFilterStatus:empty{display:none}
@media(max-width:480px){
 #advancedPanel :is(#hostSettingsControls,#settingsYou,#magnetSettingsPanel) label.host-setting:has(>input[type="checkbox"]){grid-template-columns:minmax(0,1fr) auto}
}
/* Compact click-only industry links; no third-party embed or extra card. */
#playback #nowLinks:not([hidden]){display:flex;flex-wrap:wrap;align-items:center;gap:2px 10px;margin:2px 0;font-size:.78rem;line-height:1.4}
#playback #nowLinks[data-waiting]{display:flex!important;flex-wrap:wrap;align-items:center;gap:2px 10px;margin:2px 0;font-size:.78rem;line-height:1.4;visibility:hidden}
#playback #nowLinks a{color:var(--accent);text-decoration:underline;text-underline-offset:2px;overflow-wrap:anywhere}
#playback #nowLinks a:focus-visible{outline:2px solid var(--accent);outline-offset:2px}

"""

# The queue fragment stays last: tests pin that the finish CSS ends with it.
CSS += QUEUE_FINISH_CSS
