"""Audio tab for the room page (#5522): every audio control in one place.

One source of truth. The tab owns no state and sends nothing itself:
- Sound shaping rows are mirrors of the host settings inputs that Settings
  already renders (``hostSetting-<key>``). A change here is written to that
  input and announced with its ``change`` event, so the existing save path,
  validation and status copy apply unchanged.
- Playing-now rows are mirrors of the Live transport controls (volume, mute,
  soundtrack, lip-sync, master levels). They press or set the real control.
A mirror whose real control is missing or disabled is disabled too, with the
reason in words. Built features that the browser cannot drive yet are listed
as not available here, never drawn as working controls.

Presentation: a console (volume, mute, stereo output meters) across the top,
then one card per job: Tone, Voices and loudness, Timing and languages. A
number setting gets a slider beside its typed value; both edit the one mirror.
Every row carries a short "when it takes effect" badge.
"""
from __future__ import annotations

from html import escape
from typing import cast

import settings_catalog
import dialogue_compressor
import parametric_eq

# Built on the SmoothCast computer; no browser control exists yet.
NOT_YET = (
    ("10-band equaliser", "Built for the encoder; no browser control yet."),
    ("Isolated compressor gain reduction",
     "The console shows analysed input/output and net chain gain; a compressor-only tap is not available yet."),
    ("Dialogue-first surround mix-down",
     "Automatic with the Dialogue and Night sound profiles; there is nothing to set."),
)

STYLE = r"""<style>
#audioPanel .audio-console{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,22rem),1fr));gap:var(--sc-space-md) var(--sc-space-lg);align-items:center;margin:var(--sc-space-md) 0 0;padding:var(--sc-space-md);border:1px solid color-mix(in srgb,var(--accent) 45%,var(--line));border-radius:var(--sc-radius-md);background:linear-gradient(160deg,color-mix(in srgb,var(--accent) 9%,var(--card)),var(--card) 60%)}
#audioPanel .audio-console h3{grid-column:1/-1;display:flex;flex-wrap:wrap;align-items:center;gap:var(--sc-space-sm);margin:0;font-size:1rem}
#audioPanel .audio-volume{display:grid;grid-template-columns:minmax(0,1fr) auto;gap:var(--sc-space-xs) var(--sc-space-md);align-items:center;min-width:0}
#audioPanel .audio-volume label{grid-column:1/-1;display:flex;justify-content:space-between;align-items:baseline;gap:var(--sc-space-sm);font-weight:650}
#audioPanel .audio-volume output{font-size:1.5rem;font-weight:700;font-variant-numeric:tabular-nums;line-height:1.1}
#audioPanel .audio-volume input[type=range]{width:100%;min-height:44px;margin:0;accent-color:var(--accent)}
#audioPanel .audio-volume button{min-width:6.5rem;min-height:44px;margin:0}
#audioPanel #audioEqFit{min-width:44px;min-height:44px;margin:0}
#audioPanel .audio-meter{display:grid;gap:var(--sc-space-xs);min-width:0}
#audioPanel .audio-meter-head{display:flex;justify-content:space-between;align-items:center;gap:var(--sc-space-sm);font-weight:650}
#audioPanel .audio-meter-row{display:grid;grid-template-columns:1.1rem minmax(0,1fr);gap:var(--sc-space-sm);align-items:center;font-size:.78rem;color:var(--muted)}
#audioPanel .audio-meter-track{position:relative;height:14px;border-radius:var(--sc-radius-pill);background:color-mix(in srgb,var(--media-surface) 30%,transparent);overflow:hidden}
#audioPanel .audio-meter-fill{display:block;height:100%;width:var(--level,0%);border-radius:inherit;background:linear-gradient(90deg,var(--accent),color-mix(in srgb,var(--accent) 55%,var(--text)));transition:width 120ms linear}
#audioPanel .audio-meter-peak{position:absolute;inset-block:0;left:calc(var(--peak,0%) - 2px);width:2px;background:var(--text);opacity:0}
#audioPanel .audio-meter.live .audio-meter-peak{opacity:.85}
#audioPanel .audio-meter:not(.live) .audio-meter-fill{background:var(--line)}
#audioPanel .audio-meter-fill.clipping{background:var(--danger)}
#audioPanel .audio-meter-scale{display:flex;justify-content:space-between;margin:0 0 0 calc(1.1rem + var(--sc-space-sm));font-size:.68rem;color:var(--muted);font-variant-numeric:tabular-nums}
#audioPanel .audio-clip{font-size:.72rem;font-weight:700;letter-spacing:.04em;text-transform:uppercase;color:var(--danger)}
#audioPanel .audio-levels{margin:0;font-size:.78rem;color:var(--muted);font-variant-numeric:tabular-nums}
#audioPanel .audio-card{break-inside:avoid;margin:0 0 var(--sc-space-md);padding:var(--sc-space-md);border:1px solid var(--line);border-radius:var(--sc-radius-md);background:var(--card);min-width:0}
#audioPanel .audio-card h3{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:var(--sc-space-sm);margin:0 0 var(--sc-space-xs);font-size:1rem}
#audioPanel .audio-card>p{margin:0 0 var(--sc-space-md);color:var(--muted);font-size:.84rem;line-height:1.45}
#audioPanel .audio-row{display:grid;align-content:start;gap:var(--sc-space-xs);margin:0 0 var(--sc-space-sm);padding:0 0 var(--sc-space-sm);border-bottom:1px solid color-mix(in srgb,var(--line) 60%,transparent)}
#audioPanel .audio-row:last-child,#audioPanel .audio-row:last-of-type{margin-bottom:0;padding-bottom:0;border-bottom:0}
#audioPanel .audio-row-head{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:var(--sc-space-xs) var(--sc-space-sm)}
#audioPanel .audio-row strong{font-size:.9rem;font-weight:650}
#audioPanel .audio-help summary{cursor:pointer;color:var(--muted);font-size:.77rem}
#audioPanel .audio-row small{color:var(--muted);font-size:.78rem;line-height:1.4;overflow-wrap:anywhere}
#audioPanel .audio-when{flex:none;padding:0 var(--sc-space-sm);border:1px solid var(--line);border-radius:var(--sc-radius-pill);color:var(--muted);font-size:.68rem;font-weight:600;line-height:1.7;white-space:nowrap}
#audioPanel .audio-when.now{border-color:color-mix(in srgb,var(--accent) 60%,var(--line));color:var(--text)}
#audioPanel .audio-fader{display:grid;grid-template-columns:minmax(0,1fr) 5.5rem;gap:var(--sc-space-sm);align-items:center}
#audioPanel .audio-fader input[type=range]{width:100%;min-height:44px;margin:0;accent-color:var(--accent)}
#audioPanel .audio-fader.centre input[type=range]{background:linear-gradient(90deg,transparent calc(50% - 1px),var(--muted) calc(50% - 1px),var(--muted) calc(50% + 1px),transparent calc(50% + 1px)) center/100% 14px no-repeat}
#audioPanel .audio-fader input[type=number]{text-align:right;font-variant-numeric:tabular-nums}
#audioPanel .audio-row select,#audioPanel .audio-row input[type=number],#audioPanel .audio-row input[type=text]{width:100%;min-height:44px;box-sizing:border-box;margin:0}
#audioPanel .audio-row input[type=checkbox]{width:1.4rem;height:1.4rem;min-height:0;margin:0}
#audioPanel .audio-check{display:flex;align-items:center;gap:var(--sc-space-sm);min-height:44px}
#audioPanel .audio-buttons{display:flex;flex-wrap:wrap;gap:var(--sc-space-sm)}
#audioPanel .audio-buttons button,#audioPanel .audio-card h3 button{min-width:44px;min-height:44px;margin:0}
#audioPanel .audio-guest{margin:var(--sc-space-md) 0 0;padding:var(--sc-space-md);border:1px dashed var(--line);border-radius:var(--sc-radius-md);color:var(--muted)}
#audioPanel .audio-status{display:block;margin:var(--sc-space-sm) 0 0;color:var(--muted);font-size:.8rem;min-height:1.2em}
#audioPanel .audio-later{margin:var(--sc-space-md) 0 0;padding:var(--sc-space-md);border-top:1px solid var(--line)}
#audioPanel .audio-later h3{margin:0 0 var(--sc-space-xs);font-size:.9rem;color:var(--muted)}
#audioPanel .audio-later>p{margin:0 0 var(--sc-space-sm);color:var(--muted);font-size:.8rem}
#audioPanel .audio-later ul{margin:0;padding:0;list-style:none;display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,17rem),1fr));gap:var(--sc-space-sm) var(--sc-space-lg)}
#audioPanel .audio-later li{padding:0}
#audioPanel .audio-later strong{display:block;font-size:.84rem}
#audioPanel .audio-later span{color:var(--muted);font-size:.78rem}
#audioPanel [hidden]{display:none!important}
#audioPanel :focus-visible{outline:2px solid var(--focus);outline-offset:2px}
@media(prefers-reduced-motion:reduce){#audioPanel .audio-meter-fill,#audioPanel .audio-meter-peak{transition:none!important}}
@media(forced-colors:active){#audioPanel .audio-card,#audioPanel .audio-console{border:2px solid CanvasText}#audioPanel .audio-meter-fill{background:Highlight}#audioPanel .audio-meter-track{border:1px solid CanvasText}}

/* One console, using room tokens and existing live telemetry. */
#audioPanel .audio-workspace{display:grid;grid-template-columns:minmax(0,1203fr) minmax(12rem,289fr);grid-template-areas:"tone master" "voice master" "settings master";gap:var(--sc-space-md);align-items:stretch;margin:var(--sc-space-md) 0 0}
#audioPanel #audioShaping:not([hidden]),#audioPanel #audioShapingRest:not([hidden]){display:contents}
#audioPanel .audio-settings{grid-area:settings;display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,20rem),1fr));gap:var(--sc-space-md);align-items:stretch;min-width:0}
#audioPanel .audio-console,#audioPanel .audio-card{margin:0;min-width:0;border:1px solid var(--entry-outline);border-radius:var(--sc-radius-md);box-shadow:0 0 .6rem color-mix(in srgb,var(--entry-outline) 18%,transparent);background:linear-gradient(145deg,color-mix(in srgb,var(--entry-outline) 7%,var(--card)),var(--card) 60%)}
#dashboard #audioPanel .audio-console,#dashboard #audioPanel .audio-card{border-color:var(--entry-outline)}
#audioPanel .audio-console{grid-area:master;display:flex;flex-direction:column;align-items:stretch;justify-content:flex-start;gap:var(--sc-space-md);align-self:start}
#audioPanel .audio-card[aria-labelledby=audioToneHeading]{grid-area:tone}
#audioPanel .audio-card[aria-labelledby=audioVoiceHeading]{grid-area:voice}
#audioPanel .audio-card{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,11rem),1fr));gap:var(--sc-space-sm) var(--sc-space-md);align-content:start}
#audioPanel .audio-card>.audio-row:has(#audioEqEditor),#audioPanel .audio-card>.audio-preset-nav,#audioPanel .audio-card>.field-hint{grid-column:1/-1}
#audioPanel .audio-card>h3,#audioPanel .audio-card>p,#audioPanel .audio-tone-display{grid-column:1/-1}
#audioPanel .audio-card>p{margin:0}
#audioPanel .audio-row,#audioPanel .audio-row:last-child,#audioPanel .audio-row:last-of-type{margin:0;padding:0;border:0;min-width:0}
#audioPanel .audio-row-head{align-items:baseline}
#audioPanel .audio-fader{grid-template-columns:minmax(0,1fr) minmax(3.5rem,5rem)}
#audioPanel .audio-tone-display{display:grid;grid-template-columns:2rem minmax(0,1fr);gap:var(--sc-space-xs);font-size:.72rem;color:var(--muted)}
#audioPanel .audio-tone-axis{display:flex;flex-direction:column;justify-content:space-between;padding:var(--sc-space-xs) 0;text-align:right}
#audioPanel #audioToneGraph{width:100%;height:clamp(7rem,12vw,10rem);background:color-mix(in srgb,var(--entry-outline) 8%,var(--input));border:1px solid var(--line);border-radius:var(--sc-radius-md);touch-action:none;cursor:ns-resize;color:var(--entry-outline)}
#audioPanel .audio-tone-grid{stroke:var(--border);stroke-opacity:.35;stroke-width:1;fill:none}
#audioPanel #audioToneCurve{stroke:currentColor;stroke-width:2;stroke-linejoin:round}
#audioPanel #audioToneGraph circle{fill:var(--text);stroke:currentColor;stroke-width:2;vector-effect:non-scaling-stroke}
#audioPanel #audioEqPlot{width:100%;height:clamp(8rem,15vw,12rem);background:var(--input);border:1px solid var(--line);border-radius:var(--sc-radius-md);color:var(--entry-outline);touch-action:none}
#audioPanel .audio-eq-gesture-help,#audioPanel .audio-eq-view-controls{grid-column:2}
#audioPanel .audio-eq-view-controls{display:flex;flex-wrap:wrap;align-items:center;gap:var(--sc-space-xs)}
#audioPanel .audio-channel-eq>.audio-eq-view-controls{grid-column:1/-1;grid-row:1;min-width:0}
#audioPanel .audio-channel-eq>.audio-tone-axis{grid-column:1;grid-row:2}
#audioPanel .audio-channel-eq>#audioEqPlot{grid-column:2;grid-row:2}
#audioPanel .audio-channel-eq>.audio-tone-labels{grid-column:2;grid-row:3}
#audioPanel .audio-channel-eq>.audio-eq-gesture-help{grid-column:2;grid-row:4}
#audioPanel .audio-eq-view-controls button,#audioPanel .audio-eq-view-controls select{min-height:44px}
#audioPanel #audioEqPlot.eq-expanded{height:clamp(14rem,35vh,26rem)}
#audioPanel #audioEqNodes{cursor:grab}
#audioPanel #audioEqNodes circle{fill:var(--text);stroke:currentColor;stroke-width:2;vector-effect:non-scaling-stroke}
#audioPanel #audioEqNodes text{fill:var(--input);font-size:8px;text-anchor:middle;dominant-baseline:central;pointer-events:none}
#audioPanel #audioEqNodes .eq-dragging{cursor:grabbing;stroke-width:3}
#audioPanel #audioEqPlot[aria-disabled=true]{touch-action:auto}
@media(forced-colors:active){#audioPanel #audioEqNodes circle{fill:Canvas;stroke:CanvasText}#audioPanel #audioEqNodes text{fill:CanvasText}}
#audioPanel .audio-tone-labels{grid-column:2;display:grid;grid-template-columns:repeat(3,1fr);text-align:center}
#audioPanel .audio-meter{order:1;gap:var(--sc-space-sm);--meter-height:clamp(9rem,31vh,19rem)}
#audioPanel .audio-legacy-tone{grid-column:1/-1;min-width:0;border:1px solid var(--line);border-radius:var(--sc-radius-sm);padding:var(--sc-space-sm)}
#audioPanel .audio-legacy-tone summary{cursor:pointer;min-height:44px;display:flex;align-items:center;font-weight:650;color:var(--muted)}
@media(min-width:761px){#audioPanel .audio-console{position:sticky;top:calc(var(--bar-h,64px) + var(--sc-space-md));max-height:calc(100dvh - var(--bar-h,64px) - 2 * var(--sc-space-md));overflow-y:auto;overscroll-behavior:contain}}
#audioPanel .audio-volume{order:2;grid-template-columns:1fr}
#audioPanel .audio-volume output{font-size:1.1rem}
#audioPanel .audio-volume label{flex-wrap:wrap}
#audioPanel .audio-meter-ladder{display:grid;grid-template-columns:minmax(0,1fr) 2.2rem minmax(0,1fr);gap:var(--sc-space-sm);align-items:start;justify-items:center}
#audioPanel .audio-meter-row{display:flex;flex-direction:column-reverse;align-items:center;gap:var(--sc-space-xs);width:100%}
#audioPanel .audio-meter-row:nth-child(2){grid-column:3;grid-row:1}
#audioPanel .audio-meter-scale{grid-column:2;grid-row:1;margin:0;height:var(--meter-height);display:flex;flex-direction:column;justify-content:space-between;align-items:center;font-size:.72rem}
#audioPanel .audio-meter-track{height:var(--meter-height);width:min(100%,2.1rem);border-radius:var(--sc-radius-sm);background:repeating-linear-gradient(to top,var(--line) 0 7px,transparent 7px 10px);border:1px solid var(--line);box-sizing:border-box}
#audioPanel .audio-meter-fill{position:absolute;bottom:0;left:0;width:100%;height:var(--level,0%);border-radius:0;background:linear-gradient(to top,var(--ok) 0 72%,var(--warn) 72% 92%,var(--danger) 92% 100%) bottom/100% var(--meter-height);mask-image:repeating-linear-gradient(to top,black 0 7px,transparent 7px 10px);transition:height 40ms linear}
#audioPanel .audio-meter-fill[data-motion=fall]{transition:height 420ms cubic-bezier(.2,.6,.4,1)}
#audioPanel .audio-meter:not(.live) .audio-meter-fill{height:0;background:transparent}
#audioPanel .audio-meter-peak{inset:auto 0 calc(var(--peak,0%) - 2px);height:2px;width:100%;background:var(--text);transition:inset 40ms linear}
#audioPanel .audio-meter-peak[data-motion=fall]{transition:inset 700ms linear 1.5s}
#audioPanel .audio-meter-fill.clipping{background:linear-gradient(to top,var(--ok) 0 72%,var(--warn) 72% 92%,var(--danger) 92% 100%) bottom/100% var(--meter-height)}
#audioPanel .audio-workspace:has(>#audioShaping[hidden]){grid-template-columns:minmax(0,1fr);grid-template-areas:"master" "settings"}
@media(max-width:760px){#audioPanel .audio-card>h3 :is(span,strong),#audioPanel .audio-row-head strong,#audioPanel .audio-row-head label{min-width:0;overflow-wrap:anywhere;white-space:normal}#audioPanel .audio-workspace{grid-template-columns:minmax(0,1fr);grid-template-areas:"tone" "voice" "master" "settings"}#audioPanel .audio-meter{--meter-height:12rem}}
@media(prefers-reduced-motion:reduce){#audioPanel .audio-meter-fill,#audioPanel .audio-meter-peak{transition:none!important}}
@media(forced-colors:active){#audioPanel .audio-console,#audioPanel .audio-card{border:2px solid CanvasText;box-shadow:none;background:Canvas}#audioPanel .audio-meter-fill{background:Highlight;mask-image:none}#audioPanel .audio-tone-grid{stroke:CanvasText}#audioPanel #audioToneGraph{color:Highlight}}

#audioPanel .audio-dynamics{grid-column:1/-1;display:grid;grid-template-columns:minmax(3rem,1fr) minmax(0,3fr) minmax(3rem,1fr);gap:var(--sc-space-sm);padding:var(--sc-space-sm);border:1px solid var(--line);border-radius:var(--sc-radius-md);background:var(--input);align-items:center;text-align:center}
#audioPanel .audio-dynamics-bank{min-width:0;display:grid;gap:var(--sc-space-xs);font-size:.75rem}
#audioPanel .audio-dynamics-pair{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:var(--sc-space-xs);justify-items:center}
#audioPanel .audio-dynamics-track{position:relative;height:6.5rem;width:clamp(.45rem,1.2vw,.8rem);background:repeating-linear-gradient(to top,var(--line) 0 5px,transparent 5px 7px)}
#audioPanel .audio-dynamics-track span{position:absolute;inset:auto 0 0;height:var(--level,0%);background:linear-gradient(to top,var(--ok) 0 75%,var(--warn) 75% 94%,var(--danger) 94%) bottom/100% 6.5rem;mask-image:repeating-linear-gradient(to top,black 0 5px,transparent 5px 7px)}
#audioPanel .audio-dynamics-dial{min-width:0;display:grid;gap:var(--sc-space-xs);color:var(--entry-outline)}
#audioPanel .audio-dynamics-dial strong,#audioPanel .audio-dynamics-dial output{color:var(--text)}
#audioPanel .audio-dynamics-dial svg{width:100%;max-height:7rem}
#audioPanel .audio-dial-arc,#audioPanel .audio-dial-tick{stroke:currentColor;stroke-width:2;fill:none}
#audioPanel .audio-dial-scale{font-size:10px;fill:var(--muted);text-anchor:middle}
#audioPanel #audioDynNeedle{stroke:var(--text);stroke-width:2;stroke-linecap:round}
#audioPanel .audio-dynamics-dial small{font-size:.68rem;color:var(--muted)}
#audioPanel #audioDynStatus{grid-column:1/-1}
@media(forced-colors:active){#audioPanel .audio-dynamics-track span{background:Highlight;mask-image:none}}
#audioPanel #audioPresetDetails,#audioPanel .audio-custom-compressor{grid-column:1/-1}
#audioPanel .audio-custom-compressor{min-width:0;border:1px solid var(--line);border-radius:var(--sc-radius-md);padding:var(--sc-space-sm)}
#audioPanel .audio-custom-compressor summary{cursor:pointer;min-height:44px;display:flex;align-items:center;font-weight:650}
#audioPanel .audio-custom-compressor p{margin:var(--sc-space-xs) 0;font-size:.8rem;color:var(--muted)}
#audioPanel .audio-custom-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,11rem),1fr));gap:var(--sc-space-sm) var(--sc-space-md)}
#audioPanel .audio-knob{display:block;width:3rem;height:3rem;justify-self:center;touch-action:none;cursor:ns-resize;color:var(--entry-outline)}
#audioPanel .audio-knob[data-disabled="true"]{opacity:.45;cursor:default}
#audioPanel .audio-knob-face{fill:var(--input);stroke:var(--line);stroke-width:2}
#audioPanel .audio-knob-track{fill:none;stroke:var(--border);stroke-width:3;stroke-linecap:round}
#audioPanel .audio-knob-pointer{transform:rotate(var(--knob-angle,-135deg));transform-origin:24px 24px;stroke:currentColor;stroke-width:3;stroke-linecap:round}
#audioPanel .audio-fader.audio-rotary{grid-template-columns:minmax(0,1fr) minmax(3.5rem,5rem)}
#audioPanel .audio-rotary .audio-knob{grid-column:1/-1}
@media(forced-colors:active){#audioPanel .audio-knob-pointer{stroke:Highlight}#audioPanel .audio-knob-face{stroke:CanvasText}}
#audioPanel .audio-preset-nav{display:flex;flex-wrap:wrap;gap:var(--sc-space-sm);align-items:center;margin-bottom:var(--sc-space-sm)}
#audioPanel .audio-preset-nav button{min-height:44px}
#audioPanel .audio-preset-summary{padding:var(--sc-space-sm);border:1px solid var(--line);border-radius:var(--sc-radius-md);background:var(--input);font-size:.8rem}
#audioPanel .audio-preset-summary dl{display:grid;grid-template-columns:repeat(auto-fit,minmax(5rem,1fr));gap:var(--sc-space-sm);margin:var(--sc-space-sm) 0 0}
#audioPanel .audio-preset-summary dt{color:var(--muted);font-size:.72rem}
#audioPanel .audio-preset-summary dd{margin:0;font-weight:650;font-variant-numeric:tabular-nums}
#audioPanel .audio-eq-editor{display:grid;gap:var(--sc-space-sm);min-width:0}
#audioPanel .audio-eq-nav{display:flex;gap:var(--sc-space-sm);flex-wrap:wrap}
#audioPanel .audio-eq-band{display:flex;flex-wrap:wrap;gap:var(--sc-space-sm);align-items:center}
#audioPanel .audio-eq-band label{display:inline-flex;gap:var(--sc-space-sm);align-items:center}
#audioPanel .audio-eq-band input[type=number]{width:5.5em;min-height:44px}
#audioPanel .audio-eq-type{width:auto;flex:0 1 9em;min-width:6.5em;min-height:44px;max-width:100%}
#audioPanel .audio-eq-band{flex-wrap:nowrap}
@media (max-width:620px){#audioPanel .audio-eq-band{flex-wrap:wrap}}
#audioPanel .audio-eq-band .audio-eq-band-label{font-weight:650;font-variant-numeric:tabular-nums}
#audioPanel .audio-power{background:var(--input);color:var(--text);min-width:44px;min-height:44px;border-radius:var(--sc-radius-pill);border:1px solid var(--line);font-weight:700}
#audioPanel .audio-power[aria-pressed=true]{border-color:var(--entry-outline);color:var(--entry-outline);box-shadow:0 0 .5rem color-mix(in srgb,var(--entry-outline) 45%,transparent)}
#audioPanel .audio-dynamics-track span{transition:height 40ms linear}
#audioPanel .audio-dynamics-track span[data-motion=fall]{transition:height 420ms cubic-bezier(.2,.6,.4,1)}
@media(prefers-reduced-motion:reduce){#audioPanel .audio-dynamics-track span{transition:none!important}}
/* Compact pane: hints stay for screen readers, why-text lives in tooltips, artisan controls sit in Advanced. */
#audioPanel .audio-sr,#audioPanel .audio-row>small[id$="-help"]{position:absolute;width:1px;height:1px;margin:0;padding:0;overflow:hidden;clip-path:inset(50%);white-space:nowrap}
#audioPanel .audio-workspace{margin-top:var(--sc-space-sm);gap:var(--sc-space-sm)}
#audioPanel .audio-card,#audioPanel .audio-console{padding:var(--sc-space-sm)}
#audioPanel .audio-card{gap:var(--sc-space-xs) var(--sc-space-md)}
#audioPanel .audio-card h3,#audioPanel .audio-console h3{margin:0;font-size:.95rem}
#audioPanel .audio-console{gap:var(--sc-space-sm)}
#audioPanel .audio-meter{--meter-height:clamp(5rem,16vh,8rem)}
#audioPanel #audioEqPlot{height:clamp(6.5rem,12vw,9rem)}
#audioPanel .audio-dynamics-track{height:4.5rem}
#audioPanel .audio-dynamics-dial svg{max-height:4.5rem}
#audioPanel .audio-dynamics-dial small{display:none}
#audioPanel .audio-volume #audioAdvancedToggle{width:100%;min-width:0}
#audioPanel .audio-advanced{margin:var(--sc-space-sm) 0 0;min-width:0;scroll-margin-top:calc(var(--bar-h,64px) + var(--sc-space-sm))}
#audioPanel .audio-advanced-header{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:var(--sc-space-xs);margin-bottom:var(--sc-space-sm)}
#audioPanel .audio-advanced-header h3{margin:0;font-size:1rem}
#audioPanel .audio-advanced-tools{display:flex;flex-wrap:wrap;gap:var(--sc-space-xs)}
#audioPanel .audio-advanced-header button{min-height:44px;margin:0}
#audioPanel .audio-advanced #audioShapingAdvanced:not([hidden]){display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,24rem),1fr));gap:var(--sc-space-sm);align-items:start;margin-bottom:var(--sc-space-sm)}
#audioPanel .audio-advanced .audio-card{margin:0;grid-template-columns:repeat(auto-fit,minmax(min(100%,12rem),1fr));gap:var(--sc-space-xs) var(--sc-space-sm)}
#audioPanel .audio-advanced .audio-card[aria-labelledby=audioAdvToneHeading]{grid-column:1/-1}
#audioPanel .audio-advanced .audio-card{padding:var(--sc-space-sm)}
#audioPanel .audio-advanced .audio-legacy-tone .audio-custom-grid{margin:var(--sc-space-xs) 0 0}
#audioPanel .audio-advanced .audio-preset-summary dl{gap:var(--sc-space-xs);grid-template-columns:repeat(auto-fit,minmax(4.5rem,1fr))}
#audioPanel .audio-advanced .audio-card>details,#audioPanel .audio-advanced .audio-card>.audio-preset-summary{grid-column:1/-1;min-width:0}
#audioPanel .audio-advanced .audio-custom-compressor,#audioPanel .audio-advanced .audio-legacy-tone{border:1px solid var(--line);border-radius:var(--sc-radius-sm);padding:0 var(--sc-space-sm)}
#audioPanel .audio-advanced :is(.audio-custom-compressor,.audio-legacy-tone)>summary{min-height:44px;cursor:pointer;font-weight:650}
#audioPanel .audio-advanced :is(.audio-custom-compressor,.audio-legacy-tone)[open]{padding-bottom:var(--sc-space-sm)}
#audioPanel .audio-advanced .audio-custom-grid{gap:var(--sc-space-xs) var(--sc-space-sm)}
#audioPanel .audio-advanced .audio-group-purpose{display:none}
#audioPanel .audio-advanced[data-show-help=true] .audio-group-purpose{display:block;color:var(--muted);font-size:.82rem;line-height:1.4}
#audioPanel .audio-advanced[data-show-help=true] .audio-row>small[id$="-help"]{position:static;width:auto;height:auto;clip-path:none;white-space:normal;overflow:visible;overflow-wrap:anywhere}
#audioPanel .audio-advanced .audio-later{margin:0;padding:var(--sc-space-sm) 0}
#audioPanel .audio-advanced-header button[aria-pressed=true]{border-color:var(--entry-outline);color:var(--text)}
@media(max-width:760px){#audioPanel .audio-advanced-header{align-items:flex-start}#audioPanel .audio-advanced-tools{flex:1 1 100%}}
/* compact: dials sit side by side; the drag hint stays for screen readers; controls keep touch size (issue 9073). */
#audioPanel .audio-eq-gesture-help{position:absolute;width:1px;height:1px;overflow:hidden;clip-path:inset(50%);white-space:nowrap}
#audioPanel #audioEqPlot{height:clamp(6rem,10vw,8rem)}
#audioPanel .audio-dynamics{padding:var(--sc-space-xs)}
#audioPanel .audio-dynamics-dial{grid-template-rows:repeat(3,auto);grid-auto-flow:column;grid-auto-columns:minmax(0,1fr);align-items:center}
#audioPanel .audio-dynamics-track{height:3.5rem}
#audioPanel .audio-dynamics-dial svg{max-height:3.5rem}
#audioPanel .audio-knob{width:2.4rem;height:2.4rem}
#audioPanel .audio-status:empty{display:none}
</style>"""

