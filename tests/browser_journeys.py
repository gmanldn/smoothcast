"""Shared harness for the MAJOR-release real-browser journeys (#2354).

A loopback room serves the production portal page, command fence and Up Next
queue mixin. Only the window callbacks that would reach GTK or a receiver are
modelled here (``RoomHost``), so a journey can assert what the host actually
did, not merely that a request arrived. Chromium runs headless; every request
outside the room origin is aborted, service workers are blocked and page
errors fail the journey.

Run through ``scripts/ci/major_browser_smoke.py``, which fails closed when the
browser is missing or any journey is skipped. Never use a desktop display.
"""
from __future__ import annotations

import contextlib
import os
import shutil
import tempfile
import threading
import time
from types import SimpleNamespace
from typing import Callable, Iterator

import pytest

import portal
import portal_commands
import portal_host_folders
import portal_host_ops
import portal_host_playback
import portal_host_receivers
import portal_uploads
from cast_portal_queue import PortalQueueMixin, playing_queue_id, up_next_title
from portal_errors import PortalRequestError
from room_events import store_for
from test_portal import PortalRig

OPT_IN_ENV = "SMOOTHCAST_BROWSER_SMOKE"  # the existing browser-smoke opt-in
OPT_IN = os.environ.get(OPT_IN_ENV) == "1"
SKIP_REASON = f"MAJOR-release browser journey: set {OPT_IN_ENV}=1 (run scripts/ci/major_browser_smoke.py)"
# The one gate for these journeys: add it to ``pytestmark`` instead of repeating the condition.
SKIP_UNLESS_BROWSER_SMOKE = pytest.mark.skipif(not OPT_IN, reason=SKIP_REASON)
DURATION = 600.0
# Declared states of a hermetic room, not failures: the pre-join session probe,
# and no updater or mesh attached. Anything else >= 400 fails the journey.
EXPECTED_HTTP = {"GET /api/session -> 401", "GET /api/update -> 503", "GET /api/mesh -> 503"}


def shown(path: str) -> str:
    """The title an untagged Up Next row (and its buttons) shows for *path*: the server's own
    ``up_next_title`` (#3568), so journeys never hard-code the raw file name or a copy of the cleaner."""
    return up_next_title(path, None, None)


class JourneyReceivers:
    """The headless daemon's receiver directory (``headless_discovery.ReceiverDirectory``)
    contract, over the one test receiver: the host Settings panel lists it every few seconds."""

    OPS = frozenset({"list", "select"})

    def __init__(self, host: "RoomHost") -> None:
        self._host = host

    def view(self) -> dict:
        name = self._host.receiver
        return {"receivers": [{"id": "cast:192.168.1.40:8009", "name": name, "kind": "cast",
                               "host": "192.168.1.40", "model": "", "selectable": True,
                               "selected": True}], "receivers_scanning": False}

    def apply(self, op: str, payload: dict) -> dict:
        if op == "select":
            if payload.get("id") != "cast:192.168.1.40:8009":
                raise PortalRequestError(404, "That receiver is no longer available.")
            return {"selected": self._host.receiver}
        return self.view()


