"""Shared room-name typography for the pane menu and pane titles."""

from portal_pane_layout_css import CSS as LAYOUT_CSS

CSS = r"""
/* Widget is the source of truth: glow the letters, not another title box. */
#appBar .site-tagline,
#dashboard :is(#homePanel #homeHeading,#queueHeading,#mediaHeading,#audioHeading,#videoHeading,#peopleHeading,#findHeading,#meshTitle,#roomSettingsHeading,#screensPanelHeading,#projectsHeading,#dashboard>nav>a){
  font-weight:850;letter-spacing:-.04em;color:var(--text);
  text-shadow:0 0 1px var(--room-glow),0 0 6px var(--room-glow),0 0 14px color-mix(in srgb,var(--room-glow) 55%,transparent)
}
#dashboard :is(#homePanel #homeHeading,#queueHeading,#mediaHeading,#audioHeading,#videoHeading,#peopleHeading,#findHeading,#meshTitle,#roomSettingsHeading,#screensPanelHeading,#projectsHeading,#playbackHeading){
  font-size:clamp(1.15rem,2.8vw,1.75rem);line-height:1.2;overflow-wrap:anywhere;min-width:0
}
""" + LAYOUT_CSS
