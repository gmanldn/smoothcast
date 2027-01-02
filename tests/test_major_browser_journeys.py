"""MAJOR-release user journeys in a real headless browser (#2354).

Each journey drives the production room page like a person would and asserts
both sides: what the host did, and that every open page converged on it. Run
them through ``scripts/ci/major_browser_smoke.py``; it fails closed on skips.
"""
from __future__ import annotations

import pathlib
from types import SimpleNamespace
from unittest import mock

import pytest

from browser_journeys import OPT_IN, SKIP_REASON, Guest, Room, chromium, shown, wait_until

pytestmark = [pytest.mark.e2e, pytest.mark.major_browser,
              pytest.mark.skipif(not OPT_IN, reason=SKIP_REASON)]

TRACKS = [f"/private/major-journey/track{i}.mp3" for i in range(5)]


def _titles(page) -> list[str]:
    return page.evaluate("[...document.querySelectorAll('#queue .queue-item strong')]"
                         ".map(e => e.textContent.trim())")


def _names(paths: list[str]) -> list[str]:
    return [path.rsplit("/", 1)[-1] for path in paths]


def _state_shows(guest: Guest, text: str) -> None:
    guest.page.locator("#state").filter(has_text=text).wait_for(timeout=8000)


_JUMP_LINK = ("anchor => { const a = [...document.querySelectorAll('#settingsJump a')]"
              ".find(el => el.hash === '#' + anchor); return a; }")


def _settings_link(page, anchor: str):
    """The Settings jump link for *anchor* once its section has host data (#4676)."""
    page.locator("#settingsJump a[data-settings-jump]").first.wait_for(state="attached")
    # The page hides the link to any section whose host data has not loaded yet
    # (portal_page_js show()): a hidden link cannot be clicked and select_option on a
    # hidden option is a silent no-op. Wait for it to become available so a control
    # that has not loaded yet cannot look "hidden" under qualification load.
    page.wait_for_function(f"anchor => {{ const a = ({_JUMP_LINK})(anchor); return !!a && !a.hidden; }}",
                           arg=anchor, timeout=20000)
    return page.locator(f'#settingsJump a[href="#{anchor}"]')


def _open_settings_section(page, anchor: str = "settings-playback") -> None:
    """Grouped Settings shows one section at a time (#3148), so navigate the real
    control (narrow-screen selector, else the jump link) before touching a control
    that would otherwise sit in a hidden section, then wait until that section is the
    one shown so the caller's first inner-control probe sees a visible pane."""
    link = _settings_link(page, anchor)
    picker = page.locator("#settingsGroupSelect")
    if picker.is_visible():
        picker.select_option(anchor)
    else:
        link.click()
    page.wait_for_function(
        f"anchor => {{ const a = ({_JUMP_LINK})(anchor);"
        " return !!a && !a.hidden && a.getAttribute('aria-current') === 'true'; }",
        arg=anchor, timeout=20000)


def test_declined_receiver_confirmation_does_not_start_playback():
    room = Room(TRACKS[:2])
    try:
        with chromium() as browser:
            ann = Guest(browser, room, "Ann", (1280, 900))
            ann.device_confirm = False
            ann.open("queuePanel")
            ann.page.get_by_role("button", name=f"Play {shown(TRACKS[0])} now").click()
            ann.page.locator("#errorDash").filter(has_text="Device playback not requested.").wait_for()
            assert len(ann.confirmations) == 1
            assert "upload_target" in room.app.actions
            assert "queue_play" not in room.app.actions
            assert room.app.now_playing is None
            ann.assert_clean()
    finally:
        room.close()


def test_play_from_up_next_then_pause_seek_and_stop_reach_the_host():
    room = Room(TRACKS[:3])
    try:
        with chromium() as browser:
            ann = Guest(browser, room, "Ann", (1280, 900))
            ann.open("queuePanel")
            ann.page.get_by_role("button", name=f"Play {shown(TRACKS[1])} now").click()
            wait_until(lambda: room.app.now_playing == TRACKS[1], "the host to start track1", pump=ann.page)
            ann.open("homePanel")
            ann.page.locator("#title").filter(has_text="track1.mp3").wait_for(timeout=8000)
            _state_shows(ann, "Playing")

            toggle = ann.page.locator('#playback [data-action="play_pause"]')
            toggle.filter(has_text="Pause").wait_for(timeout=8000)
            toggle.click()
            wait_until(lambda: room.app.state == "PAUSED", "the host to pause", pump=ann.page)
            _state_shows(ann, "Paused")
            toggle.filter(has_text="Resume").wait_for(timeout=8000)

            ann.page.locator("#npFine > summary").click()
            forward = ann.page.locator("#seekForwardTen")
            forward.wait_for(state="visible")
            wait_until(forward.is_enabled, "+10 s to enable for a seekable session", pump=ann.page)
            forward.click()
            wait_until(lambda: room.app.position == 10.0, "a +10 s seek on the host", pump=ann.page)

            seek = ann.page.locator("#seek")
            seek.wait_for(state="visible")
            seek.evaluate("(el) => { el.value = '300'; el.dispatchEvent(new Event('input', {bubbles: true}));"
                          " el.dispatchEvent(new Event('change', {bubbles: true})); }")
            wait_until(lambda: abs(room.app.position - 300.0) < 1.0, "a slider seek to 5:00", pump=ann.page)

            ann.page.get_by_role("button", name="Stop", exact=True).click()
            wait_until(lambda: room.app.state == "STOPPED" and room.app.now_playing is None,
                       "the host to stop", pump=ann.page)
            ann.page.locator("#title").filter(has_text="Nothing playing").wait_for(timeout=8000)
            assert room.app.queue == TRACKS[:3], "transport must not edit Up Next"
            ann.assert_clean()
    finally:
        room.close()


