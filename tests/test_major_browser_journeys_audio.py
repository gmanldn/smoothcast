"""Audio pane master volume in a real headless browser (#6547).

Production room page against the journey host; no receiver or real media. The host's stored
volume is asserted next to the DOM, and every journey ends with the console-error guard.
"""
from __future__ import annotations

import time

import pytest

from browser_journeys import OPT_IN, SKIP_REASON, Guest, Room, chromium, wait_until
from portal_errors import PortalRequestError

pytestmark = [pytest.mark.e2e, pytest.mark.major_browser,
              pytest.mark.skipif(not OPT_IN, reason=SKIP_REASON)]

SONGS = ["/private/audio/song0.mp3"]
VOLUME = "() => ({text: document.getElementById('audioVolumeText').textContent.trim(), slider: document.getElementById('audioVolume').value})"


# The name predates #9361 and is kept for test retention: mute is now offered, track switch is not.
def test_idle_audio_pane_shows_host_volume_and_offers_no_mute_or_track_switch():
    room = Room(SONGS)
    try:
        with chromium() as browser:
            guest = Guest(browser, room, "Ann", (1280, 900))
            guest.open("audioPanel")
            page = guest.page
            assert page.locator("#audioHeading").inner_text() == "Audio"
            # #9361: the TV's own mute needs nothing playing.
            page.wait_for_function("() => !document.getElementById('audioMute').disabled")
            page.wait_for_function("() => document.getElementById('audioVolumeText').textContent.trim() === '40%'")
            assert page.locator("#audioTrack").is_disabled()
            assert room.app.now_playing is None and room.app.volume == 40
            assert not {"volume", "mute"} & set(room.app.actions)  # merely opening the pane never sends a command
            page.locator("#audioMute").click()
            wait_until(lambda: room.app.muted, "idle mute reaches the host", pump=page)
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


SETTLED = """() => { const c = document.getElementById('hostSettingsControls');
  return c && !c.hidden && !c.querySelector('[id^=hostSetting-]:disabled'); }"""


def test_guest_sees_the_computer_only_note_and_no_shaping_controls():
    """Until the computer has sent the sound settings, a guest gets the note, not dead controls."""
    room = Room(SONGS)
    answer = room.server.dispatch

    def unavailable(action, payload):
        if action == "settings_shared_read":
            raise PortalRequestError(503, "Shared settings are unavailable")
        return answer(action, payload)

    try:
        with chromium() as browser:
            room.server.is_host_client = lambda client: False
            room.server.dispatch = unavailable
            guest = Guest(browser, room, "Guest", (1280, 900))
            guest.open("audioPanel")
            page = guest.page
            # A guest's readout also names the guest volume cap (#9668).
            page.wait_for_function("() => document.getElementById('audioVolumeText').textContent.trim()"
                                   " === '40% (guest limit 60%)'")
            assert page.locator("#audioShapingGuest").is_visible()
            assert page.locator("#audioShaping").is_hidden() and page.locator("#audioShapingRest").is_hidden()
            assert "settings_update" not in room.app.actions and not guest.errors
    finally:
        room.close()


def test_guest_shapes_the_sound_and_still_cannot_change_anything_else():
    room = Room(SONGS)
    try:
        with chromium() as browser:
            room.server.is_host_client = lambda client: False
            guest = Guest(browser, room, "Guest", (1280, 900))
            guest.open("audioPanel")
            page = guest.page
            page.wait_for_function("() => !document.getElementById('audioShaping').hidden", timeout=10000)
            assert page.locator("#audioShapingGuest").is_hidden()
            assert page.locator("#hostSettingsControls").is_hidden()

            def change(key, value):
                page.evaluate("""([key, value]) => { const n = document.getElementById('hostSetting-' + key);
                  if (n.type === 'checkbox') n.checked = value; else n.value = value;
                  n.dispatchEvent(new Event('change', {bubbles: true})); }""", [key, value])
                wait_until(lambda: room.app.settings[key] == (float(value) if key == "audio_sync_ms" else value),
                           f"guest {key} edit reaches the host store", pump=page)

            select = page.locator("#audioSetting-audio")
            before = room.app.settings["audio"]
            other = next(o for o in select.locator("option").evaluate_all("els => els.map(e => e.value)") if o != before)
            select.select_option(other)
            wait_until(lambda: room.app.settings["audio"] == other, "host store takes the guest's edit", pump=page)
            change("eq_bypass", True)
            change("audio_sync_ms", "150")
            change("compressor_preset", "custom")

            guest.assert_clean()

            # Everything else stays host-only, even with the guest's own valid token.
            autonext = room.app.settings["autonext"]
            status = page.evaluate("""async value => (await fetch('/api/settings', {method: 'POST',
              credentials: 'same-origin', headers: {...clientHeaders, 'Content-Type': 'application/json',
              'X-CSRF-Token': csrf}, body: JSON.stringify({key: 'autonext', value})})).status""", not autonext)
            assert status == 403 and room.app.settings["autonext"] is autonext
    finally:
        room.close()