class RoomHost(PortalQueueMixin):
    """The desktop's portal-facing state, without GTK or a receiver."""

    queue_durations: dict = {}
    busy = False
    selected_index = None

    def __init__(self, paths: list[str]) -> None:
        self.queue = list(paths)
        self.now_playing: str | None = None
        self.session = None
        self.state = "STOPPED"
        self.position = 0.0
        self.volume = 40
        self.muted = False
        self.audio_tracks: list[dict] = []
        self.selected_audio_track = "off"
        self.can_select_audio_track = False
        self.receiver = "Living room TV (test)"
        self.settings = portal.settings_catalog.host_setting_values({})
        self.actions: list[str] = []
        self._lock = threading.RLock()
        self._revision = 0
        self._queue_command_seq = 0
        # The window's media-generation fence, as cast_portal.py builds it.
        self.fence = portal_commands.CommandFence(generation=lambda: (self.now_playing,))
        self.receivers = JourneyReceivers(self)
        self.scans = 0

    def scan_devices(self) -> None:
        self.scans += 1

    # Window callbacks used by the production queue mixin.
    def _rebuild_queue(self) -> None:
        self._changed()

    def _remove_queue(self, index: int, expected_revision: int | None = None):
        del self.queue[index]
        self._changed()
        return True

    def _enqueue(self, paths: list[str], *, position: int | None = None,
                 expected_revision: int | None = None) -> None:
        # Use the same ordered event store as the portal queue authority.
        # Only receiver/desktop side effects are fake, not revision or placement.
        self._queue_command_seq += 1
        store = store_for(self)
        args = (paths,) if position is None else (paths, position)
        kind = "add" if position is None else "add_at"
        if store.submit(f"journey-enqueue-{self._queue_command_seq}", kind, *args,
                        expected_revision=expected_revision):
            self._changed()

    def clear_queue(self, expected_revision: int | None = None):
        self.queue = [path for path in self.queue if path == self.now_playing]
        self._changed()
        return True

    def _cast_path(self, path, start: float):
        self.now_playing, self.state, self.position = str(path), "PLAYING", float(start)
        self._changed()
        return None

    def _step(self, offset: int) -> None:
        index = self.queue.index(self.now_playing) + offset
        if not 0 <= index < len(self.queue):
            raise PortalRequestError(409, "There is no item in that direction")
        self._cast_path(self.queue[index], 0.0)

    def on_next(self) -> None:
        self._step(1)

    def on_prev(self) -> None:
        self._step(-1)

    def _portal_upload_target(self) -> dict:
        # The actual target-identity function over the synthetic receiver only.
        return portal_host_ops.upload_target(
            {}, receiver=self.receiver, host="192.168.1.40", state=self.state,
            has_info=True, active=self.now_playing is not None)

    # Portal dispatch: what the GTK window would answer.
    def dispatch(self, action: str, payload: dict):
        with self._lock:
            if action == "status":
                return self.status()
            if action == "transcript" and payload.get("op") == "status":  # the page's own poll (#8530)
                return {"state": "unavailable", "follow": False, "tv_wanted": False,
                        "can_control": payload.get("_portal_host") is True}
            if action == "transcript" and payload.get("op") in ("kept", "model"):  # what the settings show of it
                return {"count": 0, "stuck": False} if payload["op"] == "kept" else {"name": ""}
            self.actions.append(action)
            if action == "upload_target":
                return self._portal_upload_target()
            if action == "settings_shared_read":
                return {k: v for k, v in self.settings.items() if k in portal.settings_catalog.SHARED_MEDIA_KEYS}
            guest_keys = None
            if action in ("settings_read", "settings_update"):  # the production host gate
                guest_keys = portal_host_ops.authorise_settings(
                    self._portal.server, payload.get("_portal_auth_key"), action, payload)
            if action == "settings_read":
                return dict(self.settings)
            if action == "settings_update":
                key, value = portal.settings_catalog.validate_host_setting(
                    payload.get("key"), payload.get("value"))
                # As the real room answers: stored EQ bands and language overrides read back as text.
                self.settings[key] = portal.settings_catalog.host_setting_values(
                    {key: value, "portal_port_custom": True})[key]
                if key == "color_scheme":
                    self.settings["auto_theme"] = False
                self._changed()
                return {k: v for k, v in self.settings.items() if guest_keys is None or k in guest_keys}
            if action == "host_playback" and payload.get("op") in (None, "state"):
                return portal_host_playback.state({})
            if action == "host_folders" and payload.get("op") in (None, "state"):
                return portal_host_folders.state({})
            if action == "host_receivers":  # the headless daemon's list / select / scan
                return portal_host_receivers.apply(self, payload)
            handled = self._transport(action, payload)
            if handled is not None:
                self._changed()
                return handled
            result = self._portal_queue_action(action, payload)
            if result is None:  # Loud, so a journey never passes over an unmodelled call.
                raise PortalRequestError(501, f"{action} is not modelled by the journey host")
            return result

    def _transport(self, action: str, payload: dict) -> str | None:
        if action not in {"play_pause", "stop", "seek", "seek_back", "seek_forward",
                          "volume", "mute", "audio_track"}:
            return None
        # Receiver volume is online-and-controllable, not playback-gated (action_state.can_volume).
        if self.now_playing is None and action not in ("volume", "mute"):
            raise PortalRequestError(409, "There is nothing playing")
        if action == "play_pause":
            self.state = "PAUSED" if self.state == "PLAYING" else "PLAYING"
        elif action == "stop":
            self.now_playing, self.state, self.position = None, "STOPPED", 0.0
        elif action == "volume":
            self.volume = max(0, min(100, int(payload.get("value"))))
        elif action == "mute":
            self.muted = not self.muted
        elif action == "audio_track":
            track_id = payload.get("track_id")
            if (not self.can_select_audio_track
                    or (track_id != "off" and not any(
                        track.get("id") == track_id and track.get("available")
                        for track in self.audio_tracks))):
                raise PortalRequestError(409, "Audio-track selection is unavailable")
            self.selected_audio_track = track_id
        else:
            delta = {"seek_back": -10.0, "seek_forward": 10.0}.get(action)
            target = self.position + delta if delta is not None else float(payload.get("value"))
            self.position = max(0.0, min(DURATION, target))
        return "Command received; checking receiver state."

    def status(self) -> dict:
        active = self.now_playing is not None
        session_id, revision, _owner = self.fence.snapshot()
        return {
            "session_id": session_id, "revision": revision,
            "title": os.path.basename(self.now_playing or "") or "",
            "state": self.state, "state_label": self.state.title(), "active": active,
            "receiver": self.receiver if active else "", "duration": DURATION if active else 0,
            "position": self.position, "can_seek": active, "volume": self.volume,
            "muted": self.muted, "audio_tracks": self.audio_tracks,
            "selected_audio_track": self.selected_audio_track,
            "can_select_audio_track": active and self.can_select_audio_track,
            "queue": self._portal_queue_status(), "queue_total": len(self.queue),
            "queue_revision": self._portal_observe_queue(),
            "queue_playing_id": playing_queue_id(self.queue, self.now_playing),
            "audio_revision": portal.settings_catalog.audio_values_revision(self.settings),
        }

    def _changed(self) -> None:
        with self._lock:
            self._revision += 1

    def peek(self) -> tuple[int, dict]:
        with self._lock:
            return self._revision * 1000 + self._portal_observe_queue(), self.status()