def test_browser_reload_and_disconnect_preserve_playback_and_queue():
    paths = TRACKS[:3]
    room = Room(paths)
    try:
        with chromium() as browser:
            guest = Guest(browser, room, "Ann", (1280, 900))
            guest.open("queuePanel")
            guest.page.get_by_role("button", name=f"Play {shown(TRACKS[1])} now").click()
            wait_until(lambda: room.app.now_playing == paths[1], "the host to start track1")
            guest.open("homePanel")
            _state_shows(guest, "Playing")
            before = room.app.status()
            action_count = len(room.app.actions)

            guest.page.reload(wait_until="domcontentloaded")
            guest.open("homePanel")
            guest.page.locator("#title").filter(has_text="track1.mp3").wait_for()
            _state_shows(guest, "Playing")
            guest.assert_clean()
            guest.context.close()

            replacement = Guest(browser, room, "Ben", (390, 844))
            replacement.open("homePanel")
            replacement.page.locator("#title").filter(has_text="track1.mp3").wait_for()
            _state_shows(replacement, "Playing")
            after = room.app.status()
            for key in ("session_id", "revision", "queue_revision"):
                assert after[key] == before[key], key
            assert room.app.now_playing == paths[1]
            assert room.app.queue == paths
            assert set(room.app.actions[action_count:]) <= {"settings_read", "host_playback", "host_folders"}

            replacement.page.get_by_role("button", name="Stop", exact=True).click()
            wait_until(lambda: room.app.state == "STOPPED", "the new guest to stop playback")
            replacement.assert_clean()
    finally:
        room.close()


def test_two_guests_edit_up_next_and_both_converge_on_the_host_order():
    room = Room(TRACKS)
    try:
        with chromium() as browser:
            ann = Guest(browser, room, "Ann", (390, 844))
            ben = Guest(browser, room, "Ben", (1280, 900))
            for guest in (ann, ben):
                guest.open("queuePanel")
                guest.page.locator("#queue .queue-item").nth(4).wait_for()

            ann.page.get_by_role("button", name=f"Move {shown(TRACKS[1])} later in Up Next").click()
            expected = _names([TRACKS[0], TRACKS[2], TRACKS[1], TRACKS[3], TRACKS[4]])
            wait_until(lambda: _names(room.app.queue) == expected, "the host to apply the move")
            for guest in (ann, ben):
                guest.page.wait_for_function("(want) => JSON.stringify([...document.querySelectorAll("
                                             "'#queue .queue-item strong')].map(e => e.textContent.trim()))"
                                             " === JSON.stringify(want)", arg=[shown(n) for n in expected], timeout=8000)

            ben.page.get_by_role("button", name=f"Remove {shown(TRACKS[3])} from Up Next").click()
            expected.remove("track3.mp3")
            wait_until(lambda: _names(room.app.queue) == expected, "the host to apply the removal")
            for guest in (ann, ben):
                guest.page.wait_for_function("(n) => document.querySelectorAll('#queue .queue-item')"
                                             ".length === n", arg=len(expected), timeout=8000)
                assert _titles(guest.page) == [shown(n) for n in expected]
            assert room.app.now_playing is None, "queue edits must not start playback"
            ann.assert_clean()
            ben.assert_clean()
    finally:
        room.close()


def test_clear_up_next_keeps_current_playback_and_every_guest_converges():
    room = Room(TRACKS[:4])
    try:
        with chromium() as browser:
            ann = Guest(browser, room, "Ann", (1280, 900))
            ben = Guest(browser, room, "Ben", (390, 844))
            for guest in (ann, ben):
                guest.clear_confirm = True
                guest.open("queuePanel")
                guest.page.locator("#queue .queue-item").nth(3).wait_for()
            ann.page.get_by_role("button", name=f"Play {shown(TRACKS[0])} now").click()
            wait_until(lambda: room.app.now_playing == TRACKS[0], "the host to start track0")

            clear = ann.page.locator("#clearQueue")
            wait_until(clear.is_enabled, "Clear Up Next to enable")
            clear.click()
            wait_until(lambda: room.app.queue == [TRACKS[0]], "the host to drop waiting items")
            for guest in (ann, ben):
                guest.page.wait_for_function("(gone) => !document.querySelector('#queue')"
                                             ".textContent.includes(gone)", arg=shown(TRACKS[1]), timeout=8000)
                # The pinned Now Playing row carries the host status title (raw here); Up Next rows the cleaned one.
                assert set(_titles(guest.page)) <= {_names(TRACKS[:1])[0], shown(TRACKS[0])}, _titles(guest.page)
            assert room.app.now_playing == TRACKS[0] and room.app.state == "PLAYING", \
                "clearing Up Next must not stop current playback"
            ann.assert_clean()
            ben.assert_clean()
    finally:
        room.close()


def test_next_and_previous_move_the_host_and_every_guest_follows():
    room = Room(TRACKS[:3])
    try:
        with chromium() as browser:
            ann = Guest(browser, room, "Ann", (1280, 900))
            ben = Guest(browser, room, "Ben", (390, 844))
            ann.open("queuePanel")
            ann.page.get_by_role("button", name=f"Play {shown(TRACKS[0])} now").click()
            wait_until(lambda: room.app.now_playing == TRACKS[0], "the host to start track0")
            for guest in (ann, ben):
                guest.open("homePanel")
                guest.page.locator("#title").filter(has_text="track0.mp3").wait_for(timeout=8000)

            ann.page.locator('#playback [data-action="next"]').click()
            wait_until(lambda: room.app.now_playing == TRACKS[1], "the host to skip to track1")
            for guest in (ann, ben):
                guest.page.locator("#title").filter(has_text="track1.mp3").wait_for(timeout=8000)

            ben.page.locator('#playback [data-action="previous"]').click()
            wait_until(lambda: room.app.now_playing == TRACKS[0], "the host to go back to track0")
            for guest in (ann, ben):
                guest.page.locator("#title").filter(has_text="track0.mp3").wait_for(timeout=8000)
            assert room.app.state == "PLAYING"
            ann.assert_clean()
            ben.assert_clean()
    finally:
        room.close()


