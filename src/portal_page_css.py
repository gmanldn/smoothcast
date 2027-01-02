"""Stylesheet of the room page (#689): split out of portal.py, served inline."""
from __future__ import annotations

import portal_page_responsive_css

# /*TOKENS*/ is replaced by portal.py with the design-token CSS.
CSS = r"""
:root{font:16px system-ui,sans-serif;color-scheme:light dark}/*TOKENS*/
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--text)}main{max-width:760px;margin:auto;padding:20px}
h1{font-size:1.4rem;margin:.2rem 0}h2{font-size:1.05rem;margin:0 0 var(--sc-space-md)}p{color:var(--muted);margin:.35rem 0}
section{background:var(--card);border-radius:var(--sc-radius-md);padding:18px;margin:14px 0;box-shadow:0 8px 26px var(--shadow)}
label{display:block;margin:var(--sc-space-md) 0 6px}select{font:inherit;min-height:44px;max-width:100%;padding:0 10px;border-radius:var(--sc-radius-sm);border:1px solid var(--border);background:var(--input);color:inherit}input,button{font:inherit;min-height:44px;border-radius:var(--sc-radius-sm);border:1px solid var(--border);padding:var(--sc-space-sm) var(--sc-space-md)}
input{width:100%;color:inherit;background:var(--input)}
::placeholder{color:var(--muted);opacity:1}button{background:linear-gradient(135deg,var(--entry-fill),var(--entry-fill-end));color:var(--entry-text);border:1px solid var(--entry-outline);font-weight:650;cursor:pointer}
#musicAutogain{width:auto;min-height:0;margin-right:var(--sc-space-sm)}
dialog#shortcutsHelp{background:var(--card);color:var(--text);border:1px solid var(--border);border-radius:var(--sc-radius-md);max-width:min(92vw,480px);width:100%;padding:20px}
dialog#shortcutsHelp::backdrop{background:var(--scrim)}
#shortcutsList{display:grid;gap:var(--sc-space-sm)}
#shortcutsList li{display:flex;justify-content:space-between;gap:var(--sc-space-md);align-items:center}
#shortcutsList kbd{border:1px solid var(--border);border-radius:var(--sc-radius-sm);padding:var(--sc-space-xs) 7px;white-space:nowrap}
button.secondary{background:linear-gradient(135deg,var(--button-glass-from),var(--button-glass-to));color:var(--button-glass-text);border:1px solid var(--entry-outline)}button:disabled,input:disabled{opacity:.55;cursor:default}button:disabled{box-shadow:0 0 9px color-mix(in srgb,var(--button-glow) 45%,transparent)}.actions{display:flex;gap:var(--sc-space-sm);flex-wrap:wrap}
.actions button{flex:1 1 120px}.actions input{flex:1 1 160px;min-width:0}.muted{color:var(--muted)}.big{font-size:1.35rem;font-weight:700}.row{display:flex;justify-content:space-between;gap:var(--sc-space-md)}
progress{width:100%;height:10px}ul{padding-left:0;list-style:none}li{padding:var(--sc-space-xs) 0;overflow-wrap:anywhere}#error{color:var(--danger);min-height:1.4em}
.participants{display:flex;flex-wrap:wrap;gap:7px;margin:var(--sc-space-xs) 0 0}.person{display:flex;align-items:center;gap:6px;background:var(--input);border:1px solid var(--chip-line);border-radius:var(--sc-radius-pill);padding:var(--sc-space-xs) 9px var(--sc-space-xs) var(--sc-space-xs);font-size:.82rem}.person.offline{opacity:.45}.avatar{width:24px;height:24px;border-radius:50%;display:grid;place-items:center;font-size:.68rem;font-weight:750;color:var(--avatar-text)}
.queue-item{display:grid;grid-template-columns:minmax(0,1fr) auto;gap:var(--sc-space-sm);align-items:center;border-top:1px solid var(--line);padding:var(--sc-space-sm) 0}.queue-item:first-child{border-top:0}.queue-item strong{display:block;font-size:.88rem;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}.queue-item .muted{font-size:.74rem}.queue-actions{display:flex;gap:var(--sc-space-xs);align-items:center;flex-wrap:wrap;justify-content:flex-end}.tiny{min-height:44px;padding:var(--sc-space-xs) var(--sc-space-sm);font-size:.76rem;border-radius:var(--sc-radius-sm)}.vote{background:var(--vote);border:1px solid var(--vote-line);color:var(--on-vote)}.vote.on{background:var(--vote-on);color:white}#queuePanel .queue-actions button.vote{background:var(--queue-vote);border:1px solid var(--queue-vote-line);color:var(--queue-vote-text)}#queuePanel .queue-actions button.vote.on{background:var(--queue-vote-on);color:var(--queue-vote-on-text)}.activity{display:grid;gap:var(--sc-space-xs);font-size:.78rem;color:var(--muted);max-height:160px;overflow:auto}.activity .ev{display:flex;gap:7px}.activity time{color:var(--dim);white-space:nowrap}.empty{color:var(--muted);border:1px dashed var(--border);border-radius:var(--sc-radius-sm);padding:var(--sc-space-md);text-align:center}
header{padding:var(--sc-space-lg) 0;border-bottom:1px solid var(--header-line)}header h1{font-size:clamp(1.6rem,5vw,2.2rem);letter-spacing:-.04em}
nav{display:flex;flex-wrap:wrap;gap:var(--sc-space-xs);margin:var(--sc-space-md) 0}nav a{display:inline-flex;align-items:center;min-height:44px;padding:0 var(--sc-space-md);border-radius:var(--sc-radius-sm);background:var(--nav);color:var(--on-nav);text-decoration:none}nav a:hover{background:var(--nav-hover)}
#login{max-width:30rem;margin:24px auto}#login button{width:100%}#pin{letter-spacing:.25em}button:not(.secondary):not(.vote){color:var(--entry-text)}
.chip{display:inline-block;margin-top:var(--sc-space-xs);padding:2px 10px;border-radius:var(--sc-radius-pill);font-size:.78rem;font-weight:600;background:var(--line);color:inherit;white-space:nowrap}
.queue-item.pinned{grid-template-columns:minmax(0,1fr) auto;position:relative}
.queue-item.pinned progress{grid-column:1/-1;width:100%;height:6px}
.queue-item.pinned .queue-actions{align-self:start}
.queue-item.now .chip,.queue-item.incoming[data-stage="receiving"] .chip{background:var(--accent);color:var(--on-accent)}
.queue-item.now{border-left:4px solid var(--accent);padding-left:10px}
@media(max-width:480px){.queue-item{grid-template-columns:minmax(0,1fr)}.queue-actions{justify-content:flex-start}}
@media(prefers-reduced-motion:reduce){*,*::before,*::after{animation:none!important;transition:none!important;scroll-behavior:auto!important}}
/* Issue 4445: the Settings "Reduce motion" toggle sets this attribute before first
   paint, so an explicit per-browser choice calms the splash, level meters and
   playhead without changing the operating system setting. */
html[data-sc-reduce-motion] *,html[data-sc-reduce-motion] *::before,html[data-sc-reduce-motion] *::after{animation:none!important;transition:none!important;scroll-behavior:auto!important}
:focus-visible{outline:3px solid var(--focus);outline-offset:2px}@media(max-width:480px){main{padding:var(--sc-space-md)}section{padding:15px}}

/* Guest-first room layout: semantic tokens, progressive disclosure and touch-safe help. */
[hidden]{display:none!important}
/* Owner request: every pane fills the window width instead of a centred 1120px column. */
main{max-width:none;padding:clamp(var(--sc-space-md),3vw,28px)}
.site-mark{display:grid;place-items:center;flex:none;width:48px;height:48px;border-radius:var(--sc-radius-md);background:var(--accent);color:var(--on-accent);font-size:1.6rem;font-weight:800}
.eyebrow{font-size:.74rem;font-weight:800;letter-spacing:.1em;text-transform:uppercase;color:var(--muted)}
#login{max-width:660px;margin:24px auto}
#login h2{font-size:clamp(1.4rem,4vw,1.85rem);letter-spacing:-.025em}
#login .steps{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:var(--sc-space-sm);padding:0;margin:var(--sc-space-xl) 0;list-style:none}
#login .steps li{background:var(--input);border:1px solid var(--line);border-radius:var(--sc-radius-sm);padding:var(--sc-space-md);min-width:0;font-size:.88rem}
.steps strong{display:block;margin-bottom:var(--sc-space-xs);color:var(--text)}
#getStarted{padding:var(--sc-space-md);margin:0}
.get-started-head{display:flex;align-items:center;justify-content:space-between;gap:var(--sc-space-sm)}
#getStarted .get-started-head h2{font-size:1rem;line-height:1.3;margin:0}
#getStarted #getStartedHide{width:auto;min-height:44px;padding:0 var(--sc-space-md);flex:none}
.get-started-steps{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:var(--sc-space-md);padding:0;margin:var(--sc-space-xs) 0;list-style:none}
.get-started-steps li{display:flex;flex-direction:column;gap:var(--sc-space-xs);border-inline-start:2px solid var(--line);padding-inline-start:var(--sc-space-md);min-width:0;font-size:.88rem}
.get-started-steps li[data-done="1"]{border-inline-start-color:var(--accent)}
.get-started-steps strong{margin:0;font-size:.88rem}
.get-started-state{font-weight:650;font-size:.78rem;color:var(--muted)}
.get-started-steps li[data-done="1"] .get-started-state{color:var(--accent)}
.get-started-detail{color:var(--muted)}
.get-started-links{display:flex;flex-wrap:wrap;gap:0 var(--sc-space-sm);margin-top:auto}
#getStartedHealth{margin:0;font-size:.8rem}
.field-hint,.section-desc{font-size:.88rem;line-height:1.5;color:var(--muted);margin:0 0 var(--sc-space-md)}
.field-hint{margin:6px 0}
#activityLog{list-style:none;margin:6px 0;padding:6px 10px;max-height:7.5em;overflow-y:auto;font:12px/1.5 ui-monospace,monospace;border:1px solid rgba(128,128,128,.35);border-radius:var(--sc-radius-sm)}#activityLog:empty{display:none}#activityLog li[data-level="warn"]{color:var(--warn)}#activityLog li[data-level="error"]{color:var(--danger)}#activityLog li[data-level="ok"]{color:var(--ok)}#recoveryBanner{margin:var(--sc-space-sm) 0;padding:10px var(--sc-space-md);border-radius:var(--sc-radius-sm);border:1px solid currentColor;font-weight:600}
#takeoverFailed{color:var(--danger)}#recoveryBanner[data-level="warn"]{color:var(--warn)}#recoveryBanner[data-level="info"]{color:var(--info)}#recoveryBanner[data-level="error"]{color:var(--danger)}
#dashboard{display:grid;grid-template-columns:minmax(0,1fr);gap:14px}
#dashboard>section,#dashboard>details,#dashboard>.welcome,#dashboard>p{margin:0;min-width:0}
#dashboard>nav,#dashboard>.welcome,#dashboard>#errorDash,#dashboard>#advancedPanel,#dashboard>#castEntry,#dashboard>#meshPanel{grid-column:1/-1}
#dashboard nav{position:sticky;top:0;z-index:10;display:flex;flex-wrap:nowrap;overflow-x:auto;gap:6px;margin:0;padding:var(--sc-space-sm) 0;background:var(--bg);scrollbar-width:thin}
#dashboard nav a{white-space:nowrap;flex:none}
/* Preserve the compact Queue tab's 104 px pre-typography baseline. */
@media(max-width:560px){#dashboard nav a[href="#queuePanel"]{flex:0 0 104px}}
.welcome{background:var(--card);border:1px solid var(--line);border-radius:var(--sc-radius-md);padding:var(--sc-space-lg) 20px}
.welcome h2{font-size:1.2rem;margin:6px 0}
.quick-links{display:flex;gap:var(--sc-space-sm);flex-wrap:wrap;margin-top:var(--sc-space-md)}
.quick-links a{display:inline-flex;align-items:center;min-height:44px;padding:var(--sc-space-sm) 14px;border-radius:var(--sc-radius-sm);border:1px solid var(--border);text-decoration:none;color:var(--text);background:var(--input);font-weight:650}
.quick-links a:hover,.quick-links button:hover{background:var(--nav-hover)}
.quick-links button{display:inline-flex;align-items:center;min-height:44px;padding:var(--sc-space-sm) 14px;border-radius:var(--sc-radius-pill);border:1px solid var(--line);color:var(--text);background:var(--card);font-weight:650;font-size:inherit}
.room-link{display:grid;grid-template-columns:minmax(0,1fr) auto;gap:var(--sc-space-sm);align-items:end;border-top:1px solid var(--line);padding-top:var(--sc-space-md);margin-top:14px}
.room-link label{grid-column:1/-1;margin:0;font-weight:650}
.room-link input{min-width:0;margin:0;background:var(--input)}
.room-link button{white-space:nowrap;min-height:44px}
.room-link #roomLinkStatus{grid-column:1/-1;margin:0;min-height:1.2em}
@media(max-width:350px){.room-link{grid-template-columns:minmax(0,1fr)}.room-link button{width:100%}}
.room-heading{display:flex;gap:10px;justify-content:space-between;align-items:baseline;flex-wrap:wrap}
.room-heading h2{margin:0 0 9px}
#dashboard section{scroll-margin-top:78px}
#playback .actions button{min-height:52px}
#playback #title{overflow-wrap:anywhere;display:-webkit-box;-webkit-box-orient:vertical;-webkit-line-clamp:3;overflow:hidden}
#playback #volume{margin-top:5px}
#findPanel .find-intro{display:flex;justify-content:space-between;gap:var(--sc-space-md);align-items:baseline;flex-wrap:wrap}
#findPanel .find-intro h2{margin:0}
#findPanel .find-search{background:var(--input);border:1px solid var(--line);border-radius:var(--sc-radius-md);padding:clamp(var(--sc-space-md),2.5vw,var(--sc-space-xl));margin:14px 0 18px;min-width:0}
#findPanel .find-field{display:grid;grid-template-columns:minmax(0,1fr) auto;gap:var(--sc-space-sm);align-items:center}
#findPanel #findInput{min-width:0;margin:0;font-size:1.05rem;min-height:48px;background:var(--card)}
#findPanel #findClear,#findPanel #findSubmit{min-height:48px;padding-inline:var(--sc-space-md)}
#findPanel .find-field{position:relative}
#findPanel .find-suggest{position:absolute;top:100%;left:0;right:0;z-index:20;margin:var(--sc-space-xs) 0 0;padding:var(--sc-space-xs) 0;list-style:none;max-height:min(45vh,360px);overflow-y:auto;background:var(--card);border:1px solid var(--line);border-radius:var(--sc-radius-sm);box-shadow:0 8px 24px rgba(0,0,0,.35)}
#findPanel .find-suggest[hidden]{display:none}
#findPanel .find-suggest li{display:flex;flex-direction:column;justify-content:center;min-height:44px;padding:var(--sc-space-sm) var(--sc-space-md);cursor:pointer;overflow-wrap:anywhere}
#findPanel .find-suggest li span{font-size:.85rem}
#findPanel .find-suggest li:hover,#findPanel .find-suggest li[aria-selected="true"]{background:var(--accent);color:var(--on-accent)}
#findPanel .find-suggest li:hover span,#findPanel .find-suggest li[aria-selected="true"] span{color:var(--on-accent)}
#findPanel .find-sources{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:var(--sc-space-sm);margin-top:var(--sc-space-sm);align-items:start}
#findPanel .find-source{padding:var(--sc-space-md);border:1px solid var(--line);border-radius:var(--sc-radius-sm);background:var(--card);min-width:0}
#findPanel .find-source button{width:100%;min-height:44px}
#findPanel .find-source p{margin:6px 0 0}
@media (max-width:520px){#findPanel .find-sources{grid-template-columns:1fr}}
#findChips{display:flex;flex-wrap:wrap;gap:6px;margin-top:10px}
#findPanel #findChips button{min-height:44px;padding:var(--sc-space-sm) 13px}
#findPanel #findChips button[aria-pressed="true"]{background:var(--accent);color:var(--on-accent)}
#findPanel .find-results-head{display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:var(--sc-space-sm);margin-top:18px}
#findPanel #findOnlineStatus{margin:var(--sc-space-md) 0 0;font-weight:600}#findPanel #findRefresh{min-height:44px;margin-top:var(--sc-space-xs)}
#findPanel .find-results-head h3{margin:0;font-size:1.1rem}
#findPanel #findStatus{margin:6px 0 var(--sc-space-md);overflow-wrap:anywhere}
#findPanel .find-list{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,300px),1fr));gap:var(--sc-space-sm);margin:var(--sc-space-sm) 0 18px}
#findPanel .find-list .queue-item{display:flex;flex-direction:column;align-items:stretch;justify-content:space-between;gap:10px;border:1px solid var(--line);border-radius:var(--sc-radius-sm);padding:var(--sc-space-md);background:var(--input);min-width:0}
#findPanel .find-list .queue-item strong{font-size:1rem;white-space:normal;overflow-wrap:anywhere;line-height:1.35}
#findPanel .find-list .queue-item .muted{font-size:.85rem;line-height:1.45}
#findPanel .find-list .queue-actions{justify-content:flex-start}
#findPanel .find-list .queue-actions button{min-height:44px;padding:var(--sc-space-sm) var(--sc-space-md);width:100%}
#findPanel .find-list .field-hint:empty{display:none}
#findPanel #youtubeResults,#findPanel #magnetResults{grid-template-columns:1fr;gap:0;border:1px solid var(--line);border-radius:var(--sc-radius-sm);overflow:hidden}
#findPanel #youtubeResults .queue-item,#findPanel #magnetResults .queue-item{flex-direction:row;align-items:center;justify-content:space-between;gap:var(--sc-space-md);border:0;border-radius:0;border-top:1px solid var(--line);padding:var(--sc-space-sm) var(--sc-space-md)}
#findPanel #youtubeResults .queue-item:first-child,#findPanel #magnetResults>:first-child{border-top:0}
#findPanel #youtubeResults .queue-item>div:first-child,#findPanel #magnetResults .queue-item>div:first-child{min-width:0;flex:1}
#findPanel #youtubeResults .queue-actions,#findPanel #magnetResults .queue-actions{flex:0 0 auto;flex-wrap:nowrap}
#findPanel #youtubeResults .queue-actions button,#findPanel #magnetResults .queue-actions button{width:auto;min-height:44px;white-space:nowrap}
@media(max-width:520px){#findPanel #youtubeResults .queue-item,#findPanel #magnetResults .queue-item{flex-wrap:wrap}#findPanel #youtubeResults .queue-actions,#findPanel #magnetResults .queue-actions{width:100%}}
#magnetResultsPanel #magnetLiveSummary{margin:var(--sc-space-xs) 0;color:var(--text);font-variant-numeric:tabular-nums}
#magnetResultsPanel #magnetLiveSummary:empty,#findOnlineOffers:not(:has(a)):not(:has(#findOnlineSummary:not(:empty))),#findOnlineSummary:empty{display:none}
#findPanel .find-list .find-group{grid-column:1/-1;list-style:none}#findPanel .find-list .find-group .find-list{display:grid;gap:var(--sc-space-sm);padding:0;margin:0}#findPanel #magnetResults .find-group .find-list,#findPanel #magnetResults .find-season .find-list{grid-template-columns:minmax(0,1fr);gap:0}#findPanel #magnetResults .queue-item>div:first-child{flex:1 1 0}#findPanel #magnetResults .queue-item strong{display:block;overflow-wrap:break-word}#findPanel #magnetResults .queue-item .muted{overflow-wrap:anywhere}#findPanel #magnetResults .queue-item .queue-actions{max-width:100%}@media(max-width:520px){#findPanel #magnetResults .queue-item>div:first-child{flex-basis:100%}#findPanel #magnetResults .queue-actions{flex-wrap:wrap}}#findPanel .find-list .find-group-head{cursor:pointer;min-height:40px;display:flex;align-items:center;margin:var(--sc-space-sm) 0 0;font-weight:700;font-size:.9rem;letter-spacing:.02em;color:var(--muted)}#magnetResultsPanel .find-kind{position:relative;display:flex;flex-wrap:wrap;gap:var(--sc-space-sm);align-items:center;margin:var(--sc-space-sm) 0}#magnetResultsPanel .find-kind-chip{min-height:40px;border-radius:var(--sc-radius-pill)}#magnetResultsPanel .find-kind-menu{display:flex;flex-wrap:wrap;gap:var(--sc-space-sm)}#magnetResultsPanel .find-kind-menu[hidden],#magnetResultsPanel .find-kind[hidden]{display:none}#magnetResultsPanel .find-kind-menu button[aria-pressed=true]{font-weight:700}#findPanel .find-bar{position:sticky;bottom:0;z-index:5;display:flex;flex-wrap:wrap;gap:var(--sc-space-sm);align-items:center;padding:var(--sc-space-sm);background:var(--card,Canvas);border-top:1px solid var(--muted)}#findPanel .find-bar[hidden]{display:none}#findPanel .find-pick{order:-1}#findPanel .find-pick,#findPanel .find-pick-all{margin:0 var(--sc-space-sm) 0 0;width:20px;flex:0 0 20px;min-width:20px;min-height:20px}#findPanel .find-list .find-season{list-style:none}#findPanel .find-list .find-season .find-list{display:grid;gap:var(--sc-space-sm);padding:0;margin:0}#findPanel .find-list .find-season-head{cursor:pointer;min-height:36px;display:flex;align-items:center;margin:var(--sc-space-sm) 0 0;font-weight:600;font-size:.85rem;color:var(--muted)}
/* Compact Find work and acquisition lists, not the generic card grid (issue 8572). */
#findPanel .find-work-catalogue{border:1px solid var(--line);border-radius:var(--sc-radius-sm);margin:var(--sc-space-sm) 0;min-width:0}
#findPanel .find-work-catalogue[hidden],#findPanel .find-work-group[hidden]{display:none}
#findPanel .find-work-group+.find-work-group{border-top:1px solid var(--line)}
#findPanel .find-work-group>.find-group-head,#findPanel #magnetResults .find-group-head,#findPanel #magnetResults .find-season-head{min-height:32px;margin:0;padding:var(--sc-space-xs) var(--sc-space-sm);box-sizing:border-box}
#findPanel .find-work-group>.find-list{display:grid;grid-template-columns:minmax(0,1fr);list-style:none;gap:0;margin:0;padding:0}
#findPanel .find-work-group .queue-item{display:block;min-width:0;border:0;border-top:1px solid var(--line);border-radius:0;padding:0 var(--sc-space-sm)}
#findPanel .find-work-details>summary{min-height:30px;cursor:pointer;align-items:center;box-sizing:border-box;padding:var(--sc-space-xs) 0}
#findPanel .find-work-details>summary img,#findPanel .find-work-noposter{flex:0 0 46px;width:46px;height:69px;object-fit:contain;vertical-align:middle}
#findPanel .find-work-noposter{display:inline-block;background:var(--line);border-radius:var(--sc-radius-sm)}
#findPanel .find-work-details>summary img[hidden]{display:none}
#findPanel .find-list .find-work-details strong{font-size:.9rem;line-height:1.25;min-width:0;flex:1}
#findPanel .find-list .find-work-link{display:block;font-size:.8rem;font-weight:400}
#findPanel .find-work-details>.muted,#findPanel .find-work-empty{font-size:.8rem;line-height:1.3;padding:var(--sc-space-xs) var(--sc-space-sm) 6px;overflow-wrap:anywhere}
#findPanel #magnetResults .queue-item{padding:var(--sc-space-xs) var(--sc-space-sm);gap:var(--sc-space-sm)}
#findPanel #magnetResults .find-pick{width:20px;min-width:20px;flex:0 0 20px}
#findPanel #magnetResults .queue-item strong{font-size:.9rem;line-height:1.25}
#findPanel #magnetResults .queue-item>div:first-child .muted{display:inline;font-size:.8rem;line-height:1.3}
#findPanel #magnetResults .queue-item>div:first-child>a:not([hidden]){font-size:.8rem;margin-inline-start:.5em;overflow-wrap:anywhere}
@media(max-width:520px){#findPanel .find-work-group>.find-group-head,#findPanel .find-work-details>summary,#findPanel #magnetResults .find-group-head,#findPanel #magnetResults .find-season-head{min-height:40px}#findPanel #magnetResults .queue-item>div:first-child>a:not([hidden]){display:inline-block;min-height:24px}}
#findPanel #findOnlineOffers .find-watch,#findPanel .find-work-details .find-watch{display:flex;flex-wrap:wrap;gap:var(--sc-space-sm);margin:var(--sc-space-sm) 0}#findPanel #findOnlineOffers .find-watch:empty,#findPanel .find-work-details .find-watch:empty{display:none}#findPanel #findOnlineOffers .find-watch-chip,#findPanel .find-work-details .find-watch-chip{display:inline-flex;align-items:center;min-height:40px;padding:0 var(--sc-space-md);border-radius:var(--sc-radius-pill);border:1px solid var(--line,currentColor);font-size:.85rem;text-decoration:none;color:inherit}
#findPanel .find-availability{font-weight:650}
#findPanel #youtubeResultsPanel{box-shadow:none;margin-top:var(--sc-space-md)}
/* One compact line per video at every width: thumbnail, two-line title, channel and time, action (issue 9363). */
#findPanel #youtubeResults .queue-item{flex-wrap:nowrap;gap:var(--sc-space-sm);padding:var(--sc-space-xs) var(--sc-space-sm)}
#findPanel #youtubeResults .yt-thumb{flex:0 0 96px;width:96px;height:54px;object-fit:cover;background:var(--line);border-radius:var(--sc-radius-sm)}
#findPanel #youtubeResults .yt-info{flex:1 1 0;min-width:0}
#findPanel #youtubeResults .queue-item strong{display:-webkit-box;-webkit-box-orient:vertical;-webkit-line-clamp:2;overflow:hidden;font-size:.9rem;line-height:1.25}
#findPanel #youtubeResults .yt-info .muted{display:flex;font-size:.8rem;line-height:1.3;white-space:nowrap;overflow:hidden}
#findPanel #youtubeResults .yt-channel{min-width:0;overflow:hidden;text-overflow:ellipsis}#findPanel #youtubeResults .yt-len{flex:none;white-space:pre}
#findPanel #youtubeResults .queue-actions{width:auto}
#findPanel #youtubeMore{width:100%;margin-top:var(--sc-space-sm)}
@media(max-width:520px){#findPanel #youtubeResults .queue-item{gap:6px;padding:2px 6px}#findPanel #youtubeResults .yt-thumb{flex-basis:56px;width:56px;height:32px}#findPanel #youtubeResults .queue-item strong{font-size:.82rem;line-height:1.15}#findPanel #youtubeResults .yt-info .muted{font-size:.72rem;line-height:1.2}#findPanel #youtubeResults .queue-actions button{white-space:normal;min-width:44px;max-width:5em;min-height:44px;padding:2px var(--sc-space-xs);font-size:.75rem;line-height:1.15}}
#findPanel #libraries{margin-top:var(--sc-space-lg)}
#findPanel #findEmpty{padding:18px;text-align:left}
#findPanel #findEmpty p{margin:5px 0}
@media(max-width:360px){#findPanel .find-field{grid-template-columns:minmax(0,1fr) auto}#findPanel #findClear{padding-inline:var(--sc-space-sm)}}
#findChips button[aria-pressed="true"]{outline:2px solid var(--focus);outline-offset:1px}
#queuePanel{border-top:3px solid var(--accent)}
#queuePanel .contribute{display:flex;flex-wrap:wrap;align-items:center;gap:var(--sc-space-sm);margin:0 0 var(--sc-space-sm);padding:0 0 var(--sc-space-sm);border-bottom:var(--hair);min-width:0}
#queuePanel #contributeHeading{font-size:.85rem;color:var(--muted);white-space:nowrap}
#queuePanel .queue-add-links{display:flex;flex:1 1 auto;flex-wrap:wrap;align-items:center;gap:var(--sc-space-xs);min-width:0}
#queuePanel .queue-add-links :is(a,button){display:flex;align-items:center;justify-content:center;min-height:44px;max-width:100%;padding:var(--sc-space-xs) var(--sc-space-sm);border:1px solid var(--border);border-radius:var(--sc-radius-sm);background:var(--card);color:var(--text);text-decoration:none;overflow-wrap:anywhere;font-size:.85rem;line-height:1.25;text-align:center}
#queuePanel .queue-add-links :is(a,button)[hidden]{display:none}
#queuePanel .queue-add-links :is(a,button):first-child{border-color:var(--accent)}
#queuePanel .queue-add-links :is(a,button):hover{background:var(--nav-hover);border-color:var(--accent)}
#queuePanel .queue-add-links :is(a,button):focus-visible{outline:3px solid var(--focus);outline-offset:2px}
@media(max-width:560px){#queuePanel .queue-add-links{flex-basis:100%}#queuePanel .queue-add-links :is(a,button){flex:1 1 auto}}
#queuePanel #linkAcquisition{margin-top:var(--sc-space-md);min-width:0;box-shadow:none;border:1px solid var(--line);padding:var(--sc-space-md)}
#linkForm{display:grid;gap:var(--sc-space-sm)}#linkForm label{margin:0}#linkForm input[type="text"]{min-width:0}#linkForm button{justify-self:start;max-width:100%}
#linkForm .toggle{border-top:1px solid var(--line);padding-top:10px}#linkAvailability{margin:var(--sc-space-sm) 0;overflow-wrap:anywhere}
#libraryCopiesPanel,#linkJobPanel{margin:var(--sc-space-md) 0 0;padding:10px;border:1px solid var(--line);border-radius:var(--sc-radius-sm);box-shadow:none}
.season-head{display:flex;flex-wrap:wrap;align-items:center;gap:var(--sc-space-sm);margin:var(--sc-space-md) 0 var(--sc-space-xs)}
.season-head h4{margin:0;font-size:1rem}.season-head button{margin-left:auto;min-height:44px}.season-head button+button{margin-left:0}
#libraryCopiesPanel h3,#linkJobPanel h4{margin:0 0 var(--sc-space-sm);font-size:.95rem}
#queuePanel #clearQueue{margin:var(--sc-space-sm) 0 var(--sc-space-xs)}
#queuePanel #queue{margin:var(--sc-space-md) 0 0}
#queuePanel .queue-actions button{min-height:44px;min-width:44px}
#queuePanel #clearQueue,#findChips .tiny{min-height:44px}
.toggle{display:flex;align-items:flex-start;gap:10px;min-height:44px;padding:var(--sc-space-sm) 0}
.toggle input[type="checkbox"]{width:20px;min-height:20px;height:20px;flex:none;margin:1px 0 0;accent-color:var(--accent)}
.toggle span{flex:1;min-width:0}
.help{border-top:1px solid var(--line);margin-top:14px;padding-top:11px}
.help summary{font-weight:650;cursor:pointer;min-height:44px;display:flex;align-items:center;gap:7px;color:var(--text)}
.help summary::marker{color:var(--accent)}
.help .help-body{background:var(--input);border:1px solid var(--line);border-radius:var(--sc-radius-sm);padding:var(--sc-space-md) 14px;margin-top:7px;font-size:.87rem;line-height:1.55}
.help .help-body p{margin:.4rem 0}.help .help-body p:first-child{margin-top:0}.help .help-body p:last-child{margin-bottom:0}
#advancedPanel{background:var(--card);border:1px solid var(--line);border-radius:var(--sc-radius-md);padding:var(--sc-space-lg) 20px;scroll-margin-top:78px}
#advancedPanel>h2,#localLivePanel>h2{margin:0 0 var(--sc-space-sm)}
#advancedPanel>p{font-size:.88rem;margin:6px 0}
.advanced-grid{display:grid;grid-template-columns:minmax(0,1fr);gap:var(--sc-space-md);margin-top:14px}
.advanced-grid>section{margin:0;box-shadow:none;border:1px solid var(--line);min-width:0}
.advanced-grid h3{font-size:1rem;margin:0 0 var(--sc-space-sm)}
#dashboard #errorDash:not(:empty){background:var(--input);padding:var(--sc-space-md);border-radius:var(--sc-radius-sm)}
/* An empty live region stays mounted for announcements, but occupies no grid row. */
#dashboard>#errorDash:empty{position:absolute;width:1px;height:1px;overflow:hidden;clip-path:inset(50%)}
#queuePanel #uploadCard{min-width:0;margin-top:var(--sc-space-md);padding:var(--sc-space-md);border:1px solid var(--line);border-radius:var(--sc-radius-md);background:var(--input);box-shadow:none}
#uploadCard #videoFile{max-width:100%}
.transfer-journey{margin:14px 0;padding:14px;border:1px solid var(--line);border-radius:var(--sc-radius-md);background:var(--input);min-width:0}
.transfer-steps{display:grid;grid-template-columns:repeat(5,minmax(0,1fr));gap:5px;padding:0;margin:0 0 14px;list-style:none}
.transfer-steps li{display:grid;justify-items:center;text-align:center;align-content:start;gap:6px;font-size:.69rem;line-height:1.25;color:var(--muted);min-width:0}
.stage-dot{display:grid;place-items:center;width:27px;height:27px;border:1px solid var(--line);border-radius:50%;font-weight:700;background:var(--card);color:var(--text)}
.transfer-steps li.done .stage-dot{background:var(--accent);color:var(--on-accent);border-color:var(--accent)}
.transfer-steps li.active{font-weight:750;color:var(--text)}.transfer-steps li.active .stage-dot{outline:2px solid var(--focus);outline-offset:2px}
.transfer-route{display:flex;align-items:center;justify-content:center;flex-wrap:wrap;gap:7px;font-size:.78rem;padding:10px 6px;border-radius:var(--sc-radius-sm);border:1px dashed var(--line);overflow-wrap:anywhere}
.transfer-route strong{color:var(--text)}
.transfer-meter,.transfer-stats{display:flex;align-items:center;justify-content:space-between;gap:var(--sc-space-md);flex-wrap:wrap}
.transfer-meter{margin:13px 0 7px}.transfer-stats{margin:var(--sc-space-sm) 0 0;font-variant-numeric:tabular-nums;color:var(--muted);font-size:.8rem}
#uploadStatus{overflow-wrap:anywhere;min-height:1.3em}
.tech-details{margin-top:var(--sc-space-md);border-top:1px solid var(--line);padding-top:6px}
.tech-details>summary{cursor:pointer;min-height:44px;display:flex;align-items:center;font-weight:650;color:var(--muted)}
.transfer-live{border-top:0;margin-top:6px;padding-top:0;min-width:0}
.transfer-live h3{font-size:.95rem;margin:0 0 var(--sc-space-sm)}
.transfer-live-file{font-weight:650;overflow-wrap:anywhere;margin:0 0 var(--sc-space-sm)}
.transfer-live-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,145px),1fr));gap:var(--sc-space-sm);margin:0}
.transfer-live-grid div{border:1px solid var(--line);border-radius:var(--sc-radius-sm);padding:var(--sc-space-sm);min-width:0}
.transfer-live-grid dt{font-size:.72rem;color:var(--muted);margin-bottom:var(--sc-space-xs)}
.transfer-live-grid dd{margin:0;font-size:.84rem;font-variant-numeric:tabular-nums;overflow-wrap:anywhere}
.transfer-live #transferEvents{white-space:pre-wrap;overflow-wrap:anywhere;max-height:180px;overflow:auto;margin:var(--sc-space-sm) 0 0;font-size:.76rem;line-height:1.55;font-family:inherit;color:var(--text)}
.transfer-live details{margin-top:10px}
.transfer-live summary{cursor:pointer;font-weight:650;min-height:44px;align-content:center}
#uploadCard.drop-active{outline:3px dashed var(--focus);outline-offset:3px}
#uploadCard .upload-view-queue{display:inline-flex;align-items:center;min-height:44px;padding:9px 10px;font-weight:650;color:var(--accent);text-decoration:underline;text-underline-offset:3px}
#uploadCard .actions{align-items:center}
#queuePanel .queue-position{display:inline-block;margin-right:var(--sc-space-sm);padding:2px 7px;border-radius:var(--sc-radius-sm);background:var(--input);color:var(--muted);font-variant-numeric:tabular-nums}
#queuePanel .queue-actions button[data-queue-action="play"]{background:var(--accent);color:var(--on-accent)}
#queuePanel .queue-actions button[data-queue-action="remove"]{border:1px solid var(--line)}
#queuePanel .queue-actions{justify-content:flex-start;row-gap:6px}
#queuePanel .queue-actions button{min-height:44px;padding:7px 11px;white-space:nowrap}
#queuePanel .queue-select{width:20px;height:20px;vertical-align:middle;margin:0 var(--sc-space-sm) 0 0;accent-color:var(--accent)}
#queueFeedback{min-height:1.4em;padding:7px 10px;border-radius:var(--sc-radius-sm);background:var(--input)}
#queuePanel #queue{display:grid;gap:var(--sc-space-sm);padding:0;list-style:none}
#queuePanel #queue > .queue-item{box-sizing:border-box;min-width:0;padding:var(--sc-space-md);gap:10px;border:1px solid var(--border);border-radius:var(--sc-radius-sm);background:var(--input)}
#queuePanel #queue > .queue-item:first-child{border-top:1px solid var(--border)}
#queuePanel #queue > .queue-item.now{border-left:4px solid var(--accent)}
#queuePanel #queue > .queue-item.incoming{border-style:dashed}
#queuePanel #queue > .queue-item strong{white-space:normal;overflow-wrap:anywhere;line-height:1.35}
#queuePanel #queue > .queue-item:not(.pinned) .queue-actions{border-top:1px solid var(--line);padding-top:var(--sc-space-sm)}
#queuePanel #queue > .queue-item:not(.pinned) .chip{font-variant-numeric:tabular-nums}
@media(min-width:560px){#queuePanel .queue-item{grid-template-columns:minmax(0,1fr)}#queuePanel .queue-actions{justify-content:flex-start}}
@media(max-width:380px){.transfer-journey{padding:10px}.transfer-steps{gap:2px}.transfer-steps li{font-size:.62rem}.stage-dot{width:23px;height:23px}}

@media(min-width:820px){
  #dashboard{grid-template-columns:minmax(0,1.1fr) minmax(0,.9fr)}
  #dashboard>nav,#dashboard>.welcome,#dashboard>#errorDash,#dashboard>#advancedPanel,#dashboard>#castEntry,#dashboard>#meshPanel{grid-column:1/-1}
  #dashboard>#playback{grid-column:1}
  #dashboard>#findPanel{grid-column:2}
  #dashboard>#queuePanel{grid-column:1/-1}
  #peoplePanel{grid-column:1/-1}
  .advanced-grid{grid-template-columns:repeat(2,minmax(0,1fr))}
}
@media(max-width:560px){
  #login .steps{grid-template-columns:1fr}
  .get-started-steps{grid-template-columns:1fr}
  #login .steps li{padding:9px var(--sc-space-md)}
  .site-mark{width:42px;height:42px}
  .welcome{padding:14px}
  .actions button{flex:1 1 42%}
  #dashboard nav{margin-inline:-4px}
}

/* Ticket 591 refresh: sticky app bar with a permanent Home control, rounded system
   type, a clear surface hierarchy and Now Playing as the room's focal "screen".
   Colours come only from the tested tokens above. */
:root{--font:var(--sc-font-family);--r-lg:var(--sc-radius-lg);--r-md:var(--sc-radius-md);--r-sm:var(--sc-radius-sm);font-family:var(--font)}
body{font-family:var(--font);-webkit-font-smoothing:antialiased;text-rendering:optimizeLegibility;
  background:var(--bg);background-image:radial-gradient(120% 60% at 50% -10%,color-mix(in srgb,var(--accent) 14%,transparent),transparent 60%);background-attachment:fixed}
h1,h2,h3{color:var(--text);letter-spacing:-.018em;font-weight:720}
h2{font-size:1.18rem}
#elapsed,#duration,#volumeText,.transfer-stats,time{font-variant-numeric:tabular-nums}
header.app-bar{position:sticky;top:0;z-index:30;display:flex;align-items:center;gap:var(--sc-space-md);height:var(--bar-h);
  padding:0 max(14px,env(safe-area-inset-right)) 0 max(14px,env(safe-area-inset-left));border-bottom:1px solid var(--line);
  background:var(--bg);background:color-mix(in srgb,var(--bg) 84%,transparent);-webkit-backdrop-filter:saturate(1.5) blur(16px);backdrop-filter:saturate(1.5) blur(16px)}
.home-btn{display:inline-flex;align-items:center;gap:var(--sc-space-sm);flex:none;min-height:44px;padding:0 18px 0 13px;border-radius:var(--sc-radius-pill);
  background:var(--accent);color:var(--on-accent);font-weight:750;font-size:.98rem;text-decoration:none;box-shadow:0 6px 18px var(--shadow)}
.home-btn svg{width:22px;height:22px;fill:currentColor}
.home-btn:hover{filter:brightness(1.08)}.home-btn:active{transform:scale(.97)}
.brand{display:flex;align-items:center;gap:10px;flex:none}
.brand h1{margin:0;font-size:1.12rem;letter-spacing:-.02em;white-space:nowrap}
.sc-version{flex:none;font-size:.74rem;font-weight:650;font-variant-numeric:tabular-nums;color:var(--muted);border:1px solid var(--line);border-radius:var(--sc-radius-pill);padding:2px var(--sc-space-sm);white-space:normal;line-height:1.2;text-align:center}
.brand .site-mark{width:44px;height:44px;border-radius:var(--sc-radius-md);font-size:1.2rem;text-decoration:none;background:linear-gradient(135deg,var(--accent),var(--vote-on));transition:transform .12s ease,box-shadow .12s ease}
.brand .site-mark{background:var(--boot-bg)}.brand .site-mark svg{width:30px;height:30px;display:block}
@media(forced-colors:active){.brand .site-mark{border:1px solid ButtonText;background:Canvas}.brand .site-mark svg g{stroke:ButtonText}}
.brand .site-mark:hover{transform:translateY(-1px);box-shadow:0 6px 16px var(--shadow)}
.bar-now{margin-left:auto;flex:0 1 auto;display:flex;align-items:center;gap:9px;min-width:0;max-width:min(44vw,360px);min-height:44px;padding:0 15px;
  border-radius:var(--sc-radius-pill);border:1px solid var(--line);background:var(--card);color:var(--text);text-decoration:none;font-size:.88rem}
.bar-now:hover{border-color:var(--accent)}
.bar-dot{flex:none;width:9px;height:9px;border-radius:50%;background:var(--accent);box-shadow:0 0 0 4px color-mix(in srgb,var(--accent) 25%,transparent)}
.bar-now.paused .bar-dot{background:var(--dim);box-shadow:none}
.bar-now-text{min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.bar-now-label{color:var(--muted)}
#barNowTitle{font-weight:680}
main{padding-top:6px}
.site-intro:focus{outline:none}
.site-intro{scroll-margin-top:var(--bar-h)}
.site-intro{margin:14px 2px var(--sc-space-xs);font-size:.95rem}
#dashboard nav{top:calc(var(--bar-h) + 6px);z-index:20;margin-inline:-10px;padding:var(--sc-space-sm) 10px;border-radius:var(--sc-radius-lg);background:var(--bg);background:color-mix(in srgb,var(--bg) 90%,transparent);-webkit-backdrop-filter:blur(14px);backdrop-filter:blur(14px)}
#dashboard nav a{min-height:40px;padding:0 15px;border-radius:var(--sc-radius-pill);font-size:.9rem;font-weight:620;border:1px solid var(--line);background:var(--card);color:var(--on-nav)}
#dashboard nav a:hover{background:var(--nav-hover)}
#dashboard[data-room-blade="homePanel"]>:not(nav):not(#errorDash):not(#homePanel),
#dashboard[data-room-blade="projectsPanel"]>:not(nav):not(#errorDash):not(#projectsPanel),
#dashboard[data-room-blade="queuePanel"]>:not(nav):not(#errorDash):not(#queuePanel),
#dashboard[data-room-blade="peoplePanel"]>:not(nav):not(#errorDash):not(#peoplePanel),
#dashboard[data-room-blade="meshPanel"]>:not(nav):not(#errorDash):not(#meshPanel),
#dashboard[data-room-blade="findPanel"]>:not(nav):not(#errorDash):not(#findPanel),
#dashboard[data-room-blade="mediaPanel"]>:not(nav):not(#errorDash):not(#mediaPanel),
#dashboard[data-room-blade="audioPanel"]>:not(nav):not(#errorDash):not(#audioPanel),
#dashboard[data-room-blade="videoPanel"]>:not(nav):not(#errorDash):not(#videoPanel),
#dashboard[data-room-blade="advancedPanel"]>:not(nav):not(#errorDash):not(#advancedPanel){display:none!important}
#dashboard:not([data-room-blade])>:not(nav):not(#errorDash):not(#homePanel){display:none!important}
#dashboard[data-room-blade]>#findPanel,#dashboard[data-room-blade]>#projectsPanel,#dashboard[data-room-blade]>#advancedPanel{grid-column:1/-1}
#dashboard[data-room-blade]>#queuePanel{grid-column:1/-1}
#dashboard[data-room-blade]>#homePanel,#dashboard[data-room-blade]>#peoplePanel,#dashboard[data-room-blade]>#meshPanel{grid-column:1/-1}
#dashboard>#mediaPanel{grid-column:1/-1}
#dashboard>#audioPanel,#dashboard>#videoPanel{grid-column:1/-1}
#dashboard nav a[aria-current="page"]{border-color:var(--accent);font-weight:750}
#dashboard section,#advancedPanel,#dashboard :target{scroll-margin-top:calc(var(--bar-h) + 80px)}
section,.welcome,#advancedPanel{border-radius:var(--r-lg);border:1px solid var(--line);box-shadow:0 1px 0 color-mix(in srgb,var(--text) 6%,transparent) inset,0 14px 34px var(--shadow)}
.advanced-grid>section,.transfer-journey,.help .help-body,#login .steps li{border-radius:var(--r-md)}
input,select{border-radius:var(--r-sm)}
input:focus-visible{border-color:var(--accent)}
button{border-radius:var(--sc-radius-button);transition:filter 160ms ease,transform 160ms ease,box-shadow 160ms ease}
button:focus-visible{outline:3px solid var(--button-focus);outline-offset:2px}
/* Compact queue actions sit on tinted rows, where the standard blue ring can lose contrast. */
#queuePanel button.tiny{--entry-ring:var(--text)}
#queuePanel button.tiny:focus-visible{outline-color:var(--entry-ring)}
@media (forced-colors:active){#queuePanel button.tiny{--entry-ring:Highlight}}
#subtitlesDialog :is(button,select):disabled{opacity:.5}
button:not(.vote):not(.secondary):disabled,button.secondary:disabled{background:var(--button-disabled);color:var(--button-disabled-text);box-shadow:none;filter:none;opacity:1}
@media(prefers-contrast:more),(forced-colors:active){
 button:not(.secondary):not(.vote){background:var(--entry-fill);box-shadow:none}
 button.secondary{background:var(--button-glass-from);box-shadow:none}
 button:not(.vote):disabled{background:var(--button-disabled);color:var(--button-disabled-text)}
}
button:hover:not(:disabled){filter:brightness(1.07)}button:active:not(:disabled){transform:scale(.98)}
@media(prefers-reduced-motion:reduce){button:active:not(:disabled){transform:none}}
html[data-sc-reduce-motion] button:active:not(:disabled){transform:none}
@media(prefers-contrast:more),(forced-colors:active){
 button:hover:not(:disabled),button:active:not(:disabled){filter:none;box-shadow:none}
}
.tiny{border-radius:var(--sc-radius-pill)}
.welcome h2{font-size:1.45rem}
.quick-links a{border-radius:var(--sc-radius-pill);border-color:var(--line);background:var(--card)}
.quick-links a:hover{border-color:var(--accent);background:var(--nav-hover)}
#login{border-radius:var(--r-lg)}
#login h2{font-size:clamp(1.6rem,5vw,2.1rem)}
/* The focal screen: Now Playing glows like the TV it controls. */
#playback{position:relative;overflow:hidden;padding:var(--sc-space-xl);background:var(--card);
  background-image:radial-gradient(90% 70% at 50% -20%,color-mix(in srgb,var(--accent) 26%,transparent),transparent 70%)}
#playback::before{content:"";position:absolute;inset:0 18% auto;height:2px;border-radius:2px;background:var(--accent);opacity:.85;box-shadow:0 0 22px 4px color-mix(in srgb,var(--accent) 45%,transparent)}
#playback #title{font-size:clamp(1.45rem,4.5vw,2rem);line-height:1.15;letter-spacing:-.025em;color:var(--text);margin:.4rem 0 .2rem}
#playback #receiver{font-size:.9rem}
progress{-webkit-appearance:none;appearance:none;height:8px;border:0;border-radius:var(--sc-radius-pill);background:var(--input);overflow:hidden;margin-top:14px}
progress::-webkit-progress-bar{background:var(--input);border-radius:var(--sc-radius-pill)}
progress::-webkit-progress-value{background:var(--accent);border-radius:var(--sc-radius-pill)}
progress::-moz-progress-bar{background:var(--accent);border-radius:var(--sc-radius-pill)}
input[type="range"]{accent-color:var(--accent);background:transparent;border:0;padding:0}
#playback .actions button[data-action="play_pause"]{flex-basis:100%;min-height:56px}
@media(min-width:520px){#playback .actions button[data-action="play_pause"]{flex-basis:auto;flex-grow:2}}
.invite{display:grid;grid-template-columns:minmax(0,1fr) auto;gap:20px;align-items:center;max-width:660px;margin:0 auto 14px;padding:18px 20px}
#login:not([hidden])~.invite{margin-top:var(--sc-space-xs)}
body:has(#dashboard:not([hidden])) .invite{max-width:none}
.invite h2{margin:0 0 var(--sc-space-xs);font-size:1.15rem}
.invite-how{margin:0 0 var(--sc-space-xs);color:var(--text)}
.invite .room-link{border-top:0;margin-top:10px;padding-top:0}
.invite #roomLinkStatus:empty{display:none}
.invite #roomLinkHint{margin-bottom:0}
.invite .room-link label{font-weight:600;color:var(--muted);font-size:.88rem}
.invite-qr{margin:0;display:grid;place-items:center;width:144px;height:144px;min-width:0;overflow-wrap:anywhere}
.invite-qr img{display:block;width:144px;height:144px;padding:var(--sc-space-sm);border-radius:var(--sc-radius-md);background:white;box-shadow:0 0 0 1px var(--line);image-rendering:pixelated}
#inviteQrZoom{display:block;width:100%;height:100%;min-width:0;min-height:0;margin:0;padding:0;border:1px dashed var(--line);border-radius:var(--sc-radius-sm);background:transparent;box-shadow:none;cursor:zoom-in}
#inviteQrZoom[aria-expanded="true"]{cursor:zoom-out}
#inviteQrZoom:disabled{cursor:default}
#inviteQrZoom:has(#inviteQr:not([hidden])){border:0}
#inviteQrZoom #inviteQr{box-sizing:border-box;width:100%;height:100%}
.invite-qr figcaption{max-width:12rem;font-size:.85rem;color:var(--muted);text-align:center}
@media(max-width:560px){.invite{gap:var(--sc-space-md);padding:14px}.invite-qr{width:112px;height:112px}.invite-qr img{width:112px;height:112px;padding:6px}.invite #roomLinkHint{display:none}.invite .room-link{grid-template-columns:minmax(0,1fr)}.invite .room-link button{width:100%}}
@media(max-width:360px){.invite{grid-template-columns:minmax(0,1fr)}.invite-qr{justify-items:start}}
@media(max-width:560px){header.app-bar{gap:var(--sc-space-sm)}.home-btn{padding:0 15px 0 11px}.brand{gap:7px;flex:1 1 auto;min-width:0}.brand h1{display:none}.sc-version{flex:0 1 auto;min-width:0;overflow-wrap:anywhere;text-align:left}.bar-now{max-width:none;padding:0 var(--sc-space-md)}.bar-now-label{display:none}}
@media(max-width:340px){.brand .site-mark{display:none}}
@media(forced-colors:active){header.app-bar{background:Canvas;backdrop-filter:none}.home-btn{border:2px solid ButtonText}#playback::before{display:none}}
@media(prefers-reduced-transparency:reduce){header.app-bar,#dashboard nav{background:var(--bg);backdrop-filter:none;-webkit-backdrop-filter:none}}
/* Ticket 624: a concise Home landing pane. It is the default room view: pick a
   device, add media, and see the queue and who is here without the full wall of
   panels. Every action is a plain anchor or button so keyboard and screen
   readers work without custom widgets. */
#homePanel{grid-column:1/-1;background:var(--card);border:1px solid var(--line);border-radius:var(--r-lg);padding:var(--sc-space-xl)}
#homePanel h2{font-size:clamp(1.45rem,4.5vw,1.95rem);margin:var(--sc-space-xs) 0}
#homePanel .home-lead{color:var(--text);font-size:.98rem}
.home-actions{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,215px),1fr));gap:10px;margin:var(--sc-space-lg) 0 6px}
.home-action{display:flex;flex-direction:column;gap:var(--sc-space-xs);min-height:92px;padding:14px 15px;border:1px solid var(--border);border-radius:var(--r-md);background:var(--input);color:var(--text);text-decoration:none;transition:border-color .15s ease,background .15s ease,transform .1s ease}
.home-action:hover{border-color:var(--accent);background:var(--nav-hover);transform:translateY(-1px)}
.home-action:focus-visible{outline:3px solid var(--focus);outline-offset:2px}
.home-action:active{transform:scale(.99)}
.home-icon{font-size:1.3rem;line-height:1}
.home-action strong{font-size:.98rem}
.home-action span{font-size:.8rem;color:var(--muted);line-height:1.35}
.home-grid{display:grid;grid-template-columns:minmax(0,1fr);gap:var(--sc-space-md);margin-top:14px}
@media(min-width:720px){.home-grid{grid-template-columns:repeat(3,minmax(0,1fr))}}
.home-card{border:1px solid var(--line);border-radius:var(--r-md);padding:14px;background:var(--bg);min-width:0}
.home-card h3{margin:0 0 var(--sc-space-sm);font-size:1rem}
.home-device{font-size:1.08rem;font-weight:700;margin:0;overflow-wrap:anywhere}
#homePanel #castEntry{border-radius:var(--r-md);margin-top:14px;box-shadow:none;background:var(--input)}
#homePanel #playback{border-radius:var(--r-md);margin:0 0 14px;box-shadow:none;background:var(--input)}
#homePanel #quickCastCard{border-radius:var(--r-md);margin:0 0 14px;box-shadow:none;background:var(--input)}
/* Flat, compact Home: one focal player, one quick cast action and a short queue. */
#dashboard nav{backdrop-filter:none;-webkit-backdrop-filter:none;background:var(--bg);border-radius:0;gap:var(--sc-space-xs)}
#dashboard nav a{min-height:44px;border-color:transparent;background:transparent;padding:0 var(--sc-space-md)}
#dashboard nav a[aria-current="page"]{background:var(--input);border-color:var(--accent)}
#homePanel{background:transparent;border:0;box-shadow:none;padding:0;min-width:0}
#homePanel>.room-heading{margin:0 0 var(--sc-space-md);flex-wrap:wrap;gap:6px}
.home-room-title{display:flex;align-items:baseline;gap:10px;flex-wrap:wrap}
.home-room-title h2{margin:0}
#homePanel .home-lead{font-size:.84rem;color:var(--muted);margin:0}
#homePanel #quickCastCard{padding:14px var(--sc-space-lg)}
#homePanel #playback{padding:var(--sc-space-lg);background:var(--card)}
#homePanel #playback::before{display:none}
#homePanel #playback .actions button[data-action="play_pause"]{min-height:44px;flex-basis:auto;flex-grow:2}
#homePanel .home-actions{grid-template-columns:repeat(auto-fit,minmax(min(100%,8rem),1fr));gap:6px;margin:10px 0}
#homePanel #quickCastCard .primary-action{min-height:52px;font-size:1rem;font-weight:750}
#homePanel #quickCastCard #homeChooseScreen{display:inline-flex;align-items:center;min-height:44px;padding:0 var(--sc-space-md);border:1px solid var(--border);border-radius:var(--r-md);color:var(--text);font-weight:650;text-decoration:none}
#advancedPanel .settings-scope-list{display:grid;gap:6px;padding:var(--sc-space-md) var(--sc-space-md) var(--sc-space-md) 30px;border:1px solid var(--line);border-radius:var(--r-md);background:var(--input);color:var(--text)}
#advancedPanel .settings-scope-list li{line-height:1.45}
.preference-map{margin:10px 0;padding:var(--sc-space-md) 14px;border:1px solid var(--line);border-radius:var(--sc-radius-md);background:var(--card)}
.preference-map h4{margin:0 0 var(--sc-space-sm);font-size:1rem}
.preference-map h5{margin:10px 0 6px;font-size:.95rem}
.preference-map ul{list-style:none;margin:0;padding:0;display:grid;gap:var(--sc-space-sm)}
.preference-map li{display:grid;gap:2px;line-height:1.4}
.preference-map li span{color:var(--muted);font-size:.92em}
.host-setting-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:var(--sc-space-md)}
.host-setting{display:grid;gap:6px;align-content:start}
.tracker-manager{display:grid;gap:var(--sc-space-sm);min-width:0;margin-top:var(--sc-space-md)}
.tracker-heading{display:flex;align-items:baseline;justify-content:space-between;gap:var(--sc-space-sm)}
#magnetSettingsPanel :is(#addonRows,#indexerRows) button{min-width:44px}
#magnetSettingsPanel :is(#addonStatus,#indexerStatus,#dhtStatus)[data-ok="true"]{color:var(--ok)}
#magnetSettingsPanel :is(#addonStatus,#indexerStatus,#dhtStatus)[data-ok="false"]{color:var(--danger)}
#magnetSettingsPanel>#sourceSummary{margin:0 0 var(--sc-space-sm);padding:var(--sc-space-md);border-left:3px solid var(--ok);background:var(--input);font-weight:600}
#magnetSettingsPanel>#sourceSummary[data-tone="bad"]{border-left-color:var(--warn)}
#magnetSettingsPanel>#sourceSummary:empty{display:none}
#magnetSettingsPanel .source-group{margin-top:var(--sc-space-xl)}
#magnetSettingsPanel .source-group>h5{margin:0;font-size:1.05rem}
#magnetSettingsPanel .source-group>p{margin:var(--sc-space-xs) 0 0;color:var(--muted)}
#magnetSettingsPanel .source-card{padding:var(--sc-space-md);border:1px solid var(--line);border-radius:var(--sc-radius-md)}
#magnetSettingsPanel .source-card>p{margin:0}
#magnetSettingsPanel .source-card .tracker-heading h6{font-size:.95rem}
#magnetSettingsPanel .source-state{margin:0;font-size:.84rem;font-weight:600;color:var(--muted)}
#magnetSettingsPanel .source-state[data-tone="good"]{color:var(--ok)}
#magnetSettingsPanel .source-state[data-tone="bad"]{color:var(--danger)}
#magnetSettingsPanel .source-state[data-tone="todo"]{color:var(--text)}
#indexerForm{display:grid;gap:var(--sc-space-md);min-width:0;padding:var(--sc-space-md);border:1px solid var(--line);border-radius:var(--sc-radius-md)}
#indexerForm[hidden],#indexerMore[hidden],#prowlarrKeyForm[hidden],#prowlarrActions>[hidden],#magnetSettingsPanel .source-second[hidden]{display:none}
#indexerForm p,#magnetSettingsPanel .source-second p{margin:0}
#magnetSettingsPanel .setup-steps{display:grid;gap:var(--sc-space-xs);margin:0;padding-left:1.4em}
#magnetSettingsPanel .setup-steps[hidden]{display:none}
#magnetSettingsPanel .setup-steps li{display:list-item;padding-left:var(--sc-space-xs);font-size:.9rem;line-height:1.5}
#magnetSettingsPanel .indexer-elsewhere{display:grid;gap:var(--sc-space-md);min-width:0}
#prowlarrHere p{margin:0}
#prowlarrHere #indexerState{font-size:1rem}
#prowlarrStep:not(:empty){margin-top:var(--sc-space-xs)}
#prowlarrLink{display:inline-flex;align-items:center;min-height:44px;padding:0 var(--sc-space-md);border:1px solid var(--entry-outline);border-radius:var(--r-md);background:var(--entry-fill);color:var(--entry-text);font-weight:650;text-decoration:none}
#prowlarrActions:not(:has(>:not([hidden]))){display:none}
#indexerForm .source-field,#prowlarrKeyForm{display:grid;gap:var(--sc-space-xs);min-width:0}
#indexerForm .source-field label,#prowlarrKeyForm label{margin:0;font-weight:600}
#indexerForm .source-field input,#prowlarrKeyForm input{width:100%;min-width:0;min-height:44px;margin:0}
#indexerForm code{overflow-wrap:anywhere}
#magnetSettingsPanel .indexer-row>details{flex:1 1 100%;min-width:0}
#indexerAddressNote:empty,#indexerStatus:empty{display:none}
#magnetSettingsPanel .setup-result{margin:0;padding:var(--sc-space-md);border-left:3px solid var(--line);background:var(--input);font-weight:600}
#magnetSettingsPanel .setup-result[data-ok="true"]{border-left-color:var(--ok)}
#magnetSettingsPanel .setup-result[data-ok="false"]{border-left-color:var(--danger)}
#magnetSettingsPanel .indexer-row .indexer-about{display:grid;flex:1 1 200px;gap:var(--sc-space-xs);min-width:0}
#magnetSettingsPanel .indexer-row .indexer-about>*{overflow-wrap:anywhere}
#magnetSettingsPanel .indexer-ticks{display:flex;flex:1 1 100%;flex-wrap:wrap;gap:0 var(--sc-space-md);min-width:0;margin:0;padding:0;border:0}
#magnetSettingsPanel .indexer-ticks legend{padding:0;font-weight:600}
#magnetSettingsPanel .indexer-note{color:var(--danger);font-size:.84rem}
#magnetSettingsPanel .indexer-ticks label{display:flex;align-items:center;gap:var(--sc-space-xs);min-height:44px;margin:0}
#magnetSettingsPanel :is(#addonRows,#indexerRows) input[type="checkbox"]{flex:0 0 20px;width:20px;height:20px;min-height:20px;margin:0;padding:0;accent-color:var(--accent)}
#magnetEpisodes{display:flex;flex-wrap:wrap;align-items:center;gap:var(--sc-space-sm);margin:var(--sc-space-sm) 0}
#magnetEpisodes[hidden]{display:none}
#magnetEpisodes label{display:flex;align-items:center;gap:6px;min-width:0;margin:0;font-size:.85rem}
#magnetEpisodes select{width:auto;min-width:0;max-width:min(22rem,60vw);min-height:44px;margin:0}
#magnetEpisodes button{width:auto;margin:0}
#magnetAddonHint{display:inline-block;margin:var(--sc-space-xs) 0;min-height:44px;align-content:center}
.tracker-manager textarea{box-sizing:border-box;width:100%;min-width:0;resize:vertical}
.tracker-manager .tracker-row{display:flex;align-items:center;justify-content:space-between;gap:var(--sc-space-sm);flex-wrap:wrap;padding:var(--sc-space-sm);border:1px solid var(--line);border-radius:var(--sc-radius-md)}
.tracker-url{min-width:0;overflow-wrap:anywhere;flex:1 1 180px;font-family:ui-monospace,monospace}
.tracker-row-actions{display:flex;gap:var(--sc-space-xs);flex-wrap:wrap}
.tracker-row-actions button{min-height:32px}
#magnetSettingsPanel .tracker-manager .tracker-row{padding:2px var(--sc-space-sm);border-width:0 0 1px;border-radius:0;min-height:36px;font-size:.84rem}
#magnetSettingsPanel .tracker-manager .tracker-row-actions button{min-height:28px;padding:2px 10px;font-size:.78rem}
#magnetSettingsPanel .tracker-manager #magnetSettingTrackers{min-height:14rem;font:0.84rem/1.45 ui-monospace,monospace;white-space:pre;overflow:auto}
#magnetSettingsPanel .tracker-manager .tracker-problems{margin:0;padding-left:1.1rem;color:var(--danger);font-size:.84rem;overflow-wrap:anywhere}
#magnetSettingsPanel .tracker-manager .tracker-problems:empty{display:none}
#magnetSettingsPanel .tracker-manager .tracker-measure{flex:0 1 auto;text-align:right}
#magnetSettingsPanel .tracker-manager .tracker-measure[data-health="returning"]{color:var(--ok)}
#magnetSettingsPanel .tracker-manager .tracker-measure[data-health="silent"]{color:var(--danger)}
#magnetSettingsPanel .magnet-ticks{gap:0;min-width:0}
#magnetSettingsPanel .magnet-ticks li{display:flex;flex-wrap:wrap;align-items:center;justify-content:flex-end;gap:var(--sc-space-sm);border-bottom:var(--hair)}
#magnetSettingsPanel .tracker-heading h6{margin:0;font-size:.88rem}
#magnetSettingsPanel .magnet-ticks label{display:flex;flex:1 1 220px;align-items:center;gap:var(--sc-space-md);min-width:0;min-height:44px;margin:0;padding:0}
#magnetSettingsPanel .magnet-ticks .tracker-row-actions{display:flex;flex-wrap:wrap;align-items:center;justify-content:flex-end;gap:var(--sc-space-sm)}
#magnetSettingsPanel .magnet-ticks .tracker-row-actions label{flex:0 0 auto}
#magnetSettingsPanel .magnet-ticks input{flex:0 0 20px;width:20px;height:20px;min-height:20px;margin:0;padding:0;accent-color:var(--accent)}
#magnetSettingsPanel .magnet-ticks span{min-width:0;overflow-wrap:anywhere;color:var(--text);font-size:.86rem}
#magnetSettingsPanel .magnet-ticks small{display:block;margin:0;font-size:.74rem}
#magnetSettingsPanel .tracker-manager .queue-actions button{min-height:32px;padding:var(--sc-space-xs) var(--sc-space-md);font-size:.84rem}
#magnetSettingsPanel fieldset.host-setting{display:block;min-width:0;margin:0;padding:0;border:0;border-top:1px solid var(--line)}
#magnetSettingsPanel fieldset.host-setting>legend{float:left;width:100%;padding:6px 0 var(--sc-space-xs);font-size:.88rem;font-weight:650}
#magnetSettingsPanel fieldset.host-setting>legend+*{clear:both}
.tracker-manager details{min-width:0}
.tracker-manager details>summary{cursor:pointer;padding:6px 0}
#magnetTrackerRows{max-height:420px;overflow:auto;overscroll-behavior:contain;grid-auto-rows:max-content}
@media(max-width:760px){.tracker-row-actions button{min-height:44px;min-width:44px}.tracker-manager .row-tick{display:flex;align-items:center;justify-content:center;min-height:44px;min-width:44px}}
.host-setting select{width:100%;min-height:40px}
#homePanel .home-action{min-height:44px;flex-direction:row;align-items:center;gap:var(--sc-space-sm);padding:9px 10px;border-color:var(--line);background:transparent;transition:none}
#homePanel .home-action:hover,#homePanel .home-action:active{transform:none}
#homePanel .home-action span:not(.home-icon){display:none}
#homePanel .home-action strong{font-size:.85rem}
#homePanel .home-icon{font-size:1rem}
#homePanel .home-grid{grid-template-columns:minmax(0,1fr);gap:var(--sc-space-sm);margin-top:10px}
#homePanel .home-card{padding:var(--sc-space-md);background:var(--card)}
#homePanel .home-card summary{cursor:pointer;min-height:32px;font-weight:650}
#homePanel #castEntry{padding:0;margin-top:0;background:transparent;border:0}
body:has(#dashboard:not([hidden])[data-room-blade]:not([data-room-blade="homePanel"])) #roomInvite{display:none}
@media(min-width:720px){#homePanel .home-actions{grid-template-columns:repeat(4,minmax(0,1fr))}}
/* GTK parity (ticket 708): the Now Playing card is the same hero card as the desktop app. */
#playback{padding:var(--sc-space-xl);background-image:linear-gradient(160deg,color-mix(in srgb,var(--accent) 10%,transparent),transparent 48%)}
#playback #state{font-size:.85rem;font-weight:700;border-radius:var(--sc-radius-pill);padding:var(--sc-space-xs) 10px;background:color-mix(in srgb,currentColor 9%,transparent)}
#playback #title.big{font-size:var(--sc-type-hero);font-weight:800;line-height:1.2;overflow-wrap:anywhere}
#playback #receiver,#playback #nowDetails{font-size:.95rem}
.update-status{margin:0 0 var(--sc-space-sm);padding:6px 10px;border:1px solid var(--line);border-radius:var(--sc-radius-md);font-size:.9rem}
.update-status[data-tone=good]{border-color:var(--ok)}
.update-status[data-tone=warn]{border-color:var(--warn)}
.update-status[data-tone=bad]{border-color:var(--danger)}
.glance{display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:var(--sc-space-sm);margin:0 0 var(--sc-space-md)}
.glance-tile{background:var(--card);border:1px solid var(--line);border-radius:var(--sc-radius-md);padding:var(--sc-space-md);min-width:0}
.glance-label{display:block;color:var(--accent);font-size:.75rem;font-weight:800;letter-spacing:1px;text-transform:uppercase;margin-bottom:var(--sc-space-xs)}
.glance-tile strong{display:block;font-size:1.05rem;overflow-wrap:anywhere}
#homePanel .glance{grid-template-columns:repeat(2,minmax(0,1fr));gap:6px;margin-bottom:10px}
#homePanel .glance-tile{padding:10px var(--sc-space-md)}
#homePanel .glance-label{letter-spacing:.04em;margin-bottom:2px}
#homePanel .glance-tile strong,#homePanel .glance-tile a{font-size:.92rem;overflow-wrap:anywhere}
.home-workspace,.home-player-column{display:grid;gap:10px;min-width:0;align-content:start}
.home-workspace>section,.home-player-column>section{min-width:0;margin:0;box-shadow:none}
#homePanel #quickCastCard,#homePanel #playback{margin:0;padding:14px}
#homePanel #playback{background-image:none}
#homePanel #playback .actions button{min-height:44px}
/* Now Playing: one timeline, compact metadata, distinct transport and audio. */
#homePanel #playback{padding:clamp(14px,2.5vw,24px);background:var(--card);border:1px solid var(--line)}
#playback .room-heading{align-items:center;margin-bottom:14px}
#playback .room-heading h2{margin:0}
#playback #title.big{font-size:clamp(1.15rem,2.4vw,1.75rem);font-weight:750;line-height:1.25;margin:0 0 6px;letter-spacing:-.02em;overflow-wrap:anywhere}
#playback #receiver,#playback #nowDetails{font-size:.84rem;margin:var(--sc-space-xs) 0}
#playback .np-timeline{margin:18px 0 14px;padding:var(--sc-space-md) 0;border-top:1px solid var(--line);border-bottom:1px solid var(--line)}
#playback .np-time-labels{font-size:.85rem;font-variant-numeric:tabular-nums;color:var(--muted);align-items:center}
#playback #elapsed{color:var(--text);font-weight:650}
#playback #progress{margin:var(--sc-space-md) 0 6px;height:6px;display:block}
#playback #progress[hidden],#playback #seek[hidden],#playback #seekHelp[hidden],#playback #sourceTabHint[hidden]{display:none}
#playback #seek{display:block;margin:2px 0 0;min-height:44px}
#playback #timelineTrack{position:relative;display:flow-root}
#playback #timelineResumeMarker{position:absolute;top:50%;width:2px;height:12px;background:var(--text);box-shadow:0 0 0 1px var(--card);transform:translate(-50%,-50%);pointer-events:none}
#playback #progress:not([hidden])~#timelineResumeMarker{top:calc(var(--sc-space-md) + 3px)}
#playback #timelineResumeMarker[hidden]{display:none}
#playback #seekHelp,#playback #sourceTabHint{font-size:.78rem;margin:var(--sc-space-sm) 0 0}
#playback .np-overview{position:relative}
#playback .np-skip-mark{position:absolute;right:var(--sc-space-md);bottom:var(--sc-space-md);z-index:2;margin:0}
@media(max-width:700px){#playback .np-skip-mark{top:calc(var(--sc-space-md) + 10px);bottom:auto}}
#playback .np-skip-mark[hidden]{display:none}
#playback .np-skip-mark button{min-height:44px;padding:var(--sc-space-sm) var(--sc-space-lg);box-shadow:0 2px 10px rgba(0,0,0,.25)}
#playback .np-transport{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:var(--sc-space-sm)}
#homePanel #playback .np-transport button{min-width:0;padding:var(--sc-space-sm) var(--sc-space-xs);min-height:44px;white-space:normal}
#playback .np-secondary{margin-top:var(--sc-space-sm);display:grid;grid-template-columns:repeat(auto-fit,minmax(86px,1fr));gap:var(--sc-space-sm)}#playback #abRepeatRow:not([hidden]){margin-top:var(--sc-space-sm);display:grid;grid-template-columns:repeat(auto-fit,minmax(86px,1fr));gap:var(--sc-space-sm)}
#playback .np-secondary button{min-width:0;font-size:.8rem;padding:var(--sc-space-sm) var(--sc-space-xs)}
#playback .np-audio{margin-top:var(--sc-space-lg);padding-top:var(--sc-space-md);border-top:1px solid var(--line)}
#playback .np-audio label{margin:0;font-size:.85rem;color:var(--muted)}
#playback .np-audio #volumeText{margin:0;font-size:.85rem;color:var(--text)}
#playback .np-audio #volume{margin:0}
#playback .np-diagnostics{margin-top:var(--sc-space-md);font-size:.85rem}
#playback .np-diagnostics #activityLog{margin-top:10px}
@media(max-width:400px){#playback .np-transport{grid-template-columns:repeat(2,minmax(0,1fr))}}

#queuePanel{padding:14px;border:1px solid var(--border);border-top:3px solid var(--accent);background:var(--card)}
#queuePanel .queue-toolbar{display:flex;flex-wrap:wrap;align-items:center;gap:6px;padding:var(--sc-space-sm);margin:var(--sc-space-sm) 0;border:1px solid var(--line);border-radius:var(--sc-radius-sm);background:var(--input)}
#queuePanel .queue-toolbar button{min-height:44px}
#queuePanel [data-queue-drag]{cursor:grab}
#queuePanel [data-queue-drag]:active{cursor:grabbing}
#queuePanel .queue-item.drag-target{outline:2px dashed var(--accent);outline-offset:-2px}
#queuePanel #queue>.queue-item[data-queue-drag]:not([aria-current="true"]){-webkit-user-select:none;user-select:none;position:relative}
#queuePanel #queue .queue-position{touch-action:none;align-self:stretch;display:flex;align-items:center;justify-content:center}
#queuePanel #queue .queue-item.drag-lifted{z-index:2;box-shadow:0 8px 22px color-mix(in srgb,var(--media-surface) 45%,transparent);opacity:.92}
#queuePanel #queue .queue-item:is(.drag-before,.drag-after)::after{content:"";position:absolute;left:0;right:0;height:3px;background:var(--accent);border-radius:var(--sc-radius-pill)}
#queuePanel #queue .queue-item.drag-before::after{top:-4px}
#queuePanel #queue .queue-item.drag-after::after{bottom:-4px}
#queuePanel.drop-active{outline:3px dashed var(--accent);outline-offset:-4px}
#queuePanel .queue-transfer-summary{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:var(--sc-space-sm);padding:10px;border:1px solid var(--line);border-radius:var(--sc-radius-sm);margin:var(--sc-space-sm) 0}
#queuePanel .queue-transfer-summary a{display:inline-flex;align-items:center;min-height:44px}
#queuePanel #queueSelectionCount{flex:1 1 100%;font-size:.85rem;color:var(--muted)}
#queuePanel [data-queue-id]>div:first-child{display:grid;grid-template-columns:24px minmax(0,1fr);column-gap:8px;align-items:start}
#queuePanel [data-queue-id]>div:first-child>strong,#queuePanel [data-queue-id]>div:first-child>.muted,#queuePanel [data-queue-id]>div:first-child>.chip{grid-column:2}
#queuePanel [data-queue-id] .queue-select{grid-column:1;grid-row:1;margin:0;cursor:pointer}
#queuePanel #queue>.queue-item:has(.queue-select:checked){border-color:var(--accent);background:color-mix(in srgb,var(--accent) 9%,var(--input))}
#queuePanel [data-queue-id]>div:first-child>.chip{justify-self:start}
#homePanel .home-actions{grid-template-columns:repeat(2,minmax(0,1fr));margin:0;gap:6px}
#homePanel .home-action{overflow-wrap:anywhere}
#queuePanel .contribute{padding:10px;margin-bottom:10px}
#queuePanel .queue-add-links{grid-template-columns:repeat(auto-fit,minmax(min(100%,100px),1fr));margin-top:6px;gap:6px}
#queuePanel .queue-add-links :is(a,button){padding:var(--sc-space-sm);min-height:44px}
#queuePanel .queue-add-links span{font-size:.75rem}
#queuePanel .section-desc{margin-bottom:6px}
/* Joined room: the invitation is the slim last row of Now Playing, not a card of its own.
   The code keeps its box while it loads, so nothing below moves; pressing it enlarges it. */
#homeInviteSlot:empty{display:none}
#homeInviteSlot{order:9}
#homeInviteSlot #roomInvite{display:grid;grid-template:"head qr" auto "how qr" 1fr "link link" auto/minmax(0,1fr) auto;gap:0 var(--sc-space-md);align-items:center;max-width:none;margin:var(--sc-space-sm) 0 0;padding:var(--sc-space-sm) 0 0;border:0;border-top:var(--hair);border-radius:0;background:transparent;box-shadow:none}
#homeInviteSlot :is(.invite-text,.invite-qr){display:contents}
#homeInviteSlot #inviteHeading{grid-area:head;align-self:end;margin:0;font-size:.9rem}
#homeInviteSlot :is(.invite-how,figcaption){grid-area:how;align-self:start;max-width:none;margin:0;font-size:.8rem;text-align:left;color:var(--muted)}
#homeInviteSlot #roomInvite:has(#inviteQrFallback:not([hidden])) .invite-how{display:none}
#homeInviteSlot .room-link{grid-area:link;grid-template-columns:minmax(0,1fr) auto;gap:6px;margin:var(--sc-space-sm) 0 0}
#homeInviteSlot .room-link label,#homeInviteSlot #roomLinkHint{position:absolute;width:1px;height:1px;padding:0;margin:-1px;overflow:hidden;clip-path:inset(50%);white-space:nowrap}
#homeInviteSlot .room-link input{min-height:44px;font-size:.85rem;text-overflow:ellipsis}
#homeInviteSlot .room-link button{width:auto;margin:0;padding-inline:var(--sc-space-md);font-size:.85rem}
#homeInviteSlot #inviteQrZoom{grid-area:qr;width:64px;height:64px}
#homeInviteSlot #inviteQr{padding:3px;border-radius:var(--sc-radius-sm)}
#homeInviteSlot #inviteQrZoom[aria-expanded="true"]{width:min(240px,60vw);height:min(240px,60vw)}
#homeInviteSlot #inviteQrZoom[aria-expanded="true"] #inviteQr{padding:var(--sc-space-sm)}
@media(min-width:820px){#homeInviteSlot #roomInvite{grid-template:"head link qr" 1fr "how link qr" 1fr/minmax(0,1fr) minmax(0,28rem) auto}#homeInviteSlot .room-link{margin:0}}
@media(min-width:820px){#homePanel .glance{grid-template-columns:repeat(4,minmax(0,1fr))}
}
@media(max-width:360px){#homePanel .home-actions{grid-template-columns:minmax(0,1fr)}}
/* Ticket 2088 refresh: one visual system for every pane, carrying the splash
   brand (deep navy, blue glow, gradient mark) into the room. This layer is last
   on purpose: it settles the surface, radius, button and disclosure rules that
   the earlier per-ticket layers each set differently. Colours are tokens only. */
:root{--hair:1px solid var(--line);--tint:color-mix(in srgb,var(--text) 6%,transparent);--glow-a:34%;--glow-b:26%}
@media(prefers-color-scheme:light){:root{--glow-a:10%;--glow-b:7%}}
@media(prefers-contrast:more){:root{--glow-a:0%;--glow-b:0%}}
body{background-image:radial-gradient(ellipse 75% 55% at 0% 0%,color-mix(in srgb,var(--boot-glow-from) var(--glow-a),transparent),transparent 70%),radial-gradient(ellipse 65% 50% at 100% 100%,color-mix(in srgb,var(--boot-glow-to) var(--glow-b),transparent),transparent 70%)}
/* App bar: brand first, then where playback is, then Home. */
header.app-bar{gap:10px;border-bottom:0;background:color-mix(in srgb,var(--bg) 76%,transparent)}
header.app-bar::after{content:"";position:absolute;inset:auto 0 0;height:1px;background:linear-gradient(90deg,transparent,color-mix(in srgb,var(--accent) 60%,transparent),transparent)}
.brand{order:1;gap:11px;flex:0 1 auto;min-width:0;margin-right:auto}
.brand .site-mark{width:40px;height:40px;border-radius:var(--sc-radius-sm);box-shadow:0 0 0 1px var(--line),0 6px 20px color-mix(in srgb,var(--boot-glow-to) 45%,transparent)}
.brand .site-mark svg{width:26px;height:26px}
.brand-text{display:grid;min-width:0;line-height:1.15}
.brand h1{font-size:1.16rem;font-weight:800;letter-spacing:-.045em}
.brand .sc-version{border:0;border-radius:0;padding:0;font-size:.66rem;font-weight:600;color:var(--dim);text-align:left}
.bar-now{order:2;margin-left:0;min-height:40px;background:color-mix(in srgb,var(--card) 80%,transparent)}
.home-btn{order:3;min-height:40px;padding:0 14px 0 11px;background:transparent;color:var(--text);border:var(--hair);box-shadow:none;font-size:.88rem;font-weight:650}
.home-btn svg{width:18px;height:18px}
.home-btn:hover{filter:none;border-color:var(--accent);background:var(--tint)}
/* Now Playing is already on screen in the Live pane; the chip is the way back from the others. */
body:has(#dashboard:not([data-room-blade])) #barNow,body:has(#dashboard[data-room-blade="homePanel"]) #barNow{display:none}
body:has(#dashboard:not([hidden])) .site-intro{position:absolute;width:1px;height:1px;margin:0;overflow:hidden;clip-path:inset(50%);white-space:nowrap}
@media(max-width:560px){.brand h1{display:block;font-size:1.02rem}.brand .sc-version{font-size:.58rem;overflow-wrap:normal}.home-btn{min-height:44px;width:44px;padding:0;justify-content:center}.home-btn span{position:absolute;width:1px;height:1px;overflow:hidden;clip-path:inset(50%)}.bar-now{max-width:34vw;min-height:44px}}
/* Section tabs: one segmented control. */
#dashboard nav{justify-self:start;max-width:100%;margin:var(--sc-space-sm) 0 2px;padding:5px;gap:2px;border:var(--hair);border-radius:var(--sc-radius-pill);background:var(--card);-webkit-backdrop-filter:blur(14px);backdrop-filter:blur(14px);scrollbar-width:none}
#dashboard nav a{min-height:44px;padding:0 17px;border:0;border-radius:var(--sc-radius-pill);font-size:.9rem;font-weight:620;color:var(--muted)}
#dashboard nav a:hover{background:var(--tint);color:var(--text)}
#dashboard nav a[aria-current="page"]{background:var(--accent);color:var(--on-accent);font-weight:800}
@media(max-width:560px){#dashboard nav{margin-inline:0;border-radius:var(--sc-radius-lg)}#dashboard nav a{padding:0 13px}}
@media(prefers-reduced-transparency:reduce){#dashboard nav,.bar-now{background:var(--card);backdrop-filter:none;-webkit-backdrop-filter:none}header.app-bar{background:var(--bg)}}
/* Surfaces: a pane is a card; anything inside a pane is a flat inset. */
#dashboard>section,#login,.invite{border:var(--hair);border-radius:var(--r-lg);background-color:var(--card);padding:clamp(var(--sc-space-lg),2.6vw,26px);box-shadow:0 1px 0 color-mix(in srgb,var(--text) 5%,transparent) inset,0 18px 40px var(--shadow)}
#dashboard>#queuePanel{border-top:var(--hair)}
#dashboard>#homePanel{display:grid;gap:14px;padding:0;border:0;background:transparent;box-shadow:none}
#dashboard>section section,#dashboard>section section section,#queuePanel .contribute,#queuePanel #uploadCard,#queuePanel #linkAcquisition,#findPanel .find-source,#findPanel #findEmpty,.transfer-journey,.preference-map,#advancedPanel .settings-scope-list,#queuePanel .queue-transfer-summary{border:var(--hair);border-radius:var(--r-md);background:var(--input);box-shadow:none}
#dashboard>section section{padding:var(--sc-card-pad);margin:var(--sc-space-md) 0 0}
#dashboard>section section section,#dashboard #meshPanel>section,#findPanel .find-search{border:0;border-radius:0;background:transparent;padding:0}
#dashboard>section section section{border-top:var(--hair);margin-top:var(--sc-space-md);padding-top:var(--sc-space-md)}
#dashboard>section>h2,#dashboard .room-heading h2,#findPanel .find-intro h2{font-size:1.4rem;font-weight:780;letter-spacing:-.03em}
#dashboard section h3{font-size:1rem;font-weight:720}
.empty{border:1px dashed var(--border);border-radius:var(--r-md);padding:18px}
/* Buttons: accent for the one primary action, tonal for the rest. */
button{border-radius:var(--sc-radius-button);font-weight:680}
/* Secondary controls retain the shared Electric Glass palette. */
.tiny{border-radius:var(--sc-radius-sm)}
#findPanel #findChips button{border-radius:var(--sc-radius-pill)}
.quick-links a{min-height:44px;border:var(--hair);border-radius:var(--sc-radius-sm);background:var(--tint);font-size:.9rem}
input[type="file"]{padding:6px}
input[type="file"]::file-selector-button{font:inherit;font-weight:650;min-height:32px;margin-right:var(--sc-space-md);padding:6px 14px;border:1px solid var(--entry-outline);border-radius:var(--sc-radius-button);background:linear-gradient(135deg,var(--button-glass-from),var(--button-glass-to));color:var(--button-glass-text);cursor:pointer}
input[type="file"]:not(:disabled)::file-selector-button:hover{filter:brightness(1.07)}
input[type="file"]:disabled::file-selector-button{background:var(--button-disabled);color:var(--button-disabled-text);cursor:default;filter:none}
@media(prefers-contrast:more),(forced-colors:active),(prefers-reduced-transparency:reduce){
 input[type="file"]::file-selector-button{background:var(--button-glass-from);filter:none}
 input[type="file"]:not(:disabled)::file-selector-button:hover{filter:none}
 input[type="file"]:disabled::file-selector-button{background:var(--button-disabled);color:var(--button-disabled-text)}
}
/* Disclosures: every "more" row looks and behaves the same. */
#dashboard details>summary,#login details>summary{display:flex;align-items:center;justify-content:space-between;gap:10px;min-height:44px;list-style:none;cursor:pointer;font-size:.92rem;font-weight:650;color:var(--text)}
#dashboard details>summary::-webkit-details-marker,#login details>summary::-webkit-details-marker{display:none}
#dashboard details>summary::after,#login details>summary::after{content:"";flex:none;width:8px;height:8px;margin:0 6px 3px;border-right:2px solid var(--dim);border-bottom:2px solid var(--dim);transform:rotate(45deg);transition:transform .15s ease}
#dashboard details[open]>summary::after,#login details[open]>summary::after{transform:rotate(-135deg);margin-bottom:-3px}
.help{margin-top:14px;padding-top:var(--sc-space-xs);border-top:var(--hair)}
/* Live pane. */
#homePanel>*{margin:0}
#homePanel>dialog{margin:auto}
#homePanel>.room-heading{margin:10px 2px 0;align-items:baseline}
#dashboard #homePanel #glance{grid-template-columns:repeat(2,minmax(0,1fr));gap:0;margin:0;overflow:hidden;border:var(--hair);border-radius:var(--r-md);background:var(--card)}
#dashboard #homePanel #glance .glance-tile{margin:-1px 0 0 -1px;padding:var(--sc-space-md) var(--sc-space-lg);border:0;border-top:var(--hair);border-left:var(--hair);border-radius:0;background:transparent}
#homePanel .glance-label{font-size:.68rem;letter-spacing:.08em;color:var(--dim)}
@media(min-width:820px){#dashboard #homePanel #glance{grid-template-columns:repeat(4,minmax(0,1fr))}}
#homePanel .home-player-column{gap:14px}
@media(min-width:900px){#homePanel .home-player-column{grid-template-columns:minmax(0,1.6fr) minmax(0,1fr);grid-template-rows:auto 1fr;align-items:start}#homePanel #playback{grid-row:1/3}}
#dashboard #homePanel #playback{border:var(--hair);border-radius:var(--r-lg)}
#playback .np-timeline{margin:18px 0 var(--sc-space-md);padding:0;border:0}
#playback #scrubPreview{margin:var(--sc-space-sm) 0;font-size:.85rem}
#playback #scrubPreview[hidden],#playback #scrubFrame[hidden]{display:none}
#playback #scrubFrame{display:block;width:min(100%,320px);height:auto;max-height:180px;object-fit:contain;background:var(--input);border-radius:var(--sc-radius-sm);margin:var(--sc-space-sm) 0}
#playback #scrubPreviewStatus{font-size:.78rem;margin:var(--sc-space-xs) 0;color:var(--muted)}
#dashboard #homePanel #playback .np-transport button{gap:9px;min-height:52px}
#playback .np-transport button::before{content:"";flex:none;width:13px;height:13px;background:currentColor;clip-path:polygon(12% 4%,96% 50%,12% 96%)}
#playback .np-transport button[data-action="play_pause"][title^="Pause"]::before{clip-path:polygon(8% 4%,38% 4%,38% 96%,8% 96%,8% 4%,62% 4%,92% 4%,92% 96%,62% 96%,62% 4%)}
#playback .np-transport button[data-action="stop"]::before{clip-path:inset(10% round 2px)}
#playback .np-transport button[data-action="next"]::before,#playback .np-transport button[data-action="previous"]::before{clip-path:polygon(4% 4%,66% 50%,4% 96%,4% 4%,76% 4%,96% 4%,96% 96%,76% 96%,76% 4%)}
#playback .np-transport button[data-action="previous"]::before{transform:scaleX(-1)}
#playback .np-secondary button{min-height:44px;font-size:.84rem}
#playback .np-audio{border-top:var(--hair)}
#dashboard #homePanel #quickCastCard{padding:var(--sc-space-lg) 18px;border:var(--hair);border-radius:var(--r-md);background:var(--card)}
#dashboard #homePanel #quickCastCard .actions{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:var(--sc-space-sm)}
#dashboard #homePanel #quickCastCard .primary-action{grid-column:1/-1}
#dashboard #homePanel #quickCastCard .actions a{display:inline-flex;align-items:center;justify-content:center;min-height:44px;padding:6px 10px;border:var(--hair);border-radius:var(--sc-radius-sm);background:var(--tint);color:var(--text);font-size:.86rem;font-weight:650;text-align:center;text-decoration:none}
#dashboard #homePanel #quickCastCard .actions a:hover{border-color:var(--accent)}
#dashboard #homePanel .home-actions .home-action{gap:10px;min-height:54px;padding:10px var(--sc-space-md);border:var(--hair);border-radius:var(--r-md);background:var(--card)}
#dashboard #homePanel .home-actions .home-action:hover{border-color:var(--accent);background:var(--card)}
#homePanel .home-icon{display:grid;place-items:center;flex:none;width:30px;height:30px;border-radius:var(--sc-radius-sm);background:color-mix(in srgb,var(--accent) 16%,transparent);color:var(--accent)}
#homePanel .home-actions[hidden]{display:none}
#homePanel .home-icon svg{width:17px;height:17px;fill:none;stroke:currentColor;stroke-width:2;stroke-linecap:round;stroke-linejoin:round}
#homePanel .home-grid{margin:0}
#dashboard #homePanel>details,#dashboard #homePanel .home-card{margin:0;padding:2px var(--sc-space-lg);border:var(--hair);border-radius:var(--r-md);background:var(--card)}
#dashboard #homePanel>details[open],#dashboard #homePanel .home-card[open]{padding-bottom:14px}
/* Queue pane. */
#queuePanel .contribute{padding:14px var(--sc-space-lg)}
#queuePanel .queue-add-links :is(a,button){border:var(--hair);border-radius:var(--sc-radius-sm)}
#queuePanel .queue-add-links :is(a,button):first-child{border-color:var(--accent)}
#queuePanel #queueFeedback{padding:0;background:transparent;font-size:.84rem}
#queuePanel .queue-toolbar{padding:0;margin:var(--sc-space-md) 0;border:0;background:transparent}
#queuePanel #queueSelectionCount{flex:1 1 auto}
#queuePanel .queue-toolbar button:disabled:not(#selectVisibleQueue):not(#clearQueue){display:none}
#queuePanel #clearQueue{margin:0}
#queuePanel .queue-transfer-summary{padding:10px var(--sc-space-lg)}
#queuePanel #queue>.queue-item{padding:14px var(--sc-space-lg);border:var(--hair);border-radius:var(--r-md)}
#queuePanel #queue>.queue-item:first-child{border-top:var(--hair)}
#queuePanel #queue>.queue-item.now{border-left:3px solid var(--accent)}
#queuePanel #queue>.queue-item:not(.pinned) .queue-actions{border-top:0;padding-top:2px}
#queuePanel .queue-actions button{border-radius:var(--sc-radius-sm)}
#queuePanel .queue-actions button[data-queue-action="remove"]{margin-left:auto;background:transparent;color:var(--danger)}
#queuePanel #uploadCard,#queuePanel #linkAcquisition{padding:14px var(--sc-space-lg)}
#queuePanel #linkAcquisition{padding-block:2px}
/* Find, Mesh and Settings. */
#findPanel .find-search{margin:14px 0 18px}
#findPanel #findInput{background:var(--input)}
#findPanel #findEmpty{border-style:solid}
#dashboard #meshPanel>section{margin-top:var(--sc-space-lg);box-shadow:none}
#dashboard #meshPanel>section>h2{font-size:1.1rem}
#advancedPanel .advanced-grid{margin:14px 0}
#advancedPanel .settings-scope-list{padding:var(--sc-space-md) var(--sc-space-lg);list-style:none;font-size:.9rem}
.preference-map{padding:14px var(--sc-space-lg)}
/* The player below already shows the title; keep the strip to what it does not say. */
#dashboard #homePanel #glance .glance-tile:has(#glanceTitle){display:none}
@media(min-width:820px){#dashboard #homePanel #glance{grid-template-columns:repeat(3,minmax(0,1fr))}}
@media(max-width:480px){#dashboard #homePanel #glance .glance-tile:has(#glanceWhere){grid-column:1/-1}}
#dashboard #homePanel .home-card summary{min-height:44px}
.advanced-grid>section:last-child:nth-child(odd){grid-column:1/-1}
.toggle #musicAutogain{width:20px;height:20px;min-height:20px;margin:1px 0 0}
#dashboard #meshPanel .advanced-grid>section{margin:0;padding:var(--sc-card-pad);border:var(--hair);border-radius:var(--r-md);background:var(--input)}
#dashboard #meshPanel .advanced-grid h3{margin:0 0 var(--sc-space-sm)!important}
/* Ticket 2113: queue first with one add area and transfers last; compact power-user Settings. */
#queuePanel #queueFeedback{margin:0 0 6px}
#queuePanel #queue{margin-bottom:14px}
#queuePanel .contribute{display:grid;grid-template-columns:minmax(0,1fr);gap:var(--sc-space-sm);margin:0 0 10px;padding:var(--sc-space-md) 14px}
#queuePanel .contribute>.field-hint{display:none}
#queuePanel .contribute h3{font-size:.72rem;font-weight:750;letter-spacing:.08em;text-transform:uppercase;color:var(--dim)}
#queuePanel .queue-add-links{grid-template-columns:repeat(3,minmax(0,1fr));margin-top:0;gap:var(--sc-space-sm)}
#queuePanel .queue-add-links :is(a,button){min-height:48px;padding:var(--sc-space-sm) var(--sc-space-md)}
#queuePanel .queue-add-links span{font-size:.74rem;line-height:1.3}
@media(max-width:560px){#queuePanel .queue-add-links span{display:none}#queuePanel .queue-add-links :is(a,button){align-items:center;text-align:center;padding:var(--sc-space-sm) 6px}}
/* The chooser above is the one way in; the card is the detail of that choice, not a second picker. */
#queuePanel #uploadCard{padding:var(--sc-space-md) 14px;margin:0 0 10px}
#queuePanel #uploadCard>h3,#queuePanel #uploadCard>.section-desc,#queuePanel #uploadCard>label[for="videoFile"]{position:absolute;width:1px;height:1px;overflow:hidden;clip-path:inset(50%);white-space:nowrap}
#queuePanel #uploadCard{position:relative}
#queuePanel #uploadCard #videoFile{min-height:44px;margin:0;font-size:.9rem}
#queuePanel #uploadCard #uploadSelectionHint{font-size:.76rem;line-height:1.4;margin:6px 0 0;color:var(--dim)}
#queuePanel #uploadCard #uploadSelectionSummary{margin:var(--sc-space-xs) 0 0}
#queuePanel #uploadCard .toggle{margin:var(--sc-space-sm) 0}
#queuePanel #uploadCard .toggle .field-hint{font-size:.76rem;line-height:1.4}
#queuePanel .transfer-journey{display:grid;grid-template-columns:minmax(0,1fr);gap:var(--sc-space-sm);padding:10px var(--sc-space-md);margin:var(--sc-space-sm) 0}
#queuePanel .transfer-steps{display:flex;flex-wrap:wrap;gap:var(--sc-space-xs) 6px;margin:0}
#queuePanel .transfer-steps li{display:inline-flex;align-items:center;gap:6px;padding:3px 10px 3px 3px;border:var(--hair);border-radius:var(--sc-radius-pill);font-size:.72rem;white-space:nowrap}
#queuePanel .transfer-steps li:not(:last-child)::after{content:"";display:none}
#queuePanel .stage-dot{width:20px;height:20px;font-size:.68rem}
#queuePanel .transfer-route{justify-content:flex-start;padding:0;border:0;font-size:.76rem;color:var(--muted)}
#queuePanel .transfer-meter{margin:0}
#queuePanel .transfer-stats{margin:0}
#queuePanel .transfer-journey progress{margin:0}
#queuePanel #transferTech{margin:0}
@media(min-width:900px){
  #queuePanel .transfer-journey{grid-template-columns:minmax(0,1fr) auto;align-items:center}
  #queuePanel .transfer-journey>.transfer-meter,#queuePanel .transfer-journey>progress,#queuePanel .transfer-journey>.transfer-stats,#queuePanel .transfer-journey>#transferTech,#queuePanel .transfer-journey>#transferExplanation{grid-column:1/-1}
}
#queuePanel #uploadCard .actions{margin-top:var(--sc-space-sm)}
#queuePanel #linkAcquisition{margin:0 0 10px}
#queuePanel .queue-transfer-summary{margin:0 0 var(--sc-space-xs);padding:var(--sc-space-sm) 14px;gap:var(--sc-space-xs) var(--sc-space-md)}
#queuePanel .queue-transfer-summary>div{display:flex;align-items:baseline;gap:10px;flex-wrap:wrap;min-width:0}
#queuePanel .queue-transfer-summary strong{font-size:.72rem;font-weight:750;letter-spacing:.08em;text-transform:uppercase;color:var(--dim)}
#queuePanel .queue-transfer-summary p{margin:0}
/* Settings */
#advancedPanel .advanced-grid{grid-template-columns:repeat(auto-fit,minmax(min(100%,300px),1fr));gap:10px}
#advancedPanel .advanced-grid>section{padding:var(--sc-space-md) 14px}
#advancedPanel .advanced-grid .field-hint{font-size:.78rem;line-height:1.4}
#advancedPanel .advanced-grid .toggle{margin:6px 0}
#advancedPanel .preference-note{font-size:.8rem;color:var(--muted);margin:var(--sc-space-md) 0 6px}
#advancedPanel #superQuizLink{color:var(--text)}
#advancedPanel .preference-catalog{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,300px),1fr));gap:10px;align-items:start}
#advancedPanel .preference-catalog>*{margin:0;min-width:0}
#advancedPanel .preference-catalog>#hostSettingsControls,#advancedPanel .preference-catalog>#hostLocalSettings,#advancedPanel .preference-catalog>:not(.preference-map){grid-column:1/-1}
#advancedPanel .preference-map{padding:var(--sc-space-md) 14px}
#advancedPanel .preference-map>h4{font-size:.72rem;font-weight:750;letter-spacing:.08em;text-transform:uppercase;color:var(--dim);margin:0 0 var(--sc-space-sm)}
#advancedPanel .preference-map li{font-size:.84rem}
#advancedPanel .preference-map li span{font-size:.76rem;line-height:1.4}
#advancedPanel .preference-map>p{margin:0 0 6px;font-size:.84rem;line-height:1.4;color:var(--muted)}
#advancedPanel .preference-map :is(.queue-actions,p)>button{min-height:32px;padding:var(--sc-space-xs) var(--sc-space-md);font-size:.84rem}
#advancedPanel .preference-map form>input:not([type="checkbox"]){min-height:34px;padding:var(--sc-space-xs) 10px;font-size:.84rem}
#roomAccessPanel>ul,#hostReceiversPanel>ul{list-style:none;margin:0 0 6px;padding:0;display:block}
#roomAccessPanel>ul>li,#hostReceiversPanel>ul>li{display:flex;align-items:center;justify-content:space-between;gap:var(--sc-space-md);min-height:40px;padding:var(--sc-space-xs) 0;border-top:var(--hair)}
#hostReceiversPanel>ul>li>button{flex:1;justify-content:flex-start;text-align:left;min-height:32px;padding:var(--sc-space-xs) var(--sc-space-md);font-size:.84rem}
/* The host has the real controls, so the read-only map of the same pages would only repeat them. */
#advancedPanel .preference-catalog:has(#hostSettingsControls:not([hidden]))>section[aria-label$=" preferences"],
#advancedPanel:has(#hostSettingsControls:not([hidden])) .preference-note{display:none}
#hostSettingsControls{order:-1}
#hostSettingsControls>p:not([id]){font-size:.84rem;color:var(--muted);margin:0 0 var(--sc-space-md)}
#hostSettingsControls>section{margin-top:14px;padding-top:var(--sc-space-md);border-top:var(--hair)}
#hostSettingsControls>section>h4{font-size:1.02rem;font-weight:720;margin:0 0 var(--sc-space-xs);color:var(--text)}
#hostSettingsControls h5{font-size:.7rem;font-weight:750;letter-spacing:.08em;text-transform:uppercase;color:var(--dim);margin:var(--sc-space-md) 0 var(--sc-space-xs)}
#hostSettingsControls .host-setting-grid{grid-template-columns:repeat(auto-fill,minmax(min(100%,340px),1fr));gap:0 var(--sc-space-xl)}
#hostSettingsControls .host-setting{grid-template-columns:minmax(0,1fr) minmax(0,170px);gap:1px var(--sc-space-md);align-items:center;padding:7px 0;border-top:var(--hair);min-height:44px}
#hostSettingsControls .host-setting>strong{font-size:.88rem;font-weight:650;line-height:1.3}
#hostSettingsControls .host-setting>select,#hostSettingsControls .host-setting>input{grid-column:2;grid-row:1/3;justify-self:end;width:100%;min-height:36px;margin:0;padding:var(--sc-space-xs) var(--sc-space-sm);font-size:.86rem}
#hostSettingsControls .host-setting>input[type="checkbox"]{width:20px;height:20px;min-height:20px;padding:0;accent-color:var(--accent)}
/* Help is an overlay, never a grid item that expands on hover. */
#hostSettingsControls .host-setting{position:relative}
#hostSettingsControls .setting-default{display:inline;margin-left:.4em;font-size:.74rem;font-weight:400;color:var(--dim);line-height:1.35}
#hostSettingsControls .setting-advanced{display:inline;font-size:.68rem;font-weight:500;color:var(--muted)}
#hostSettingsControls .setting-tooltip{position:absolute;inset:auto 0 calc(100% + 4px);z-index:20;margin:0;padding:10px var(--sc-space-md);border:1px solid var(--line);border-radius:var(--r-md);background:var(--card);color:var(--text);box-shadow:0 4px 16px var(--shadow);font-size:.84rem;line-height:1.5;white-space:normal;overflow-wrap:anywhere;visibility:hidden;opacity:0;pointer-events:none}
#hostSettingsControls .host-setting:hover,#hostSettingsControls .host-setting:focus-within{z-index:2}
#hostSettingsControls .host-setting:hover>.setting-tooltip,#hostSettingsControls .host-setting:focus-within>.setting-tooltip{visibility:visible;opacity:1}
#settingsYou .host-setting{grid-template-columns:minmax(0,1fr) minmax(0,170px);gap:1px var(--sc-space-md);align-items:center;padding:7px 0;border-top:var(--hair);min-height:44px}
#settingsYou .host-setting>strong{font-size:.88rem;font-weight:650;line-height:1.3}
#settingsYou .host-setting:has(>input[type="checkbox"]){grid-template-columns:minmax(0,1fr) auto}
#settingsYou .host-setting>select,#settingsYou .host-setting>input{grid-column:2;grid-row:1/3;justify-self:end;width:100%;min-height:36px;margin:0;padding:var(--sc-space-xs) var(--sc-space-sm);font-size:.86rem}
#settingsYou .host-setting>input[type="checkbox"]{width:20px;height:20px;min-height:20px;padding:0;accent-color:var(--accent)}
#settingsYou .host-setting{position:relative}
#settingsYou .setting-tooltip{position:absolute;inset:auto 0 calc(100% + 4px);z-index:20;margin:0;padding:10px var(--sc-space-md);border:1px solid var(--line);border-radius:var(--r-md);background:var(--card);color:var(--text);box-shadow:0 4px 16px var(--shadow);font-size:.84rem;line-height:1.5;white-space:normal;overflow-wrap:anywhere;visibility:hidden;opacity:0;pointer-events:none}
#settingsYou .host-setting:hover,#settingsYou .host-setting:focus-within{z-index:2}
#settingsYou .host-setting:hover>.setting-tooltip,#settingsYou .host-setting:focus-within>.setting-tooltip{visibility:visible;opacity:1}
#magnetSettingsPanel :is(.host-setting-grid>.host-setting,.tracker-manager>.host-setting:has(>input[type="checkbox"])){grid-template-columns:minmax(0,1fr) minmax(0,170px);gap:1px var(--sc-space-md);align-items:center;padding:7px 0;border-top:var(--hair);min-height:44px}
#magnetSettingsPanel :is(.host-setting-grid>.host-setting,.tracker-manager>.host-setting:has(>input[type="checkbox"]))>strong{font-size:.88rem;font-weight:650;line-height:1.3}
#magnetSettingsPanel :is(.host-setting-grid>.host-setting,.tracker-manager>.host-setting:has(>input[type="checkbox"])):has(>input[type="checkbox"]){grid-template-columns:minmax(0,1fr) auto}
#magnetSettingsPanel :is(.host-setting-grid>.host-setting,.tracker-manager>.host-setting:has(>input[type="checkbox"]))>select,#magnetSettingsPanel :is(.host-setting-grid>.host-setting,.tracker-manager>.host-setting:has(>input[type="checkbox"]))>input{grid-column:2;grid-row:1/3;justify-self:end;width:100%;min-height:36px;margin:0;padding:var(--sc-space-xs) var(--sc-space-sm);font-size:.86rem}
#magnetSettingsPanel :is(.host-setting-grid>.host-setting,.tracker-manager>.host-setting:has(>input[type="checkbox"]))>input[type="checkbox"]{width:20px;height:20px;min-height:20px;padding:0;accent-color:var(--accent)}
#magnetSettingsPanel :is(.host-setting-grid>.host-setting,.tracker-manager>.host-setting:has(>input[type="checkbox"])){position:relative}
#magnetSettingsPanel .host-setting>.setting-tooltip{position:absolute;inset:auto 0 calc(100% + 4px);z-index:20;margin:0;padding:10px var(--sc-space-md);border:1px solid var(--line);border-radius:var(--r-md);background:var(--card);color:var(--text);box-shadow:0 4px 16px var(--shadow);font-size:.84rem;line-height:1.5;white-space:normal;overflow-wrap:anywhere;visibility:hidden;opacity:0;pointer-events:none}
#magnetSettingsPanel :is(.host-setting-grid>.host-setting,.tracker-manager>.host-setting:has(>input[type="checkbox"])):hover,#magnetSettingsPanel :is(.host-setting-grid>.host-setting,.tracker-manager>.host-setting:has(>input[type="checkbox"])):focus-within{z-index:2}
#magnetSettingsPanel :is(.host-setting-grid>.host-setting,.tracker-manager>.host-setting:has(>input[type="checkbox"])):hover>.setting-tooltip,#magnetSettingsPanel :is(.host-setting-grid>.host-setting,.tracker-manager>.host-setting:has(>input[type="checkbox"])):focus-within>.setting-tooltip{visibility:visible;opacity:1}
#advancedPanel .preference-catalog{grid-template-columns:minmax(0,1fr);align-items:stretch}
#advancedPanel .preference-catalog>section{width:100%;box-sizing:border-box;min-width:0}
#hostSettingsControls>section>section{margin:10px 0;padding:var(--sc-space-md) 14px;border:1px solid var(--line);border-radius:var(--r-md);min-width:0}
#hostSettingsControls>section>section>h5{margin:0 0 var(--sc-space-sm)}
#hostSettingsControls .host-setting-grid{grid-template-columns:repeat(auto-fit,minmax(min(100%,340px),1fr));align-items:stretch}
#hostSettingsControls .host-setting{min-height:44px}
#hostSettingsControls .host-setting:has(>input[type="checkbox"]){grid-template-columns:minmax(0,1fr) minmax(0,170px)}
#queuePanel #uploadCard #videoFile::file-selector-button{display:none}
#queuePanel #uploadCard #videoFile{padding:10px var(--sc-space-md);cursor:pointer}
#queuePanel>.quick-links{margin:0 0 6px}
@media(min-width:1000px){#advancedPanel .advanced-grid{grid-template-columns:minmax(0,1fr) minmax(0,1fr) minmax(0,1.5fr)}#advancedPanel .advanced-grid>section{grid-column:auto!important}}
#advancedPanel #nameForm .actions,#advancedPanel #roomNameForm .actions{display:flex;flex-wrap:wrap;gap:var(--sc-space-sm)}
#advancedPanel #nameForm input,#advancedPanel #roomNameForm input{flex:999 1 12rem;min-width:0}
#advancedPanel #nameForm button,#advancedPanel #roomNameForm button{flex:1 0 auto;white-space:nowrap;min-height:44px;padding:0 14px}
#advancedPanel #hostStorageReadout{display:flex;flex-wrap:wrap;align-items:baseline;gap:var(--sc-space-xs) var(--sc-space-md);padding:10px 14px;margin:10px 0}
#advancedPanel #hostStorageReadout h3{margin:0;font-size:.72rem;font-weight:750;letter-spacing:.08em;text-transform:uppercase;color:var(--dim)}
#advancedPanel #hostStorageReadout p{margin:0;font-size:.86rem;overflow-wrap:anywhere}
/* All control kinds reserve the same column width. */
@media(max-width:480px){#hostSettingsControls .host-setting{grid-template-columns:minmax(0,1fr) minmax(0,140px)}}
#advancedPanel{display:grid;grid-template-columns:minmax(190px,230px) minmax(0,1fr);gap:0 var(--sc-space-xl);align-items:start}
#advancedPanel>*{grid-column:2;min-width:0}
#advancedPanel>h2{grid-column:1/-1}
#advancedPanel>.settings-jump{grid-column:1;grid-row:2/span 12;position:sticky;top:72px;display:grid;gap:var(--sc-space-sm);align-content:start;padding:0}
#advancedPanel .settings-jump label{font-size:.72rem;font-weight:750;letter-spacing:.08em;text-transform:uppercase;color:var(--dim)}
#advancedPanel .settings-jump input{min-height:36px;margin:0;width:100%}
#advancedPanel .settings-jump #settingsFilterStatus{margin:0;min-height:0}
#advancedPanel .settings-jump-links{display:grid;gap:var(--sc-space-xs)}
#advancedPanel .settings-jump-links a{padding:var(--sc-space-sm) var(--sc-space-md);border:var(--hair);border-radius:var(--r-md);font-size:.86rem;text-decoration:none;color:var(--text);background:var(--input)}
#advancedPanel .settings-jump-links a:hover,#advancedPanel .settings-jump-links a:focus-visible{border-color:var(--accent)}
#advancedPanel .settings-jump-links a[aria-current="true"]{border-color:var(--accent);font-weight:700}
#advancedPanel .settings-jump .settings-jump-select{display:none}
#advancedPanel .settings-jump-links a[hidden],#advancedPanel .sc-filtered,#advancedPanel .sc-pane-off{display:none!important}
@media(max-width:760px){#advancedPanel{grid-template-columns:minmax(0,1fr)}#advancedPanel>*,#advancedPanel>.settings-jump{grid-column:1}#advancedPanel>.settings-jump{grid-row:auto;position:static}#advancedPanel .settings-jump-links{display:none}#advancedPanel .settings-jump label.settings-jump-select,#advancedPanel .settings-jump select.settings-jump-select{display:block}#advancedPanel .settings-jump input,#advancedPanel .settings-jump select.settings-jump-select{min-height:44px}}
#advancedPanel [id^="settings-"],#advancedPanel #hostFolders,#advancedPanel #hostMaintenance,#advancedPanel #hostTransfer,#advancedPanel #hostLocalSettings,#advancedPanel #roomAccessPanel,#advancedPanel #hostReceiversPanel,#advancedPanel #magnetSettingsPanel,#advancedPanel #settingsYou{scroll-margin-top:72px}
#advancedPanel #hostFolders,#advancedPanel #hostFolderBrowser{overflow-wrap:anywhere}
#hostLocalSettings ul{grid-template-columns:repeat(auto-fill,minmax(min(100%,300px),1fr));gap:6px var(--sc-space-xl)}
/* Inline first paint and readiness fade; no external asset or forced minimum. */
#scBoot[hidden]{display:none}
#scBoot{position:fixed;inset:0;z-index:2147483647;display:grid;place-content:center;text-align:center;color:var(--boot-title);background:radial-gradient(ellipse at top left,var(--boot-glow-from),transparent 45%),radial-gradient(ellipse at bottom right,var(--boot-glow-to),transparent 40%),var(--boot-bg);font-family:system-ui,sans-serif}
#scBoot svg{width:clamp(76px,18vw,132px);height:auto;margin:0 auto var(--sc-space-md)}
#scBoot strong{font-size:clamp(2rem,7vw,4rem);letter-spacing:-.045em}
#scBoot span{color:var(--boot-text);font-size:clamp(1rem,3vw,1.45rem);max-width:min(90vw,42rem);margin-inline:auto;text-wrap:balance}
html.sc-boot body>:not(#scBoot):not(script){visibility:hidden}
html.sc-boot.sc-same-pane body>#appBar{visibility:visible;pointer-events:none}
html.sc-boot #scBoot{visibility:visible}
#scBoot.sc-boot-fade{opacity:0;pointer-events:none;transition:opacity 150ms ease-out}
#scBootHint{color:var(--boot-text);max-width:min(85vw,30rem);margin:var(--sc-space-lg) auto 0}
#scBootRetry{justify-self:center;margin-top:var(--sc-space-md)}
@media(prefers-reduced-motion:reduce){#scBoot.sc-boot-fade{transition:none}}
"""