# Cards, in reading order: (heading id, heading, one-line purpose, keys). A key the
# catalogue adds later and no card names still appears, under "More sound settings".
COMPRESSOR_KEYS = tuple(dialogue_compressor.config_key(name) for name in dialogue_compressor.RANGES)
COMPRESSOR_USAGE = {
    "compressor_threshold_db": "Lower the threshold to compress quieter speech; higher values affect only louder peaks.",
    "compressor_ratio": "Higher ratios reduce dynamics more strongly; 1:1 does not compress.",
    "compressor_attack_ms": "Short attack catches transients; longer attack preserves the initial impact.",
    "compressor_release_ms": "Short release recovers quickly but can pump; longer release smooths level changes.",
    "compressor_knee_db": "A wider knee makes compression engage gradually around the threshold.",
    "compressor_mix": "Blend dry and compressed signals: 0 is fully dry, 1 is fully wet.",
    "compressor_makeup_db": "Restore level lost through compression; too much gain can trigger limiting.",
    "compressor_output_gain_db": "Trim the final compressor output; reduce gain if peaks approach clipping.",
}

CARDS = (
    ("audioToneHeading", "Channel EQ", "Master tone — drag the numbered bands, or pick a preset. Applies to the next Cast encode; not a measured frequency response.",
     ("eq_preset",)),
    ("audioVoiceHeading", "Dialog Compressor", "Pick how strongly speech is levelled so quiet words stay clear without loud peaks; applies at the next Cast encode.",
     ("audio", "compressor_preset")),
    ("audioLanguageHeading", "Audio Settings", "Which soundtrack and subtitles SmoothCast picks when a film has several.",
     ("preferred_audio_languages", "language_overrides")),
)
# Everything artisan lives behind the pane's single "Advanced…" disclosure. No control is
# removed: each keeps its id and its mirror of the Settings input, so scripts and tests reach it.
ADVANCED = (
    ("audioAdvToneHeading", "Equaliser and tone detail",
     "Numeric band editing and A/B comparison; everyday three-band controls are on Live. Expand precision tone and trim for exact entry.",
     ("strip_mode", "strip_bass", "strip_mid", "strip_top", "strip_trim", "eq_bypass", "eq_bands")),
    ("audioAdvVoiceHeading", "Compressor detail",
     "Fine-tune dynamics with threshold, ratio, attack, release, knee, mix and gain. Compare saved A/B snapshots before the next cast.",
     COMPRESSOR_KEYS),
    ("audioAdvLevelHeading", "Gain and loudness",
     "Manage overall gain and programme-to-programme loudness; leave headroom for peaks and EQ boosts.",
     ("audio_gain", "audio_loudness", "music_autogain")),
    ("audioAdvTimingHeading", "Dialogue and timing",
     "Set default music ducking, dialogue boost with subtitles and audio delay. These are host defaults, not the current film controls.",
     ("ducking_db", "subtitle_boost_db", "audio_sync_ms")),
)
TONE_FADERS = ("strip_bass", "strip_mid", "strip_top", "strip_trim")
# Everyday names inside the Tone card; Settings keeps the catalogue's fuller titles.
PLAIN_TITLES = {"strip_mode": "Tone mode", "strip_bass": "Bass", "strip_mid": "Mid",
                "strip_top": "Top (treble)", "strip_trim": "Trim (overall level)", "eq_preset": "EQ preset", "eq_bypass": "Bypass EQ", "eq_bands": "EQ bands"}