def test_host_gets_shaping_controls_and_an_edit_lands_in_the_host_store():
    room = Room(SONGS)
    try:
        with chromium() as browser:
            room.server.is_host_client = lambda client: True  # the role is fixed at login
            host = Guest(browser, room, "Host", (1280, 900))
            host.open("advancedPanel")
            host.page.wait_for_function(SETTLED, timeout=20000)
            host.open("audioPanel")
            page = host.page
            page.wait_for_function("() => !document.getElementById('audioShaping').hidden", timeout=10000)
            assert page.locator("#audioShapingGuest").is_hidden()
            select = page.locator("#audioSetting-audio")
            before = room.app.settings["audio"]
            other = next(o for o in select.locator("option").evaluate_all("els => els.map(e => e.value)") if o != before)
            select.select_option(other)
            wait_until(lambda: room.app.settings["audio"] == other, "host store takes the Audio edit", pump=page)
            host.assert_clean()
    finally:
        room.close()


def test_a_guests_sound_change_shows_on_the_hosts_open_page_and_spares_the_control_in_hand():
    """#10336: no reload; a half-typed value stays until the host lets go of it."""
    room = Room(SONGS)
    shown = "([id, want]) => document.getElementById(id).value === want"
    try:
        with chromium() as browser:
            room.server.is_host_client = lambda client: True  # the role is fixed at login
            host = Guest(browser, room, "Host", (1280, 900))
            host.open("advancedPanel")
            host.page.wait_for_function(SETTLED, timeout=20000)
            host.open("audioPanel")
            room.server.is_host_client = lambda client: False
            guest = Guest(browser, room, "Guest", (1280, 900))
            guest.open("audioPanel")
            for page in (host.page, guest.page):
                page.wait_for_function("() => !document.getElementById('audioShaping').hidden", timeout=10000)

            def change(page, key, value):
                started = time.monotonic()
                page.evaluate("""([key, value]) => { const n = document.getElementById('hostSetting-' + key);
                  n.value = value; n.dispatchEvent(new Event('change', {bubbles: true})); }""", [key, value])
                wait_until(lambda: str(room.app.settings[key]) == value, f"{key} reaches the host store", pump=page)
                return started

            def change_and_wait(source_page, key, value, target_page, target_id, expected):
                started = change(source_page, key, value)
                target_page.wait_for_function(shown, arg=[target_id, expected], timeout=1000)
                elapsed = time.monotonic() - started
                assert elapsed <= 1.0, f"{target_id} took {elapsed:.3f}s to reflect {key}"

            bands = "highpass 80 0 0.7 on | peak 1000 4 1 on | peak 2500 0 1 on | peak 4000 0 1 on | peak 8000 0 1 on | highshelf 9000 0 0.7 on"
            change_and_wait(guest.page, "eq_bands", bands, host.page, "hostSetting-eq_bands", bands)
            change_and_wait(
                guest.page, "compressor_preset", "custom", host.page, "audioSetting-compressor_preset", "custom")

            # The other way, with the guest part-way through typing in another sound control.
            guest.page.evaluate("""() => { const n = document.getElementById('hostSetting-language_overrides');
              n.value = 'half ty'; n.dispatchEvent(new Event('input', {bubbles: true})); }""")
            change(host.page, "language_overrides", "some show: audio=fra")
            change_and_wait(
                host.page, "compressor_preset", "warm", guest.page, "hostSetting-compressor_preset", "warm")
            assert guest.page.evaluate("document.getElementById('hostSetting-language_overrides').value") == "half ty"
            guest.page.evaluate("""() => document.getElementById('hostSetting-language_overrides')
              .dispatchEvent(new Event('focusout', {bubbles: true}))""")
            guest.page.wait_for_function(
                "() => document.getElementById('hostSetting-language_overrides').value.includes('audio=fra')", timeout=5000)
            host.assert_clean()
            guest.assert_clean()
    finally:
        room.close()


