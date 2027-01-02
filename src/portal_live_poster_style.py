"""Self-contained styles for the Live preview, emitted before its script."""
FADE_MS = 300

CSS = """
#livePoster{position:relative;margin:10px 0 12px;aspect-ratio:16/9;width:100%;max-width:360px;box-sizing:border-box;
border-radius:var(--sc-radius-md);overflow:hidden;background:#0b111a;box-shadow:0 8px 28px rgba(0,0,0,.28);border:0 solid transparent}
#livePoster[hidden]{display:none}
#livePoster[data-kind="art"],#livePoster[data-kind="placeholder"]{border:3px solid var(--accent,#3b82f6)}
#livePoster canvas{position:absolute;inset:0;width:100%;height:100%;object-fit:contain;opacity:0;
transition:opacity __FADE__ms ease}
#livePoster canvas.on{opacity:1}
#livePoster .lp-card{position:absolute;inset:0;display:flex;flex-direction:column;align-items:center;justify-content:center;
gap:4px;padding:12px;text-align:center;color:#eef3fa;background:linear-gradient(160deg,#16243a,#0b111a)}
#livePoster .lp-card[hidden]{display:none}
#livePoster .lp-card strong,#livePoster .lp-card span{position:relative;z-index:1}
#playback .np-description{position:relative;isolation:isolate;min-width:0}
#playback .np-brand{position:absolute;inset:0;overflow:hidden;z-index:-1;pointer-events:none;opacity:.13;mask-image:linear-gradient(90deg,transparent,currentColor)}
#playback .np-brand .sc-cityscape{position:absolute;inset:0;width:100%;height:100%;object-fit:cover}
#playback .np-brand-mark{position:absolute;right:5%;bottom:12%;width:16%;opacity:.35}
#playback .np-brand-mark svg{width:100%;height:auto}
#playback #nowFilename{font-size:.75rem;opacity:.75;overflow-wrap:anywhere;margin:.25rem 0 .5rem}
#playback #nowTech{font-size:.76rem;color:var(--accent);font-weight:650;letter-spacing:.025em;margin:.2rem 0}
#playback #nowFilename[hidden],#playback #nowTech[hidden]{display:none}
@media(forced-colors:active){#playback .np-brand{display:none}}
#livePoster .lp-card strong{font-size:1.05rem;overflow-wrap:anywhere}
#livePoster .lp-card strong:empty{display:none}
#livePoster .lp-card span{font-size:.8rem;color:#bac8da}
#livePoster .lp-why{position:relative;z-index:1;font-size:.74rem;line-height:1.3;color:#bac8da}
#livePoster .lp-why[hidden],#playback[data-mirror="true"] #livePoster .lp-why{display:none}
#livePoster figcaption{position:absolute;left:8px;bottom:8px;display:flex;gap:6px;align-items:center;
padding:3px 9px;border-radius:var(--sc-radius-pill);background:rgba(8,12,18,.7);color:#eef3fa;font-size:.74rem;
font-variant-numeric:tabular-nums}
@media (prefers-reduced-motion:reduce){#livePoster canvas{transition:none}}
""".replace("__FADE__", str(FADE_MS))
