"""Screens: browsers that act as playback targets for the shared room.

Any phone, tablet, laptop or TV browser that has paired with the room can open
``/screen`` and become a *screen* (video) or *speaker* (audio). The host never
needs an app on that device. A screen is a target that is independent of the
Cast/DLNA receiver: controlling it never stops, replaces or re-owns the host's
own playback session.

This module is GTK-free and I/O-free. It owns:

* the bounded, expiring registry of screens;
* a per-screen ordered command mailbox (sequence numbers fence stale orders);
* direct-play versus host-transcode route selection from browser capability.

Trust boundaries: a screen is owned by the paired session that registered it.
Only that session may poll or report for it; any paired participant may send it
commands, exactly like the shared queue. Media is addressed only by the room's
opaque queue IDs; filesystem paths never appear here.

A signed-in Jellyfin app can be a row too (``ScreenRegistry.apps``, set only while the host
allows such apps). It has no page that polls: ``apps`` says which apps are connected and what
they are doing, and orders for them are taken with ``take``.
"""
from __future__ import annotations

from collections import OrderedDict, deque
from dataclasses import dataclass, field
import math
import re
import threading
import time
from typing import Any, Callable, Protocol

import guest_messages
import screen_karaoke
import volume_ceiling

MAX_SCREENS = 8
MAX_APPS = 8                # beside the browser screens, never instead of one
SCREEN_TTL = 30.0          # seconds without any poll/report before removal
NEAR_END = 5.0             # seconds: a conversion that breaks this close to the end has ended
STALE_AFTER = 12.0         # seconds without contact before "not ready"
MAX_NAME = 32
APP_MARK = " (Jellyfin app)"  # the app chose its own name; this says what it is wherever the name is shown
MAX_PENDING_ORDERS = 16
COMMAND_CACHE = 64
MAX_POSITION = 24 * 60 * 60
POLL_WAIT_MAX = 8.0

ACTIONS = frozenset({"play", "pause", "resume", "seek", "stop", "volume", "board", "karaoke"})
_BOARD_ROOM = re.compile(r"^[A-Z0-9]{4,12}$")   # a SuperQuiz room code; the address is built here, never sent in
STATES = frozenset({"idle", "loading", "playing", "paused", "buffering", "ended", "error"})
_ID = re.compile(r"^[a-f0-9]{8}$")
_ITEM = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_COMMAND_ID = re.compile(r"^[A-Za-z0-9:_.-]{1,128}$")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")

# Container suffix -> (media kind, MIME type a browser reports it can play).
# A suffix is only a hint about the container; codec failures are reported by
# the browser at playback time and shown to the room honestly.
_SUFFIX_MIME: dict[str, tuple[str, str]] = {
    ".mp4": ("video", "video/mp4"), ".m4v": ("video", "video/mp4"),
    ".mov": ("video", "video/mp4"), ".webm": ("video", "video/webm"),
    ".mkv": ("video", "video/x-matroska"), ".ogv": ("video", "video/ogg"),
    ".avi": ("video", ""), ".wmv": ("video", ""), ".ts": ("video", ""),
    ".mpg": ("video", ""), ".mpeg": ("video", ""), ".flv": ("video", ""),
    ".m2ts": ("video", ""), ".mts": ("video", ""), ".vob": ("video", ""),
    ".3gp": ("video", ""), ".3g2": ("video", ""),
    ".mp3": ("audio", "audio/mpeg"), ".m4a": ("audio", "audio/mp4"),
    ".aac": ("audio", "audio/aac"), ".flac": ("audio", "audio/flac"),
    ".ogg": ("audio", "audio/ogg"), ".oga": ("audio", "audio/ogg"),
    ".opus": ("audio", "audio/ogg"), ".wav": ("audio", "audio/wav"),
    ".aiff": ("audio", ""), ".aif": ("audio", ""), ".wma": ("audio", ""),
    ".mka": ("audio", ""),
}
# MIME types a screen may claim support for. Anything else is ignored.
KNOWN_MIMES = frozenset(mime for _kind, mime in _SUFFIX_MIME.values() if mime)