class Room(PortalRig):
    """The shared ``PortalRig`` loopback server, over a ``RoomHost`` instead of a call log."""

    def __init__(self, paths: list[str]) -> None:
        self.app = RoomHost(paths)
        self.calls: list = []
        self.queue: list = []
        self.scratch = tempfile.mkdtemp(prefix="smoothcast-major-browser-")
        uploads = portal_uploads.UploadManager(os.path.join(self.scratch, "uploads"))
        self.server = portal._PortalHTTPServer(("127.0.0.1", 0), "1234", self.app.dispatch,
                                               uploads=uploads, clock=time.monotonic,
                                               fence=self.app.fence)
        self.server.pin_required = False
        self.app._portal = SimpleNamespace(server=self.server)  # the mixin resolves upload paths through it
        self.server.status_peek = self.app.peek
        self.port = self.server.server_address[1]
        self.origin = f"http://{self.host}"
        self.thread = threading.Thread(target=self.server.serve_forever,
                                        kwargs={"poll_interval": 0.02}, daemon=True)
        self.thread.start()


    def close(self) -> None:
        super().close()
        shutil.rmtree(self.scratch, ignore_errors=True)


def edit_is_quick(elapsed_ms: float, baseline_ms: float, cap_ms: float = 3000.0,
                  scale: float = 3.0, ceiling_ms: float = 10000.0) -> bool:
    """Whether an edit on a big list was quick, judged against the same host's own speed.

    One slow sample is either the product or the host scheduler. Within the cap it is
    quick. Past the cap it is still quick when a small-list edit measured seconds earlier
    on the same page was itself slow, because then the host, not list size, is the cause;
    a size-dependent regression is many times slower than the small-list baseline.
    Nothing past the hard ceiling is accepted.
    """
    if elapsed_ms >= ceiling_ms:
        return False
    return elapsed_ms < cap_ms or elapsed_ms <= scale * baseline_ms


_LIVE_PAGES: list = []  # every Guest page of the running browser, so waits can service them


def _default_pump():
    return next((page for page in reversed(_LIVE_PAGES) if not page.is_closed()), None)