def test_the_host_sees_who_changed_the_sound_once():
    """#10302: one guest working one control is one line, with the guest's name and the final value."""
    room = Room(SONGS)
    lines = "() => [...document.querySelectorAll('#activity .ev span')].map(e => e.textContent).filter(t => t.includes('Bass'))"
    try:
        with chromium() as browser:
            room.server.is_host_client = lambda client: True  # the role is fixed at login
            host = Guest(browser, room, "Host", (1280, 900))
            host.open("peoplePanel")
            room.server.is_host_client = lambda client: False
            guest = Guest(browser, room, "Sam", (1280, 900))
            guest.open("audioPanel")
            page = guest.page
            page.wait_for_function("() => !document.getElementById('audioShaping').hidden", timeout=10000)
            for value in (1, 2):
                page.evaluate("""value => { const n = document.getElementById('hostSetting-strip_bass');
                  n.value = value; n.dispatchEvent(new Event('change', {bubbles: true})); }""", str(value))
                wait_until(lambda: room.app.settings["strip_bass"] == value, "Bass reaches the host store", pump=page)
                page.wait_for_function("() => !document.getElementById('hostSetting-strip_bass').disabled")
            host.page.wait_for_function(f"() => ({lines})().includes('Sam set Bass to +2 dB')", timeout=5000)
            assert host.page.evaluate(lines) == ["Sam set Bass to +2 dB"]
            host.assert_clean()
            guest.assert_clean()
    finally:
        room.close()


def test_unreported_receiver_volume_reads_unavailable_not_zero():
    room = Room(SONGS)
    try:
        room.app.volume = None  # the receiver reports no volume
        with chromium() as browser:
            guest = Guest(browser, room, "Ann", (1280, 900))
            guest.open("audioPanel")
            page = guest.page
            page.wait_for_function(
                "() => document.getElementById('audioVolumeText').textContent.trim() === 'Volume unavailable'")
            assert page.locator("#audioVolume").is_disabled()
            assert "volume" not in room.app.actions
            guest.assert_clean()
    finally:
        room.close()


def test_mute_and_soundtrack_choices_reach_the_receiving_room_without_errors():
    room = Room(SONGS)
    room.app.now_playing, room.app.state = SONGS[0], "PLAYING"
    room.app.audio_tracks = [
        {"id": "t0123456789ab", "label": "English · AAC", "available": True, "reason": ""},
        {"id": "tabcdef123456", "label": "Commentary · AAC", "available": True, "reason": ""},
    ]
    room.app.can_select_audio_track = True
    try:
        with chromium() as browser:
            guest = Guest(browser, room, "Ann", (1280, 900))
            guest.open("audioPanel")
            page = guest.page
            page.wait_for_function("() => !document.getElementById('audioMute').disabled")
            page.wait_for_function("() => !document.getElementById('audioTrack').disabled")

            page.locator("#audioMute").click()
            wait_until(lambda: room.app.muted, "mute reaches the receiving room", pump=page)
            # The page drops a second command while the first is in flight (busy); a person
            # picks the soundtrack after the mute settles, so the journey does too.
            page.wait_for_function("() => !busy")
            page.locator("#audioTrack").select_option("tabcdef123456")
            wait_until(lambda: room.app.selected_audio_track == "tabcdef123456",
                       "soundtrack choice reaches the receiving room", pump=page)
            guest.assert_clean()
    finally:
        room.close()