class ScreenError(Exception):
    """A safe rejection with an HTTP status and a user-facing message."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


def media_kind(suffix: str) -> str | None:
    """Return ``video``/``audio`` for a known media suffix, else ``None``."""
    entry = _SUFFIX_MIME.get(str(suffix).lower())
    return entry[0] if entry else None


def direct_mime(suffix: str) -> str:
    """MIME type to serve for direct play, or ``""`` when never direct-played."""
    entry = _SUFFIX_MIME.get(str(suffix).lower())
    return entry[1] if entry else ""


@dataclass(frozen=True)
class Route:
    """How the host will deliver one item to one screen."""

    kind: str              # "video" or "audio"
    mode: str              # "direct" or "transcode"
    mime: str              # Content-Type the screen will receive
    reason: str = ""       # human sentence when transcoding is needed

    def public(self) -> dict:
        return {"kind": self.kind, "mode": self.mode, "mime": self.mime,
                "reason": self.reason}


def choose_route(suffix: str, capabilities: frozenset[str] | set[str],
                 *, can_transcode: bool) -> Route:
    """Pick direct play when the browser reports support; otherwise transcode.

    Raises ``ScreenError(415)`` with an actionable reason when neither works.
    """
    kind = media_kind(suffix)
    if kind is None:
        raise ScreenError(415, "That file type cannot be played on a screen")
    mime = direct_mime(suffix)
    if mime and mime in capabilities:
        return Route(kind, "direct", mime)
    if not can_transcode:
        raise ScreenError(
            415, "This screen cannot play that format and the host has no "
                 "FFmpeg to convert it")
    out_mime = "video/mp4" if kind == "video" else "audio/mp4"
    why = ("This screen's browser cannot play the original format, so the host "
           "converts it on the fly.")
    return Route(kind, "transcode", out_mime, why)


def clean_name(value: object, fallback: str = "Screen") -> str:
    """Printable, bounded display name."""
    if not isinstance(value, str):
        return fallback
    text = _CONTROL.sub("", value).strip()
    text = re.sub(r"\s+", " ", text)[:MAX_NAME].strip()
    return text or fallback


def clean_text(value: object, limit: int) -> str:
    """Printable single-line text bounded to *limit* characters."""
    if not isinstance(value, str):
        return ""
    return re.sub(r"\s+", " ", _CONTROL.sub("", value)).strip()[:limit]


def clean_capabilities(value: object) -> frozenset[str]:
    """Keep only well-known MIME types from an untrusted capability list."""
    if not isinstance(value, (list, tuple)):
        return frozenset()
    return frozenset(item for item in value[:64]
                     if isinstance(item, str) and item in KNOWN_MIMES)


def _number(value: object, upper: float = MAX_POSITION) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        number = float(value)
    except OverflowError:  # an oversized JSON integer: clamp, or reject if negative
        return float(upper) if value > 0 else None
    if not math.isfinite(number) or number < 0:
        return None
    return min(number, upper)


def _intent(action: str, item: object, start: object, value: object,
            follow: object) -> tuple:
    """Stable user inputs that identify one order, for command-ID reuse checks.

    Display metadata (title, duration, container suffix) is deliberately left out
    so a retry that only re-labels the same request still replays its receipt.
    """
    if action == "play":
        return (action, item if isinstance(item, str) else "",
                _number(start) or 0.0, bool(follow))
    if action == "seek":
        return (action, _number(value))
    if action == "volume":
        return (action, value if type(value) is int else None)
    if action == "board":
        return (action, value if isinstance(value, str) else None)
    if action == "karaoke":
        return (action, repr(value))
    return (action,)


@dataclass
class AppPlay:
    """What the room last started on an app row."""

    media: str = ""          # the app's own ID for it; "" when the room holds nothing there
    started: bool = False    # the app has reported playing it
    ordered: float = 0.0


class Apps(Protocol):
    """Where app rows come from."""

    # These two are called with the registry's lock held: they must not wait or call it back.
    def rows(self) -> list[tuple[str, str, bool]]:
        """(stable key, name the app gave, connected now), most recent first."""

    def refresh(self, screen: Screen, now: float) -> None:
        """Bring the row up to date with what the app last reported."""

    # These two are called without the lock.
    def find(self, path: str, screen: Screen) -> str:
        """The app's own ID for a queued file; ``ScreenError`` says what to do when it has none."""

    def deliver(self, screen_id: str) -> None:
        """Hand over the orders this row has waiting. Does nothing for a browser screen."""


