"""The splash retains a green wordmark and blue halo with accessible motion overrides."""
import portal_page_live_css as css

SRC = css.__dict__.get("CSS") or next(v for v in vars(css).values() if isinstance(v, str) and "#scBoot" in v)


def test_splash_title_is_green_glow_with_a_sweep():
    assert "#scBoot>strong{color:var(--scene-wordmark)" in SRC
    assert "filter:drop-shadow(0 0 2px var(--scene-wordmark-halo))" in SRC
    assert "#scBoot>span{color:var(--scene-wordmark)}" in SRC
    assert "sc-splash-sweep" in SRC and "sc-splash-breathe" in SRC


def test_splash_title_motion_stops_for_reduced_motion():
    tail = SRC[SRC.index("@media(prefers-reduced-motion:reduce){#scBoot>strong"):]
    assert "animation:none" in tail.split("\n")[0]


def test_splash_accessibility_overrides_remove_glow_after_animation_rules():
    tail = SRC[SRC.rindex("@media(prefers-contrast:more),(forced-colors:active)"):]
    assert "text-shadow:none" in tail and "filter:none" in tail
    assert "animation:none" in tail and "-webkit-text-fill-color:currentColor" in tail
    assert "html[data-sc-reduce-motion] #scBoot>strong" in tail