def test_volume_change_reaches_the_host_and_every_guest_shows_it():
    room = Room(TRACKS[:2])
    try:
        with chromium() as browser:
            ann = Guest(browser, room, "Ann", (1280, 900))
            ben = Guest(browser, room, "Ben", (390, 844))
            ann.open("queuePanel")
            ann.page.get_by_role("button", name=f"Play {shown(TRACKS[0])} now").click()
            wait_until(lambda: room.app.now_playing == TRACKS[0], "the host to start track0", pump=ann.page)
            for guest in (ann, ben):
                guest.open("homePanel")
                wait_until(guest.page.locator("#volume").is_enabled, "volume to enable", pump=ann.page)

            ann.page.locator("#volume").evaluate(
                "(el) => { el.value = '73'; el.dispatchEvent(new Event('input', {bubbles: true}));"
                " el.dispatchEvent(new Event('change', {bubbles: true})); }")
            wait_until(lambda: room.app.volume == 73, "the host to store volume 73", pump=ann.page)
            for guest in (ann, ben):
                guest.page.locator("#volumeText").filter(has_text="73%").wait_for(timeout=8000)
            assert room.app.now_playing == TRACKS[0] and room.app.state == "PLAYING", \
                "volume must not interrupt playback"
            ann.assert_clean()
            ben.assert_clean()
    finally:
        room.close()


def test_a_second_guest_pauses_seeks_back_and_stops_and_the_first_guest_follows():
    room = Room(TRACKS[:2])
    try:
        with chromium() as browser:
            ann = Guest(browser, room, "Ann", (1280, 900))
            ben = Guest(browser, room, "Ben", (390, 844))
            ann.open("queuePanel")
            ann.page.get_by_role("button", name=f"Play {shown(TRACKS[0])} now").click()
            wait_until(lambda: room.app.now_playing == TRACKS[0], "the host to start track0", pump=ann.page)
            for guest in (ann, ben):
                guest.open("homePanel")
                guest.page.locator("#title").filter(has_text="track0.mp3").wait_for(timeout=8000)
            ben.page.locator("#npFine > summary").click()
            back = ben.page.locator("#seekBackTen")
            wait_until(back.is_enabled, "-10 s to enable", pump=ann.page)

            ben.page.locator('#playback [data-action="play_pause"]').click()
            wait_until(lambda: room.app.state == "PAUSED", "the host to pause", pump=ann.page)
            _state_shows(ann, "Paused")

            ben.page.locator("#seek").evaluate(
                "(el) => { el.value = '300'; el.dispatchEvent(new Event('input', {bubbles: true}));"
                " el.dispatchEvent(new Event('change', {bubbles: true})); }")
            wait_until(lambda: abs(room.app.position - 300.0) < 1.0, "a slider seek to 5:00", pump=ann.page)
            back.click()
            wait_until(lambda: abs(room.app.position - 290.0) < 1.5, "a -10 s seek on the host", pump=ann.page)

            ben.page.get_by_role("button", name="Stop", exact=True).click()
            wait_until(lambda: room.app.now_playing is None and room.app.state == "STOPPED",
                       "the host to stop", pump=ann.page)
            ann.page.locator("#title").filter(has_text="Nothing playing").wait_for(timeout=8000)
            assert room.app.queue == TRACKS[:2], "transport must not edit Up Next"
            ann.assert_clean()
            ben.assert_clean()
    finally:
        room.close()


def test_renaming_yourself_in_settings_shows_the_new_name_to_other_guests():
    room = Room(TRACKS[:1])
    try:
        with chromium() as browser:
            ann = Guest(browser, room, "Ann", (1280, 900))
            ben = Guest(browser, room, "Ben", (390, 844))
            ben.open("peoplePanel")
            ben.page.locator("#people").filter(has_text="Ann").wait_for(timeout=8000)

            ann.open("advancedPanel")
            ann.page.locator("#displayName").fill("Annabel")
            ann.page.locator("#saveDisplayName").click()
            ann.page.locator("#profileStatus").filter(has_text="Display name updated").wait_for(timeout=8000)
            ben.page.locator("#people").filter(has_text="Annabel").wait_for(timeout=8000)

            ann.page.reload(wait_until="domcontentloaded")
            ann.page.locator("#playbackHeading").wait_for(state="attached")
            ann.open("advancedPanel")
            wait_until(lambda: ann.page.locator("#displayName").input_value() == "Annabel",
                       "the renamed profile to survive a reload")
            ann.assert_clean()
            ben.assert_clean()
    finally:
        room.close()


def test_host_setting_saves_to_the_host_and_survives_a_reload():
    room = Room(TRACKS[:1])
    try:
        with chromium() as browser:
            host = Guest(browser, room, "Host", (1280, 900))
            host.open("advancedPanel")
            _open_settings_section(host.page)
            box = host.page.locator("#hostSetting-auto_crop")
            box.wait_for(state="attached")
            wait_until(box.is_enabled, "host settings to load")
            before = room.app.settings["auto_crop"]
            assert box.is_checked() is before
            box.set_checked(not before)
            wait_until(lambda: room.app.settings["auto_crop"] is (not before),
                       "the host to store auto_crop")
            host.page.locator("#hostSettingsStatus").filter(has_text="Saved").wait_for(timeout=8000)

            host.page.reload(wait_until="domcontentloaded")
            host.page.locator("#playbackHeading").wait_for(state="attached")
            host.open("advancedPanel")
            wait_until(lambda: host.page.locator("#hostSetting-auto_crop").is_enabled(),
                       "host settings to reload")
            assert host.page.locator("#hostSetting-auto_crop").is_checked() is (not before)
            host.assert_clean()
    finally:
        room.close()