@dataclass
class Screen:
    id: str
    name: str
    owner_key: str                  # hashed session key of the registering page
    owner_id: str                   # room participant id (for display only)
    capabilities: frozenset[str]
    registered: float
    last_seen: float
    _orders_changed: threading.Condition = field(repr=False, compare=False)
    state: str = "idle"
    position: float = 0.0
    duration: float = 0.0
    item: str = ""                  # queue ID currently loaded
    title: str = ""
    kind: str = ""                  # video/audio of the loaded item
    mode: str = ""                  # direct/transcode of the loaded item
    error: str = ""
    volume: int = 100
    volume_known: bool = False   # reported or ordered, not just the default
    volume_seq: int = 0          # last volume order; older reports predate it
    follow: bool = False            # advance through the shared queue
    conversion: object = None       # the newest one made for it
    broke_off: float = 0.0          # that one broke off in the middle: seconds to wait between tries to go on
    seq: int = 0                    # last order issued
    play_seq: int = 0               # seq of the last "play" order
    ack: int = 0                    # last order the screen says it applied
    orders: deque = field(default_factory=lambda: deque(maxlen=MAX_PENDING_ORDERS))
    commands: OrderedDict = field(default_factory=OrderedDict)
    anchor: dict | None = None  # latest play/stop order, kept after the mailbox evicts it
    resume_ack: int = 0  # reclaimed: this ack proves a new document applied the resume
    karaoke: screen_karaoke.Settings = field(default_factory=screen_karaoke.Settings)
    app: AppPlay | None = None  # set for a Jellyfin app, None for a browser

    def public(self, now: float) -> dict:
        age = max(0.0, now - self.last_seen)
        row = {
            "id": self.id, "name": self.name, "ready": age <= STALE_AFTER,
            "state": self.state, "position": round(self.position, 1),
            "duration": round(self.duration, 1), "item": self.item,
            "title": self.title, "kind": self.kind, "mode": self.mode,
            "error": self.error, "volume": self.volume, "follow": self.follow,
            "video": "video/mp4" in self.capabilities
                     or "video/webm" in self.capabilities,
        }
        return {**row, **self.karaoke.public()} if self.app is None else {**row, "app": True}

    def let_go(self) -> None:
        """Forget what was playing: nothing here belongs to the room any more."""
        self.follow, self.state, self.error = False, "idle", ""
        self.item = self.title = self.kind = self.mode = ""
        self.position = self.duration = 0.0
        self.karaoke.reset()
        if self.app is not None:
            self.app = AppPlay()


