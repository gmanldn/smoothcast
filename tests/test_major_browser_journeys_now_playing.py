"""The Now Playing card meets #2076 in a real headless browser, on a phone and a desktop.

Acceptance: a compact readable title (release names cleaned, full filename kept),
one visible timeline, no fake 100% and a stated reason when the length is unknown,
transport and volume kept apart, diagnostics collapsed, 44 px controls and no
sideways scrolling at 320 px. Run through ``scripts/ci/major_browser_smoke.py``.
"""
from __future__ import annotations

import pytest

from browser_journeys import DURATION, OPT_IN, SKIP_REASON, Guest, Room, chromium

pytestmark = [pytest.mark.e2e, pytest.mark.major_browser,
              pytest.mark.skipif(not OPT_IN, reason=SKIP_REASON)]

RELEASE = "/media/The.Expanse.S02E05.Home.1080p.AMZN.WEB-DL.DDP5.1.H.264-NTb[eztv].mkv"
FILENAME = RELEASE.rsplit("/", 1)[1]

CARD = r"""() => {
  const shown = el => !!el && !el.hidden && el.offsetParent !== null
    && getComputedStyle(el).visibility !== 'hidden';
  const card = document.getElementById('playback');
  const title = document.getElementById('title');
  const progress = document.getElementById('progress');
  const seek = document.getElementById('seek');
  const help = document.getElementById('seekHelp');
  const lines = title.getBoundingClientRect().height / parseFloat(getComputedStyle(title).lineHeight);
  return {
    title: title.textContent, fullName: title.title, titleLines: Math.round(lines * 10) / 10,
    sideways: document.documentElement.scrollWidth - document.documentElement.clientWidth
      + card.scrollWidth - card.clientWidth,
    progress: shown(progress), progressValue: progress.value, progressMax: progress.max,
    seek: shown(seek) && !seek.disabled,
    reason: shown(help) ? help.textContent.trim() : '',
    duration: document.getElementById('duration').textContent.trim(),
    small: [...card.querySelectorAll('button,input,select,summary,a')].filter(shown)
      .map(el => [el.id || el.dataset.action || el.textContent.trim().slice(0, 24),
                  Math.round(el.getBoundingClientRect().width), Math.round(el.getBoundingClientRect().height)])
      .filter(([, w, h]) => w < 44 || h < 44),
    openDiagnostics: [...card.querySelectorAll('details')].filter(d => d.open && shown(d) && shown(d.querySelector('summary')))
      .map(d => d.querySelector('summary').textContent),
    volumeInTransport: !!card.querySelector('.np-transport #volume'),
    transport: shown(card.querySelector('.np-transport')), volume: shown(document.getElementById('volume')),
  };
}"""


def _room(known: bool) -> Room:
    room = Room([RELEASE])
    room.app._cast_path(RELEASE, 42.0)
    if not known:
        reported = room.app.status

        def no_length() -> dict:
            status = reported()
            status["duration"], status["can_seek"] = 0, False
            return status
        room.app.status = no_length
    return room


@pytest.mark.parametrize("viewport", [(320, 800), (1280, 900)], ids=["phone-320", "desktop"])
@pytest.mark.parametrize("known", [True, False], ids=["known-length", "unknown-length"])
def test_now_playing_card_is_compact_honest_and_reachable(viewport, known):
    room = _room(known)
    try:
        with chromium() as browser:
            ann = Guest(browser, room, "Ann", viewport)
            ann.open("homePanel")
            page = ann.page
            page.wait_for_function("() => document.getElementById('state').textContent.trim() === 'Playing'")
            card = page.evaluate(CARD)

            assert card["title"] == "The Expanse · S02 E05 · Home", card["title"]
            assert card["fullName"] == FILENAME, "the full filename stays available"
            assert card["titleLines"] <= 3.05, f"title takes {card['titleLines']} lines"
            assert card["sideways"] == 0, "the card scrolls sideways"
            assert card["small"] == [], f"controls under 44 px: {card['small']}"
            assert card["openDiagnostics"] == [], "diagnostics start collapsed"
            assert card["transport"] and card["volume"] and not card["volumeInTransport"]

            assert card["seek"] != card["progress"], f"exactly one timeline is shown: {card}"
            if known:
                assert card["seek"] and card["duration"] == "10:00"
                assert card["reason"] == ""
            else:
                assert card["progress"] and not card["seek"]
                assert float(card["progressValue"]) < float(card["progressMax"]), "never a fake 100%"
                assert card["duration"] not in ("", "0:00", "10:00"), card["duration"]
                assert "duration" in card["reason"].lower() or "length" in card["reason"].lower(), card["reason"]
            ann.assert_clean()
    finally:
        room.close()


def test_known_length_seek_moves_playback_and_the_timeline():
    room = _room(True)
    try:
        with chromium() as browser:
            ann = Guest(browser, room, "Ann", (320, 800))
            ann.open("homePanel")
            page = ann.page
            page.wait_for_function("() => !document.getElementById('seek').disabled")
            page.eval_on_selector("#seek", """el => {
              el.value = String(el.max * 0.5);
              el.dispatchEvent(new Event('input', {bubbles: true}));
              el.dispatchEvent(new Event('change', {bubbles: true}));
            }""")
            page.wait_for_function(f"() => Number(document.getElementById('seek').value) >= {DURATION * 0.5 - 1}")
            deadline = page.evaluate("Date.now()") + 8000
            while abs(room.app.position - DURATION * 0.5) > 2 and page.evaluate("Date.now()") < deadline:
                page.wait_for_timeout(100)
            assert abs(room.app.position - DURATION * 0.5) <= 2, room.app.position
            assert room.app.now_playing == RELEASE and room.app.state == "PLAYING"
            ann.assert_clean()
    finally:
        room.close()