def test_settings_and_profile_edits_mid_playback_leave_playback_and_queue_alone():
    """Cross-pane (#5914): while a track plays, one guest saves a host setting in Settings and
    another renames themself in People; Live and Up Next on both must keep the same playback,
    position and queue, and the host must see no transport or queue command."""
    room = Room(TRACKS)
    try:
        room.app.now_playing, room.app.state, room.app.position = TRACKS[0], "PLAYING", 77.0
        room.app._changed()
        with chromium() as browser:
            host = Guest(browser, room, "Host", (1280, 900))
            peer = Guest(browser, room, "Peer", (390, 844))
            peer.open("peoplePanel")
            peer.page.locator("#people").filter(has_text="Host").wait_for(timeout=8000)
            cursor = len(room.app.actions)

            host.open("advancedPanel")
            _open_settings_section(host.page)
            box = host.page.locator("#hostSetting-auto_crop")
            box.wait_for(state="attached")
            wait_until(box.is_enabled, "host settings to load")
            before = room.app.settings["auto_crop"]
            box.set_checked(not before)
            wait_until(lambda: room.app.settings["auto_crop"] is (not before),
                       "the host to store auto_crop")

            peer.open("advancedPanel")
            peer.page.locator("#displayName").fill("Peer renamed")
            peer.page.locator("#saveDisplayName").click()
            peer.page.locator("#profileStatus").filter(has_text="Display name updated").wait_for(timeout=8000)
            host.open("peoplePanel")
            host.page.locator("#people").filter(has_text="Peer renamed").wait_for(timeout=8000)

            for guest in (host, peer):
                guest.open("homePanel")
                guest.page.locator("#state").filter(has_text="Playing").wait_for(timeout=8000)
                guest.page.locator("#title").filter(has_text="track0.mp3").wait_for()
                guest.open("queuePanel")
                for track in TRACKS:
                    guest.page.locator("#queue").filter(has_text=shown(track)).wait_for(timeout=8000)
                guest.assert_clean()
            assert room.app.now_playing == TRACKS[0] and room.app.state == "PLAYING"
            assert room.app.position == 77.0 and room.app.queue == TRACKS
            assert set(room.app.actions[cursor:]) <= {
                "settings_read", "settings_update", "host_playback", "host_folders",
                "host_receivers", "upload_target"}, room.app.actions[cursor:]
    finally:
        room.close()


@pytest.mark.parametrize("width", [320, 390, 1440])
def test_every_pane_fits_the_viewport_and_names_its_controls(width):
    room = Room(TRACKS)
    try:
        with chromium() as browser:
            guest = Guest(browser, room, "Viewer", (width, 800))
            panels = guest.page.evaluate(
                "[...document.querySelectorAll('nav a[href^=\"#\"]')].map(a => a.getAttribute('href').slice(1))")
            assert len(panels) >= 6, panels
            problems = []
            for panel in panels:
                guest.open(panel)
                wide, inner = guest.page.evaluate(
                    "[document.documentElement.scrollWidth, innerWidth]")
                if wide > inner:
                    problems.append(f"{panel}: {wide}px wide in a {inner}px viewport")
                unnamed = guest.page.evaluate(f"""[...document.querySelectorAll('#{panel} button')]
                    .filter(b => b.offsetParent !== null)
                    .filter(b => !(b.getAttribute('aria-label') || b.getAttribute('title')
                                   || b.textContent).trim()).length""")
                if unnamed:
                    problems.append(f"{panel}: {unnamed} visible unnamed button(s)")
            assert not problems, problems
            guest.assert_clean()
    finally:
        room.close()


def test_guest_upload_to_up_next_reaches_the_host_and_every_guest():
    room = Room(TRACKS[:1])
    audio = SimpleNamespace(has_video=False, audio_streams=[object()], is_audio_only=True, duration=1.0)
    song = pathlib.Path(room.scratch) / "guest-song.mp3"
    song.write_bytes(b"abcdef" * 100)
    try:
        with chromium() as browser, mock.patch("streamer.ffprobe", return_value=audio):
            ann = Guest(browser, room, "Ann", (1280, 900))
            ben = Guest(browser, room, "Ben", (390, 844))
            ben.open("queuePanel")
            from playwright.sync_api import expect
            card = ann.page.locator("#playback #quickCastCard")
            expect(card).to_have_count(1)
            expect(ann.page.locator("#playback #homeActions")).to_have_count(1)
            assert card.evaluate("(e) => getComputedStyle(e).borderLeftWidth === '0px'")
            for size in ((390, 844), (1280, 900)):
                ann.page.set_viewport_size({"width": size[0], "height": size[1]})
                for ident in ("uploadCastNow", "homeChooseScreen", "homeAddToggle", "identifyExternal"):
                    control = card.locator("#" + ident)
                    expect(control).to_be_visible()
                    assert control.bounding_box()["height"] >= 44
                    assert control.get_attribute("title")
                assert ann.page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth + 1")
            expect(ann.page.locator("#playback #volume")).to_be_visible()
            expect(card.get_by_role("button", name="Add to Up Next", exact=True)).to_have_count(1)
            expect(card.get_by_role("button", name="Add", exact=True)).to_have_count(0)
            expect(card.locator("#quickQueueUpload")).to_have_count(0)
            add = card.get_by_role("button", name="Add to Up Next", exact=True)
            add.click()
            expect(ann.page.locator("#homeActions")).to_be_visible()
            expect(add).to_have_attribute("aria-expanded", "true")
            for option in ("#homeUpload", "#homeYoutube", "#homeMagnet", "#homeFind"):
                expect(ann.page.locator(option)).to_be_visible()
            ann.page.keyboard.press("Escape")
            expect(ann.page.locator("#homeActions")).to_be_hidden()
            expect(add).to_be_focused()
            add.click()
            # The press opens the file picker; the card stays folded until a file is chosen (#4995, #10048).
            with ann.page.expect_file_chooser() as chosen:
                ann.page.locator("#homeUpload").click()
            expect(ann.page.locator("#uploadQueue")).to_be_checked()
            expect(ann.page.locator("#uploadCard")).to_have_attribute("data-review", "idle")
            chosen.value.set_files(str(song))
            expect(ann.page.locator("#uploadCard")).to_have_attribute("data-review", "active")
            ann.page.locator("#uploadCard").wait_for(state="visible")
            upload = ann.page.locator("#uploadButton")
            wait_until(upload.is_enabled, "Upload and add to enable", pump=ann.page)
            upload.click()
            wait_until(lambda: len(room.app.queue) == 2,
                       "the host to receive the upload in Up Next", timeout=20.0, pump=ann.page)
            assert room.app.queue[0] == TRACKS[0] and room.app.now_playing is None, \
                "a queue upload must append and must not start playback"
            ann.open("queuePanel")
            for guest in (ann, ben):
                guest.page.locator("#queue").filter(has_text=shown(str(song))).wait_for(timeout=10000)
            ann.assert_clean()
            ben.assert_clean()
    finally:
        room.close()