def shaping_keys() -> tuple[str, ...]:
    """Host settings in the catalogue's Audio group, in catalogue order."""
    return tuple(key for key, item in settings_catalog.HOST_CONTROLS.items()
                 if item["group"] == "Audio")


def when(item: dict) -> tuple[str, bool]:
    """Short badge for the catalogue's apply timing: (label, takes effect now)."""
    timing = cast(str, item["apply_timing"]).lower()
    later = any(word in timing for word in ("next", "restart", "(re)start"))
    return ("From the next cast", False) if later else ("Straight away", True)


# One sentence per Audio setting: when you would reach for it. Tested for completeness.
WHY = {
    "audio": "Choose Original for fidelity, Dialogue for unclear speech, or Night when loud peaks disturb others.",
    "compressor_preset": "Choose gentle compression for music and stronger compression for dialogue in noisy rooms.",
    "subtitle_boost_db": "Try +3 dB to lift dialogue while subtitles are on; 0 leaves it unchanged.",
    "audio_sync_ms": "Use a positive value when sound arrives before the picture; 0 adds no delay.",
    "ducking_db": "Try -12 dB for clear dialogue over music; 0 turns ducking off.",
    "strip_mode": "Choose Manual to enable individual tone controls; leave Autogain for unattended playback.",
    "strip_bass": "Reduce boom on small speakers or lift thin bass; large boosts reduce headroom.",
    "strip_mid": "Lift speech presence or reduce harsh midrange; start with small changes.",
    "strip_top": "Lift dull recordings or reduce hiss and sibilance; avoid large boosts.",
    "strip_trim": "Reduce overall level to preserve headroom after EQ boosts.",
    "preferred_audio_languages": "Set preferred spoken language order; blank respects the source default.",
    "audio_gain": "Lift quiet dialogue on films mixed too low; raise it in small steps so loud scenes do not clip.",
    "audio_loudness": "Turn on to even out loudness between programmes so you are not adjusting volume between them.",
    "music_autogain": "Turn on so music tracks play at a similar level and you are not chasing the volume knob.",
    "eq_preset": "Start from a ready-made curve such as speech or warm vocal instead of building bands by hand.",
    "eq_bands": "Shape the sound precisely: cut a boomy room tone, tame harsh sibilance or lift thin dialogue.",
    "eq_bypass": "Switch the EQ off to hear your original sound and judge whether the curve actually helps.",
    "language_overrides": "Use when one series should always play in a different language from your general preference.",
}


def why(key: str) -> str:
    """The "why would I use this" sentence every Audio control shows in its tooltip (#8362)."""
    text = WHY.get(key) or COMPRESSOR_USAGE.get(key, "")
    return f"Why use it: {text}" if text else ""


def _mirror(key: str) -> str:
    item = settings_catalog.HOST_CONTROLS[key]
    ident, source, hint = f"audioSetting-{key}", f"hostSetting-{key}", f"audioSetting-{key}-help"
    title = escape(PLAIN_TITLES.get(key) or cast(str, item["title"]))
    reason = settings_catalog.ADVANCED_SETTING_REASONS.get(key, "")
    usage = why(key)
    default = item["default"]
    if item["kind"] == "choice":
        default = next(label for label, value in settings_catalog._choices_for(key, item) if value == default)
    elif item["kind"] == "boolean":
        default = "On" if default else "Off"
    elif item["kind"] in ("languages", "overrides", "eq_bands"):
        default = "file default" if item["kind"] != "eq_bands" else "the chosen preset"
    bounds_help = ""
    if item["kind"] == "number":
        unit = str(item.get("unit", ""))
        suffix = f" {unit}" if unit else ""
        bounds_help = (f"Range: {item.get('min', 0):g} to {item.get('max', 24):g}{suffix}; "
                       f"step {item.get('step', 1):g}{suffix}.")
    help_text = escape(" ".join(str(value) for value in (
        item["description"], f"Default: {default}.", bounds_help, item["apply_timing"], reason, usage
    ) if value))
    common = (f'id="{ident}" data-audio-mirror="{source}" aria-describedby="{hint}" '
              f'title="{help_text}" data-tip="{help_text}" disabled')
    label, now = when(item)
    badge = f'<span class="audio-when{" now" if now else ""}">{escape(label)}</span>'
    kind = item["kind"]
    if kind == "boolean":
        return (f'<div class="audio-row" title="{help_text}"><div class="audio-row-head"><label class="audio-check" for="{ident}">'
                f'<input {common} type="checkbox"><strong>{title}</strong></label>{badge}</div>'
                f'<small id="{hint}">{help_text}</small></div>')
    if kind == "number":
        low = float(cast(float, item.get("min", 0.0)))
        high = float(cast(float, item.get("max", 24.0)))
        step = float(cast(float, item.get("step", 1.0)))
        unit = cast(str, item.get("unit", ""))
        bounds = f'min="{low:g}" max="{high:g}" step="{step:g}"'
        if unit:
            title += f" ({escape(unit)})"
        # The slider is a second handle on the same mirror, not a second control with its own value.
        centre = " centre" if low < 0 < high else ""
        knob = ""
        if key in COMPRESSOR_KEYS:
            centre += " audio-rotary"
            knob = (f'<svg id="{ident}-knob" class="audio-knob" viewBox="0 0 48 48" aria-hidden="true" '
                    'data-disabled="true"><title>Drag vertically to adjust, double-click to reset; use slider or number for keyboard entry.</title>'
                    '<path class="audio-knob-track" d="M8 40 A22.6 22.6 0 1 1 40 40"/>'
                    '<circle class="audio-knob-face" cx="24" cy="24" r="16"/>'
                    '<path class="audio-knob-pointer" d="M24 24V12"/></svg>')
        control = (f'<div class="audio-fader{centre}">{knob}'
                   f'<input type="range" data-audio-range="{ident}" {bounds} value="{max(low, min(high, 0.0)):g}" '
                   f'data-default="{float(cast(float, item["default"])):g}" '
                   f'aria-label="{title} slider" aria-describedby="{hint}" title="{help_text}" data-tip="{help_text}" disabled>'
                   f'<input {common} type="number" inputmode="decimal" {bounds}></div>')
    elif kind == "eq_bands":
        control = f'<input {common} type="text" hidden maxlength="2000">' + _eq_editor()
    elif kind in ("languages", "overrides"):
        limit = 200 if kind == "languages" else 2000
        control = f'<input {common} type="text" maxlength="{limit}" autocomplete="off" spellcheck="false">'
    else:
        options = "".join(
            f'<option value="{escape(str(value), quote=True)}">{escape(label)}</option>'
            for label, value in settings_catalog._choices_for(key, item))
        control = f"<select {common}>{options}</select>"
    return (f'<div class="audio-row" title="{help_text}"><div class="audio-row-head"><label for="{ident}"><strong>{title}</strong></label>'
            f'{badge}</div>{control}<small id="{hint}">{help_text}</small></div>')


_EQ_TYPE_LABELS = {"peak": "Bell", "lowshelf": "Low shelf", "highshelf": "High shelf",
                   "highpass": "High-pass", "lowpass": "Low-pass"}


def _eq_editor() -> str:
    """Numeric per-band editor: fixed rows, so the script only fills and reads values."""
    import json
    presets = {name: [[b["type"], b["freq"], b["gain"], b["q"], b["on"]] for b in parametric_eq.clamp(bands)]
               for name, (_label, bands) in parametric_eq.PRESETS.items()}
    bounds = {"freq": (parametric_eq.FREQ_MIN, parametric_eq.FREQ_MAX, "any"),
              "gain": (-parametric_eq.GAIN_MAX_DB, parametric_eq.GAIN_MAX_DB, "0.5"),
              "q": (parametric_eq.Q_MIN, parametric_eq.Q_MAX, "0.05")}
    labels = {"freq": "Hz", "gain": "dB", "q": "Q"}
    rows = []
    options = "".join(f'<option value="{escape(kind)}">{escape(_EQ_TYPE_LABELS[kind])}</option>'
                      for kind in parametric_eq.TYPES)
    for i in range(parametric_eq.MAX_BANDS):
        cells = "".join(
            f'<label><span id="audioEqBand{i}-{f}-label">{labels[f]}</span><input id="audioEqBand{i}-{f}" data-eq-field="{f}" type="number" inputmode="decimal" '
            f'min="{lo:g}" max="{hi:g}" step="{step}" aria-label="Band {i + 1} {labels[f]}" disabled></label>'
            for f, (lo, hi, step) in bounds.items())
        rows.append(f'<div class="audio-eq-band" id="audioEqBand{i}" hidden><span class="audio-eq-band-label">{i + 1}</span>'
                    f'<select id="audioEqBand{i}-type" class="audio-eq-type" aria-label="Band {i + 1} filter type" '
                    'title="Bell adjusts a frequency region; shelves adjust a broad range; pass filters remove frequencies on one side." '
                    f'disabled>{options}</select>{cells}<label class="audio-check"><input id="audioEqBand{i}-on" type="checkbox" aria-label="Band {i + 1} on" disabled>On</label></div>')
    return (f'<div class="audio-eq-editor" id="audioEqEditor" data-presets="{escape(json.dumps(presets), quote=True)}" '
            f'data-types="{escape(json.dumps(_EQ_TYPE_LABELS), quote=True)}">'
            '<div class="audio-eq-nav"><button id="audioEqPrev" type="button" class="secondary" disabled>Previous preset</button>'
            '<button id="audioEqNext" type="button" class="secondary" disabled>Next preset</button></div>'
            '<div class="audio-eq-nav" aria-label="EQ comparison and history">'
            '<button id="audioEqStoreA" type="button" class="secondary" title="Store the complete saved EQ in slot A on this page" disabled>Store A</button>'
            '<button id="audioEqLoadA" type="button" class="secondary" title="Restore slot A on the SmoothCast computer for the next cast" disabled>A: empty</button>'
            '<button id="audioEqStoreB" type="button" class="secondary" title="Store the complete saved EQ in slot B on this page" disabled>Store B</button>'
            '<button id="audioEqLoadB" type="button" class="secondary" title="Restore slot B on the SmoothCast computer for the next cast" disabled>B: empty</button>'
            '<button id="audioEqCopy" type="button" class="secondary" title="Copy the full EQ state to this page’s clipboard" disabled>Copy</button>'
            '<button id="audioEqPaste" type="button" class="secondary" title="Restore the copied EQ state on the SmoothCast computer" disabled>Paste</button>'
            '<button id="audioEqUndo" type="button" class="secondary" title="Undo the last confirmed EQ edit on this page" disabled>Undo</button>'
            '<button id="audioEqRedo" type="button" class="secondary" title="Redo the last undone EQ edit on this page" disabled>Redo</button></div>'
            '<small id="audioEqSnapshotStatus" role="status" hidden></small>'
            '<small id="audioEqBandCount" role="status">No saved curve loaded</small>'
            + "".join(rows) +
            '<p id="audioEqError" class="field-hint" role="alert" hidden></p></div>')


def _tone_graph() -> str:
    # The three fixed tone controls are not a measured parametric EQ response.
    return (
        '<div class="audio-tone-display"><div class="audio-tone-axis" aria-hidden="true">'
        '<span>+12</span><span>0</span><span>−12</span></div>'
        '<svg id="audioToneGraph" viewBox="0 0 600 120" preserveAspectRatio="none" '
        'role="img" aria-label="Three master tone gain settings; use the sliders below for keyboard adjustment">'
        '<path class="audio-tone-grid" d="M0 12H600 M0 36H600 M0 60H600 M0 84H600 M0 108H600 '
        'M100 0V120 M200 0V120 M300 0V120 M400 0V120 M500 0V120"/>'
        '<polyline id="audioToneCurve" points="" fill="none" vector-effect="non-scaling-stroke"/>'
        '<circle id="audioTonePoint0" cx="100" cy="60" r="5" hidden/>'
        '<circle id="audioTonePoint1" cx="300" cy="60" r="5" hidden/>'
        '<circle id="audioTonePoint2" cx="500" cy="60" r="5" hidden/></svg>'
        '<div class="audio-tone-labels"><span>Bass</span><span>Mid</span><span>Treble</span></div></div>')


_EQ_POINTS = tuple(round(20 * 1000 ** (i / 95), 3) for i in range(96))  # 20 Hz..20 kHz, log-spaced


def _eq_paths() -> dict[str, str]:
    """Per-preset SVG path of the real FFmpeg-equivalent response (headroom included)."""
    paths = {}
    for name in parametric_eq.PRESETS:
        db = parametric_eq.response_db(_EQ_POINTS, name)
        paths[name] = "M" + "L".join(
            f"{i * 600 / 95:.1f} {60 - max(-15.0, min(15.0, v)) * 4:.1f}" for i, v in enumerate(db))
    return paths


def _eq_plot() -> str:
    paths = "".join(f'<path data-eq-preset="{escape(name)}" d="{d}" hidden/>' for name, d in _eq_paths().items())
    import math
    ticks = ((20, "20"), (100, "100"), (1000, "1k"), (10000, "10k"), (20000, "20k"))
    positions = [(600 * math.log10(freq / parametric_eq.FREQ_MIN) / 3, label) for freq, label in ticks]
    marks = "".join(f'<text x="{x:.1f}" y="118" text-anchor="{anchor}">{label}</text>'
                    for (x, label), anchor in zip(positions, ("start", "middle", "middle", "middle", "end")))
    grid = "M0 60H600 " + " ".join(f"M{x:.1f} 0V120" for x, _ in positions[1:-1])
    zoom_axes = []
    for name, low in (("low", 20), ("mid", 200), ("high", 2000)):
        zoom_ticks = [(600 * math.log10(factor), low * factor) for factor in (1, 2, 5, 10)]
        labels = "".join(f'<text x="{x:.1f}" y="118" text-anchor="{anchor}">'
                         f'{freq / 1000:g}k</text>' if freq >= 1000 else
                         f'<text x="{x:.1f}" y="118" text-anchor="{anchor}">{freq:g}</text>'
                         for (x, freq), anchor in zip(zoom_ticks, ("start", "middle", "middle", "end")))
        zoom_grid = "M0 60H600 " + " ".join(f"M{x:.1f} 0V120" for x, _ in zoom_ticks[1:-1])
        zoom_axes.append(f'<g id="audioEqAxis-{name}" hidden><path class="audio-tone-grid" d="{zoom_grid}"/>'
                         f'<g class="audio-dial-scale">{labels}</g></g>')
    nodes = "".join(
        f'<g id="audioEqNode{i}" hidden><circle r="6"/><text>{i + 1}</text></g>'
        for i in range(parametric_eq.MAX_BANDS))
    return (
        '<div class="audio-tone-display audio-channel-eq">'
        '<div class="audio-eq-view-controls">'
        '<label for="audioEqZoom">Frequency view</label><select id="audioEqZoom">'
        '<option value="full">100% · 20 Hz–20 kHz</option><option value="low">300% · 20–200 Hz</option>'
        '<option value="mid">300% · 200 Hz–2 kHz</option><option value="high">300% · 2–20 kHz</option></select>'
        '<button id="audioEqFit" type="button" class="secondary" title="Fit the whole frequency range">Fit</button>'
        '<button id="audioEqExpand" type="button" class="secondary" aria-pressed="false" title="Increase graph height">Expand</button>'
        '<button id="audioEqQMode" type="button" class="secondary" aria-pressed="false" disabled '
        'title="Drag vertically to adjust Q (bandwidth or resonance) instead of gain">Q drag</button></div>'
        '<div class="audio-tone-axis" aria-hidden="true">'
        '<span>+15 dB</span><span>0</span><span>−15 dB</span></div>'
        '<svg id="audioEqPlot" viewBox="0 0 600 120" preserveAspectRatio="none" role="img" '
        'aria-label="Calculated channel EQ response at 48 kHz, 20 hertz to 20 kilohertz, before the safety limiter">'
        f'<g id="audioEqAxis-full"><path class="audio-tone-grid" d="{grid}"/>'
        f'<g class="audio-dial-scale">{marks}</g></g>{"".join(zoom_axes)}'
        f'<g id="audioEqCurves" fill="none" stroke="currentColor" stroke-width="2" vector-effect="non-scaling-stroke">{paths}'
        '<path id="audioEqCustomCurve" hidden/><path id="audioEqBypassCurve" d="M0 60H600" hidden/></g>'
        f'<g id="audioEqNodes" aria-hidden="true">{nodes}</g></svg>'
        '<div class="audio-tone-labels"><span>Hz</span><span id="audioEqReadout" role="status">Flat</span><span>48 kHz model · limiter guards clipping</span></div>'
        '<small class="audio-eq-gesture-help">Drag an enabled numbered band: horizontal changes frequency, vertical changes gain. '
        'Pass filters move horizontally only in gain mode. Q drag changes bandwidth/resonance. '
        'Use the band fields for keyboard entry or Q.</small></div>')