class ScreenRegistry:
    """Thread-safe, bounded registry of browser screens for one room."""

    def __init__(self, *, clock: Callable[[], float] = time.monotonic,
                 can_transcode: Callable[[], bool] = lambda: True) -> None:
        self._clock = clock
        self._can_transcode = can_transcode
        self._lock = threading.RLock()
        self._screens: dict[str, Screen] = {}
        self._ids = 0
        self.apps: Apps | None = None
        # Told of every report, with the lock held, so it must not wait. A sentence means the film did not end but was lost.
        self.watch: Callable[[str, int, str, str, float, float], str] | None = None

    # -- lifecycle -----------------------------------------------------------
    def _expire(self, now: float) -> None:
        if self.apps is not None:
            self._sync_apps(self.apps, now)
        for screen_id, screen in list(self._screens.items()):
            if now - screen.last_seen > SCREEN_TTL:
                self._drop_screen(screen_id)

    def _sync_apps(self, apps: Apps, now: float) -> None:
        """One row per connected app. A row outlives a lost connection as long as a browser's does."""
        held = {s.owner_key: s for s in self._screens.values() if s.app is not None}
        for key, name, connected in apps.rows():
            screen = held.get(key)
            if screen is None:
                if not connected or len(held) >= MAX_APPS:
                    continue
                screen = held[key] = Screen(
                    self._new_id(), self._unique_name(clean_name(name, "TV"), mark=APP_MARK), key, "",
                    frozenset(KNOWN_MIMES), now, now, threading.Condition(self._lock), app=AppPlay())
                self._screens[screen.id] = screen
            if connected:
                screen.last_seen = now
        for screen in held.values():
            apps.refresh(screen, now)

    def _drop_screen(self, screen_id: str) -> None:
        screen = self._screens.pop(screen_id)
        screen._orders_changed.notify_all()

    def _new_id(self) -> str:
        import secrets
        while True:
            screen_id = secrets.token_hex(4)
            if screen_id not in self._screens:
                return screen_id

    def register(self, owner_key: str, owner_id: str, name: object,
                 capabilities: object, *, claim: object = None) -> Screen:
        """Create or re-claim this session's screen. One screen per session."""
        now = self._clock()
        caps = clean_capabilities(capabilities)
        clean = clean_name(name)
        with self._lock:
            self._expire(now)
            existing = None
            if isinstance(claim, str) and _ID.fullmatch(claim):
                candidate = self._screens.get(claim)
                if candidate is not None and candidate.owner_key == owner_key:
                    existing = candidate
            if existing is None:
                for candidate in self._screens.values():
                    if candidate.owner_key == owner_key:
                        existing = candidate
                        break
            if existing is not None:
                existing.name = self._unique_name(clean, except_id=existing.id)
                existing.capabilities = caps
                existing.last_seen = now
                # The returning document has an empty player whatever the browser
                # applied before, so replay the current intent rather than only
                # the orders it missed (#752).
                if existing.anchor is not None:
                    existing.resume_ack = existing.anchor["seq"]
                elif existing.orders:
                    existing.resume_ack = existing.orders[0]["seq"]
                if existing.resume_ack:
                    existing._orders_changed.notify_all()
                return existing
            if sum(s.app is None for s in self._screens.values()) >= MAX_SCREENS:
                raise ScreenError(409, "This room already has the maximum number "
                                       "of screens")
            screen = Screen(self._new_id(), self._unique_name(clean), owner_key,
                            owner_id, caps, now, now, threading.Condition(self._lock))
            self._screens[screen.id] = screen
            return screen

    def _unique_name(self, name: str, *, except_id: str = "", mark: str = "") -> str:
        taken = {s.name for s in self._screens.values() if s.id != except_id}
        if name + mark not in taken:
            return name + mark
        for number in range(2, 100):
            suffix = f" {number}"
            candidate = f"{name[:MAX_NAME - len(suffix)]}{suffix}{mark}"
            if candidate not in taken:
                return candidate
        return name + mark

    def remove(self, screen_id: str, owner_key: str) -> bool:
        with self._lock:
            screen = self._screens.get(screen_id)
            if screen is None or screen.owner_key != owner_key:
                return False
            self._drop_screen(screen_id)
            return True

    def drop_owner_keys(self, keys: set[str] | frozenset[str]) -> int:
        """Remove screens whose paired session was revoked or expired."""
        with self._lock:
            doomed = [sid for sid, s in self._screens.items()
                      if s.owner_key in keys]
            for sid in doomed:
                self._drop_screen(sid)
            return len(doomed)

    def retain_owner_keys(self, is_active: Callable[[str], bool]) -> int:
        """Drop screens whose session is no longer valid."""
        with self._lock:
            doomed = [sid for sid, s in self._screens.items()
                      if s.app is None and not is_active(s.owner_key)]
            for sid in doomed:
                self._drop_screen(sid)
            return len(doomed)

    def close(self) -> None:
        with self._lock:
            for screen_id in list(self._screens):
                self._drop_screen(screen_id)

    # -- reads ---------------------------------------------------------------
    def snapshot(self) -> list[dict]:
        now = self._clock()
        with self._lock:
            self._expire(now)
            return [s.public(now) for s in sorted(
                self._screens.values(), key=lambda s: (s.registered, s.id))]

    def get(self, screen_id: str) -> Screen | None:
        with self._lock:
            self._expire(self._clock())
            return self._screens.get(screen_id)

    def capabilities(self, screen_id: str) -> frozenset[str]:
        screen = self.get(screen_id)
        return screen.capabilities if screen is not None else frozenset()

    # -- screen side: poll and report ---------------------------------------
    def poll(self, screen_id: str, owner_key: str, since: int,
             wait: float = 0.0) -> dict:
        """Return orders newer than *since*; optionally long-poll up to *wait*.

        Polling counts as contact, so an idle screen stays registered.
        """
        deadline = self._clock() + max(0.0, min(wait, POLL_WAIT_MAX))
        with self._lock:
            while True:
                now = self._clock()
                self._expire(now)
                screen = self._screens.get(screen_id)
                if screen is None or screen.owner_key != owner_key:
                    raise ScreenError(404, "This screen is no longer registered")
                screen.last_seen = now
                if screen.resume_ack or (
                        screen.orders and screen.orders[0]["seq"] > since + 1):
                    return self._resync(screen)
                pending = [dict(o) for o in screen.orders if o["seq"] > since]
                if pending or screen.karaoke.news or now >= deadline:
                    return {"seq": screen.seq, "orders": pending, "karaoke": screen.karaoke.told()}
                screen._orders_changed.wait(timeout=deadline - now)

    @staticmethod
    def _resync(screen: Screen) -> dict:
        """Answer a cursor that fell behind the bounded mailbox.

        Orders between the cursor and the oldest retained one are gone, so the
        screen cannot tell what it missed and must not apply later controls to a
        film that may have been replaced. Rebuild the current intent from the
        host instead: the latest play or stop order (resuming a play where the
        host last saw it) followed by whatever retained orders came after it.
        ``resync.from`` is the cursor the screen should adopt before applying
        ``orders``; it is also what a fresh poll must send to see no gap.
        """
        anchor = screen.anchor
        if anchor is None:
            orders = [dict(o) for o in screen.orders]
            return {"seq": screen.seq, "orders": orders, "karaoke": screen.karaoke.told(),
                    "resync": {"from": orders[0]["seq"] - 1}}
        first = dict(anchor)
        if first["kind"] == "play":
            first["start"] = round(screen.position, 1)
        later = [dict(o) for o in screen.orders if o["seq"] > anchor["seq"]]
        return {"seq": screen.seq, "orders": [first, *later], "karaoke": screen.karaoke.told(),
                "resync": {"from": anchor["seq"] - 1}}

    def report(self, screen_id: str, owner_key: str, report: dict) -> dict:
        """Record the screen's playback state. Returns follow-on information.

        ``advance`` is the finished item's ID when the screen is following the
        shared queue and an order newer than the finished play has not already
        replaced it; the caller decides what comes next.
        """
        if not isinstance(report, dict):
            raise ScreenError(400, "Report must be a JSON object")
        state = report.get("state")
        if state not in STATES:
            raise ScreenError(400, "Unknown playback state")
        now = self._clock()
        with self._lock:
            self._expire(now)
            screen = self._screens.get(screen_id)
            if screen is None or screen.owner_key != owner_key:
                raise ScreenError(404, "This screen is no longer registered")
            screen.last_seen = now
            ack = report.get("ack")
            if (isinstance(ack, int) and not isinstance(ack, bool)
                    and 0 <= ack <= screen.seq):
                screen.ack = max(screen.ack, ack)
                if screen.resume_ack and ack >= screen.resume_ack:
                    screen.resume_ack = 0
            previous = screen.state
            # Legacy clients omit play_seq. Accept them only before any play or
            # stop generation exists; otherwise their playback evidence is
            # ambiguous and may describe an item that has already been replaced.
            about = report.get("play_seq")
            current = not screen.resume_ack and (
                (isinstance(about, int) and not isinstance(about, bool)
                 and about == screen.play_seq)
                or ("play_seq" not in report and screen.play_seq == 0)
            )
            advance, again, lost = "", 0.0, ""
            if current:
                screen.position = _number(report.get("position")) or 0.0
                duration = _number(report.get("duration"))
                if duration is not None and duration > 0:
                    screen.duration = duration
                volume = report.get("volume")
                if (isinstance(volume, int) and not isinstance(volume, bool)
                        and 0 <= volume <= 100
                        and screen.ack >= screen.volume_seq):
                    screen.volume, screen.volume_known = volume, True
                # A program that died looks like the end of the film from there. Near its end, take it for the end.
                # A conversion that could not begin is an error there, which the page may still have tries for.
                if screen.broke_off and (state == "ended" or state == "error" and report.get("tries") is True) \
                        and not 0 < screen.duration - NEAR_END <= screen.position:
                    state, again = "buffering", screen.broke_off
                error = report.get("error")
                lost = "" if self.watch is None else self.watch(
                    screen.id, screen.play_seq, screen.item, state, screen.position, screen.duration)
                if lost:
                    state, error = "error", lost
                screen.error = clean_text(error, 120) if state == "error" else ""
                screen.state = state
                screen.karaoke.report(report.get("karaoke"))
                if state == "ended" and previous != "ended" and screen.follow \
                        and screen.item:
                    advance = screen.item
            return {"advance": advance, "play_seq": screen.play_seq, "again": again, "lost": lost}

    def converting(self, owner_key: str, item: str) -> object:
        """A conversion of *item* begins for this session's screen; hand the answer to ``broke``."""
        ticket = object()
        with self._lock:
            for screen in self._screens.values():
                if screen.owner_key == owner_key and screen.item == item:
                    screen.conversion, screen.broke_off = ticket, 0.0
        return ticket

    def broke(self, conversion: object, rest: float, length: float = 0.0) -> None:
        """The conversion broke off: *rest* seconds between tries to go on. *length* of the film, if nobody told it yet."""
        with self._lock:
            for screen in self._screens.values():
                if conversion is not None and screen.conversion is conversion:
                    screen.broke_off = rest
                    screen.duration = screen.duration or length

    # -- app side ------------------------------------------------------------
    def take(self, screen_id: str) -> list[dict]:
        """The orders an app has not been given yet, oldest first. They are given once."""
        with self._lock:
            screen = self._screens.get(screen_id)
            if screen is None or screen.app is None:
                return []
            orders = list(screen.orders)
            screen.orders.clear()
            return orders

    def with_app(self, key: str, change: Callable[[Screen], Any]) -> Any:
        """Run ``change`` on an app's row under the lock; None when it has no row."""
        with self._lock:
            screen = next((s for s in self._screens.values() if s.app is not None and s.owner_key == key), None)
            return change(screen) if screen is not None else None

    # -- controller side -----------------------------------------------------
    @staticmethod
    def _stop(screen: Screen, order: dict) -> None:
        """Unload the screen's item and queue the stop order (caller holds the lock)."""
        screen.play_seq = order["seq"]
        screen.follow = False
        screen.state = "idle"
        screen.item = screen.title = screen.kind = screen.mode = ""
        screen.position = screen.duration = 0.0
        screen.karaoke.reset()
        if screen.app is not None:
            screen.app = AppPlay()
        screen.anchor = dict(order)
        screen.orders.append(order)

    def command(self, screen_id: str, action: str, *, command_id: object = None,
                item: str = "", title: str = "", duration: float = 0.0,
                suffix: str = "", value: object = None,
                follow: bool = False, start: float = 0.0,
                expected_play_seq: int | None = None, guest: bool = False, media: str = "", sung: bool = False) -> dict:
        """Issue one fenced order to a screen; identical retries are idempotent."""
        if action not in ACTIONS:
            raise ScreenError(400, "Unsupported screen action")
        if command_id is not None and (
                not isinstance(command_id, str)
                or not _COMMAND_ID.fullmatch(command_id)):
            raise ScreenError(400, "Command ID is invalid")
        now = self._clock()
        with self._lock:
            self._expire(now)
            screen = self._screens.get(screen_id)
            if screen is None:
                raise ScreenError(404, "That screen is no longer here")
            if (expected_play_seq is not None
                    and screen.play_seq != expected_play_seq):
                raise ScreenError(409, "Playback changed before the next item could start")
            intent = _intent(action, item, start, value, follow)
            if command_id is not None and command_id in screen.commands:
                stored_intent, stored_receipt = screen.commands[command_id]
                if stored_intent != intent:
                    raise ScreenError(
                        409, "That command ID was already used for a different request")
                screen.commands.move_to_end(command_id)
                return dict(stored_receipt)
            if screen.app is not None and action == "board":
                raise ScreenError(409, "A Jellyfin app cannot show the quiz board. Open the screen page on that TV instead.")
            if screen.app is not None and action == "karaoke":
                raise ScreenError(409, "A Jellyfin app has no karaoke settings. Open the screen page on that TV instead.")
            if screen.app is not None and action == "play" and not media:
                raise ScreenError(415, "A Jellyfin app can only play files from a shared library folder")
            if now - screen.last_seen > STALE_AFTER:
                raise ScreenError(409, "That screen is not responding right now")
            order: dict = {"kind": action}
            if action == "play":
                if not _ITEM.fullmatch(item or ""):
                    raise ScreenError(400, "Choose something from the queue")
                # An app fetches the film itself and settles the format when it does.
                route = choose_route(suffix, screen.capabilities, can_transcode=self._can_transcode())\
                    if screen.app is None else Route(media_kind(suffix) or "video", "direct", "")
                begin = _number(start) or 0.0
                base = f"/api/media/{item}"
                convert = f"{base}?mode=transcode" if self._can_transcode() else ""
                order.update(item=item, title=clean_name(title, "Untitled"),
                             duration=round(float(duration or 0.0), 1),
                             start=begin, route=route.public(),
                             url=convert if route.mode == "transcode" else base,
                             # Used by the screen if the browser accepts the
                             # container but cannot decode its codecs.
                             fallback=convert if route.mode == "direct" else "",
                             follow=bool(follow))
                if sung:  # its words are ready: the screen shows them unasked
                    order["sung"] = True
            elif action == "seek":
                position = _number(value)
                if position is None:
                    raise ScreenError(400, "Seek position must be a number")
                order["value"] = position
            elif action == "volume":
                if (isinstance(value, bool) or not isinstance(value, int)
                        or not 0 <= value <= 100):
                    raise ScreenError(400, "Volume must be from 0 to 100")
                if guest:  # under the lock, after replay: a retry keeps its receipt
                    value = volume_ceiling.guest_percent(
                        value, screen.volume if screen.volume_known else None)
                    if value is None:
                        raise ScreenError(409, guest_messages.GUEST_VOLUME_LIMITED)
                order["value"] = value
            elif action == "board":
                # The screen leaves its player page to show the SuperQuiz board, so it
                # must be idle; the address is built here from a checked room code.
                if not isinstance(value, str) or not _BOARD_ROOM.fullmatch(value):
                    raise ScreenError(400, "That quiz room code is not valid")
                if screen.item and screen.state not in {"ended", "error", "idle"}:
                    raise ScreenError(409, "That screen is playing something. Stop it first.")
                order["url"] = f"/superquiz/tv?room={value}&from=screen"
            elif action in {"pause", "resume", "karaoke"} and not screen.item:
                raise ScreenError(409, "Nothing is playing on that screen")
            elif action == "karaoke" and (refused := screen.karaoke.order(value)):
                raise ScreenError(*refused)
            if action == "board" and screen.item:
                # A finished video is still loaded: stop the player before leaving it.
                screen.seq += 1
                self._stop(screen, {"kind": "stop", "seq": screen.seq})
            if action != "karaoke":     # settings are told with every poll, not queued
                screen.seq += 1
            order["seq"] = screen.seq
            if action == "play":
                screen.karaoke.reset()
                screen.play_seq = screen.seq
                screen.conversion, screen.broke_off = None, 0.0
                screen.item = order["item"]
                screen.title = order["title"]
                screen.kind = order["route"]["kind"]
                screen.mode = order["route"]["mode"]
                screen.duration = order["duration"]
                screen.position = order["start"]
                screen.state = "loading"
                screen.error = ""
                screen.follow = order["follow"]
                if screen.app is not None:
                    screen.app = AppPlay(media, ordered=now)
                    order["media"] = media
            if action == "play":
                screen.anchor = dict(order)
            elif action == "volume":
                screen.volume, screen.volume_known = order["value"], True
                screen.volume_seq = screen.seq
            if action == "stop":
                self._stop(screen, order)
            elif action != "karaoke":
                screen.orders.append(order)
            receipt = {"ok": True, "seq": screen.seq, "screen": screen.id}
            if command_id is not None:
                screen.commands[command_id] = (intent, receipt)
                while len(screen.commands) > COMMAND_CACHE:
                    screen.commands.popitem(last=False)
            screen._orders_changed.notify_all()
            return dict(receipt)