def test_searching_for_something_missing_says_so_and_clearing_resets_find():
    room = Room(TRACKS[:1])
    room.server.library_search_stream = lambda text, limit: iter(
        [("results", {"groups": [], "pending_origins": []}), ("done", {})])
    try:
        with chromium() as browser:
            ann = Guest(browser, room, "Ann", (390, 844))
            ann.open("findPanel")
            ann.page.locator("#findEmpty").wait_for(state="visible")
            ann.page.locator("#findInput").fill("zzz-no-such-title")
            ann.page.locator("#findSubmit").click()
            status = ann.page.locator("#findStatus")
            status.filter(has_text="No shared library matches").wait_for(timeout=8000)
            assert ann.page.locator("#findResults > *").count() == 0
            ann.page.locator("#findClear").click()
            ann.page.locator("#findEmpty").wait_for(state="visible")
            assert ann.page.locator("#findInput").input_value() == ""
            assert room.app.queue == TRACKS[:1], "searching must not edit Up Next"
            ann.assert_clean()
    finally:
        room.close()


def test_screens_pane_lists_a_connected_screen_and_returns_to_empty_when_it_leaves():
    room = Room(TRACKS[:2])
    shown: list[dict] = []
    room.server.screens.snapshot = lambda: list(shown)
    try:
        with chromium() as browser:
            ann = Guest(browser, room, "Ann", (1280, 900))
            ann.open("meshPanel")
            ann.page.evaluate("location.hash = '#screensPanel'")
            ann.page.wait_for_function("() => document.getElementById('dashboard').dataset.roomBlade === 'meshPanel'")
            assert ann.page.locator('#dashboard > nav a[href="#meshPanel"]').get_attribute("aria-current") == "page"
            ann.page.locator("#screensList .empty").wait_for(state="visible")
            shown.append({"id": "tv1", "name": "Lounge TV", "video": True, "ready": True,
                          "state": "idle", "item": None, "title": "", "duration": 0,
                          "position": 0, "mode": "direct", "error": ""})
            room.app._changed()
            ann.page.locator("#screensCount").filter(has_text="1 connected").wait_for(timeout=8000)
            row = ann.page.locator("#screensList li").filter(has_text="Lounge TV")
            row.wait_for(timeout=8000)
            assert row.locator("button[aria-label='Stop playback on Lounge TV']").is_disabled()
            shown.clear()
            ann.page.locator("#screensList .empty").wait_for(timeout=8000)
            assert ann.page.locator("#screensCount").inner_text().strip() == ""
            assert room.app.queue == TRACKS[:2], "browsing Screens must not edit Up Next"
            ann.assert_clean()
    finally:
        room.close()


def test_a_pane_that_is_only_passed_by_asks_the_room_for_nothing():
    room = Room(TRACKS[:2])
    asked: list[str] = []
    try:
        with chromium() as browser:
            ann = Guest(browser, room, "Ann", (1440, 900))
            ann.page.on("request", lambda sent: asked.extend(
                path for path in ("/api/survey", "/api/screens/quick-connect") if path in sent.url))
            ann.open("meshPanel")
            wait_until(lambda: set(asked) == {"/api/survey", "/api/screens/quick-connect"}, "an open pane to ask for both")
            ann.page.wait_for_function("() => document.querySelector('#roomSurvey .sv-body, #roomSurvey .sv-note, #roomSurvey .sv-group')")
            ann.open("queuePanel")
            asked.clear()
            ann.page.evaluate("""async () => {
                for (let i = 0; i < 12; i++) {
                    location.hash = i % 2 ? "queuePanel" : "meshPanel";
                    await new Promise(done => setTimeout(done, 60));
                }
            }""")
            ann.open("meshPanel")
            wait_until(lambda: set(asked) == {"/api/survey", "/api/screens/quick-connect"}, "a pane that stays open to ask")
            assert asked.count("/api/screens/quick-connect") == 1, asked
            assert asked.count("/api/survey") <= 2, asked  # the survey's own clock may have ticked meanwhile
            ann.assert_clean()
    finally:
        room.close()