def _dynamics_display() -> str:
    def bars(prefix, label):
        return (f'<div class="audio-dynamics-bank"><strong>{label}</strong>'
                '<div class="audio-dynamics-pair">' + "".join(
                    f'<div><div class="audio-dynamics-track"><span id="audioDyn{prefix}{channel}"></span></div>'
                    f'<small>{channel}</small></div>' for channel in ("L", "R")) + '</div></div>')

    return (
        '<div class="audio-dynamics" id="audioDynamics" aria-label="Analysed input and output levels">'
        + bars("In", "IN") +
        '<div class="audio-dynamics-dial"><strong>Net chain gain</strong>'
        '<svg viewBox="0 0 240 100" role="img" aria-label="Net change in RMS level, minus 24 to plus 24 dB">'
        '<path class="audio-dial-arc" d="M61 60 A65 65 0 0 1 179 60"/>'
        '<path class="audio-dial-tick" d="M61 60L70 65 M85 33L90 41 M120 23V33 M155 33L150 41 M179 60L170 65"/>'
        '<g class="audio-dial-scale"><text x="49" y="57">−24</text><text x="78" y="24">−12</text>'
        '<text x="120" y="13">0</text><text x="162" y="24">+12</text><text x="191" y="57">+24</text></g>'
        '<line id="audioDynNeedle" x1="120" y1="88" x2="120" y2="28" hidden/>'
        '<circle cx="120" cy="88" r="4" fill="currentColor"/></svg>'
        '<output id="audioDynGain" aria-live="off">Unavailable</output>'
        '<small>Analysed window · includes all processing, not compressor-only attenuation.</small>'
        '<strong>Compressor gain reduction</strong>'
        '<svg viewBox="0 0 240 100" role="img" aria-label="Compressor gain reduction, 0 to 24 dB">'
        '<path class="audio-dial-arc" d="M61 60 A65 65 0 0 1 179 60"/>'
        '<path class="audio-dial-tick" d="M61 60L70 65 M120 23V33 M179 60L170 65"/>'
        '<g class="audio-dial-scale"><text x="49" y="57">0</text><text x="120" y="13">12</text>'
        '<text x="191" y="57">24</text></g>'
        '<line id="audioDynReductionNeedle" x1="120" y1="88" x2="120" y2="28" hidden/>'
        '<circle cx="120" cy="88" r="4" fill="currentColor"/></svg>'
        '<output id="audioDynReduction" aria-live="off">Unavailable</output>'
        '<small>Compressor stage only. Only shown when available for this source.</small></div>'
        + bars("Out", "OUT") +
        '<p id="audioDynStatus" class="audio-levels">No analysed input/output reading yet</p></div>')


def _compressor_preset_readout() -> str:
    import json

    presets = {name: dialogue_compressor.settings_for(name) for name in dialogue_compressor.PRESETS}
    rows = []
    for name, (label, _values) in dialogue_compressor.PRESETS.items():
        values = dialogue_compressor.settings_for(name)
        stats = (("Threshold", f"{values['threshold_db']:g} dB"), ("Ratio", f"{values['ratio']:g}:1"),
                 ("Attack", f"{values['attack_ms']:g} ms"), ("Release", f"{values['release_ms']:g} ms"),
                 ("Knee", f"{values['knee_db']:g} dB"), ("Mix", f"{values['mix'] * 100:g}%"),
                 ("Makeup", f"{values['makeup_db']:g} dB"), ("Output", f"{values['output_gain_db']:g} dB"))
        cells = "".join(f'<div><dt>{escape(key)}</dt><dd>{escape(value)}</dd></div>' for key, value in stats)
        rows.append(f'<div id="audioPreset-{escape(name)}" class="audio-preset-summary" hidden>'
                    f'<strong>{escape(label)} · next encode</strong><dl>{cells}</dl></div>')
    nav = (f'<div id="audioPresetNav" class="audio-preset-nav" role="group" aria-label="Compressor preset navigation" '
           f'data-parameters="{escape(json.dumps(list(dialogue_compressor.RANGES)), quote=True)}" '
           f'data-presets="{escape(json.dumps(presets), quote=True)}" hidden>'
           '<button id="audioPresetPrev" type="button" class="secondary">Previous</button>'
           '<button id="audioPresetNext" type="button" class="secondary">Next</button>'
           + "".join(f'<button id="audioAb{s}Store" type="button" class="secondary">Store as {s}</button>'
                     f'<button id="audioAb{s}Load" type="button" class="secondary" disabled>{s}: empty</button>'
                     for s in ("A", "B")) +
           '<button id="audioCompressorCopy" type="button" class="secondary" disabled>Copy settings</button>'
           '<button id="audioCompressorPaste" type="button" class="secondary" disabled>Paste as Custom</button>'
           '<small>A/B remembers Custom parameter snapshots or fixed factory presets. Copy and paste uses this page only. '
           'Changes apply from the next cast.</small></div>'
           '<p id="audioCompressorSnapshotStatus" role="status" class="field-hint" hidden></p>')
    return nav + '<div id="audioPresetDetails" hidden>' + "".join(rows) + '</div>'


def _cards(settings: bool = False) -> str:
    keys = shaping_keys()
    out = []
    for heading, title, why, wanted in CARDS:
        if (heading not in ("audioToneHeading", "audioVoiceHeading")) != settings:
            continue
        rows = "".join(_mirror(key) for key in wanted if key in keys)
        if not rows:
            continue
        extra = ""
        if heading == "audioToneHeading":
            tip = "Switch the whole equaliser on or off. Off passes sound through unchanged; bands keep their settings, so you can compare."
            extra = (f'<button id="audioEqPower" type="button" class="audio-power" aria-pressed="false" disabled '
                     f'title="{tip}" data-tip="{tip}">EQ</button>')
        graph = _eq_plot() if heading == "audioToneHeading" else _dynamics_display() if heading == "audioVoiceHeading" else ""
        out.append(f'<section class="audio-card" aria-labelledby="{heading}" title="{escape(why)}"><h3 id="{heading}">'
                   f'<span>{escape(title)}</span>{extra}</h3>{graph}{rows}</section>')
    return "".join(out)


def _advanced_groups() -> str:
    """Host-only artisan controls, inside the Advanced disclosure (hidden for guests)."""
    keys = shaping_keys()
    placed = {key for group in (CARDS, ADVANCED) for _id, _title, _why, wanted in group for key in wanted}
    rest = tuple(key for key in keys if key not in placed)
    groups = [*ADVANCED]
    if rest:
        groups.append(("audioMoreHeading", "More sound settings", "Other sound settings on the SmoothCast computer.", rest))
    out = []
    for heading, title, why, wanted in groups:
        rows = "".join(_mirror(key) for key in wanted if key in keys and key not in COMPRESSOR_KEYS)
        extra = lead = ""
        if heading == "audioAdvToneHeading":
            faders = " ".join("audioSetting-" + key for key in TONE_FADERS if key in keys)
            tip = "Set bass, mid, top and trim back to 0 dB, so you can start the simple tone strip again from neutral."
            extra = (f'<button id="audioToneReset" type="button" class="secondary" disabled data-audio-reset="{faders}" '
                     f'title="{tip}" data-tip="{tip}">Reset to 0</button>')
            tone_keys = ("strip_mode", *TONE_FADERS)
            precision = "".join(_mirror(key) for key in tone_keys if key in keys)
            rows = "".join(_mirror(key) for key in wanted if key in keys and key not in tone_keys)
            lead = ('<details class="audio-legacy-tone"><summary>Precision master tone &amp; trim (also on Live)</summary>'
                    + _tone_graph() + '<div class="audio-custom-grid">' + precision + "</div></details>")
        elif heading == "audioAdvVoiceHeading":
            lead = _compressor_preset_readout()
            custom = "".join(_mirror(key) for key in COMPRESSOR_KEYS if key in keys)
            if custom:
                lead += ('<details class="audio-custom-compressor"><summary>Custom compressor controls</summary>'
                         '<p id="audioCustomCompressorStatus" role="status">Waiting for saved audio settings.</p>'
                         '<div class="audio-custom-grid">' + custom + '</div></details>')
        if not rows and not lead:
            continue
        out.append(f'<section class="audio-card audio-adv-group" aria-labelledby="{heading}" title="{escape(why)}">'
                   f'<h3 id="{heading}"><span>{escape(title)}</span>{extra}</h3>'
                   f'<p class="audio-group-purpose">{escape(why)}</p>{lead}{rows}</section>')
    return "".join(out)


# Plain-language tooltips for controls built without one: what it does, range, default.
# Disabled controls get the reason appended by the script (data-tip keeps the base text).
_BAND_TIPS = {
    "freq": "Centre or corner frequency of this EQ band, 20 to 20000 Hz.",
    "gain": "Boost or cut at this band, -15 to +15 dB; 0 dB leaves it untouched.",
    "q": "Width of this band, 0.1 to 10. Higher Q is narrower and more precise; default is about 1.",
    "on": "Switch this band on or off without losing its settings.",
}
TIPS = {
    "audioEqZoom": "Zoom the frequency graph. 100% shows the whole 20 Hz to 20 kHz range.",
    "audioEqPrev": "Select the previous EQ band.",
    "audioEqNext": "Select the next EQ band.",
    "audioPresetPrev": "Load the previous compressor preset. Takes effect on the next cast.",
    "audioPresetNext": "Load the next compressor preset. Takes effect on the next cast.",
    "audioAbAStore": "Store the current compressor settings in slot A for comparison.",
    "audioAbALoad": "Switch the compressor to the settings stored in slot A.",
    "audioAbBStore": "Store the current compressor settings in slot B for comparison.",
    "audioAbBLoad": "Switch the compressor to the settings stored in slot B.",
    "audioCompressorCopy": "Copy all compressor settings so they can be pasted later.",
    "audioCompressorPaste": "Apply the copied compressor settings. Takes effect on the next cast.",
    "audioTrack": "Choose the soundtrack, such as language or commentary, for the film playing now.",
}


def _tip(html: str) -> str:
    """Give every control above a title, unless it already has one."""
    import re

    def one(match: "re.Match[str]") -> str:
        tag = match.group(0)
        ident = re.search(r'\bid="([^"]+)"', tag)
        if " title=" in tag or ident is None:
            return tag
        key = ident.group(1)
        band = re.fullmatch(r"audioEqBand\d+-(freq|gain|q|on)", key)
        text = _BAND_TIPS[band.group(1)] if band else TIPS.get(key)
        if text is None:
            return tag
        return tag[:-1] + f' title="{escape(text)}" data-tip="{escape(text)}">'

    html = re.sub(r"<(?:input|select|button)\b[^>]*>", one, html)
    for press, text in (("audioDelayEarlier", "Move the sound 50 ms earlier."),
                        ("audioDelayLater", "Move the sound 50 ms later."),
                        ("audioDelayReset", "Put lip-sync back to 0 ms.")):
        html = html.replace(f'data-audio-press="{press}">',
                            f'data-audio-press="{press}" title="{text}" data-tip="{text}">')
    return html


def panel_html() -> str:
    later = "".join(f"<li><strong>{escape(name)}</strong><span>{escape(why)}</span></li>"
                    for name, why in NOT_YET)
    return _tip(STYLE + LIVE_TONE_STYLE + (
        '<section id="audioPanel" aria-labelledby="audioHeading">'
        '<div class="room-heading"><h2 id="audioHeading" class="pane-title" tabindex="-1">Audio</h2></div>'
        '<div class="audio-workspace">'
        f'<div id="audioShaping" hidden>{_cards()}</div>'
        '<section class="audio-console" aria-labelledby="audioNowHeading"><h3 id="audioNowHeading"><span>Master</span>'
        '<span class="audio-when now" id="audioNowHint">Straight away</span></h3>'
        '<div class="audio-volume"><label for="audioVolume"><span>TV or speaker volume</span>'
        '<output id="audioVolumeText" for="audioVolume" role="status" aria-live="polite">Volume unavailable</output></label>'
        '<input id="audioVolume" title="Volume of the TV or speaker playing now. Changes straight away." type="range" min="0" max="100" value="0" disabled aria-describedby="audioVolumeText">'
        '<button id="audioMute" title="Mute or unmute the TV or speaker." type="button" class="secondary" disabled>Mute</button>'
        '<button id="audioAdvancedToggle" type="button" class="secondary" aria-expanded="false" aria-controls="audioAdvanced" '
        'title="Open advanced audio settings. Fine-tune equalisation, compression, loudness and timing without changing anything merely by opening this panel.">Advanced...</button></div>'
        '<div class="audio-meter" id="audioMeter" title="Master output level of the stream sent to the TV or speaker. Fast rise, slow fall; the white tick holds the recent peak." role="group" aria-labelledby="audioMeterLabel">'
        '<div class="audio-meter-head"><span id="audioMeterLabel">Master A</span>'
        '<span class="audio-clip" id="audioClip" title="The output reached full scale. Lower the volume or tone boosts to avoid distortion." hidden aria-label="Master A peak: clipping">PEAK</span></div>'
        '<div class="audio-meter-ladder"><div class="audio-meter-row"><span aria-hidden="true">L</span><span class="audio-meter-track" id="audioTrackL" role="meter" aria-label="Left channel output level" aria-valuemin="0" aria-valuemax="100">'
        '<span class="audio-meter-fill" id="audioMeterL"></span><span class="audio-meter-peak" id="audioMeterPeakL"></span></span></div>'
        '<div class="audio-meter-row"><span aria-hidden="true">R</span><span class="audio-meter-track" id="audioTrackR" role="meter" aria-label="Right channel output level" aria-valuemin="0" aria-valuemax="100">'
        '<span class="audio-meter-fill" id="audioMeterR"></span><span class="audio-meter-peak" id="audioMeterPeakR"></span></span></div>'
        '<div class="audio-meter-scale" aria-hidden="true"><span>0</span><span>−12</span><span>−24</span><span>−36</span><span>−48</span><span>−60</span></div></div>'
        '<p id="audioLevels" class="audio-levels" role="status" aria-live="off">No level reading yet</p></div>'
        '</section>'
        '<div class="audio-settings">'
        '<section class="audio-card" id="audioTimingCard" aria-labelledby="audioTimingHeading" hidden '
        'title="Soundtrack and lip-sync for what is playing right now. Use it when a film starts in the wrong language or voices drift from lips.">'
        '<h3 id="audioTimingHeading"><span>This film</span><span class="audio-when now">Straight away</span></h3>'
        '<div class="audio-row" id="audioTrackMirrorRow" hidden><div class="audio-row-head">'
        '<label for="audioTrack"><strong>Soundtrack</strong></label></div>'
        '<select id="audioTrack" disabled aria-describedby="audioTrackHelp"></select>'
        '<small id="audioTrackHelp">Switch language or commentary on the current film.</small></div>'
        '<div class="audio-row" id="audioSyncRow" hidden role="group" aria-labelledby="audioSyncLabel">'
        '<div class="audio-row-head"><strong id="audioSyncLabel">Lip-sync</strong></div><div class="audio-buttons">'
        '<button type="button" class="secondary" data-audio-press="audioDelayEarlier">Sound earlier</button>'
        '<button type="button" class="secondary" data-audio-press="audioDelayLater">Sound later</button>'
        '<button type="button" class="secondary" data-audio-press="audioDelayReset">Reset</button></div>'
        '<small>Moves the sound 50 ms at a time until voices match lips.</small></div>'
        '</section>'
        f'<div id="audioShapingRest" hidden>{_cards(True)}</div>'
        '</div>'
        '</div>'
        '<section id="audioAdvanced" class="audio-advanced" aria-labelledby="audioAdvancedHeading" hidden>'
        '<div class="audio-advanced-header"><h3 id="audioAdvancedHeading" tabindex="-1">Advanced audio</h3>'
        '<div class="audio-advanced-tools" id="audioAdvancedTools" hidden>'
        '<button id="audioAdvancedHelp" type="button" class="secondary" aria-pressed="false" aria-controls="audioShapingAdvanced" '
        'title="Show each parameter’s purpose, default, supported range, step and when it takes effect. Useful for learning the controls without hovering.">Show parameter help</button>'
        '<button id="audioAdvancedEditors" type="button" class="secondary" aria-controls="audioShapingAdvanced" '
        'title="Open or close the legacy tone and custom compressor editors together. This changes only the display, not audio settings.">Expand editors</button></div>'
        '<button id="audioAdvancedClose" type="button" class="secondary" title="Close advanced audio and return to the Advanced button.">Close</button></div>'
        f'<div id="audioShapingAdvanced" hidden>{_advanced_groups()}</div>'
        f'<section class="audio-later" aria-labelledby="audioLaterHeading"><h3 id="audioLaterHeading">Not in the browser yet</h3>'
        f'<p>Built into SmoothCast, but without a control on this page so far.</p><ul>{later}</ul></section>'
        '</section>'
        '<p id="audioShapingGuest" class="audio-guest">Tone, voice and language settings are set on the SmoothCast computer. '
        'Open this page there to change them.</p>'
        '<small id="audioShapingStatus" class="audio-status" role="status" aria-live="polite"></small>'
        '</section>') + SCRIPT + LIVE_TONE_SCRIPT)


