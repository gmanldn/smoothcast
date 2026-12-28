"""#6025 cross-pane journey: a Find result is queued, played from the Queue pane, and a peer follows.

Only the shared-library indexer is replaced (one real file inside a shared root, resolved by the
production ``media_source.library_source``); the room page, command fence and Up Next mixin are
the production ones. No receiver, catalogue or real media. Run through
``scripts/ci/major_browser_smoke.py``.
"""
from __future__ import annotations

import pathlib

import pytest

from portal_errors import PortalRequestError

from browser_journeys import OPT_IN, SKIP_REASON, Guest, Room, chromium, shown, wait_until

pytestmark = [pytest.mark.e2e, pytest.mark.major_browser,
              pytest.mark.skipif(not OPT_IN, reason=SKIP_REASON)]

KEY = "qh:" + "a" * 32
TITLE = "Cross Pane Song"


class OneFileIndexer:
    def __init__(self, root: pathlib.Path, path: pathlib.Path) -> None:
        self.root, self.path = root, path

    def entry(self, key):
        return {"folder_id": "f_1"} if key == KEY else None

    def resolve_path(self, key):
        return self.path if key == KEY else None

    def shared_roots(self):
        return [self.root]


def test_find_result_queued_then_played_from_queue_and_a_peer_follows_every_pane():
    room = Room([])
    root = pathlib.Path(room.scratch) / "library"
    root.mkdir()
    song = root / "cross-pane-song.mp3"
    song.write_bytes(b"abc" * 100)
    path = str(song.resolve())
    room.app._library_indexer = OneFileIndexer(root, song.resolve())
    groups = [{"type": "songs", "items": [
        {"id": KEY, "title": TITLE, "artist": "Ann", "copies": [{"origin": "local", "online": True}]}]}]
    room.server.library_search_stream = lambda text, limit: iter(
        [("results", {"groups": groups, "pending_origins": []}), ("done", {})])
    try:
        with chromium() as browser:
            ann = Guest(browser, room, "Ann", (390, 844))
            ben = Guest(browser, room, "Ben", (1280, 900))
            ben.open("queuePanel")

            # Find -> Add to Up Next: the host queues the file but never starts playback.
            ann.open("findPanel")
            ann.page.locator("#findInput").fill("cross pane")
            ann.page.locator("#findSubmit").click()
            row = ann.page.locator("#findResults li").filter(has_text=TITLE)
            row.wait_for(timeout=8000)
            row.get_by_role("button", name=f"Add {TITLE} to Up Next").click()
            wait_until(lambda: room.app.queue == [path], "the host to queue the Find result", pump=ann.page)
            assert room.app.now_playing is None, "adding from Find must not start playback"
            ben.page.locator("#queue .queue-item").filter(has_text=shown(path)).wait_for(timeout=10000)

            # Queue pane -> Play now: the same item starts on the room receiver.
            ann.open("queuePanel")
            ann.page.get_by_role("button", name=f"Play {shown(path)} now").click()
            wait_until(lambda: room.app.now_playing == path, "playback of the queued Find result", pump=ann.page)
            assert room.app.queue == [path], "playing a queued row must not duplicate it"

            # Ann moves to Home while Ben stays on Queue: both converge on what is playing.
            ann.open("homePanel")
            for guest in (ann, ben):
                guest.page.locator("#state").filter(has_text="Playing").wait_for(state="attached", timeout=8000)
                guest.page.locator("#title").filter(has_text="cross-pane-song.mp3").wait_for(state="attached", timeout=8000)
            ben.page.wait_for_function(
                "() => [...document.querySelectorAll('#queue .queue-item .chip')].some(c => c.textContent === 'Playing now')")
            ann.assert_clean()
            ben.assert_clean()
    finally:
        room.close()