def test_a_guest_signs_a_tv_in_with_the_code_it_shows_and_sees_no_form_while_tv_apps_are_off():
    import tv_apps_quickconnect
    codes = tv_apps_quickconnect.QuickConnect()
    room = Room(TRACKS[:2])
    asked: list[str] = []
    try:
        with chromium() as browser:
            ann = Guest(browser, room, "Ann", (390, 844))
            ann.page.on("request", lambda sent: asked.append(sent.url) if "quick-connect" in sent.url else None)
            ann.open("meshPanel")
            form = ann.page.locator("#tvCodeForm")
            ann.page.locator("#screensPanelHeading").scroll_into_view_if_needed()
            wait_until(lambda: len(asked) == 1, "the pane to ask once")
            assert form.is_hidden()

            room.server.tv_apps = SimpleNamespace(
                sessions=SimpleNamespace(quick_connect=codes), address_for=lambda _peer: "http://192.168.1.20:8096",
                empty=lambda: True)
            tv = codes.ask({"client": "Jellyfin", "device": "<b>Den</b>", "deviceid": "1", "version": "1", "token": ""}, "tv")
            ann.page.locator("#dashboard > nav a[href='#queuePanel']").click()
            ann.page.locator("#screensPanel").wait_for(state="hidden")
            assert len(asked) == 1, "switched off, it must not keep asking"
            ann.open("meshPanel")
            ann.page.locator("#screensPanelHeading").scroll_into_view_if_needed()
            ann.page.locator("#tvCodeWaiting").filter(has_text="<b>Den</b> (Jellyfin)").wait_for(timeout=8000)
            assert form.locator("#tvCodeAddress").inner_text().endswith("type http://192.168.1.20:8096")
            assert "nothing to show" in form.locator("#tvCodeEmpty").inner_text()
            ann.page.get_by_label("Quick Connect code").fill(tv.code)
            form.locator("#tvCodeSend", has_text="Sign in this TV").click()
            ann.page.locator("#tvCodeMsg").filter(has_text="is signing in as Ann.").wait_for(timeout=8000)
            assert codes.take(tv.secret).name == "Ann"
            assert ann.page.evaluate("document.documentElement.scrollWidth") <= 390
            ann.assert_clean()
    finally:
        room.close()


def test_the_screens_pane_says_why_jellyfin_apps_cannot_come_in():
    import tv_apps_quickconnect
    room = Room(TRACKS[:2])
    room.server.tv_apps_trouble = "Another program already uses port 8096."
    try:
        with chromium() as browser:
            ann = Guest(browser, room, "Ann", (390, 844))
            ann.open("meshPanel")
            ann.page.locator("#screensPanelHeading").scroll_into_view_if_needed()
            ann.page.locator("#tvAppsTrouble").filter(has_text="already uses port 8096").wait_for(timeout=8000)
            assert ann.page.locator("#tvCodeForm").is_hidden()
            room.server.tv_apps = SimpleNamespace(
                sessions=SimpleNamespace(quick_connect=tv_apps_quickconnect.QuickConnect()),
                address_for=lambda _peer: None, empty=lambda: False)
            ann.page.locator("#tvCodeForm").wait_for(timeout=12000)     # mended: the open pane finds out by itself
            assert ann.page.locator("#tvAppsTrouble").is_hidden()
            ann.assert_clean()
    finally:
        room.close()


def test_find_shows_hostile_titles_as_text_and_disables_offline_media():
    hostile = '<img src=x onerror="window.__pwned=1">Song'
    copy = {"origin": "local", "online": True}
    off = {"origin": "peer", "origin_name": "Den PC", "online": False}
    groups = [{"type": "songs", "items": [
        {"id": "k1", "title": hostile, "artist": "Ann", "copies": [copy]},
        {"id": "k2", "title": "Offline song", "copies": [off]}]}]
    room = Room(TRACKS[:1])
    room.server.library_search_stream = lambda text, limit: iter(
        [("results", {"groups": groups, "pending_origins": []}), ("done", {})])
    try:
        with chromium() as browser:
            ann = Guest(browser, room, "Ann", (390, 844))
            ann.open("findPanel")
            ann.page.locator("#findInput").fill("song")
            ann.page.locator("#findSubmit").click()
            row = ann.page.locator("#findResults li").filter(has_text="onerror")
            row.wait_for(timeout=8000)
            assert row.locator("strong").inner_text() == hostile
            assert ann.page.locator("#findResults img").count() == 0
            assert ann.page.evaluate("window.__pwned === undefined")
            assert row.get_by_text("On This computer").is_visible()
            offline = ann.page.locator("#findResults li").filter(has_text="Offline song")
            assert offline.get_by_text("Den PC is offline").is_visible()
            assert offline.get_by_role("button", name="Play Offline song now").is_disabled()
            assert offline.get_by_role("button", name="Add Offline song to Up Next").is_disabled()
            assert room.app.queue == TRACKS[:1], "searching must not edit Up Next"
            ann.assert_clean()
    finally:
        room.close()


def test_audio_signal_meter_panel_shows_levels_then_idles_when_the_feed_stops():
    import signal_meter_log
    meter = signal_meter_log.SignalMeter(clock=lambda: 1.0)  # frozen: never stale under load
    room = Room(TRACKS[:1])
    try:
        with mock.patch.object(signal_meter_log, "_SHARED", meter), chromium() as browser:
            host = Guest(browser, room, "Host", (1280, 900))
            host.open("advancedPanel")
            _open_settings_section(host.page, "hostMaintenance")
            host.page.locator("#hostSignal").wait_for(state="attached")
            host.page.evaluate("document.getElementById('hostSignal').open = true")
            host.page.locator("#hostSignalHint").filter(has_text="becomes active").wait_for(timeout=8000)
            meter.publish(SimpleNamespace(in_l=-30.0, in_r=-28.0, out_l=-12.0, out_r=-10.0), "Local preview")
            host.page.locator("#hostSignalHint").filter(has_text="Local preview").wait_for(timeout=8000)
            row = host.page.locator("#hostSignalBars [role=meter]").nth(3)
            assert row.get_attribute("aria-valuenow") == "-10"
            meter.publish(None)
            host.page.locator("#hostSignalHint").filter(has_text="becomes active").wait_for(timeout=8000)
            assert host.page.locator("#hostSignalBars [role=meter]").nth(3).get_attribute("aria-valuenow") == "-60"
            host.assert_clean()
    finally:
        room.close()