SCRIPT = r"""<script>
// #5522: the Audio tab mirrors existing controls. It keeps no state, sends no
// request and starts no timer; every action goes through the real control.
(()=>{
  const get=id=>document.getElementById(id),panel=get("audioPanel"),dash=get("dashboard");
  if(!panel||!dash||typeof MutationObserver!=="function")return;
  const mirrors=[...panel.querySelectorAll("[data-audio-mirror]")];
  const presses=[...panel.querySelectorAll("[data-audio-press]")];
  const volume=get("audioVolume"),volumeText=get("audioVolumeText"),mute=get("audioMute");
  const track=get("audioTrack"),trackRow=get("audioTrackMirrorRow"),syncRow=get("audioSyncRow");
  const levels=get("audioLevels"),meter=get("audioMeter"),clip=get("audioClip"),timing=get("audioTimingCard");
  const ranges=[...panel.querySelectorAll("[data-audio-range]")],resets=[...panel.querySelectorAll("[data-audio-reset]")];
  // The Live meter paints with CSS variables; copy them, never recompute a level here.
  const BARS=[["audioMeterL","levelsL","--level"],["audioMeterR","levelsR","--level"],["audioMeterPeakL","levelsPeakL","--peak"],["audioMeterPeakR","levelsPeakR","--peak"]];
  const paint=(mine,theirs,name)=>{
    if(!mine||!mine.style)return;
    const value=theirs&&theirs.style?theirs.style.getPropertyValue(name):"";
    if(mine.style.getPropertyValue(name)!==value){
      // DJM-style ballistics: rise at once, fall slowly, peak tick holds before it drops.
      const before=parseFloat(mine.style.getPropertyValue(name))||0,after=parseFloat(value)||0;
      mine.dataset.motion=after<before?"fall":"rise";
      mine.style.setProperty(name,value||"0%");
    }
  };
  const mark=(node,name,on)=>{if(node&&node.classList&&node.classList.contains(name)!==on)node.classList.toggle(name,on)};
  const shaping=get("audioShaping"),guest=get("audioShapingGuest"),status=get("audioShapingStatus");
  const text=(node,value)=>{if(node&&node.textContent!==value)node.textContent=value};
  const flag=(node,name,value)=>{if(node&&node[name]!==value)node[name]=value};
  const usable=node=>!!node&&!node.disabled&&!node.closest("[hidden]");
  function fire(node,type){node.dispatchEvent(new Event(type,{bubbles:true}))}
  function sync(){
    const real={volume:get("volume"),mute:get("toggleMute"),track:get("audioTrackJump")};
    if(real.volume){
      if(document.activeElement!==volume&&volume.value!==real.volume.value)volume.value=real.volume.value;
      flag(volume,"disabled",real.volume.disabled);
      text(volumeText,(get("volumeText")?.textContent||"").trim()||"Volume unavailable");
    }
    if(real.mute){flag(mute,"disabled",real.mute.disabled);text(mute,(real.mute.textContent||"").trim()||"Mute")}
    const tracks=!!real.track&&!real.track.closest("[hidden]")&&real.track.options.length>0;
    flag(trackRow,"hidden",!tracks);
    if(tracks){
      const want=[...real.track.options].map(o=>o.value+"\u0000"+o.textContent).join("\u0001");
      if(track.dataset.options!==want){
        track.dataset.options=want;
        track.replaceChildren(...[...real.track.options].map(o=>{const c=document.createElement("option");c.value=o.value;c.textContent=o.textContent;return c}));
      }
      if(document.activeElement!==track&&track.value!==real.track.value)track.value=real.track.value;
      flag(track,"disabled",real.track.disabled);
    }
    let anyPress=false;
    for(const button of presses){const target=get(button.dataset.audioPress),ok=usable(target);flag(button,"disabled",!ok);anyPress=anyPress||!!target}
    flag(syncRow,"hidden",!anyPress);
    flag(timing,"hidden",!tracks&&!anyPress);
    const live=get("masterLevels"),reading=(get("levelsText")?.textContent||"").trim();
    const metered=!!live&&!live.hidden&&!!reading&&!!live.querySelector?.(".live");
    for(const [mine,theirs,name] of BARS)paint(get(mine),metered?get(theirs):null,name);
    for(const side of ["L","R"])mark(get("audioMeter"+side),"clipping",metered&&!!get("levels"+side)?.classList.contains("clipping"));
    for(const side of ["L","R"]){
      const bar=get("audioTrack"+side),pct=parseInt(get("audioMeter"+side)?.style.getPropertyValue("--level")||"",10);
      if(!bar)continue;
      if(metered&&Number.isFinite(pct)){bar.setAttribute("aria-valuenow",String(pct));const said=new RegExp(side==="L"?"left ([^,\u00b7]+)":"right ([^,\u00b7]+)","i").exec(reading);bar.setAttribute("aria-valuetext",(side==="L"?"Left ":"Right ")+(said?said[1].trim():pct+" percent of the meter scale"))}
      else{bar.removeAttribute("aria-valuenow");bar.setAttribute("aria-valuetext","No level reading")}
    }
    mark(meter,"live",metered);mark(meter,"clipping",metered&&!!live.classList?.contains("clipping"));
    const levelsPct=["L","R"].map(side=>parseInt(get("audioMeter"+side)?.style.getPropertyValue("--level")||"",10));
    const silent=metered&&levelsPct.every(v=>Number.isFinite(v)&&v<=0);
    meter.dataset.state=!metered?"unavailable":silent?"silent":"live";
    flag(clip,"hidden",!(metered&&get("levelsClip")&&!get("levelsClip").hidden));
    text(levels,live&&!live.hidden&&reading?(silent?"Silence":reading):"No level reading yet");
    const host=get("hostSettingsControls"),open=!!host&&!host.hidden;
    flag(shaping,"hidden",!open);flag(get("audioShapingRest"),"hidden",!open);flag(get("audioShapingAdvanced"),"hidden",!open);flag(get("audioAdvancedTools"),"hidden",!open);flag(guest,"hidden",open);
    if(open){
      for(const mine of mirrors){
        const theirs=get(mine.dataset.audioMirror);if(!theirs){flag(mine,"disabled",true);continue}
        if(document.activeElement!==mine){
          if(mine.type==="checkbox")flag(mine,"checked",theirs.checked);
          else if(mine.value!==theirs.value)mine.value=theirs.value;
        }
        flag(mine,"disabled",theirs.disabled);
      }
      text(status,(get("hostSettingsStatus")?.textContent||"").trim());
    }else text(status,"");
    for(const range of ranges){
      const box=get(range.dataset.audioRange);if(!box)continue;
      const rotary=rotaries.get(range);
      // Do not overwrite an in-flight preview, but invalidate it if authority or the saved value changes.
      if(rotary?.drag&&!rotary.valid())rotary.cancel();
      if(rotary?.drag)box.value=range.value;
      else if(document.activeElement!==range&&box.value!==""&&range.value!==box.value)range.value=box.value;
      flag(range,"disabled",box.disabled||!open);
      if(rotary)rotary.paint();
    }
    const power=get("audioEqPower"),bypassBox=get("audioSetting-eq_bypass");
    if(power){
      const on=!!bypassBox&&!bypassBox.checked;
      flag(power,"disabled",!bypassBox||bypassBox.disabled||!open);
      if(power.getAttribute("aria-pressed")!==String(on))power.setAttribute("aria-pressed",String(on));
      text(power,on?"EQ on":"EQ off");
    }
    for(const node of panel.querySelectorAll("[data-tip]")){
      const base=node.dataset.tip,want=node.disabled?base+" Unavailable now: "+(open?(node.dataset.audioMirror||node.dataset.audioRange?"the host setting is currently unavailable or being saved.":"no live stream or source yet."):"only the SmoothCast computer can change this."):base;
      if(node.title!==want)node.title=want;
    }
    syncTone();
    syncEq();
    syncEqEditor();
    syncEqSnapshots();
    syncDynamics();
    syncPreset();
    for(const button of resets){
      const boxes=button.dataset.audioReset.split(" ").map(get).filter(Boolean);
      flag(button,"disabled",!open||!boxes.length||boxes.some(b=>b.disabled)||boxes.every(b=>Number(b.value)===0));
    }
  }

  // Factory paths are precomputed; Custom uses the same model locally.
  // EQ_RESPONSE_BEGIN
  // Numerical counterpart of parametric_eq.py; guarded by native parity tests.
  function eqResponse(rows,freqs){
    const rate=48000,lo=20,hi=20000;
    if(!Array.isArray(rows)||rows.length<6||rows.length>10||!rows.every(b=>
      Array.isArray(b)&&b.length===5&&["peak","lowshelf","highshelf","highpass","lowpass"].includes(b[0])&&
      Number.isFinite(b[1])&&b[1]>=lo&&b[1]<=hi&&Number.isFinite(b[2])&&Math.abs(b[2])<=15&&
      Number.isFinite(b[3])&&b[3]>=.1&&b[3]<=10&&typeof b[4]==="boolean"))return null;
    const gained=k=>k==="peak"||k==="lowshelf"||k==="highshelf";
    // Use the same precision as the emitted FFmpeg graph, after active-band selection.
    // Decimal ties must follow Python's nearest-even formatting, including exact
    // binary ties (e.g. 0.25), not JavaScript's away-from-zero toFixed ties.
    function emitted(value,digits){
      const factor=10**digits,scaled=Math.abs(value)*factor;
      const lower=Math.floor(scaled);
      // Only exactly representable ties qualify: the decimal halfway value
      // must be binary-exact. Other apparent ties are resolved by toFixed.
      const exactHalf=(2*lower+1)%5**digits===0&&scaled===lower+.5;
      return exactHalf?Math.sign(value)*(lower+lower%2)/factor:Number(value.toFixed(digits));
    }
    const bands=rows.filter(([k,f,g,q,on])=>on&&(gained(k)?Math.abs(g)>=.05:
      !(k==="highpass"&&f<=lo)&&!(k==="lowpass"&&f>=hi)))
      .map(([k,f,g,q,on])=>[k,emitted(f,1),gained(k)?emitted(g,1):0,emitted(q,3),on]);
    if(!bands.length)return {db:freqs.map(()=>0),preamp:0};
    const sections=bands.flatMap(([k,f,g,q])=>{
      const w=2*Math.PI*Math.min(f,rate*.499)/rate,c=Math.cos(w),alpha=Math.sin(w)/(2*q);
      const a=10**(g/40),beta=2*Math.sqrt(a)*alpha;
      if(k==="peak")return [[1+alpha*a,-2*c,1-alpha*a,1+alpha/a,-2*c,1-alpha/a]];
      if(k==="lowshelf")return [[
        a*((a+1)-(a-1)*c+beta),2*a*((a-1)-(a+1)*c),a*((a+1)-(a-1)*c-beta),
        (a+1)+(a-1)*c+beta,-2*((a-1)+(a+1)*c),(a+1)+(a-1)*c-beta]];
      if(k==="highshelf")return [[
        a*((a+1)+(a-1)*c+beta),-2*a*((a-1)+(a+1)*c),a*((a+1)+(a-1)*c-beta),
        (a+1)-(a-1)*c+beta,2*((a-1)-(a+1)*c),(a+1)-(a-1)*c-beta]];
      if(k==="highpass"||k==="lowpass"){
        const pole=Math.exp(-2*Math.PI*Math.min(f,rate*.499)/rate);
        const first=k==="highpass"?[(1+pole)/2,-(1+pole)/2,0,1,-pole,0]:
          [1-pole,0,0,1,-pole,0];
        const second=k==="highpass"?[(1+c)/2,-(1+c),(1+c)/2,1+Math.sin(w)/2,-2*c,1-Math.sin(w)/2]:
          [(1-c)/2,1-c,(1-c)/2,1+Math.sin(w)/2,-2*c,1-Math.sin(w)/2];
        return [first,second];
      }
      return [[1,0,0,1,0,0]];
    });
    function sectionDb(f){
      const w=2*Math.PI*Math.max(1,Math.min(rate/2-1,f))/rate;
      const c=Math.cos(w),s=-Math.sin(w),c2=c*c-s*s,s2=2*c*s;
      let sum=0;
      for(const [b0,b1,b2,a0,a1,a2] of sections){
        const numerator=Math.hypot(b0+b1*c+b2*c2,b1*s+b2*s2);
        const denominator=Math.hypot(a0+a1*c+a2*c2,a1*s+a2*s2);
        sum+=20*Math.log10(Math.max(numerator/denominator,1e-9));
      }
      return sum;
    }
    // Same bounded peak search: log grid, centres, two local refinements.
    const grid=Array.from({length:96},(_,i)=>lo*(hi/lo)**(i/95));
    let best=-Infinity,at=lo;
    function score(f){const db=sectionDb(f);if(db>best||(db===best&&f>at)){best=db;at=f}}
    for(const f of [...grid,...bands.map(b=>b[1])])score(f);
    let span=(hi/lo)**(1/95);
    for(let pass=0;pass<2;pass++){
      const start=at/span,end=at*span;
      let top=-Infinity,where=start;
      for(let i=0;i<24;i++){const f=start*(end/start)**(i/23),v=sectionDb(f);
        if(v>top||(v===top&&f>where)){top=v;where=f}}
      if(top>best){best=top;at=where}
      span=span**(1/8);
    }
    const boost=Math.max(0,best,...bands.filter(b=>gained(b[0])).map(b=>b[2]));
    const excess=Math.max(0,boost-12),scaled=excess*10,base=Math.floor(scaled),fraction=scaled-base;
    const rounded=Math.abs(fraction-.5)<1e-10?base+(base%2):Math.round(scaled);
    const preamp=excess>=.05?-rounded/10:0;
    return {db:freqs.map(f=>preamp+sectionDb(f)),preamp};
  }
  // EQ_RESPONSE_END
  let eqResponseKey=null,eqResponseCache=null,eqDrag=null;
  const eqGraph=get("audioEqPlot");
  const eqClamp=(v,low,high)=>Math.max(low,Math.min(high,v));
  const eqViews={full:[20,20000],low:[20,200],mid:[200,2000],high:[2000,20000]};
  let eqView="full",eqExpanded=false,eqQMode=false;
  const eqX=f=>600*Math.log10(f/eqViews[eqView][0])/Math.log10(eqViews[eqView][1]/eqViews[eqView][0]);
  const eqY=b=>60-4*(/pass$/.test(b[0])?0:b[2]);
  const eqSet=(node,key,value)=>{if(node&&node.getAttribute(key)!==String(value))node.setAttribute(key,String(value))};
  function eqDragAllowed(){
    const bypass=get("hostSetting-eq_bypass");
    return eqEditable()&&!!bypass&&!bypass.disabled&&!bypass.checked&&
      !!get("audioSetting-eq_bypass")&&!get("audioSetting-eq_bypass").disabled;
  }
  function eqHostKey(){
    return JSON.stringify([get("hostSetting-eq_preset")?.value,get("hostSetting-eq_bands")?.value,
      get("hostSetting-eq_bypass")?.checked]);
  }
  function eqDragValid(){return !!eqDrag&&eqDragAllowed()&&eqHostKey()===eqDrag.hostKey}
  function cancelEqDrag(){
    if(!eqDrag)return;
    const id=eqDrag.id;eqDrag=null;
    if(eqGraph?.hasPointerCapture?.(id))eqGraph.releasePointerCapture(id);
    request();
  }
  function paintEqNodes(rows,enabled){
    eqSet(eqGraph,"aria-disabled",!enabled);
    const [low,high]=eqViews[eqView];
    flag(get("audioEqQMode"),"disabled",!enabled);
    eqSet(get("audioEqQMode"),"aria-pressed",eqQMode);
    for(const name of Object.keys(eqViews))get("audioEqAxis-"+name)?.toggleAttribute("hidden",name!==eqView);
    for(let i=0;i<10;i++){
      const node=get("audioEqNode"+i),b=rows[i];
      if(!node)continue;
      const visible=enabled&&!!b&&b[4]&&Number.isFinite(b[1])&&Number.isFinite(b[2])&&b[1]>=low&&b[1]<=high;
      node.toggleAttribute("hidden",!visible);
      if(visible)eqSet(node,"transform","translate("+eqClamp(eqX(b[1]),0,600)+" "+eqClamp(eqY(b),0,120)+")");
      mark(node,"eq-dragging",eqDrag?.index===i);
    }
  }
  function syncEq(){
    const pick=get("audioSetting-eq_preset"),off=get("audioSetting-eq_bypass"),readout=get("audioEqReadout");
    const curves=get("audioEqCurves"),custom=get("audioEqCustomCurve"),flat=get("audioEqBypassCurve");
    if(!pick||!curves)return;
    const bypass=!!off&&off.checked,ready=eqEditable()&&!!off&&!off.disabled;
    if(eqDrag&&!eqDragValid())cancelEqDrag();
    const rows=eqDrag?eqDrag.rows:eqSource(),preview=!!eqDrag;
    paintEqNodes(rows,ready&&!bypass);
    let result=null;
    const computed=preview||pick.value==="custom"||eqView!=="full";
    if(ready&&!bypass&&computed){
      const key=eqView+JSON.stringify(rows);
      if(key!==eqResponseKey){
        eqResponseKey=key;
        const [low,high]=eqViews[eqView];
        const frequencies=Array.from({length:96},(_,i)=>Math.round(low*(high/low)**(i/95)*1000)/1000);
        eqResponseCache=eqResponse(rows,frequencies);
        if(eqResponseCache&&custom){
          const d="M"+eqResponseCache.db.map((v,i)=>(i*600/95).toFixed(1)+" "+
            (60-Math.max(-15,Math.min(15,v))*4).toFixed(1)).join("L");
          if(custom.getAttribute("d")!==d)custom.setAttribute("d",d);
        }
      }
      result=eqResponseCache;
    }
    for(const path of curves.children){
      const visible=ready&&(bypass?path===flat:computed?path===custom&&!!result:path.dataset.eqPreset===pick.value);
      path.toggleAttribute("hidden",!visible);
    }
    const label=!ready?"Waiting for saved EQ settings":bypass?"Bypassed (0 dB)":preview?
      "Preview · band "+(eqDrag.index+1)+" · "+eqDrag.rows[eqDrag.index][1]+" Hz · "+eqDrag.rows[eqDrag.index][2]+" dB"+
      (eqDrag.qMode?" · Q "+eqDrag.rows[eqDrag.index][3]:""):
      pick.value==="custom"?result?"Custom · preamp "+result.preamp.toFixed(1)+" dB":"Custom · response unavailable":
      computed&&!result?"Response unavailable":(pick.selectedOptions?.[0]?.textContent||pick.value);
    text(readout,label);
  }
  for(const id of ["audioSetting-eq_preset","audioSetting-eq_bypass"])get(id)?.addEventListener("change",syncEq);
  get("audioEqPower")?.addEventListener("click",()=>{
    const box=get("audioSetting-eq_bypass");
    if(box&&!box.disabled){box.checked=!box.checked;fire(box,"change")}
  });
  // Per-band numeric editor: fixed rows filled from the saved preset or custom bands; an edit saves
  // the whole curve through the eq_bands mirror (the host then selects Custom). Nothing is requested here.
  const eqEditor=get("audioEqEditor"),EQ_FIELDS=["freq","gain","q"];
  const EQ_PRESETS=eqEditor?JSON.parse(eqEditor.dataset.presets||"{}"):{},EQ_TYPES=eqEditor?JSON.parse(eqEditor.dataset.types||"{}"):{};
  const eqInput=(i,f)=>get("audioEqBand"+i+"-"+f);
  function eqSource(){
    const pick=get("audioSetting-eq_preset"),box=get("audioSetting-eq_bands");
    const saved=pick?.value==="custom"?(box?.value||"").split("|").map(p=>p.trim().split(/\s+/)).filter(r=>r.length===5)
      .map(r=>[r[0],Number(r[1]),Number(r[2]),Number(r[3]),r[4]==="on"]):[];
    return saved.length?saved:(EQ_PRESETS[pick?.value]||EQ_PRESETS.flat||[]);
  }
  function eqEditable(){
    const host=get("hostSettingsControls"),realPreset=get("hostSetting-eq_preset"),realBands=get("hostSetting-eq_bands");
    const pick=get("audioSetting-eq_preset"),box=get("audioSetting-eq_bands");
    return shown()&&!eqSnapshotBusy&&!!host&&!host.hidden&&!!realPreset&&!realPreset.disabled&&!!realBands&&!realBands.disabled&&
      !!pick&&!pick.disabled&&!!box&&!box.disabled&&!shaping.hidden;
  }
  function syncEqEditor(){
    if(!eqEditor)return;
    const usable=eqEditable();
    for(const id of ["audioEqPrev","audioEqNext"])flag(get(id),"disabled",!usable);
    const rows=eqSource(),key=JSON.stringify(rows)+usable;
    text(get("audioEqBandCount"),rows.length+" bands · "+rows.filter(b=>b[4]).length+" enabled");
    if(eqEditor.dataset.shown===key)return;
    eqEditor.dataset.shown=key;
    for(let i=0;i<10;i++){
      const row=get("audioEqBand"+i),b=rows[i];if(!row)continue;
      flag(row,"hidden",!b);if(!b)continue;
      const type=eqInput(i,"type");
      if(type){if(document.activeElement!==type)flag(type,"value",b[0]);flag(type,"disabled",!usable)}
      EQ_FIELDS.forEach((f,at)=>{
        const input=eqInput(i,f);if(!input)return;
        const pass=/pass$/.test(b[0]);
        if(document.activeElement!==input&&input.value!==String(f==="q"&&pass?18:b[at+1]))input.value=String(f==="q"&&pass?18:b[at+1]);
        if(f==="q")text(get("audioEqBand"+i+"-q-label"),pass?"dB/oct":"Q");
        flag(input,"disabled",!usable||(f==="gain"&&pass)||(f==="q"&&pass));
      });
      const on=get("audioEqBand"+i+"-on");if(on){flag(on,"checked",b[4]);flag(on,"disabled",!usable)}
    }
  }
  function eqEdit(){
    cancelEqDrag();
    const box=get("audioSetting-eq_bands"),rows=eqSource().map(r=>r.slice()),error=get("audioEqError");
    if(!eqEditable())return;
    for(let i=0;i<rows.length;i++){
      const type=eqInput(i,"type"),kind=type?.value;
      if(!Object.prototype.hasOwnProperty.call(EQ_TYPES,kind)){
        text(error,"Band "+(i+1)+" needs a supported filter type.");flag(error,"hidden",false);return;
      }
      rows[i][0]=kind;
      for(let at=0;at<3;at++){
        const input=eqInput(i,EQ_FIELDS[at]),n=Number(input.value);
        if(EQ_FIELDS[at]==="gain"&&/pass$/.test(kind)){rows[i][at+1]=0;continue}
        if(EQ_FIELDS[at]==="q"&&/pass$/.test(kind))continue;
        if(input.value===""||!Number.isFinite(n)||n<Number(input.min)||n>Number(input.max)){
          const names={freq:"frequency",gain:"gain",q:"Q"};
          text(error,"Band "+(i+1)+" "+names[EQ_FIELDS[at]]+" must be from "+input.min+" to "+input.max+".");
          flag(error,"hidden",false);return;
        }
        rows[i][at+1]=n;
      }
      rows[i][4]=!!get("audioEqBand"+i+"-on")?.checked;
    }
    flag(error,"hidden",true);
    box.value=rows.map(r=>r[0]+" "+r[1]+" "+r[2]+" "+r[3]+" "+(r[4]?"on":"off")).join(" | ");
    for(let i=0;i<rows.length;i++){
      const gain=eqInput(i,"gain"),pass=/pass$/.test(rows[i][0]);
      if(pass)flag(gain,"value","0");
      flag(gain,"disabled",pass);
    }
    fire(box,"change");
  }
  function eqStep(direction){
    cancelEqDrag();
    const pick=get("audioSetting-eq_preset");if(!eqEditable())return;
    const names=[...pick.options].filter(o=>!o.disabled&&o.value!=="custom").map(o=>o.value),at=Math.max(0,names.indexOf(pick.value));
    if(!names.length)return;
    pick.value=names[(at+direction+names.length)%names.length];fire(pick,"change");
  }
  if(eqEditor){
    for(let i=0;i<10;i++){for(const f of [...EQ_FIELDS,"type","on"])eqInput(i,f)?.addEventListener("change",eqEdit)}
    get("audioEqPrev")?.addEventListener("click",()=>eqStep(-1));
    get("audioEqNext")?.addEventListener("click",()=>eqStep(1));
  }
  // Page-local, bounded history; only confirmed host responses become entries.
  const eqSlots={A:null,B:null},eqUndo=[],eqRedo=[];
  let eqCopied=null,eqAnchor=null,eqSnapshotBusy=false,eqSnapshotMessage="";
  const eqSame=(a,b)=>!!a&&!!b&&a.preset===b.preset&&a.bands===b.bands&&a.bypass===b.bypass;
  const eqRemember=(stack,state)=>{stack.push({...state});if(stack.length>32)stack.shift()};
  const eqCurrent=()=>shown()&&!shaping.hidden&&!eqDrag&&!eqSnapshotBusy?window.scReadEqSnapshot?.()||null:null;
  function eqResetHistory(state){
    eqUndo.length=0;eqRedo.length=0;eqAnchor=state?{...state}:null;
  }
  function eqReconcile(state){
    if(!state)return;
    if(eqAnchor&&!eqSame(eqAnchor,state)){eqResetHistory(state);eqSnapshotMessage="EQ changed elsewhere; editing history reset."}
    else if(!eqAnchor)eqAnchor={...state};
  }
  window.scAudioEqSaved=(before,after)=>{
    if(!shown()||shaping.hidden||eqSnapshotBusy||!before||!after)return;
    if(eqSame(before,after))return;
    if(!eqSame(eqAnchor,before))eqResetHistory(before);
    eqRemember(eqUndo,before);eqRedo.length=0;eqAnchor={...after};request();
  };
  function syncEqSnapshots(){
    const current=eqCurrent();eqReconcile(current);
    const ready=!!current&&typeof window.scRestoreEqSnapshot==="function";
    for(const slot of ["A","B"]){
      const state=eqSlots[slot];
      text(get("audioEqLoad"+slot),slot+": "+(state?state.preset+(state.bypass?" (bypassed)":""):"empty"));
      flag(get("audioEqStore"+slot),"disabled",!current);
      flag(get("audioEqLoad"+slot),"disabled",!ready||!state||eqSame(current,state));
    }
    flag(get("audioEqCopy"),"disabled",!current);
    flag(get("audioEqPaste"),"disabled",!ready||!eqCopied||eqSame(current,eqCopied));
    flag(get("audioEqUndo"),"disabled",!ready||!eqUndo.length);
    flag(get("audioEqRedo"),"disabled",!ready||!eqRedo.length);
    text(get("audioEqSnapshotStatus"),eqSnapshotMessage);
    flag(get("audioEqSnapshotStatus"),"hidden",!eqSnapshotMessage||shaping.hidden);
  }
  async function eqRestoreState(state,mode){
    const current=eqCurrent();if(!current||!state||eqSame(current,state)||typeof window.scRestoreEqSnapshot!=="function")return;
    eqReconcile(current);
    // Reconciliation may have invalidated the requested history entry.
    if(mode==="undo"&&!eqSame(eqUndo[eqUndo.length-1],state))return;
    if(mode==="redo"&&!eqSame(eqRedo[eqRedo.length-1],state))return;
    eqSnapshotBusy=true;eqSnapshotMessage="Restoring EQ settings…";request();
    try{
      const ok=await window.scRestoreEqSnapshot({state:{...state},expected:{...current}});
      if(!ok){eqResetHistory(null);eqSnapshotMessage="Restore not confirmed; editing history cleared.";return}
      if(mode==="undo"){eqUndo.pop();eqRemember(eqRedo,current)}
      else if(mode==="redo"){eqRedo.pop();eqRemember(eqUndo,current)}
      else{eqRemember(eqUndo,current);eqRedo.length=0}
      eqAnchor={...state};eqSnapshotMessage="EQ snapshot saved for the next cast.";
    }catch(_){eqResetHistory(null);eqSnapshotMessage="Restore not confirmed; editing history cleared."}
    finally{eqSnapshotBusy=false;request()}
  }
  for(const slot of ["A","B"]){
    get("audioEqStore"+slot)?.addEventListener("click",()=>{
      const state=eqCurrent();if(!state)return;
      eqSlots[slot]={...state};eqSnapshotMessage="Stored EQ slot "+slot+" on this page.";request();
    });
    get("audioEqLoad"+slot)?.addEventListener("click",()=>{void eqRestoreState(eqSlots[slot],"compare")});
  }
  get("audioEqCopy")?.addEventListener("click",()=>{
    const state=eqCurrent();if(!state)return;
    eqCopied={...state};eqSnapshotMessage="Copied EQ settings on this page.";request();
  });
  get("audioEqPaste")?.addEventListener("click",()=>{void eqRestoreState(eqCopied,"paste")});
  get("audioEqUndo")?.addEventListener("click",()=>{void eqRestoreState(eqUndo[eqUndo.length-1],"undo")});
  get("audioEqRedo")?.addEventListener("click",()=>{void eqRestoreState(eqRedo[eqRedo.length-1],"redo")});
  // Pointer editing uses the existing whole-curve mirror. Numeric fields remain
  // the keyboard equivalent and continue to show saved values during preview.
  function eqPointerPreview(event){
    if(!eqDrag||event.pointerId!==eqDrag.id)return;
    if(!eqDragValid()){cancelEqDrag();return}
    if(!Number.isFinite(event.clientX)||!Number.isFinite(event.clientY))return;
    const d=eqDrag,b=d.rows[d.index],dx=event.clientX-d.x,dy=event.clientY-d.y;
    const frequency=eqClamp(d.original[1]*d.span**(dx/d.width),d.low,d.high);
    b[1]=dx===0?d.original[1]:Math.round(frequency*10)/10;
    if(d.qMode){
      b[3]=dy===0?d.original[3]:eqClamp(Math.round(d.original[3]*10**(-dy/d.height)*100)/100,.1,10);
    }else{
      b[2]=/pass$/.test(b[0])?0:dy===0?d.original[2]:
        eqClamp(Math.round((d.original[2]-dy*30/d.height)*2)/2,-15,15);
    }
    request();
  }
  if(eqGraph){
    eqGraph.addEventListener("pointerdown",event=>{
      if(eqDrag||event.button!==0||!eqDragAllowed()||!Number.isFinite(event.clientX)||!Number.isFinite(event.clientY))return;
      const rect=eqGraph.getBoundingClientRect();
      if(rect.width<=0||rect.height<=0)return;
      const rows=eqSource().map(b=>b.slice()),[low,high]=eqViews[eqView];
      if(rows.length<6||rows.length>10)return;
      // Choose the closest enabled handle within a 44px-diameter touch target.
      let index=-1,distance=22;
      for(let i=0;i<rows.length;i++){
        const b=rows[i];if(!b[4]||b[1]<low||b[1]>high)continue;
        const delta=Math.hypot(event.clientX-rect.left-eqX(b[1])*rect.width/600,
          event.clientY-rect.top-eqY(b)*rect.height/120);
        if(delta<distance){index=i;distance=delta}
      }
      if(index<0)return;
      const realPreset=get("hostSetting-eq_preset"),realBands=get("hostSetting-eq_bands");
      if(realPreset.value!==get("audioSetting-eq_preset").value||realBands.value!==get("audioSetting-eq_bands").value)return;
      eqDrag={id:event.pointerId,index,rows,original:rows[index].slice(),hostKey:eqHostKey(),
        x:event.clientX,y:event.clientY,width:rect.width,height:rect.height,low,high,span:high/low,qMode:eqQMode};
      eqGraph.setPointerCapture(event.pointerId);event.preventDefault();request();
    });
    eqGraph.addEventListener("pointermove",eqPointerPreview);
    eqGraph.addEventListener("pointerup",event=>{
      if(!eqDrag||event.pointerId!==eqDrag.id)return;
      if(!Number.isFinite(event.clientX)||!Number.isFinite(event.clientY)){cancelEqDrag();return}
      eqPointerPreview(event);
      if(!eqDragValid()){cancelEqDrag();return}
      const d=eqDrag,b=d.rows[d.index];cancelEqDrag();
      if(b[1]===d.original[1]&&b[2]===d.original[2]&&b[3]===d.original[3])return;
      const box=get("audioSetting-eq_bands");
      box.value=d.rows.map(r=>r[0]+" "+r[1]+" "+r[2]+" "+r[3]+" "+(r[4]?"on":"off")).join(" | ");
      fire(box,"change");request();
    });
    const cancel=event=>{if(eqDrag?.id===event.pointerId)cancelEqDrag()};
    eqGraph.addEventListener("pointercancel",cancel);
    eqGraph.addEventListener("lostpointercapture",cancel);
  }
  function eqSelectView(view){
    if(!shown()||!Object.prototype.hasOwnProperty.call(eqViews,view))return;
    cancelEqDrag();eqView=view;flag(get("audioEqZoom"),"value",view);request();
  }
  get("audioEqZoom")?.addEventListener("change",()=>eqSelectView(get("audioEqZoom").value));
  get("audioEqFit")?.addEventListener("click",()=>eqSelectView("full"));
  get("audioEqExpand")?.addEventListener("click",()=>{
    if(!shown())return;
    cancelEqDrag();eqExpanded=!eqExpanded;mark(eqGraph,"eq-expanded",eqExpanded);
    eqSet(get("audioEqExpand"),"aria-pressed",eqExpanded);
    text(get("audioEqExpand"),eqExpanded?"Collapse":"Expand");request();
  });
  get("audioEqQMode")?.addEventListener("click",()=>{
    if(!eqDragAllowed())return;
    cancelEqDrag();eqQMode=!eqQMode;eqSet(get("audioEqQMode"),"aria-pressed",eqQMode);request();
  });
  function syncPreset(){
    const details=get("audioPresetDetails"),preset=get("audioSetting-compressor_preset");
    const profile=get("hostSetting-audio"),saved=get("hostSetting-compressor_preset");
    const show=!!preset&&!!saved&&profile?.value==="dialogue"&&!shaping.hidden;
    const ready=show&&presetUsable()&&!snapshotBusy;
    const current=ready?snapshotCurrent():null;
    text(get("audioCustomCompressorStatus"),shaping.hidden||!saved||saved.disabled||!profile||profile.disabled?
      "Waiting for saved audio settings.":profile.value!=="dialogue"?
      "You can edit the saved Custom values; they are inactive outside the Dialogue profile.":
      saved.value!=="custom"?"You can edit the saved Custom values; select Custom to apply them on the next cast.":
      "Custom selected. Edits apply on the next cast or encoder restart.");
    if(!details)return;
    const selected=show?get("audioPreset-"+preset.value):null;
    flag(details,"hidden",!selected);
    for(const row of details.querySelectorAll(".audio-preset-summary"))flag(row,"hidden",row!==selected);
    flag(get("audioPresetNav"),"hidden",!show);
    for(const id of ["audioPresetPrev","audioPresetNext"])flag(get(id),"disabled",!ready);
    for(const slot of ["A","B"]){
      const held=slots[slot],option=held&&[...preset.options].find(o=>o.value===held.preset);
      text(get("audioAb"+slot+"Load"),slot+": "+(option?option.textContent:"empty"));
      flag(get("audioAb"+slot+"Load"),"disabled",!ready||!option||
        (held?.preset==="custom"&&(!current||!snapshotSupported())));
      flag(get("audioAb"+slot+"Store"),"disabled",!current);
    }
    flag(get("audioCompressorCopy"),"disabled",!current?.parameters);
    flag(get("audioCompressorPaste"),"disabled",!current||!copiedParameters||!snapshotSupported());
    flag(get("audioCompressorSnapshotStatus"),"hidden",!show||!snapshotMessage);
    text(get("audioCompressorSnapshotStatus"),snapshotMessage);
  }
  // Immutable snapshots are page-local; all persisted values remain owned by the host.
  const nav=get("audioPresetNav"),slots={A:null,B:null};
  const compressorNames=nav?JSON.parse(nav.dataset.parameters||"[]"):[];
  const factory=nav?JSON.parse(nav.dataset.presets||"{}"):{};
  let copiedParameters=null,snapshotBusy=false,snapshotMessage="";
  const snapshotSupported=()=>typeof window.scRestoreCompressorSnapshot==="function";
  function snapshotCurrent(){
    if(!presetUsable()||compressorNames.length!==8)return null;
    const preset=get("hostSetting-compressor_preset").value,parameters={};
    for(const name of compressorNames){
      const input=get("hostSetting-compressor_"+name);
      if(!input||input.disabled||input.value===""||!Number.isFinite(Number(input.value)))return null;
      parameters[name]=Number(input.value);
    }
    return {preset,expected:{preset,parameters},parameters:preset==="custom"?{...parameters}:
      Object.prototype.hasOwnProperty.call(factory,preset)?{...factory[preset]}:null};
  }
  async function restoreSnapshot(parameters){
    const current=snapshotCurrent();
    if(snapshotBusy||!current||!parameters||!snapshotSupported())return;
    snapshotBusy=true;snapshotMessage="Restoring compressor settings…";request();
    try{
      const ok=await window.scRestoreCompressorSnapshot({parameters:{...parameters},expected:current.expected});
      snapshotMessage=ok?"Compressor snapshot saved for the next cast.":"Restore not confirmed. Check host settings before retrying.";
    }catch(_){snapshotMessage="Restore not confirmed. Check host settings before retrying."}
    finally{snapshotBusy=false;request()}
  }
  function presetUsable(){
    const host=get("hostSettingsControls"),profile=get("hostSetting-audio"),preset=get("hostSetting-compressor_preset");
    return shown()&&!!host&&!host.hidden&&!!profile&&!profile.disabled&&profile.value==="dialogue"&&!!preset&&!preset.disabled;
  }
  function choosePreset(value){
    const mine=get("audioSetting-compressor_preset"),real=mine&&get(mine.dataset.audioMirror);
    if(snapshotBusy||!presetUsable()||!mine||mine.disabled||!real||real.disabled||mine.value===value)return;
    if(![...mine.options].some(o=>o.value===value))return;
    mine.value=value;fire(mine,"change");
  }
  function stepPreset(direction){
    const mine=get("audioSetting-compressor_preset");if(!mine)return;
    const values=[...mine.options].map(o=>o.value),at=values.indexOf(mine.value);
    choosePreset(values[(at+direction+values.length)%values.length]);
  }
  get("audioPresetPrev")?.addEventListener("click",()=>stepPreset(-1));
  get("audioPresetNext")?.addEventListener("click",()=>stepPreset(1));
  for(const slot of ["A","B"]){
    get("audioAb"+slot+"Store")?.addEventListener("click",()=>{
      if(snapshotBusy)return;const current=snapshotCurrent();if(!current)return;
      slots[slot]=current;snapshotMessage="Stored compressor slot "+slot+" on this page.";request();
    });
    get("audioAb"+slot+"Load")?.addEventListener("click",()=>{
      const held=slots[slot];if(!held||snapshotBusy||!presetUsable())return;
      if(held.preset==="custom")void restoreSnapshot(held.parameters);
      else choosePreset(held.preset);
    });
  }
  get("audioCompressorCopy")?.addEventListener("click",()=>{
    if(snapshotBusy)return;const current=snapshotCurrent();if(!current?.parameters)return;
    copiedParameters={...current.parameters};snapshotMessage="Copied compressor settings on this page.";request();
  });
  get("audioCompressorPaste")?.addEventListener("click",()=>{if(copiedParameters)void restoreSnapshot(copiedParameters)});

  // Fixed-band gain guide: no invented frequency response or spectrum.
  const graph=get("audioToneGraph"),toneKeys=["strip_bass","strip_mid","strip_top"];
  let toneDrag=null;
  const toneBox=i=>get("audioSetting-"+toneKeys[i]);
  const toneValue=i=>{const b=toneBox(i);return b&&b.value!==""&&Number.isFinite(Number(b.value))?Number(b.value):null};
  function syncTone(){
    if(!graph)return;
    const points=[];
    for(let i=0;i<3;i++){
      const node=get("audioTonePoint"+i),b=toneBox(i);
      const value=toneDrag?.index===i?toneDrag.value:toneValue(i);
      const shownValue=!!b&&!b.disabled&&value!==null&&!shaping.hidden;
      node.toggleAttribute("hidden",!shownValue);
      if(shownValue){
        const y=60-Math.max(-12,Math.min(12,value))*4;
        if(node.getAttribute("cy")!==String(y))node.setAttribute("cy",String(y));
        points.push((100+i*200)+","+y);
      }
    }
    const curve=get("audioToneCurve"),value=points.length===3?points.join(" "):"";
    if(curve.getAttribute("points")!==value)curve.setAttribute("points",value);
  }
  function tonePreview(event){
    if(!toneDrag||event.pointerId!==toneDrag.pointer)return;
    const rect=graph.getBoundingClientRect();
    if(rect.height<=0)return;
    const gain=(60-(event.clientY-rect.top)*120/rect.height)/4;
    toneDrag.value=Math.max(-12,Math.min(12,Math.round(gain*2)/2));
    syncTone();
  }
  if(graph){
    graph.addEventListener("pointerdown",event=>{
      if(toneDrag||event.button!==0||shaping.hidden)return;
      const rect=graph.getBoundingClientRect();
      if(rect.width<=0)return;
      const index=Math.max(0,Math.min(2,Math.floor((event.clientX-rect.left)/rect.width*3)));
      const box=toneBox(index),real=box&&get(box.dataset.audioMirror);
      if(!box||box.disabled||!real||real.disabled||toneValue(index)===null)return;
      toneDrag={index,pointer:event.pointerId,value:toneValue(index),original:real.value};
      graph.setPointerCapture(event.pointerId);tonePreview(event);event.preventDefault();
    });
    graph.addEventListener("pointermove",tonePreview);
    graph.addEventListener("pointerup",event=>{
      if(!toneDrag||event.pointerId!==toneDrag.pointer)return;
      tonePreview(event);
      const {index,value,original}=toneDrag;toneDrag=null;
      const box=toneBox(index),real=box&&get(box.dataset.audioMirror);
      if(!shaping.hidden&&box&&!box.disabled&&real&&!real.disabled&&real.value===original&&Number(box.value)!==value){
        box.value=String(value);fire(box,"change");
      }
      syncTone();request();
    });
    const cancel=()=>{toneDrag=null;syncTone();request()};
    graph.addEventListener("pointercancel",cancel);
    graph.addEventListener("lostpointercapture",cancel);
  }

  // Retain only the latest validated sample; repaint through the existing
  // coalesced visible-tab sync. No new timer or meter request.
  let dynamics=null,fenced=null;
  // Compressor reduction is drawn only when the host declares the capability,
  // the number is finite and >= 0, and the source/position/generation fence is
  // well formed and does not contradict the last accepted one (the same
  // generation always names the same source). Anything else is "Unavailable".
  function reductionOf(sample){
    const value=sample.gain_reduction_db,caps=sample.capabilities;
    const fence=typeof sample.source==="string"&&sample.source!==""&&
      typeof sample.position==="number"&&Number.isFinite(sample.position)&&sample.position>=0&&
      Number.isInteger(sample.generation)&&sample.generation>=0;
    if(!caps||caps.gain_reduction_db!==true||typeof value!=="number"||!Number.isFinite(value)||value<0||!fence)return null;
    if(fenced&&fenced.generation===sample.generation&&fenced.source!==sample.source)return null;
    fenced={source:sample.source,generation:sample.generation};
    return value;
  }
  window.scAudioDynamics=(sample,floor)=>{
    const keys=["in_l","in_r","out_l","out_r","net_gain_db"];
    const valid=sample&&keys.every(key=>typeof sample[key]==="number"&&Number.isFinite(sample[key]));
    dynamics=valid&&typeof floor==="number"&&Number.isFinite(floor)&&floor<0?
      {floor,...Object.fromEntries(keys.map(key=>[key,sample[key]])),reduction:reductionOf(sample)}:null;
    request();
  };
  function syncDynamics(){
    const dial=get("audioDynNeedle");if(!dial)return;
    for(const [id,key] of [["InL","in_l"],["InR","in_r"],["OutL","out_l"],["OutR","out_r"]]){
      const value=dynamics?Math.max(0,Math.min(100,(dynamics[key]-dynamics.floor)/-dynamics.floor*100)):0;
      const node=get("audioDyn"+id),percent=value+"%";
      if(node.style.getPropertyValue("--level")!==percent){
        node.dataset.motion=value<(parseFloat(node.style.getPropertyValue("--level"))||0)?"fall":"rise";
        node.style.setProperty("--level",percent);
      }
    }
    dial.toggleAttribute("hidden",!dynamics);
    const reduction=dynamics?dynamics.reduction:null,needle=get("audioDynReductionNeedle");
    if(needle){
      needle.toggleAttribute("hidden",reduction===null);
      if(reduction!==null){
        const turn="rotate("+(-64.8+Math.min(24,reduction)/24*129.6)+" 120 88)";
        if(needle.getAttribute("transform")!==turn)needle.setAttribute("transform",turn);
      }
      text(get("audioDynReduction"),reduction===null?"Unavailable":reduction.toFixed(1)+" dB");
    }
    if(dynamics){
      const gain=dynamics.net_gain_db,angle=Math.max(-24,Math.min(24,gain))*2.7;
      const transform="rotate("+angle+" 120 88)";
      if(dial.getAttribute("transform")!==transform)dial.setAttribute("transform",transform);
      text(get("audioDynGain"),(gain>0?"+":"")+gain.toFixed(1)+" dB");
      text(get("audioDynStatus"),"Input L "+dynamics.in_l.toFixed(1)+" · R "+dynamics.in_r.toFixed(1)+
        " dBFS / Output L "+dynamics.out_l.toFixed(1)+" · R "+dynamics.out_r.toFixed(1)+" dBFS");
    }else{
      text(get("audioDynGain"),"Unavailable");
      text(get("audioDynStatus"),"No analysed input/output reading yet");
    }
  }
  let queued=false;
  const shown=()=>dash.getAttribute("data-room-blade")==="audioPanel";
  function request(){
    if(queued||!shown())return;queued=true;
    requestAnimationFrame(()=>{queued=false;if(shown())try{sync()}catch(_){}});
  }
  window.scAudioTabSync=request;
  // Local presentation only: do not write a host setting to open or close a panel.
  function wireAdvanced(get){
    const region=get("audioAdvanced"),toggle=get("audioAdvancedToggle"),close=get("audioAdvancedClose");
    const help=get("audioAdvancedHelp"),editors=get("audioAdvancedEditors"),heading=get("audioAdvancedHeading");
    if(!region||!toggle||!close||!help||!editors||!heading)return;
    const nested=[...region.querySelectorAll(".audio-legacy-tone,.audio-custom-compressor")];
    const setOpen=open=>{
      region.hidden=!open;toggle.setAttribute("aria-expanded",String(open));
      if(open){heading.focus({preventScroll:true});region.scrollIntoView({block:"start"})}
      else toggle.focus();
    };
    toggle.addEventListener("click",()=>setOpen(region.hidden));
    close.addEventListener("click",()=>setOpen(false));
    help.addEventListener("click",()=>{
      const on=help.getAttribute("aria-pressed")!=="true";
      help.setAttribute("aria-pressed",String(on));region.dataset.showHelp=String(on);
      help.textContent=on?"Hide parameter help":"Show parameter help";
    });
    const syncEditors=()=>{editors.textContent=nested.some(node=>!node.open)?"Expand editors":"Collapse editors"};
    editors.addEventListener("click",()=>{
      const open=nested.some(node=>!node.open);
      for(const node of nested)node.open=open;
      syncEditors();
    });
    for(const node of nested)node.addEventListener("toggle",syncEditors);
    syncEditors();
  }
  wireAdvanced(get);
  volume.addEventListener("input",()=>{const real=get("volume");if(!usable(real))return;real.value=volume.value;fire(real,"input")});
  volume.addEventListener("change",()=>{const real=get("volume");if(!usable(real))return;real.value=volume.value;fire(real,"change")});
  mute.addEventListener("click",()=>{const real=get("toggleMute");if(usable(real))real.click()});
  track.addEventListener("change",()=>{const real=get("audioTrackJump");if(!usable(real))return;real.value=track.value;fire(real,"change")});
  for(const button of presses)button.addEventListener("click",()=>{const real=get(button.dataset.audioPress);if(usable(real))real.click()});
  const rotaries=new Map();
  for(const range of ranges){
    const box=()=>get(range.dataset.audioRange),knob=get(range.dataset.audioRange+"-knob");
    const real=()=>get(box()?.dataset.audioMirror);
    const authorized=()=>shown()&&!!get("hostSettingsControls")&&!get("hostSettingsControls").hidden&&
      !!box()&&!box().disabled&&!!real()&&!real().disabled;
    // Dragging previews the number; only letting go saves, so one drag is one write.
    range.addEventListener("input",()=>{const b=box();if(b&&!b.disabled)b.value=range.value;rotaries.get(range)?.paint()});
    range.addEventListener("change",()=>{const b=box();if(!b||b.disabled)return;b.value=range.value;fire(b,"change");rotaries.get(range)?.paint()});
    // DAW convention: double-click a fader or knob to return it to the catalogue default.
    const resetToDefault=()=>{
      const b=box(),want=range.dataset.default;
      if(!b||b.disabled||!authorized()||want===undefined||b.value===want)return;
      b.value=want;range.value=want;fire(b,"change");rotaries.get(range)?.paint();
    };
    range.addEventListener("dblclick",resetToDefault);
    knob?.addEventListener("dblclick",resetToDefault);
    if(!knob)continue;
    const low=Number(range.min),high=Number(range.max),step=Number(range.step);
    const clamp=n=>Math.min(high,Math.max(low,n));
    const rotary={
      drag:null,
      paint(){
        const n=Number(range.value),ready=authorized()&&box().value!==""&&Number.isFinite(n);
        const angle=ready?-135+270*(clamp(n)-low)/(high-low):-135;
        knob.style.setProperty("--knob-angle",angle.toFixed(2)+"deg");
        knob.dataset.disabled=String(!ready);
      },
      valid(){return !!this.drag&&authorized()&&real().value===this.drag.saved},
      cancel(){
        this.drag=null;
        const value=real()?.value;
        if(value!==undefined){box().value=value;if(value!=="")range.value=value}
        this.paint();
      }
    };
    rotaries.set(range,rotary);
    knob.addEventListener("pointerdown",event=>{
      if(rotary.drag||event.button!==0||!authorized()||box().value===""||!Number.isFinite(Number(real().value)))return;
      if(!Number.isFinite(low)||!Number.isFinite(high)||high<=low||!(step>0))return;
      rotary.drag={id:event.pointerId,y:event.clientY,start:Number(real().value),saved:real().value};
      range.value=real().value;box().value=range.value;
      knob.setPointerCapture(event.pointerId);event.preventDefault();
    });
    knob.addEventListener("pointermove",event=>{
      const d=rotary.drag;if(!d||event.pointerId!==d.id)return;
      if(!rotary.valid()){rotary.cancel();return}
      const raw=d.start+(d.y-event.clientY)*(high-low)/180;
      const value=clamp(low+Math.round((raw-low)/step)*step);
      range.value=String(Number(value.toFixed(8)));fire(range,"input");
    });
    knob.addEventListener("pointerup",event=>{
      const d=rotary.drag;if(!d||event.pointerId!==d.id)return;
      if(!rotary.valid()){rotary.cancel();return}
      rotary.drag=null;
      if(Number(range.value)!==d.start)fire(range,"change");
      rotary.paint();request();
    });
    const cancel=event=>{if(rotary.drag?.id===event.pointerId)rotary.cancel()};
    knob.addEventListener("pointercancel",cancel);
    knob.addEventListener("lostpointercapture",cancel);
  }
  for(const button of resets)button.addEventListener("click",()=>{
    for(const b of button.dataset.audioReset.split(" ").map(get)){
      if(!b||b.disabled||Number(b.value)===0)continue;
      b.value="0";fire(b,"change");
    }
    request();
  });
  for(const mine of mirrors)mine.addEventListener("change",()=>{
    const theirs=get(mine.dataset.audioMirror),host=get("hostSettingsControls");if(!host||host.hidden||!theirs||theirs.disabled)return;
    if(mine.type==="checkbox")theirs.checked=mine.checked;else theirs.value=mine.value;
    fire(theirs,"change");request();
  });
  // The real controls change by text, attributes and child nodes; watch only
  // those subtrees, and only repaint while this tab is the one on screen.
  const watch=new MutationObserver(request);
  for(const id of ["playback","hostSettingsControls"]){
    const node=get(id);
    if(node)watch.observe(node,{subtree:true,childList:true,characterData:true,attributes:true,attributeFilter:["hidden","disabled"]});
  }
  // Meter bars move by style and class only; watch just that small group.
  const liveMeter=get("masterLevels");
  if(liveMeter)watch.observe(liveMeter,{subtree:true,attributes:true,attributeFilter:["style","class"]});
  new MutationObserver(()=>{if(!shown())cancelEqDrag();request()}).observe(dash,{attributes:true,attributeFilter:["data-room-blade","hidden"]});
  request();
})();
</script>"""