class TwoReceivers:
    """The headless directory's contract over two receivers, with its own refusal to switch while
    a cast is active (``headless_discovery``: "Stop this cast before switching receivers.")."""

    OPS = frozenset({"list", "select"})
    ROWS = {"cast:192.168.1.40:8009": "Living room TV (test)", "cast:192.168.1.41:8009": "Kitchen speaker (test)"}

    def __init__(self, host) -> None:
        self.host = host

    def apply(self, op, payload):
        if op == "select":
            name = self.ROWS.get(payload.get("id"))
            if name is None:
                raise PortalRequestError(404, "That receiver is not available. Scan again.")
            if self.host.now_playing is not None and name != self.host.receiver:
                raise PortalRequestError(409, "Stop this cast before switching receivers.")
            self.host.receiver = name
            self.host._changed()
            return {"selected": name}
        return {"receivers": [{"id": rid, "name": name, "kind": "cast", "host": rid.split(":")[1], "model": "",
                               "selectable": True, "selected": name == self.host.receiver}
                              for rid, name in self.ROWS.items()], "receivers_scanning": False}


def test_receiver_change_mid_playback_is_refused_everywhere_then_applies_once_stopped():
    songs = [f"/private/up-next/song{i}.mp3" for i in range(2)]
    room = Room(songs)
    room.app.receivers = TwoReceivers(room.app)
    room.app._cast_path(songs[0], 12.0)
    try:
        with chromium() as browser:
            room.server.is_host_client = lambda client: True  # the role is fixed at login
            ann = Guest(browser, room, "Ann", (1280, 900))
            room.server.is_host_client = lambda client: False
            ben = Guest(browser, room, "Ben", (390, 844))
            ben.open("queuePanel")
            ann.open("advancedPanel")
            ann.page.locator('#settingsJump a[href="#roomAccessPanel"]').click()  # "Room and network"
            kitchen = ann.page.locator("#hostReceiverList button").filter(has_text="Kitchen speaker")
            kitchen.wait_for(timeout=10000)
            ann.page.locator("#hostReceiverList button").filter(has_text="Living room TV (test) (in use)").wait_for()
            before = list(room.app.actions)

            # Mid-playback: the host refuses, nothing moves, no transport command is sent.
            kitchen.click()
            ann.page.locator("#hostReceiverStatus").filter(has_text="Stop this cast before switching receivers.").wait_for()
            assert room.app.receiver == "Living room TV (test)"
            assert room.app.now_playing == songs[0] and room.app.state == "PLAYING"
            assert not {"stop", "play_pause", "seek"} & set(room.app.actions[len(before):]), room.app.actions
            assert ann.http_errors == ["POST /api/receivers -> 409"], ann.http_errors
            ann.http_errors.clear()
            ben.page.locator("#queue .queue-item").filter(has_text=shown(songs[0])).locator(".chip", has_text="Playing now").wait_for()

            # Stop from the guest on Queue/Home, then the same click switches and every pane agrees.
            ben.open("homePanel")
            ben.page.get_by_role("button", name="Stop", exact=True).click()
            wait_until(lambda: room.app.now_playing is None, "the guest stop", pump=ann.page)
            kitchen.click()
            wait_until(lambda: room.app.receiver == "Kitchen speaker (test)", "the receiver switch", pump=ann.page)
            ann.page.locator("#hostReceiverList button").filter(has_text="Kitchen speaker (test) (in use)").wait_for()
            ann.page.locator("#hostReceiverList button").filter(has_text="Living room TV (test)").and_(
                ann.page.locator(":not(:disabled)")).wait_for()
            ben.open("queuePanel")
            ben.page.locator("#queue .queue-item").filter(has_text=shown(songs[1])).wait_for()
            assert room.app.queue == songs, "switching receivers must not touch Up Next"
            assert room.app.now_playing is None

            # The next play lands on the new receiver, and both guests show it.
            ben.page.get_by_role("button", name=f"Play {shown(songs[1])} now").click()
            wait_until(lambda: room.app.now_playing == songs[1], "playback on the new receiver", pump=ann.page)
            assert room.app.status()["receiver"] == "Kitchen speaker (test)"
            ann.open("homePanel")
            for guest in (ann, ben):
                guest.page.locator("#state").filter(has_text="Playing").wait_for(state="attached", timeout=8000)
            ann.assert_clean()
            ben.assert_clean()
    finally:
        room.close()