CSS += portal_page_responsive_css.CSS
# Phone widths (#3442): every control in the room's main views is at least a
# 44 px touch target. Links keep their look; only their hit area grows.
CSS += r"""
@media(max-width:480px){
#roomRenameLink,.home-lead a,#glanceQueue,.get-started-links a{display:inline-flex;align-items:center;min-height:44px;min-width:44px}
#hostSettingsControls .host-setting>select,#hostSettingsControls .host-setting>input:not([type="checkbox"]),#hostMaintenance select,#hostTransfer select{min-height:44px}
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
#appBar .home-btn{flex:none}
@media(max-width:560px){
  #appBar .brand{gap:6px;min-width:0}
  #appBar .brand .site-mark{width:38px;height:38px}
  #appBar .brand .site-mark svg{width:28px;height:28px}
  #appBar .brand h1{font-size:1.12rem}
  #appBar .brand .sc-version{font-size:.69rem;line-height:1.2}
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
@media(prefers-color-scheme:light){#queuePanel [data-queue-id] .muted{color:var(--text)}}
@media(prefers-color-scheme:light){#queuePanel .transfer-live-grid dt{color:var(--text)}}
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
"""

# Update details panel (#5487): before the Live and finish layers, which stay last.
from portal_page_update_details_js import CSS as UPDATE_DETAILS_CSS  # noqa: E402

CSS += UPDATE_DETAILS_CSS

# Films from the home's own media servers (#493).
from portal_media_servers_js import CSS as MEDIA_SERVERS_CSS

CSS += MEDIA_SERVERS_CSS

# Live front page layout (#3983, #3985): its own module, appended last (#4123).
from portal_page_live_css import LIVE_CSS  # noqa: E402

CSS += LIVE_CSS

from portal_page_finish_css import CSS as FINISH_CSS  # noqa: E402

CSS += FINISH_CSS