def live_tone_html() -> str:
    """Everyday master strip; advanced precision entry uses the same host inputs."""
    knobs = []
    for key, label in (("strip_bass", "Bass"), ("strip_mid", "Mid"), ("strip_top", "Treble")):
        item = settings_catalog.HOST_CONTROLS[key]
        tip = escape(f'{item["description"]} {why(key)} {item["apply_timing"]} Drag up/down, double-click to reset, or use the arrow keys.')
        knobs.append(
            f'<div class="live-tone-band" title="{tip}"><label for="liveTone-{key}">{label}</label>'
            f'<svg class="live-tone-knob" viewBox="0 0 64 64" aria-hidden="true" data-tone-knob="{key}">'
            '<path class="live-tone-scale" d="M11 53 A29.7 29.7 0 1 1 53 53"/>'
            '<path class="live-tone-zero" d="M32 2V8"/>'
            '<circle class="live-tone-rim" cx="32" cy="32" r="22"/>'
            '<circle class="live-tone-face" cx="32" cy="32" r="18"/>'
            '<path class="live-tone-pointer" d="M32 24V13"/></svg>'
            f'<input id="liveTone-{key}" data-tone-input="{key}" type="range" min="-12" max="12" step="0.5" value="0" disabled aria-label="{label} gain in decibels" title="{tip}">'
            f'<output for="liveTone-{key}" data-tone-value="{key}">—</output></div>')
    return (
        '<section id="liveToneStrip" hidden aria-labelledby="liveToneHeading">'
        '<div class="live-tone-head"><strong id="liveToneHeading">Master EQ</strong>'
        '<span class="live-tone-timing">Next cast / restart</span></div>'
        '<div class="live-tone-bands">' + "".join(knobs) + '</div>'
        '<div class="live-tone-mode"><label for="liveToneMode">Tone mode</label>'
        '<select id="liveToneMode" disabled title="Manual applies the three saved gains on the next filtered cast. Autogain bypasses manual tone; loudness normalisation is separate.">'
        '<option value="autogain">Autogain</option><option value="manual">Manual</option></select>'
        '<button id="liveToneAdvanced" class="secondary" type="button" title="Open Audio for parametric EQ, trim, compression and precise controls.">Audio…</button></div>'
        '<small id="liveToneStatus" role="status" aria-live="polite">Waiting for host audio settings.</small></section>')


