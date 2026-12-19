"""Static layout contract for the local preview bar (Refs #5291). No browser, no receiver."""
import re

import portal_local_preview as lp


def _ids(markup):
    return re.findall(r'<button id="(\w+)"', markup)


def test_play_locally_and_play_to_device_are_adjacent_and_lead_the_bar():
    bar = lp.HTML.split('class="local-preview-bar"', 1)[1].split("</div>", 1)[0]
    ids = _ids(bar)
    assert ids[:2] == ["localPreviewPlay", "localPreviewDevice"]
    assert bar.index("localPreviewItem") < bar.index("localPreviewPlay")


def test_device_play_is_disabled_until_a_target_is_confirmed():
    tag = re.search(r'<button id="localPreviewDevice"[^>]*>', lp.HTML).group(0)
    assert " disabled" in tag and "Ask before" in tag


def test_buttons_keep_a_44px_touch_target_and_local_only_labelling():
    assert "#localPreview .local-preview-bar button{min-height:44px}" in lp.CSS
    assert "independently of the TV" in lp.HTML


def test_thin_seek_track_keeps_the_touch_target():
    css = lp.CSS
    assert "#seek::-webkit-slider-runnable-track{height:6px" in css
    assert "#seek::-moz-range-track" in css
    assert not re.search(r"#seek\{[^}]*height:\s*[0-9.]+px", css), "input box must stay full height"


def test_preview_pane_is_single_column_and_hides_the_poster():
    assert ".np-overview:has(#localPreviewVideo:not([hidden])){grid-template-columns:minmax(0,1fr)}" in lp.CSS
    assert "#livePoster{display:none}" in lp.CSS


def test_independent_queue_player_has_explicit_disclosure_and_cannot_displace_transport():
    assert '<details id="localPreview" open hidden' in lp.HTML
    assert 'Play queued media locally or on device' in lp.HTML
    assert 'const anchor=external&&deck?deck:timeline' in lp.SCRIPT
    assert 'if(anchor&&!running&&root.previousElementSibling!==anchor)' in lp.SCRIPT
    assert 'if(external!==previousExternal&&!running)root.open=!external' in lp.SCRIPT