class _LinkCounters:
    """psutil's view of one Wi-Fi interface: 8 Mb/s down and 1 Mb/s up between samples."""

    def __init__(self) -> None:
        self.samples = 0

    def net_if_addrs(self):
        return {"wlan0": [SimpleNamespace(address="127.0.0.1", netmask="255.0.0.0")]}

    def net_if_stats(self):
        return {"wlan0": SimpleNamespace(isup=True, speed=300)}

    def net_io_counters(self, pernic=True):
        self.samples += 1
        return {"wlan0": SimpleNamespace(bytes_recv=self.samples * 5_000_000, bytes_sent=self.samples * 625_000,
                                         errin=0, errout=0, dropin=0, dropout=0)}


def test_network_pane_shows_the_measured_link_and_found_computers_and_drops_one_that_leaves():
    import network_conditions
    import peer_discovery

    hostile = '<img src=x onerror="window.__pwned=1">Attic'
    peers = [peer_discovery.Peer("a" * 32, "Den PC", "192.168.1.20", 8080, peer_discovery.PROTOCOL_VERSION,
                                 ("room", "screens"), 1.0),
             peer_discovery.Peer("b" * 32, hostile, "192.168.1.30", 8080, peer_discovery.PROTOCOL_VERSION + 1,
                                 ("room",), 1.0)]
    room = Room(TRACKS[:2])
    scratch = pathlib.Path(room.scratch)
    (scratch / "wireless").write_text("Inter-| sta-|   Quality\n face | tus | link level\n"
                                      " wlan0: 0000   50.  -58.  -256        0      0      0\n")
    (scratch / "arp").write_text("IP address HW type Flags HW address Mask Device\n"
                                 "192.168.1.1 0x1 0x2 aa:bb:cc:dd:ee:01 * wlan0\n"
                                 "192.168.1.20 0x1 0x2 aa:bb:cc:dd:ee:02 * wlan0\n"
                                 "192.168.1.40 0x1 0x0 00:00:00:00:00:00 * wlan0\n")
    ticks = iter(range(0, 10**6, 5))  # every poll reads fresh counters 5 s after the last
    sampler = network_conditions.Sampler(psutil=_LinkCounters(), clock=lambda: float(next(ticks)),
                                         wireless=scratch / "wireless", arp=scratch / "arp")
    asked: list[str] = []
    room.server.network_sampler = SimpleNamespace(sample=lambda address: asked.append(address) or sampler.sample(address))
    room.server.peer_directory = SimpleNamespace(snapshot=lambda: [peer.public() for peer in peers])
    room.app._cast_path(TRACKS[0], 0.0)
    try:
        with chromium() as browser:
            ann = Guest(browser, room, "Ann", (1280, 900))
            ann.open("meshPanel")
            text = lambda id_: ann.page.locator(f"#{id_}").text_content().strip()  # noqa: E731
            ann.page.locator("#netVerdict").filter(has_text="Wi-Fi signal is strong.").wait_for(timeout=8000)
            assert text("netKind") == "Wi-Fi · 300 Mb/s"
            assert text("netAddress") == "127.0.0.1\n127.0.0.0/8"
            assert text("netSignal") == "71% · -58 dBm"
            assert text("netNeighbours") == "2"
            assert text("netLiveText") == "Live · mesh service off, showing this room and discovery"
            # Traffic needs two readings; the pane polls again by itself while it stays open.
            ann.page.locator("#netDown").filter(has_text="8.0 Mb/s").wait_for(timeout=15000)
            assert text("netUp") == "1.0 Mb/s"

            rows = ann.page.locator("#netMachines li")
            ann.page.locator("#netMachineCount").filter(has_text="4 machines · 2 not joined").wait_for(timeout=8000)
            assert "Casting" in rows.filter(has_text="This computer").inner_text()
            assert "Wi-Fi wlan0 · 127.0.0.1" in rows.filter(has_text="This computer").inner_text()
            den = rows.filter(has_text="Den PC")
            assert "Found · not joined" in den.inner_text() and "Can join" in den.inner_text()
            assert den.get_by_role("link", name="Open its room").get_attribute("href") == "http://192.168.1.20:8080/"
            attic = rows.filter(has_text="onerror")
            assert attic.locator(".nm-n").evaluate("n => n.firstChild.textContent") == hostile
            assert "Needs an update" in attic.inner_text()
            assert ann.page.locator("#netPanel img").count() == 0
            assert ann.page.evaluate("window.__pwned === undefined")
            tv = rows.filter(has_text=room.app.receiver)
            assert "Playing" in tv.inner_text() and "track0.mp3" in tv.inner_text()

            peers.pop(0)
            ann.page.locator("#netMachineCount").filter(has_text="3 machines · 1 not joined").wait_for(timeout=15000)
            assert rows.filter(has_text="Den PC").count() == 0
            assert set(asked) == {"127.0.0.1"}, "the pane may only read the room's own loopback link"
            assert room.app.queue == TRACKS[:2], "viewing the network must not edit Up Next"
            ann.assert_clean()
    finally:
        room.close()