LIVE_TONE_STYLE = r"""<style>
#playback #liveToneStrip[hidden]{display:none!important}
#playback #liveToneStrip{display:grid;grid-template-columns:minmax(0,1fr) auto;gap:var(--sc-space-xs) var(--sc-space-md);align-items:center;padding:var(--sc-space-sm);margin:var(--sc-space-xs) 0;border:1px solid var(--line);border-radius:var(--sc-radius-md);background:linear-gradient(145deg,color-mix(in srgb,var(--entry-outline) 8%,var(--card)),var(--card) 65%);min-width:0;grid-column:1/-1}
#playback .live-tone-head{grid-column:1/-1;display:flex;flex-wrap:wrap;align-items:baseline;justify-content:space-between;gap:var(--sc-space-xs);font-size:.85rem}
#playback .live-tone-timing,#playback #liveToneStatus{font-size:.74rem;color:var(--muted)}
#playback .live-tone-bands{display:grid;grid-template-columns:repeat(3,minmax(44px,1fr));gap:var(--sc-space-xs);min-width:0}
#playback .live-tone-band{display:grid;justify-items:center;align-content:center;gap:2px;position:relative;min-width:0;text-align:center;font-size:.78rem}
#playback .live-tone-band label{margin:0;font-weight:650}
#playback .live-tone-band output{font-variant-numeric:tabular-nums;font-weight:650;white-space:nowrap}
#playback .live-tone-knob{width:clamp(44px,6vw,60px);height:clamp(44px,6vw,60px);touch-action:none;cursor:ns-resize;color:var(--entry-outline);overflow:visible}
#playback .live-tone-scale{fill:none;stroke:var(--line);stroke-width:3;stroke-linecap:round}
#playback .live-tone-zero{stroke:var(--muted);stroke-width:2}
#playback .live-tone-rim{fill:var(--media-surface);stroke:var(--line);stroke-width:2}
#playback .live-tone-face{fill:var(--input);stroke:var(--border);stroke-width:1}
#playback .live-tone-pointer{stroke:currentColor;stroke-width:4;stroke-linecap:round;transform-origin:32px 32px;transform:rotate(var(--tone-angle,0deg))}
#playback .live-tone-knob[data-disabled=true]{opacity:.45;cursor:default}
#playback .live-tone-band input{position:absolute;left:50%;top:1.25rem;transform:translateX(-50%);width:44px;height:44px;min-height:44px;padding:0;margin:0;opacity:0;pointer-events:none}
#playback .live-tone-band:focus-within .live-tone-knob{outline:2px solid var(--focus);outline-offset:2px;border-radius:50%}
#playback .live-tone-mode{display:grid;grid-template-columns:minmax(0,1fr);gap:var(--sc-space-xs);min-width:0}
#playback .live-tone-mode label{font-size:.75rem;color:var(--muted);margin:0}
#playback .live-tone-mode select,#playback .live-tone-mode button{min-height:44px;margin:0;min-width:0;width:100%}
#playback #liveToneStatus{grid-column:1/-1;overflow-wrap:anywhere}
@media(max-width:480px){#playback #liveToneStrip{grid-template-columns:minmax(0,1fr)}#playback .live-tone-mode{grid-template-columns:auto minmax(0,1fr) auto;align-items:center}}
@media(forced-colors:active){#playback .live-tone-pointer{stroke:Highlight}#playback .live-tone-rim,#playback .live-tone-face{stroke:CanvasText}}
</style>"""


