"""Audio pane master volume in a real headless browser (#6547).

Production room page against the journey host; no receiver or real media. The host's stored
volume is asserted next to the DOM, and every journey ends with the console-error guard.
"""
from __future__ import annotations

import pytest

from browser_journeys import OPT_IN, SKIP_REASON, Guest, Room, chromium, wait_until

pytestmark = [pytest.mark.e2e, pytest.mark.major_browser,
              pytest.mark.skipif(not OPT_IN, reason=SKIP_REASON)]

SONGS = ["/private/audio/song0.mp3"]
VOLUME = "() => ({text: document.getElementById('audioVolumeText').textContent.trim(), slider: document.getElementById('audioVolume').value})"


def test_idle_audio_pane_shows_host_volume_and_offers_no_mute_or_track_switch():
    room = Room(SONGS)
    try:
        with chromium() as browser:
            guest = Guest(browser, room, "Ann", (1280, 900))
            guest.open("audioPanel")
            page = guest.page
            assert page.locator("#audioHeading").inner_text() == "Audio"
            assert page.locator("#audioMute").is_disabled()
            page.wait_for_function("() => document.getElementById('audioVolumeText').textContent.trim() === '40%'")
            assert page.locator("#audioTrack").is_disabled()
            assert room.app.now_playing is None and room.app.volume == 40
            assert "volume" not in room.app.actions  # merely opening the pane never sends a command
            guest.assert_clean()
    finally:
        room.close()


def test_volume_keys_reach_the_host_and_the_readout_follows_when_playing():
    room = Room(SONGS)
    try:
        with chromium() as browser:
            guest = Guest(browser, room, "Ann", (1280, 900))
            guest.open("audioPanel")
            page = guest.page
            room.app.now_playing, room.app.state = SONGS[0], "PLAYING"
            room.app._changed()
            page.wait_for_function("() => !document.getElementById('audioMute').disabled", timeout=10000)
            start = room.app.volume
            page.locator("#audioVolume").focus()
            page.keyboard.press("ArrowLeft")
            page.keyboard.press("ArrowLeft")
            page.wait_for_function(f"() => document.getElementById('audioVolumeText').textContent.trim() === '{start - 2}%'",
                                   timeout=10000)
            wait_until(lambda: room.app.volume == start - 2, "host volume follows the slider", pump=page)
            assert page.evaluate(VOLUME) == {"text": f"{start - 2}%", "slider": str(start - 2)}
            page.keyboard.press("Home")
            page.wait_for_function("() => document.getElementById('audioVolumeText').textContent.trim() === '0%'",
                                   timeout=10000)
            wait_until(lambda: room.app.volume == 0, "host volume reaches 0", pump=page)
            guest.assert_clean()
    finally:
        room.close()


def test_idle_volume_slider_reaches_the_host_without_an_error():
    """Production lets an online receiver's volume change with nothing playing (#6547)."""
    room = Room(SONGS)
    try:
        with chromium() as browser:
            guest = Guest(browser, room, "Ann", (1280, 900))
            guest.open("audioPanel")
            page = guest.page
            page.wait_for_function("() => document.getElementById('audioVolumeText').textContent.trim() === '40%'")
            assert page.locator("#audioVolume").is_enabled()
            page.locator("#audioVolume").focus()
            page.keyboard.press("ArrowLeft")
            wait_until(lambda: room.app.volume == 39, "idle host volume follows the slider", pump=page)
            assert room.app.now_playing is None
            page.wait_for_function("() => document.getElementById('audioVolumeText').textContent.trim() === '39%'",
                                   timeout=10000)
            guest.assert_clean()
    finally:
        room.close()
