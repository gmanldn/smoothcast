"""Pane audit: Looper while buffering, 320px Tone mode and header chips, one Find explanation."""
from __future__ import annotations

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import portal_host_maintenance
import portal_live_tone
import portal_page_js
import portal_pane_layout_css


def test_looper_disables_marks_while_buffering_and_says_why():
    page = portal_host_maintenance.panel_html()
    assert 'shortcutState.starting||shortcutState.state==="BUFFERING"' in page
    assert "note.textContent=wait;note.hidden=!wait;" in page
    assert "!canSend(shortcutState)||Boolean(wait)" in page
    assert "if(!canSend(state))return;" in page


def test_find_does_not_repeat_the_youtube_explanation():
    script = portal_page_js.__dict__
    text = "".join(value for value in script.values() if isinstance(value, str))
    assert 'status.textContent=$("youtubeAvailability").textContent' not in text
    assert "see the note under the YouTube button" in text


def test_tone_mode_label_takes_its_own_row_on_narrow_phones():
    assert ("@media(max-width:379px){#playback .live-tone-mode{grid-template-columns:minmax(0,1fr) auto}"
            "#playback .live-tone-mode label{grid-column:1/-1}}") in portal_live_tone.LIVE_TONE_STYLE


def test_header_chips_wrap_narrow_and_now_playing_takes_the_free_width():
    css = portal_pane_layout_css.CSS
    assert "#appBar #barNow{flex:99 1 0;min-width:48px}" in css
    assert "#appBar #updateBtn.update-btn{white-space:normal;line-height:12px}" in css
    assert "-webkit-line-clamp:2" in css
    # Two lines must fill the 44px chip's content box, or a third line shows through.
    assert "line-height:21px;font-size:.72rem;padding-block:0" in css