LIVE_TONE_SCRIPT = r"""<script>
(()=>{
  const get=id=>document.getElementById(id),root=get("liveToneStrip"),dash=get("dashboard");
  if(!root||!dash)return;
  const gate=get("hostSettingsControls"),mode=get("liveToneMode"),status=get("liveToneStatus");
  const source=key=>get("hostSetting-"+key),shown=()=>dash.getAttribute("data-room-blade")==="homePanel"&&!dash.hidden;
  const host=()=>!!gate&&!gate.hidden;
  const keys=["strip_mode","strip_bass","strip_mid","strip_top"];
  const ready=key=>shown()&&host()&&keys.every(k=>source(k)&&!source(k).disabled)&&!!source(key);
  const bands=[...root.querySelectorAll("[data-tone-input]")].map(input=>{
    const key=input.dataset.toneInput;
    return {key,input,knob:root.querySelector('[data-tone-knob="'+key+'"]'),out:root.querySelector('[data-tone-value="'+key+'"]'),drag:null};
  });
  const finite=value=>value!==""&&Number.isFinite(Number(value));
  const bounded=value=>Math.min(12,Math.max(-12,Math.round(value*2)/2));
  const manual=()=>ready("strip_mode")&&source("strip_mode").value==="manual";
  const allowed=b=>manual()&&ready(b.key)&&finite(source(b.key).value);
  function paint(b, value){
    const valid=finite(value),n=valid?bounded(Number(value)):0,disabled=!allowed(b);
    b.input.disabled=disabled;
    b.knob.dataset.disabled=String(disabled);
    b.knob.style.setProperty("--tone-angle",(n*11.25)+"deg");
    const label=valid?(n>0?"+":"")+n.toFixed(1)+" dB":"—";
    if(b.out.textContent!==label)b.out.textContent=label;
    if(b.input.getAttribute("aria-valuetext")!==label)b.input.setAttribute("aria-valuetext",label);
  }
  function sync(){
    if(!shown()) {for(const b of bands)b.drag=null;return}
    root.hidden=!host();
    if(!host()) {mode.disabled=true;for(const b of bands){b.drag=null;b.input.disabled=true;b.knob.dataset.disabled="true"}return}
    const realMode=source("strip_mode");
    mode.disabled=!ready("strip_mode");
    if(realMode&&mode.value!==realMode.value)mode.value=realMode.value;
    for(const b of bands){
      const value=source(b.key)?.value??"";
      if(b.drag&&(!allowed(b)||value!==b.drag.saved))b.drag=null;
      if(!b.drag&&finite(value)&&b.input.value!==value)b.input.value=value;
      paint(b,b.drag?b.input.value:value);
    }
    const message=mode.disabled?"Waiting for host audio settings.":mode.value!=="manual"?
      "Autogain: manual EQ bypassed. Select Manual to edit.":"Drag knobs or use arrow keys · double-click resets.";
    const saved=(get("hostSettingsStatus")?.textContent||"").trim();
    const next=message+(saved&&!saved.startsWith("Saved on this computer")?" · "+saved:"");
    if(status.textContent!==next)status.textContent=next;
  }
  function write(key,value){
    if(!ready(key))return;
    const real=source(key);
    if(String(value)===real.value)return;
    real.value=String(value);
    real.dispatchEvent(new Event("change",{bubbles:true}));
    sync();
  }
  mode.addEventListener("change",()=>{if(["manual","autogain"].includes(mode.value))write("strip_mode",mode.value)});
  get("liveToneAdvanced").addEventListener("click",()=>document.querySelector('nav a[href="#audioPanel"]')?.click());
  for(const b of bands){
    b.input.addEventListener("input",()=>paint(b,b.input.value));
    b.input.addEventListener("change",()=>{if(allowed(b))write(b.key,bounded(Number(b.input.value)));else sync()});
    b.knob.addEventListener("pointerdown",e=>{
      if(e.button!==0||b.drag||!allowed(b))return;
      const saved=source(b.key).value;b.drag={id:e.pointerId,y:e.clientY,start:Number(saved),saved};
      b.input.focus({preventScroll:true});b.knob.setPointerCapture(e.pointerId);e.preventDefault();
    });
    b.knob.addEventListener("pointermove",e=>{
      if(!b.drag||e.pointerId!==b.drag.id)return;
      if(!allowed(b)||source(b.key).value!==b.drag.saved){b.drag=null;sync();return}
      b.input.value=String(bounded(b.drag.start+(b.drag.y-e.clientY)*24/180));paint(b,b.input.value);
    });
    b.knob.addEventListener("pointerup",e=>{
      const d=b.drag;if(!d||e.pointerId!==d.id)return;b.drag=null;
      if(allowed(b)&&source(b.key).value===d.saved&&Number(b.input.value)!==d.start)write(b.key,Number(b.input.value));
      sync();
    });
    const cancel=e=>{if(b.drag?.id===e.pointerId){b.drag=null;sync()}};
    b.knob.addEventListener("pointercancel",cancel);b.knob.addEventListener("lostpointercapture",cancel);
    b.knob.addEventListener("dblclick",()=>{if(allowed(b))write(b.key,0)});
  }
  let queued=false;
  function request(){if(queued)return;queued=true;requestAnimationFrame(()=>{queued=false;sync()})}
  const original=window.scAudioTabSync;
  window.scAudioTabSync=()=>{original?.();request()};
  const watch=new MutationObserver(request);
  watch.observe(dash,{attributes:true,attributeFilter:["data-room-blade","hidden"]});
  if(gate)watch.observe(gate,{subtree:true,attributes:true,attributeFilter:["hidden","disabled"]});
  request();
})();
</script>"""