def wait_until(predicate: Callable[[], bool], what: str, timeout: float = 8.0, pump=None) -> None:
    """Poll host-side state; never sleep a fixed time and hope.

    ``pump`` is a page whose routed requests must keep flowing while we wait: sync
    Playwright only services them inside a Playwright call, so a bare sleep would stall them.
    """
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        # A bare sleep never services page events: a confirm dialog raised after the click
        # returned stayed unanswered and the command was never sent (#6099). Any Playwright
        # call dispatches events for every page of the connection.
        target = pump if pump is not None else _default_pump()
        target.wait_for_timeout(50) if target is not None else time.sleep(0.05)
    raise AssertionError(f"timed out after {timeout}s waiting for {what}")


class Guest:
    """One hermetic browser context joined to the room."""

    def __init__(self, browser, room: Room, name: str, viewport: tuple[int, int]) -> None:
        self.room = room
        self.errors: list[str] = []
        self.blocked: list[str] = []
        self.console_errors: list[str] = []
        self.http_errors: list[str] = []
        self.device_confirm = True
        self.clear_confirm = False
        self.accept_confirms: tuple[str, ...] = ()  # exact confirm() prefixes this journey expects
        self.confirmations: list[str] = []
        self.context = browser.new_context(
            viewport={"width": viewport[0], "height": viewport[1]}, service_workers="block")
        self.page = page = self.context.new_page()
        _LIVE_PAGES.append(page)
        page.on("pageerror", lambda error: self.errors.append(f"pageerror: {error}"))
        page.on("console", self._record_console)
        page.on("response", self._record_failure)
        page.on("dialog", self._handle_dialog)
        page.route(lambda url: not url.startswith(room.origin + "/"), self._only_room)
        page.goto(room.origin + "/", wait_until="domcontentloaded")
        page.locator("#name").fill(name)
        page.locator("#loginForm button").click()
        page.locator("#playbackHeading").wait_for(state="attached")

    def _handle_dialog(self, dialog) -> None:
        message = dialog.message
        self.confirmations.append(message)
        prefix = f"Play this media on {self.room.app.receiver}?"
        if dialog.type == "confirm" and message in (
                prefix + " This replaces current playback.",
                prefix + " This may wake the TV or switch its input to Chromecast."):
            (dialog.accept if self.device_confirm else dialog.dismiss)()
        elif (dialog.type == "confirm" and self.clear_confirm
              and message.startswith("Clear ")
              and message.endswith(" from Up Next for everyone? This does not stop what is currently playing.")):
            dialog.accept()
        elif dialog.type == "confirm" and self.accept_confirms and message.startswith(self.accept_confirms):
            dialog.accept()
        else:
            self.errors.append(f"unexpected dialog: {message}")
            dialog.dismiss()

    def _only_room(self, route) -> None:
        # Only foreign URLs are routed: sync Playwright services a routed room request
        # only inside a Playwright call, which stalled uploads and host-state polling.
        self.blocked.append(route.request.url)
        route.abort()

    def _record_console(self, message) -> None:
        # console.error()/warn-as-error output is a page defect the user never sees. A failed
        # fetch is also logged by Chromium as "Failed to load resource"; those are already
        # judged by status in http_errors/blocked, so they are not counted twice here.
        if message.type == "error" and not message.text.startswith("Failed to load resource"):
            self.console_errors.append(message.text)

    def _record_failure(self, response) -> None:
        # The page hides many failed fetches; a journey must not pass over them.
        if response.status >= 400 and response.url.startswith(self.room.origin + "/"):
            path = response.url[len(self.room.origin):].split("?", 1)[0]
            failure = f"{response.request.method} {path} -> {response.status}"
            if failure not in EXPECTED_HTTP:
                self.http_errors.append(failure)

    def open(self, panel: str) -> None:
        self.page.locator(f'nav a[href="#{panel}"]').first.click()
        self.page.locator(f"#{panel}").wait_for(state="visible")

    def assert_clean(self) -> None:
        assert not self.errors, self.errors
        assert not self.console_errors, f"page logged console errors: {self.console_errors}"
        assert not self.blocked, f"page tried to leave the room origin: {self.blocked}"
        assert not self.http_errors, f"room requests failed: {self.http_errors}"


@contextlib.contextmanager
def chromium(args: tuple[str, ...] = ()) -> Iterator[object]:
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            headless=True, args=["--disable-background-networking", *args])
        try:
            yield browser
        finally:
            _LIVE_PAGES.clear()
            browser.close()
