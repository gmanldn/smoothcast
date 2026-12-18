"""The splash title uses the masthead's green glow, with motion that respects reduced-motion (#7963)."""
import portal_page_live_css as css

SRC = css.__dict__.get("CSS") or next(v for v in vars(css).values() if isinstance(v, str) and "#scBoot" in v)


def test_splash_title_is_green_glow_with_a_sweep():
    assert "#scBoot>strong{--splash-green:var(--room-glow" in SRC
    assert "sc-splash-sweep" in SRC and "sc-splash-breathe" in SRC


def test_splash_title_motion_stops_for_reduced_motion():
    tail = SRC[SRC.index("@media(prefers-reduced-motion:reduce){#scBoot>strong"):]
    assert "animation:none" in tail.split("\n")[0]