_DROP_FILE = """(target) => {
    const data = new DataTransfer();
    data.items.add(new File(["test"], "dropped.mp4", {type: "video/mp4"}));
    const el = target === "window" ? window : document.getElementById(target);
    for (const type of ["dragover", "drop"]) {
        const ev = new DragEvent(type, {dataTransfer: data, bubbles: true, cancelable: true});
        el.dispatchEvent(ev);
        if (!ev.defaultPrevented) return type + " not prevented";
    }
    return "prevented";
}"""


def test_a_file_dropped_outside_the_upload_panels_keeps_the_room_and_opens_upload_review():
    room = Room(TRACKS[:1])
    try:
        with chromium() as browser:
            ann = Guest(browser, room, "Ann", (1280, 900))
            ann.open("homePanel")
            # Unhandled, Chromium would open the file and leave the room (#3367).
            assert ann.page.evaluate(_DROP_FILE, "homePanel") == "prevented"
            ann.page.locator("#uploadCard").wait_for(state="visible")
            assert ann.page.evaluate("location.hash") == "#uploadCard"
            assert ann.page.locator("#videoFile").evaluate("i => i.files[0].name") == "dropped.mp4"
            assert ann.page.locator("#uploadQueue").is_checked()
            assert "Review and choose Upload and add" in ann.page.locator("#uploadStatus").inner_text()
            assert ann.page.url.startswith(room.origin + "/")
            # A native file input elsewhere (host import picker) keeps its own drop.
            assert ann.page.evaluate(_DROP_FILE, "hostImportFile") == "dragover not prevented"
            assert room.app.queue == TRACKS[:1], "a drop selects files for review; it never uploads"
            assert not {"queue_add", "cast_upload"} & set(room.app.actions)
            ann.assert_clean()

            # Before joining, the drop is swallowed: no navigation, no file selected.
            fresh = browser.new_context(service_workers="block")
            page = fresh.new_page()
            page.route(lambda url: not url.startswith(room.origin + "/"), lambda route: route.abort())
            page.goto(room.origin + "/", wait_until="domcontentloaded")
            page.locator("#loginForm").wait_for(state="visible")
            assert page.evaluate(_DROP_FILE, "loginForm") == "prevented"
            assert page.locator("#videoFile").evaluate("i => i.files.length") == 0
            assert page.locator("#loginForm").is_visible()
            fresh.close()
    finally:
        room.close()


_PHONE_PROBE = r"""(panel) => {
  const root = document.getElementById(panel), vw = innerWidth, out = [];
  const shown = el => el.offsetParent !== null && getComputedStyle(el).visibility !== "hidden";
  const what = el => (el.id ? "#" + el.id : el.tagName.toLowerCase())
    + " '" + (el.getAttribute("aria-label") || el.textContent || "").trim().slice(0, 30) + "'";
  for (const el of root.querySelectorAll(
      "button, select, input:not([type=hidden]), textarea, summary, a[href], [role=button]")) {
    if (!shown(el)) continue;
    const r = el.getBoundingClientRect();
    let w = r.width, h = r.height;
    if (el.type === "checkbox" || el.type === "radio") {
      const label = el.closest("label") || (el.id && document.querySelector(`label[for="${el.id}"]`));
      if (label) { const b = label.getBoundingClientRect(); w = Math.max(w, b.width); h = Math.max(h, b.height); }
    }
    // Links inside running text are exempt from the target size (WCAG 2.5.5 "inline").
    const inline = el.tagName === "A" && getComputedStyle(el).display === "inline" && el.closest("p, li");
    if (!inline && (w < 44 || h < 44)) out.push(`${Math.round(w)}x${Math.round(h)} target ${what(el)}`);
    if (r.right > vw + 0.5 || r.left < -0.5) out.push(`off-screen ${what(el)}`);
    if (["BUTTON", "SELECT", "A", "SUMMARY"].includes(el.tagName) && el.scrollWidth > el.clientWidth + 1
        && getComputedStyle(el).overflowX !== "visible") out.push(`clipped ${what(el)}`);
  }
  return out;
}"""


@pytest.mark.parametrize("width", [320, 360, 390, 414])
def test_phone_widths_give_every_room_control_a_44px_target_and_nothing_clipped(width):
    """#3442: Home, Queue, Media, Screens, People and the host Settings panels on a phone.

    Find has its own layout ticket (#2070). The host browser is used so host-only
    panels are shown; every <details> is opened so folded controls are measured too.
    """
    room = Room(TRACKS[:4])
    try:
        with chromium() as browser:
            host = Guest(browser, room, "Host", (width, 800))
            panels = [p for p in host.page.evaluate(
                "[...document.querySelectorAll('nav a[href^=\"#\"]')].map(a => a.getAttribute('href').slice(1))")
                if p != "findPanel"]
            assert {"homePanel", "queuePanel", "advancedPanel"} <= set(panels), panels
            host.open("advancedPanel")
            # Grouped Settings shows one section at a time (#3148): walk each section
            # so the phone probe measures every host control, not just the default one.
            sections = host.page.evaluate(
                "[...document.querySelectorAll('#settingsJump a[data-settings-jump]')]"
                ".map(a => a.getAttribute('href').slice(1))")
            problems = []
            for panel in panels:
                host.open(panel)
                host.page.evaluate(f"document.querySelectorAll('#{panel} details').forEach(d => d.open = true)")
                for anchor in (sections if panel == "advancedPanel" else [None]):
                    if anchor is not None:
                        _open_settings_section(host.page, anchor)
                    problems += [f"{panel}: {p}" for p in host.page.evaluate(_PHONE_PROBE, panel)]
                    wide, inner = host.page.evaluate("[document.documentElement.scrollWidth, innerWidth]")
                    if wide > inner:
                        problems.append(f"{panel}: page is {wide}px wide in {inner}px")
            assert not problems, problems
            host.assert_clean()
    finally:
        room.close()