def test_guest_selects_existing_receiver_without_host_privilege_or_queue_damage():
    songs = [f"/private/up-next/song{i}.mp3" for i in range(2)]
    room = Room(songs)
    room.app.receivers = TwoReceivers(room.app)
    room.app._cast_path(songs[0], 12.0)
    try:
        with chromium() as browser:
            room.server.is_host_client = lambda client: False
            guest = Guest(browser, room, "Guest", (1280, 900))
            guest.open("advancedPanel")
            page = guest.page
            page.locator('#settingsJump a[href="#roomAccessPanel"]').wait_for(state="visible")
            page.locator('#settingsJump a[href="#roomAccessPanel"]').click()
            kitchen = page.locator("#hostReceiverList button").filter(has_text="Kitchen speaker")
            kitchen.wait_for(timeout=10000)
            assert page.locator("#hostReceiverAdd").is_hidden()
            assert page.locator("#roomAccessPanel").is_hidden()
            kitchen.click()
            page.locator("#hostReceiverStatus").filter(has_text="Stop this cast before switching receivers.").wait_for()
            assert room.app.receiver == "Living room TV (test)"
            assert room.app.queue == songs and room.app.now_playing == songs[0]
            assert guest.http_errors == ["POST /api/receivers -> 409"]
            guest.http_errors.clear()
            guest.open("homePanel")
            page.get_by_role("button", name="Stop", exact=True).click()
            wait_until(lambda: room.app.now_playing is None, "guest stop", pump=page)
            guest.open("advancedPanel")
            page.locator('#settingsJump a[href="#roomAccessPanel"]').click()
            kitchen.click()
            wait_until(lambda: room.app.receiver == "Kitchen speaker (test)", "guest receiver selection", pump=page)
            page.locator("#hostReceiverList button").filter(has_text="Kitchen speaker (test) (in use)").wait_for()
            assert room.app.queue == songs and room.app.now_playing is None
            assert page.locator("#hostReceiverAdd").is_hidden()
            guest.assert_clean()
    finally:
        room.close()


def test_a_guest_stops_while_another_is_on_queue_which_keeps_its_rows_and_restarts_from_there():
    songs = [f"/private/up-next/song{i}.mp3" for i in range(2)]
    room = Room(songs)
    room.app._cast_path(songs[0], 30.0)
    try:
        with chromium() as browser:
            ann = Guest(browser, room, "Ann", (390, 844))
            ben = Guest(browser, room, "Ben", (1280, 900))
            ben.open("queuePanel")
            playing = ben.page.locator("#queue .queue-item").filter(has_text=shown(songs[0])).locator(
                ".chip", has_text="Playing now")
            playing.wait_for(timeout=10000)

            # Ann stops from Home: Ben's Queue keeps both rows and loses only the playing marker.
            ann.page.get_by_role("button", name="Stop", exact=True).click()
            wait_until(lambda: room.app.now_playing is None and room.app.state == "STOPPED",
                       "the guest stop", pump=ann.page)
            playing.wait_for(state="detached", timeout=10000)
            for song in songs:
                ben.page.locator("#queue .queue-item").filter(has_text=shown(song)).wait_for()
            assert room.app.queue == songs, "stopping must not edit Up Next"

            # Ben restarts from the Queue pane and Ann's Home follows.
            ben.page.get_by_role("button", name=f"Play {shown(songs[0])} now").click()
            wait_until(lambda: room.app.now_playing == songs[0] and room.app.state == "PLAYING",
                       "the restart from Queue", pump=ben.page)
            assert room.app.queue == songs
            playing.wait_for(timeout=10000)
            ann.page.locator("#state").filter(has_text="Playing").wait_for(state="attached", timeout=8000)
            ann.page.locator("#title").filter(has_text="song0.mp3").wait_for(state="attached", timeout=8000)
            ann.assert_clean()
            ben.assert_clean()
    finally:
        room.close()


