"""Masthead layout and accessible pane identity overrides."""

# One owner of the vertical room-shell contract. All consumers (sticky
# header, navigation, notices and scroll offsets) share --bar-h. Desktop
# does not grow to accommodate a branding or status-control change.
# Below 560px the two header rows need 46 + 4 + 48 px, not 112 (#9626).
MASTHEAD_HEIGHT_CSS = r"""
:root:has(#appBar){--bar-h:92px}
@media(max-width:760px){:root:has(#appBar){--bar-h:92px}}
@media(max-width:560px){:root:has(#appBar){--bar-h:76px}}
@media(max-width:960px){
 :root:has(#appBar #updateBtn:not([hidden]),#appBar #barTransfers:not([hidden])){--bar-h:112px}
}
@media(min-width:560.02px) and (max-width:760px){
 :root:has(#appBar #barNow:not([hidden])):not(:has(#appBar #updateBtn:not([hidden]),#appBar #barTransfers:not([hidden]))){--bar-h:112px}
}
@media(max-width:560px){
 :root:has(#appBar #updateBtn:not([hidden]),#appBar #barTransfers:not([hidden])),:root:has(#appBar #barNow:not([hidden])){--bar-h:100px}
}
"""

CSS = MASTHEAD_HEIGHT_CSS + r"""/* The tagline is a sibling of the unchanged wordmark/version group. It may
   wrap at phone widths, never pushing the logo out of the masthead. */
#appBar .brand-text{flex-shrink:0}
/* The separator is its own flex item; the brand gap is identical on either side. */
#appBar .site-tagline{flex:0 1 auto;min-width:0;display:flex;align-items:baseline;gap:var(--masthead-brand-gap);margin-inline-start:0;
  font-family:inherit;font-size:clamp(.72rem,2.4vw,1.02rem);line-height:1.15;overflow-wrap:anywhere}
/* Optical alignment with the larger wordmark, without changing flex layout or bar height. */
@media(min-width:761px){#appBar .site-tagline{position:relative;top:.2em}}
/* On phones the wordmark group may shrink so the tagline never pushes the page wider than the viewport. */
@media(max-width:560px){#appBar .brand-text{flex-shrink:1;min-width:0}}
/* The tagline gives up its width first; a wider font must not push the wordmark under it. */
@media(min-width:380px) and (max-width:560px){#appBar .site-tagline{flex-shrink:99}}
/* On narrow phones the wordmark keeps its width and only the tagline wraps, so it cannot overlap the title. */
@media(max-width:379px){#appBar .brand-text{flex-shrink:0}}
/* Enlarged text can leave no room beside the wordmark: below a readable width the tagline takes its
   own line instead of collapsing to one letter per line and painting past the screen. The 6em basis
   keeps it beside the wordmark whenever that much is free (#8861, #8890). */
@media(max-width:379px){#appBar .brand{flex-wrap:wrap}#appBar .site-tagline{flex:1 1 6em;min-width:6em}}
/* A two-line version at 361 px must still fit inside the bar (#7621). */
@media(max-width:560px){#appBar .brand .sc-version{line-height:1.05}}
/* Keep the visible now-playing control on its own row on narrow screens
   when there are no update/transfer controls competing for that row. */
@media(max-width:760px){
 #appBar:has(#barNow:not([hidden])):not(:has(#updateBtn:not([hidden]),#barTransfers:not([hidden]))){flex-wrap:wrap;align-content:center;row-gap:4px}
 #appBar:has(#barNow:not([hidden])):not(:has(#updateBtn:not([hidden]),#barTransfers:not([hidden]))) .brand{flex:1 1 calc(100% - 56px);margin-right:0}
 #appBar:has(#barNow:not([hidden])):not(:has(#updateBtn:not([hidden]),#barTransfers:not([hidden]))) #barNow{order:4;flex:1 1 100%;max-width:none;min-height:40px}
}
/* Preserve the wordmark and tagline; truncate playback text instead. */
@media(min-width:761px){
 #appBar .brand{min-width:min-content}
 #appBar .site-tagline{min-width:min-content;overflow-wrap:normal}
 /* The brand also grows: an equal share left the chip reading "Now pla..." beside empty bar. */
 #appBar #barNow{flex:99 1 0;min-width:48px}
 /* A wide font or enlarged text must not push the page sideways: Update ellipsizes first (issue 9073). */
 #appBar #updateBtn.update-btn{flex:0 1 auto;min-width:88px}
 #appBar .brand,#appBar #projectHeaderControl,#appBar #receiverChip{flex-shrink:999}
}
/* The fullest narrow desktop bar has 20px less than a wide font needs: Update gives it up (issue 10477). */
@media(min-width:961px) and (max-width:1024px){#appBar #updateBtn.update-btn{min-width:64px}}
/* The label outranks a long TV name: it stays whole and the other controls ellipsize (issue 9788).
   Below 1200 px a floor would push a full bar sideways, as the vw limit stops enlarged text doing. */
@media(min-width:1200px){#appBar #barNow{min-width:min(11.5em,17vw)}}
/* Between the phone and wide-desktop layouts the tagline plus Update and Transfers do not fit on one
   row (#7621): move the status controls to a second row, as phones do, until 960 px. */
@media(min-width:761px) and (max-width:960px){
 #appBar:has(#updateBtn:not([hidden]),#barTransfers:not([hidden])){flex-wrap:wrap;align-content:center;row-gap:4px}
 #appBar:has(#updateBtn:not([hidden]),#barTransfers:not([hidden])) .brand{flex:1 1 calc(100% - 56px);margin-right:0}
 #appBar:has(#updateBtn:not([hidden]),#barTransfers:not([hidden])) #barTransfers{order:4}
 #appBar:has(#updateBtn:not([hidden]),#barTransfers:not([hidden])) #updateBtn{order:5}
}
/* Static pane headings receive programmatic focus; real controls keep their focus rings. */
#dashboard :is(#homePanel #homeHeading,#queueHeading,#mediaHeading,#audioHeading,#videoHeading,#peopleHeading,#findHeading,#meshTitle,#roomSettingsHeading,#screensPanelHeading,#projectsHeading):focus{outline:none}
#dashboard>nav>a:focus-visible{outline:3px solid var(--focus);outline-offset:-3px}
@media(prefers-contrast:more),(forced-colors:active){
 #appBar .site-tagline,
 #dashboard :is(#homePanel #homeHeading,#queueHeading,#mediaHeading,#audioHeading,#videoHeading,#peopleHeading,#findHeading,#meshTitle,#roomSettingsHeading,#screensPanelHeading,#projectsHeading,#dashboard>nav>a){text-shadow:none}
 #dashboard :is(#homePanel #homeHeading,#queueHeading,#mediaHeading,#audioHeading,#videoHeading,#peopleHeading,#findHeading,#meshTitle,#roomSettingsHeading,#screensPanelHeading,#projectsHeading),#dashboard>nav>a[aria-current="page"]{text-decoration:underline;text-underline-offset:.2em}
}
@media(forced-colors:active){
 #appBar .site-tagline{color:CanvasText}
 #dashboard :is(#homePanel #homeHeading,#dashboard>nav>a):where(a){color:ButtonText}
}

/* The logo group is always the first item in the masthead, at every width (#7890): any
   later-added control (receiver chip, Home, Update, Transfers) sorts after it, never before. */
#appBar .brand{order:-1}
#appBar .receiver-chip{order:3;flex:0 1 auto}
/* Phones have two masthead rows. Update and the receiver chip share what Home and Projects leave,
   rather than wrapping to a third row that pushes the wordmark off the top (#8861). */
@media(max-width:560px){
 #appBar:has(#updateBtn:not([hidden]),#barTransfers:not([hidden])) :is(#updateBtn,.receiver-chip){flex:1 1 0;min-width:64px}
 #appBar #updateBtn::before{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
 #appBar:has(#updateBtn:not([hidden])) #updateBtn{min-width:88px}
}
/* Masthead: 50% larger logo, then "SmoothCast - Media Engineered" in the rail's green glow. */
#appBar .brand h1{font-weight:850;letter-spacing:-.04em;color:var(--text);
  text-shadow:0 0 1px var(--room-glow),0 0 6px var(--room-glow),0 0 14px color-mix(in srgb,var(--room-glow) 55%,transparent)}
#appBar .site-tagline::before{content:"-";flex:none}
#appBar .brand .site-mark{width:75px;height:75px}
#appBar .brand .site-mark svg{width:51px;height:51px}
/* Issue 9017 (owner, 24 Dec): desktop keeps the tall 92px masthead and the 75px mark. Do not slim it. */
@media(max-width:560px){#appBar .brand .site-mark{width:57px;height:57px}#appBar .brand .site-mark svg{width:42px;height:42px}}
/* Narrow phones (#8122): the logo steps down so the tagline clears the wordmark.
   The vw cap stops an enlarged wordmark running under Donate (issue 10075), measured with the
   widest common system font, DejaVu Sans, where it is 6.4 times as wide as its size (issue 10477). */
@media(max-width:379px){#appBar .brand{--masthead-brand-gap:4px}#appBar .brand h1{font-size:min(1.15rem,7.8vw)}}
@media(max-width:399px){#appBar .brand .site-mark{width:44px;height:44px}#appBar .brand .site-mark svg{width:34px;height:34px}}
@media(max-width:359px){#appBar .brand h1{font-size:min(1.125rem,7.8vw)}}
@media(min-width:379.02px) and (max-width:410px){#appBar .brand h1{font-size:min(1.25rem,7.8vw)}}
/* A wrapped second row (now playing, Update, Transfers) leaves no room for the 75px logo (#8122). */
@media(min-width:561px) and (max-width:760px){#appBar .brand .site-mark{width:57px;height:57px}#appBar .brand .site-mark svg{width:42px;height:42px}}
@media(min-width:761px) and (max-width:960px){#appBar:has(#updateBtn:not([hidden]),#barTransfers:not([hidden])) .brand .site-mark{width:57px;height:57px}#appBar:has(#updateBtn:not([hidden]),#barTransfers:not([hidden])) .brand .site-mark svg{width:42px;height:42px}}
/* The 100px phone header holds a 46px logo above a 48px second row; a 57px one overflows it. */
@media(min-width:400px) and (max-width:560px){#appBar:has(#updateBtn:not([hidden]),#barTransfers:not([hidden]),#barNow:not([hidden])) .brand .site-mark{width:46px;height:46px}#appBar:has(#updateBtn:not([hidden]),#barTransfers:not([hidden]),#barNow:not([hidden])) .brand .site-mark svg{width:36px;height:36px}}
@media(max-width:349px){#appBar{gap:var(--sc-space-xs);padding-inline:6px}#appBar .brand{--masthead-brand-gap:3px}}
/* The narrowest phones wrap the update state and TV name onto two lines inside the same 48px controls. */
@media(max-width:379px){
 #appBar #updateBtn.update-btn{white-space:normal;line-height:12px}
 #appBar #updateBtn.update-btn::after{display:none}
 #appBar #receiverChip{display:-webkit-box;-webkit-box-orient:vertical;-webkit-line-clamp:2;white-space:normal;overflow-wrap:anywhere;line-height:21px;font-size:.72rem;padding-block:0;padding-inline:var(--sc-space-xs)}
}
/* Masthead Donate control (issue 9314): the room's button role, the height of its neighbours. */
#appBar .donate-btn{display:inline-flex;align-items:center;justify-content:center;flex:0 0 auto;box-sizing:border-box;min-height:48px;min-width:44px;padding:0 var(--sc-space-md);
  border:1px solid var(--entry-outline);border-radius:var(--sc-radius-button);text-decoration:none;font-size:.88rem;font-weight:650;white-space:nowrap;
  background:linear-gradient(135deg,var(--button-glass-from),var(--button-glass-to));color:var(--button-glass-text);
  box-shadow:0 0 10px color-mix(in srgb,var(--button-glow) 28%,transparent)}
#appBar .donate-btn:hover{filter:brightness(1.07)}
#appBar .donate-btn:focus-visible{outline:3px solid var(--button-focus);outline-offset:2px}
.donate-heart{display:none}
/* Phones have no room for the word on either masthead row: a heart, still announced as Donate. */
@media(max-width:560px){#appBar .donate-btn{padding:0;min-height:44px}#appBar .donate-label{display:none}#appBar .donate-heart{display:inline}}
/* A wrapped masthead keeps Donate on the logo row, so no third row appears. */
@media(min-width:561px) and (max-width:960px){#appBar:has(#donateButton):has(#updateBtn:not([hidden]),#barTransfers:not([hidden])) .brand{flex-basis:calc(100% - 7.5rem)}}
@media(max-width:760px){#appBar:has(#donateButton):has(#barNow:not([hidden])):not(:has(#updateBtn:not([hidden]),#barTransfers:not([hidden]))) .brand{flex-basis:calc(100% - 10.5rem)}}
/* A crowded narrow desktop masthead has no room for the word either (issue 10075). */
@media(min-width:961px) and (max-width:1024px){#appBar:has(#updateBtn:not([hidden]),#barTransfers:not([hidden]),#barNow:not([hidden])) .donate-btn{padding:0}#appBar:has(#updateBtn:not([hidden]),#barTransfers:not([hidden]),#barNow:not([hidden])) .donate-label{display:none}#appBar:has(#updateBtn:not([hidden]),#barTransfers:not([hidden]),#barNow:not([hidden])) .donate-heart{display:inline}}
/* Heart-only alone leaves the narrowest phones about 14px short (issue 10075): tighten the bar,
   keeping Donate, the mark and the wordmark at full size. */
@media(max-width:359px){#appBar:has(#donateButton){gap:2px;padding-inline:var(--sc-space-xs)}#appBar:has(#donateButton) .brand{--masthead-brand-gap:3px}}
/* Beside the wordmark "Automatically" broke mid-word (issue 10075): on a narrow bar the tagline sits
   under it, without the separator dash. The limit is in rem, so it follows the text size: 23.9rem is a
   410px screen at the default size and proportionally wider with enlarged text (issue 10174).
   The vw cap keeps an enlarged tagline on one line, so both lines fit inside the bar; it never
   applies at the default size. */
#appBar{container:masthead / inline-size}
@container masthead (max-width:23.9rem){
 #appBar .brand{display:grid;grid-template-columns:auto minmax(0,1fr);align-content:center;column-gap:var(--masthead-brand-gap);row-gap:0}
 #appBar .brand .site-mark{grid-column:1;grid-row:1 / span 2}
 #appBar .brand .brand-text{grid-column:2;grid-row:1}
 #appBar .brand .site-tagline{grid-column:2;grid-row:2;min-width:0;overflow-wrap:break-word;font-size:min(.72rem,4.4vw)}
 #appBar .brand .site-tagline::before{content:none}
 #appBar .brand .sc-demo{grid-column:2;justify-self:start}
}
/* Above 410px that layout only appears with enlarged text: the wordmark keeps clear of Donate. */
@media(min-width:410.02px){@container masthead (max-width:23.9rem){#appBar .brand h1{font-size:min(1.28rem,7.8vw)}}}
@media(min-width:560.02px) and (max-width:760px){@container masthead (max-width:23.9rem){#appBar .brand h1{font-size:min(1.28rem,6.5vw)}}}
/* Just above the phone layout, enlarged text needs Donate's word's room for a whole "Automatically" (issue 10477). */
@media(min-width:560.02px) and (max-width:760px){@container masthead (max-width:29rem){
 #appBar .donate-btn{padding:0}#appBar .donate-label{display:none}#appBar .donate-heart{display:inline}
}}
/* From 761px the 45rem limit is never reached at the default size: enlarged text caps the wordmark and
   stacks the tagline, so the header stops pushing the page sideways (issue 10229). */
@media(min-width:761px){@container masthead (max-width:45rem){
 #appBar .brand{display:grid;grid-template-columns:auto auto;justify-content:start;align-content:center;column-gap:var(--masthead-brand-gap);row-gap:0;min-width:min-content}
 #appBar .brand .site-mark{grid-column:1;grid-row:1 / span 2}
 #appBar .brand .brand-text{grid-column:2;grid-row:1}
 #appBar .brand h1{font-size:min(1.8rem,4vw)}
 #appBar .brand .site-tagline{grid-column:2;grid-row:2;top:0;font-size:min(.72rem,2.4vw)}
 #appBar .brand .site-tagline::before{content:none}
 #appBar #barNow{min-width:44px;flex-grow:1}
 #appBar .donate-btn{padding:0}#appBar .donate-label{display:none}#appBar .donate-heart{display:inline}
}}
@media(min-width:761px) and (max-width:1024px){@container masthead (max-width:45rem){#appBar .brand h1{font-size:min(1.8rem,3.6vw)}}}
@media(forced-colors:active){#appBar .donate-btn{border:2px solid ButtonText}}
"""

import portal_receiver_chip

CSS += portal_receiver_chip.CSS
