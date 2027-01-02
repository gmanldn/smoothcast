"""Colours and layout of the transcript view."""
from __future__ import annotations

# (light, dark) backgrounds for speakers 1, 2, 3 ...: green, blue, yellow, orange, purple, pink, teal, grey-blue.
SPEAKER_COLOURS = (("#d5f2da", "#123d24"), ("#d8e8fd", "#132f55"), ("#fdf0b8", "#43370a"),
                   ("#ffe0c2", "#4e2a0c"), ("#eadcfb", "#37245a"), ("#fbdbea", "#511e3a"),
                   ("#cdf4ef", "#113f40"), ("#e1e5ed", "#343d50"))

_MARK = ("#ffd84d", "#000")  # search hit (background, text), the same in both themes
# Colours live in custom properties; the rules only reference them.
_LIGHT = "".join(f"--speaker-{n}:{light};" for n, (light, _) in enumerate(SPEAKER_COLOURS))
_DARK = "".join(f"--speaker-{n}:{dark};" for n, (_, dark) in enumerate(SPEAKER_COLOURS))
_SPEAKERS = "".join(f"#transcriptDialog .sp{n}{{background:var(--speaker-{n})}}" for n in range(len(SPEAKER_COLOURS)))

# grid-column: the narrow heading is a two-column grid, where this button takes its own row.
# with-tools: Up Next's own buttons stand beside the facts, not below. A row that opens much taller moves its
# own middle off the bar that is dragged.
STYLE = """#dashboard #playback #transcriptOpen{grid-column:1/-1;flex:0 0 auto;min-height:44px;max-width:100%;font-size:.8rem;white-space:normal}
#dashboard #playback #transcriptOpen[hidden]{display:none}
#dashboard #playback #subtitlesOpen[hidden]~#transcriptOpen{margin-inline-start:auto}
@media(min-width:900px){#queuePanel #queue>.queue-item>.queue-row-inspect.with-tools{grid-template-columns:minmax(0,1fr) auto;align-items:center;column-gap:var(--sc-space-sm)}}
#transcriptDialog{margin:auto;box-sizing:border-box;width:min(96vw,760px);max-width:96vw;height:min(92vh,900px);max-height:92vh;overflow:auto;padding:12px;background:var(--card);color:var(--text);border:1px solid var(--border);border-radius:var(--sc-radius-md)}
#transcriptDialog[open]{display:flex;flex-direction:column;gap:var(--sc-space-sm)}
#transcriptDialog::backdrop{background:var(--scrim)}
#transcriptDialog :is(h2,h3,p){margin:0;overflow-wrap:anywhere}
#transcriptDialog :is(button,input,select){min-height:44px}
#transcriptDialog [hidden]{display:none}
#transcriptDialog .actions{margin:0}
#transcriptDialog :is(input,select){box-sizing:border-box;width:100%}
#transcriptDialog summary{min-height:44px;display:flex;align-items:center;cursor:pointer}
#transcriptDialog summary::before{content:"\\25B8";margin-inline-end:.5em}
#transcriptDialog details[open]>summary::before{content:"\\25BE"}
#transcriptNameRows{max-height:25vh;overflow:auto}
#transcriptNameRows label{display:block}
#transcriptDialog textarea{box-sizing:border-box;width:100%;min-height:96px}
#transcriptList{position:relative;flex:1 0 35vh;height:35vh;overflow:auto;border:1px solid var(--border);border-radius:var(--sc-radius-md);padding:6px;overscroll-behavior:contain}
#transcriptList .section{background:var(--input);color:var(--text);border-radius:8px;padding:6px 8px;margin-bottom:6px}
#transcriptList .section h3{font-size:.85rem}
#transcriptList .cue{display:flex;gap:var(--sc-space-sm);padding:2px 4px;border-left:4px solid transparent}
#transcriptList .cue .at{flex:0 0 auto;min-height:0;margin:0;padding:0 2px;border:0;border-radius:var(--sc-radius-sm);background:none;color:inherit;font:inherit;font-variant-numeric:tabular-nums;text-decoration:underline;cursor:pointer}
#transcriptList .cue .at:disabled{opacity:1;text-decoration:none;cursor:default}
#transcriptList .cue span{flex:1 1 auto;min-width:0;overflow-wrap:anywhere}
#transcriptList .cue .fix{flex:0 0 auto;min-height:32px;margin:0;padding:2px 10px;font-size:.8rem}
#transcriptList .cue .edit{flex:1 1 auto;display:flex;flex-wrap:wrap;gap:var(--sc-space-sm)}
#transcriptList .cue .edit textarea{min-height:64px}
#transcriptList .cue[aria-current]{border-left-color:var(--text);font-weight:700}
#transcriptList mark{background:var(--mark);color:var(--on-mark)}
#transcriptList .rollup{border-top:2px solid var(--border);padding-top:8px}
#transcriptList .rollup ul{margin:4px 0;padding-left:20px}
#transcriptList .rollup li{padding:3px 6px;border-radius:var(--sc-radius-sm);margin-bottom:3px}
""" + (f"#transcriptDialog{{--mark:{_MARK[0]};--on-mark:{_MARK[1]};{_LIGHT}}}" + _SPEAKERS
       + "\n@media(prefers-color-scheme:dark){#transcriptDialog{" + _DARK + "}}")