class StagedUpdate:
    """The update runner's contract (``snapshot``/``apply``/``check``) for one staged candidate.
    ``apply`` and ``check`` record the call: a pane detour must never start either."""

    def __init__(self) -> None:
        self.state = "available"
        self.calls: list[str] = []

    def snapshot(self) -> dict:
        if self.state == "current":
            return {"state": "current", "can_update": False, "message": "SmoothCast is up to date"}
        return {"state": "available", "can_update": True, "restart_scope": "core",
                "candidate_label": "9.9.9", "target_version": "9.9.9", "message": "Ready to install."}

    def apply(self, confirmed: bool = False) -> dict:
        self.calls.append("apply")
        return {"ok": False, "message": "never from a detour"}

    def check(self) -> None:
        self.calls.append("check")


def test_mesh_and_update_detour_during_playback_leaves_the_cast_and_queue_alone(monkeypatch):
    import config_persistence
    monkeypatch.setattr(config_persistence, "load_config", lambda: {})  # never the real profile
    songs = [f"/private/up-next/song{i}.mp3" for i in range(2)]
    room = Room(songs)
    room.app._cast_path(songs[0], 30.0)
    updater = room.server.update_runner = StagedUpdate()
    try:
        with chromium() as browser:
            ann = Guest(browser, room, "Ann", (1280, 900))
            ben = Guest(browser, room, "Ben", (390, 844))
            ben.open("queuePanel")
            playing = ben.page.locator("#queue .queue-item").filter(has_text=shown(songs[0])).locator(
                ".chip", has_text="Playing now")
            playing.wait_for(timeout=10000)
            button = ann.page.locator("#updateBtn")
            button.filter(has_text="Update and restart page").wait_for(timeout=15000)
            before = list(room.app.actions)

            # Detour into Mesh while an update is staged: the header offer stays, nothing is applied.
            ann.open("meshPanel")
            ann.page.locator("#netLiveText").filter(has_text="Live").wait_for(timeout=10000)
            button.filter(has_text="Update and restart page").wait_for()
            assert button.is_enabled() and not updater.calls, updater.calls
            assert room.app.now_playing == songs[0] and room.app.state == "PLAYING"
            assert room.app.actions == before, room.app.actions

            # The candidate is applied elsewhere: the header on the Mesh pane (and Ben's) follows.
            updater.state = "current"
            for guest in (ann, ben):
                guest.page.locator("#updateBtn").filter(has_text="Up to date").wait_for(timeout=15000)

            # Back on Home the cast, the Queue peer and Up Next are exactly as they were.
            ann.open("homePanel")
            ann.page.locator("#state").filter(has_text="Playing").wait_for(state="attached", timeout=8000)
            ann.page.locator("#title").filter(has_text="song0.mp3").wait_for(state="attached", timeout=8000)
            playing.wait_for()
            assert room.app.queue == songs and room.app.now_playing == songs[0]
            assert room.app.actions == before and not updater.calls
            ann.assert_clean()
            ben.assert_clean()
    finally:
        room.close()


