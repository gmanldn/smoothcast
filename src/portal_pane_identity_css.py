"""Shared room-name typography for the pane menu and pane titles."""

CSS = r"""
/* Widget is the source of truth: glow the letters, not another title box. */
#dashboard :is(#homePanel #homeHeading,#queueHeading,#mediaHeading,#audioHeading,#videoHeading,#peopleHeading,#findHeading,#meshTitle,#roomSettingsHeading,#screensPanelHeading,#dashboard>nav>a){
  font-weight:850;letter-spacing:-.04em;color:var(--text);
  text-shadow:0 0 1px var(--room-glow),0 0 6px var(--room-glow),0 0 14px color-mix(in srgb,var(--room-glow) 55%,transparent)
}
#dashboard :is(#homePanel #homeHeading,#queueHeading,#mediaHeading,#audioHeading,#videoHeading,#peopleHeading,#findHeading,#meshTitle,#roomSettingsHeading,#screensPanelHeading){
  font-size:clamp(1.15rem,2.8vw,1.75rem);line-height:1.2;overflow-wrap:anywhere;min-width:0
}
/* Static pane headings receive programmatic focus; real controls keep their focus rings. */
#dashboard :is(#homePanel #homeHeading,#queueHeading,#mediaHeading,#audioHeading,#videoHeading,#peopleHeading,#findHeading,#meshTitle,#roomSettingsHeading,#screensPanelHeading):focus{outline:none}
#dashboard>nav>a:focus-visible{outline:3px solid var(--focus);outline-offset:-3px}
@media(prefers-contrast:more),(forced-colors:active){
 #dashboard :is(#homePanel #homeHeading,#queueHeading,#mediaHeading,#audioHeading,#videoHeading,#peopleHeading,#findHeading,#meshTitle,#roomSettingsHeading,#screensPanelHeading,#dashboard>nav>a){text-shadow:none}
 #dashboard :is(#homePanel #homeHeading,#queueHeading,#mediaHeading,#audioHeading,#videoHeading,#peopleHeading,#findHeading,#meshTitle,#roomSettingsHeading,#screensPanelHeading),#dashboard>nav>a[aria-current="page"]{text-decoration:underline;text-underline-offset:.2em}
}
@media(forced-colors:active){
 #dashboard :is(#homePanel #homeHeading,#dashboard>nav>a):where(a){color:ButtonText}
}
"""
