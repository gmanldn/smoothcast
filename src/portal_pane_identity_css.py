"""Shared room-name typography for the pane menu and pane titles."""

CSS = r"""
/* Widget is the source of truth: glow the letters, not another title box. */
#appBar .site-tagline,
#dashboard :is(#homePanel #homeHeading,#queueHeading,#mediaHeading,#audioHeading,#videoHeading,#peopleHeading,#findHeading,#meshTitle,#roomSettingsHeading,#screensPanelHeading,#dashboard>nav>a){
  font-weight:850;letter-spacing:-.04em;color:var(--text);
  text-shadow:0 0 1px var(--room-glow),0 0 6px var(--room-glow),0 0 14px color-mix(in srgb,var(--room-glow) 55%,transparent)
}
#dashboard :is(#homePanel #homeHeading,#queueHeading,#mediaHeading,#audioHeading,#videoHeading,#peopleHeading,#findHeading,#meshTitle,#roomSettingsHeading,#screensPanelHeading){
  font-size:clamp(1.15rem,2.8vw,1.75rem);line-height:1.2;overflow-wrap:anywhere;min-width:0
}
/* The tagline is a sibling of the unchanged wordmark/version group. It may
   wrap at phone widths, never pushing the logo out of the masthead. */
#appBar .brand-text{flex-shrink:0}
#appBar .site-tagline{flex:0 1 auto;min-width:0;margin-inline-start:var(--sc-space-xs);
  font-family:inherit;font-size:clamp(.72rem,2.4vw,1.02rem);line-height:1.15;overflow-wrap:anywhere}
@media(max-width:360px){#appBar .site-tagline{margin-inline-start:0}}
/* Keep the visible now-playing control on its own row on narrow screens
   when there are no update/transfer controls competing for that row. */
@media(max-width:560px){
 :root:has(#appBar #barNow:not([hidden])):not(:has(#appBar #updateBtn:not([hidden]),#appBar #barTransfers:not([hidden]))){--bar-h:112px}
 #appBar:has(#barNow:not([hidden])):not(:has(#updateBtn:not([hidden]),#barTransfers:not([hidden]))){flex-wrap:wrap;align-content:center;row-gap:4px}
 #appBar:has(#barNow:not([hidden])):not(:has(#updateBtn:not([hidden]),#barTransfers:not([hidden]))) .brand{flex:1 1 calc(100% - 56px);margin-right:0}
 #appBar:has(#barNow:not([hidden])):not(:has(#updateBtn:not([hidden]),#barTransfers:not([hidden]))) #barNow{flex:1 1 100%;max-width:none;min-height:40px}
}
/* Static pane headings receive programmatic focus; real controls keep their focus rings. */
#dashboard :is(#homePanel #homeHeading,#queueHeading,#mediaHeading,#audioHeading,#videoHeading,#peopleHeading,#findHeading,#meshTitle,#roomSettingsHeading,#screensPanelHeading):focus{outline:none}
#dashboard>nav>a:focus-visible{outline:3px solid var(--focus);outline-offset:-3px}
@media(prefers-contrast:more),(forced-colors:active){
 #appBar .site-tagline,
 #dashboard :is(#homePanel #homeHeading,#queueHeading,#mediaHeading,#audioHeading,#videoHeading,#peopleHeading,#findHeading,#meshTitle,#roomSettingsHeading,#screensPanelHeading,#dashboard>nav>a){text-shadow:none}
 #dashboard :is(#homePanel #homeHeading,#queueHeading,#mediaHeading,#audioHeading,#videoHeading,#peopleHeading,#findHeading,#meshTitle,#roomSettingsHeading,#screensPanelHeading),#dashboard>nav>a[aria-current="page"]{text-decoration:underline;text-underline-offset:.2em}
}
@media(forced-colors:active){
 #appBar .site-tagline{color:CanvasText}
 #dashboard :is(#homePanel #homeHeading,#dashboard>nav>a):where(a){color:ButtonText}
}
"""