def test_revoked_guest_on_a_locked_room_is_told_then_rejoins_once_unlocked_without_touching_the_cast():
    songs = [f"/private/up-next/song{i}.mp3" for i in range(2)]
    room = Room(songs)
    policy = pathlib.Path(room.scratch) / "room_policy.json"  # never the real profile
    room.server.guest_policy_path = policy
    room.app._cast_path(songs[0], 30.0)
    try:
        with chromium() as browser:
            room.server.is_host_client = lambda client: False  # a lock never refuses the host itself
            ann = Guest(browser, room, "Ann", (390, 844))
            ben = Guest(browser, room, "Ben", (1280, 900))
            ann.open("queuePanel")
            ben.page.locator("#state").filter(has_text="Playing").wait_for(state="attached", timeout=8000)
            chip = ann.page.locator("#queue .queue-item").filter(has_text=shown(songs[0])).locator(
                ".chip", has_text="Playing now")
            chip.wait_for(timeout=10000)
            before = list(room.app.actions)

            # Auth/lock: the host removes Ann and locks the room; she is told, not silently re-admitted.
            token = next(c["value"] for c in ann.context.cookies() if c["name"] == "sc_portal_session")
            policy.write_text('{"default_role": "viewer", "locked": true}')
            assert room.server.revoke_participant(room.server.session_participant(token)) == 1
            ann.page.locator("#error").filter(has_text="Room access expired").wait_for(timeout=15000)
            assert ann.page.locator("#login").is_visible() and ann.page.locator("#dashboard").is_hidden()
            ann.page.locator("#name").fill("Ann")
            ann.page.locator("#loginForm button").click()
            ann.page.locator("#error").filter(has_text="not accepting new guests").wait_for(timeout=8000)
            assert ann.page.locator("#dashboard").is_hidden()
            assert room.app.now_playing == songs[0] and room.app.state == "PLAYING"
            assert room.app.actions == before, "a removed guest must not move the cast"
            ben.page.locator("#state").filter(has_text="Playing").wait_for(state="attached")

            # Unlocked, the same guest rejoins and sees what is playing.
            policy.write_text('{"default_role": "viewer", "locked": false}')
            ann.page.locator("#loginForm button").click()
            ann.page.locator("#dashboard").wait_for(state="visible", timeout=8000)
            ann.open("homePanel")
            ann.page.locator("#state").filter(has_text="Playing").wait_for(state="attached", timeout=8000)
            refusals = {"GET /api/status -> 401", "GET /api/events -> 401", "GET /api/update -> 401",
                        "GET /api/mesh -> 401", "POST /api/login -> 403", "POST /api/transcript -> 403"}  # which pollers race is timing
            assert {"GET /api/status -> 401", "POST /api/login -> 403"} <= set(ann.http_errors) <= refusals, ann.http_errors
            ann.http_errors.clear()

            assert room.app.queue == songs and room.app.actions == before
            ann.assert_clean()
            ben.assert_clean()
    finally:
        room.close()


def test_host_down_mid_journey_shows_the_strip_leaves_the_cast_alone_and_recovers_when_it_returns():
    songs = [f"/private/up-next/song{i}.mp3" for i in range(2)]
    room = Room(songs)
    room.app._cast_path(songs[0], 30.0)
    try:
        with chromium() as browser:
            ann = Guest(browser, room, "Ann", (390, 844))
            ann.open("queuePanel")
            chip = ann.page.locator("#queue .queue-item").filter(has_text=shown(songs[0])).locator(
                ".chip", has_text="Playing now")
            chip.wait_for(timeout=10000)
            strip = ann.page.locator("#recoveryStrip")
            assert strip.is_hidden()
            before = list(room.app.actions)

            # Host down: end every open event stream (healthy SSE would otherwise suppress status
            # polling) and refuse every room request, as an unreachable computer does.
            def refuse(route):
                ann.blocked_by_outage += 1
                route.abort("connectionrefused")

            ann.blocked_by_outage = 0
            api = lambda url: url.startswith(room.origin + "/api/")  # noqa: E731 - one object to route and unroute
            ann.page.route(api, refuse)
            room.server.stopping.set()
            strip.wait_for(state="visible", timeout=30000)
            assert "Reconnecting to SmoothCast" in ann.page.locator("#recoveryLine").inner_text()
            assert ann.page.locator("#errorDash").inner_text().strip() == ""
            assert ann.blocked_by_outage, "the outage must have been exercised"
            # The last snapshot stays on screen, and the host never saw a command.
            chip.wait_for()
            assert room.app.queue == songs and room.app.now_playing == songs[0]
            assert room.app.state == "PLAYING" and room.app.actions == before, room.app.actions

            # Host back: the page reconnects by itself and the strip clears.
            room.server.stopping.clear()
            ann.page.unroute(api, refuse)
            strip.wait_for(state="hidden", timeout=40000)
            chip.wait_for()
            assert room.app.queue == songs and room.app.actions == before, room.app.actions
            ann.assert_clean()
    finally:
        room.close()
