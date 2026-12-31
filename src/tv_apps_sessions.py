"""Which TV apps are here, what each is playing, and the live connection to every one of them.

An app says what it can do, opens ``/socket``, and reports its playback. Everyone's apps see each
other, as everyone in the room sees the room's screens. Nothing is sent to an app while the lock
is held, so a TV that stalls delays only its own messages.
"""
from __future__ import annotations

import json
import sqlite3
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

import error_log
import task_runtime
import tv_apps_http
import tv_apps_library
import tv_apps_progress
import tv_apps_remote
import tv_apps_socket
from tv_apps_auth import Session
from tv_apps_http import HttpError, Request, Response, empty, reply

TICKS = tv_apps_progress.TICKS
MAX_LIVE, MAX_SOCKETS, SOCKETS_EACH = 128, 64, 4     # sockets hold listener connections (128 in all)
MAX_QUEUE = 300
KEEP_LISTED = 16 * 60.0                         # an app that says nothing leaves the list
LOST_AFTER = 5 * 60.0                           # playing, but neither connected nor reporting
GUESS_AHEAD = 30.0                              # how far a place is carried on between reports
TICK = 1.0
_STATE = ("VolumeLevel", "AudioStreamIndex", "SubtitleStreamIndex", "MediaSourceId", "PlayMethod", "LiveStreamId")


@dataclass
class Playing:
    item: tv_apps_library.Item
    duration: float                             # seconds, 0 when unknown
    shown: dict                                 # the item as apps see it, made once per film
    position: float = 0.0
    at: float = 0.0                             # when ``position`` was true
    paused: bool = False
    report: dict = field(default_factory=dict)  # the app's last report, for the fields nobody interprets


@dataclass
class Live:
    session: Session
    seen: float
    capabilities: dict
    listed: bool = True
    playing: Playing | None = None
    viewing: dict | None = None
    checked_in: float | None = None
    paused_since: float | None = None
    sockets: list[tv_apps_socket.Socket] = field(default_factory=list)


# Called with (session id, "start" | "progress" | "stop", the playing state) after each report.
Listener = Callable[[str, str, Playing], None]


def message(kind: str, data: Any = None) -> str:
    body: dict[str, Any] = {"MessageId": uuid.uuid4().hex}
    if data is not None:
        body["Data"] = data
    return json.dumps({**body, "MessageType": kind}, ensure_ascii=False, separators=(",", ":"))


def iso(at: float | None) -> str:
    if at is None:
        return "0001-01-01T00:00:00.0000000Z"
    return datetime.fromtimestamp(at, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f") + "0Z"


def seconds(value: object) -> float | None:
    """Ticks from an app as seconds; None for anything that is not a sensible place."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value < 1 << 50:
        return None
    return value / TICKS


def _names(value: object) -> list[str]:
    return [str(name)[:64] for name in value[:64]] if isinstance(value, list) else []


class Sessions:
    def __init__(self, service: Any, *, clock: Callable[[], float] = time.monotonic,
                 now: Callable[[], float] = time.time) -> None:
        self.service = service
        self._clock, self._now = clock, now
        self._lock = threading.RLock()
        self._live: dict[str, Live] = {}
        self._watching: dict[tv_apps_socket.Socket, list[float]] = {}    # socket -> [every, next due]
        self._places = tv_apps_progress.Places(service.store, clock=clock, now=now)
        self._ticking = False
        self.on_report: list[Listener] = []

    # -- who is here -----------------------------------------------------
    def note(self, session: Session) -> Live:
        """The live record of a signed-in app, made on its first word to us."""
        replaced: list[Live] = []
        with self._lock:
            live = self._live.get(session.id)
            if live is None:
                live = self._live[session.id] = Live(session, self._clock(), self._known(session))
                replaced = self._make_room(session)
            live.session, live.seen, live.listed = session, self._clock(), True
        for old in replaced:
            self._ended(old, old.playing)
            for link in old.sockets:
                link.close()
        return live

    def _make_room(self, session: Session) -> list[Live]:
        """One record per app: signing in again, or as someone else, replaces the earlier one."""
        old = [live for live in self._live.values() if live.session.id != session.id and session.device_id
               and (live.session.device_id, live.session.client) == (session.device_id, session.client)]
        spare = sorted((live for live in self._live.values() if not live.sockets and live.session.id != session.id),
                       key=lambda live: live.seen)
        for live in old + spare[:max(0, len(self._live) - len(old) - MAX_LIVE)]:
            self._live.pop(live.session.id, None)
        return old

    @staticmethod
    def _key(session: Session) -> str:
        return "capabilities:" + tv_apps_library.item_id(session.client, session.device_id)

    def _known(self, session: Session) -> dict:
        """An app says what it can do once; it must still be true after this computer restarts."""
        return (self.service.store.pref(session.user.id, self._key(session)) if session.device_id else {}) or {
            "PlayableMediaTypes": [], "SupportedCommands": [], "SupportsMediaControl": False,
            "SupportsPersistentIdentifier": True}

    def set_capabilities(self, session: Session, told: dict) -> None:
        kept = {"PlayableMediaTypes": _names(told.get("PlayableMediaTypes")),
                "SupportedCommands": _names(told.get("SupportedCommands")),
                "SupportsMediaControl": told.get("SupportsMediaControl") is True,
                "SupportsPersistentIdentifier": told.get("SupportsPersistentIdentifier") is not False}
        live = self.note(session)
        with self._lock:
            changed, live.capabilities = live.capabilities != kept, kept
        if changed and session.device_id:
            self.service.store.set_pref(session.user.id, self._key(session), kept)

    def get(self, session_id: str) -> Live | None:
        with self._lock:
            return self._live.get(tv_apps_library.clean_id(session_id))

    def listing(self) -> list[Live]:
        with self._lock:
            return sorted((live for live in self._live.values() if live.listed),
                          key=lambda live: live.seen, reverse=True)

    def controllable(self, live: Live) -> bool:
        return bool(live.sockets) and live.capabilities["SupportsMediaControl"] is True

    def idle_for(self, live: Live) -> float:
        return self._clock() - live.seen

    def position(self, playing: Playing) -> float:
        """Where the film is now: the last report carried on, never far and never past the end."""
        ahead = 0.0 if playing.paused else min(GUESS_AHEAD, max(0.0, self._clock() - playing.at))
        place = playing.position + ahead
        return min(place, playing.duration) if playing.duration else place

    # -- playback reports ------------------------------------------------
    def report(self, session: Session, kind: str, told: dict) -> None:
        """``kind`` is start, progress or stop. An item the house no longer has changes nothing."""
        item = self.service.library.item(told.get("ItemId"))
        if item is None or not item.key:
            return
        place, uid = seconds(told.get("PositionTicks")), session.user.id
        live = self.note(session)
        with self._lock:
            known = live.playing if live.playing and live.playing.item.id == item.id else None
        playing = known or Playing(item, _duration(self.service, item), _shown(self.service, session, item))
        with self._lock:
            changed = playing.paused != (told.get("IsPaused") is True)
            at = self.position(playing) if place is None else place
            playing.position = min(at, playing.duration) if playing.duration else at
            playing.at, playing.paused = self._clock(), told.get("IsPaused") is True
            playing.report = {**playing.report, **_kept(told)}
            live.checked_in = self._now()
            live.paused_since = (live.paused_since or live.checked_in) if playing.paused and kind != "stop" else None
            replaced = live.playing if kind != "stop" and not known else None   # some apps never say it stopped
            if kind != "stop":
                live.playing = playing
            elif known:
                live.playing = None
        self._ended(live, replaced)
        self._save(uid, kind, told, playing, place, at_once=changed or kind == "stop")
        if kind != "progress":
            self.user_data_changed(uid, [item.id])
        if kind == "stop":
            self._ended(live, playing)
        else:
            self._tell(live.session.id, kind, playing)
        self._keep_ticking()

    def _save(self, uid: str, kind: str, told: dict, playing: Playing, place: float | None, *, at_once: bool) -> None:
        key = playing.item.saved_as
        tracks = {name: told[field] for name, field in (("audio", "AudioStreamIndex"), ("subtitle", "SubtitleStreamIndex"))
                  if type(told.get(field)) is int and -1 <= told[field] < 1000}
        if kind == "start":
            self._places.started(uid, key)
        elif kind == "stop" and place is None and told.get("Failed") is not True:
            self._places.finished(uid, key)
        elif place is not None and told.get("Failed") is not True:
            self._places.moved(uid, key, {**tv_apps_progress.settle(playing.position, playing.duration), **tracks},
                               at_once=at_once)

    def _tell(self, session_id: str, kind: str, playing: Playing) -> None:
        for listener in list(self.on_report):
            listener(session_id, kind, playing)

    def _ended(self, live: Live, playing: Playing | None) -> None:
        """This film is over on this app, whether it said so or vanished: free what fed it."""
        if playing is not None:
            stopped = getattr(self.service.playback, "stopped", None)       # the playback part, once it lands
            if stopped is not None and playing.report.get("PlaySessionId"):
                stopped(playing.report["PlaySessionId"])
            self._tell(live.session.id, "stop", playing)

    # -- live connections --------------------------------------------------
    def serve(self, session: Session, link: tv_apps_socket.Socket) -> None:
        """Own one app's connection until it ends; runs on that request's thread."""
        live = self.note(session)
        with self._lock:
            full = sum(len(other.sockets) for other in self._live.values()) >= MAX_SOCKETS
            if not full:
                live.sockets.append(link)
                crowd = live.sockets[:-SOCKETS_EACH]
        if full:
            link.close(1013)
            return
        for old in crowd:
            old.close()
        self._keep_ticking()
        try:
            link.send(message("ForceKeepAlive", int(tv_apps_socket.IDLE_SECONDS)))
            for text in link.messages():
                self._heard(session, link, text)
        finally:
            self._left(live, link)

    def _heard(self, session: Session, link: tv_apps_socket.Socket, text: str) -> None:
        try:
            told = json.loads(text)
        except (ValueError, RecursionError):
            link.close(1007)
            return
        kind = told.get("MessageType") if isinstance(told, dict) else None
        self.note(session)
        if kind == "KeepAlive":
            link.send(message("KeepAlive"))
        elif kind == "SessionsStart":
            with self._lock:                    # "first delay, every" in milliseconds
                self._watching[link] = [_every(told.get("Data")), self._clock()]
        elif kind == "SessionsStop":
            with self._lock:
                self._watching.pop(link, None)

    def _left(self, live: Live, link: tv_apps_socket.Socket) -> None:
        with self._lock:
            self._watching.pop(link, None)
            if link in live.sockets:
                live.sockets.remove(link)
            if not live.sockets and live.playing is None:
                live.listed = False             # until its next word, as the reference server does
        self._flush(everything=True)

    def send(self, session_id: str, kind: str, data: Any) -> bool:
        """One instruction to one app, on its newest connection. False when nobody is listening."""
        live = self.get(session_id)
        with self._lock:
            links = list(reversed(live.sockets)) if live else []
        return any(link.send(message(kind, data)) for link in links)

    def _send_all(self, kind: str, data: Any, *, uid: str | None = None) -> None:
        with self._lock:
            links = [link for live in self._live.values() if uid in (None, live.session.user.id) for link in live.sockets]
        text = message(kind, data) if links else ""
        for link in links:
            link.send(text)

    def user_data_changed(self, user_id: str, item_ids: list[str]) -> None:
        """Tell one person's other apps that something was watched, marked or favourited."""
        with self._lock:
            session = next((live.session for live in self._live.values()
                            if live.session.user.id == user_id and live.sockets), None)
        if session is None:
            return
        changed: dict[str, dict] = {}
        for item_id in item_ids:
            item = self.service.library.item(item_id)
            while item is not None and item.id not in changed:      # and the season, series or view above it
                changed[item.id] = _user_data(self.service, session, item)
                item = self.service.library.item(item.parent) if item.parent else None
        if changed:
            self._send_all("UserDataChanged", {"UserId": user_id, "UserDataList": list(changed.values())}, uid=user_id)

    def library_changed(self, *, added: list[str] | None = None, updated: list[str] | None = None,
                        removed: list[str] | None = None) -> None:
        self._send_all("LibraryChanged", {
            "FoldersAddedTo": [], "FoldersRemovedFrom": [], "ItemsAdded": added or [], "ItemsRemoved": removed or [],
            "ItemsUpdated": updated or [], "CollectionFolders": [], "IsEmpty": not (added or updated or removed)})

    def end(self, session_id: str) -> None:
        """This app signed out: close its connections and forget it."""
        with self._lock:
            live = self._live.pop(session_id, None)
        self._flush(everything=True)
        if live is not None:
            self._ended(live, live.playing)
            for link in live.sockets:
                link.close()

    def close_all(self) -> None:
        """Close every app's live connection. Used when everyone is signed out and when the room ends."""
        with self._lock:
            gone, self._live = list(self._live.values()), {}
            self._watching.clear()
        self._flush(everything=True)
        for live in gone:
            self._ended(live, live.playing)
            for link in live.sockets:
                link.close(1001)

    # -- the slow clock ------------------------------------------------------
    def _keep_ticking(self) -> None:
        """One thread while any app is here, none while none is."""
        with self._lock:
            if self._ticking or not self._live:
                return
            self._ticking = True
        runtime = task_runtime.shared()
        if runtime.spawn_daemon("tv-apps-clock", runtime.scope(), self._run_clock, thread_name="sc-tv-apps-clock") is None:
            with self._lock:
                self._ticking = False

    def _run_clock(self, scope: task_runtime.Scope) -> None:
        while not scope.wait(TICK):
            self.tick()
            with self._lock:
                if not self._live:
                    self._ticking = False
                    return
        with self._lock:
            self._ticking = False

    def tick(self) -> None:
        now = self._clock()
        with self._lock:
            due = [link for link, plan in self._watching.items() if plan[1] <= now]
            for link in due:
                self._watching[link][1] = now + self._watching[link][0]
            lost = [(live, live.playing) for live in self._live.values()
                    if live.playing and not live.sockets and now - live.playing.at > LOST_AFTER]
            for live, _playing in lost:
                live.playing = None
            for key in [k for k, live in self._live.items()
                        if not live.sockets and not live.playing and now - live.seen > KEEP_LISTED]:
                del self._live[key]
        self._flush()
        for live, playing in lost:
            self._ended(live, playing)
        if due:
            text = message("Sessions", [self.info(live) for live in self.listing()])
            for link in due:
                link.send(text)

    def _flush(self, *, everything: bool = False) -> None:
        try:
            self._places.flush(everything=everything)
        except sqlite3.Error:                   # kept, and tried again on the next tick
            error_log.log_throttled("tv_apps.places", error_log.site_tag("other")
                                    + "Could not save where a TV app stopped", code="runtime.background_job_failed")

    # -- as other apps see it --------------------------------------------------
    def info(self, live: Live) -> dict:
        """SessionInfoDto."""
        with self._lock:
            session, playing, able = live.session, live.playing, live.capabilities
            state: dict[str, Any] = {"CanSeek": False, "IsPaused": False, "IsMuted": False,
                                     "RepeatMode": "RepeatNone", "PlaybackOrder": "Default"}
            found = {"PlayState": state, "AdditionalUsers": [], "Capabilities": able,
                     "PlayableMediaTypes": able["PlayableMediaTypes"], "Id": session.id,
                     "UserId": session.user.id, "UserName": session.user.name, "Client": session.client,
                     "LastActivityDate": iso(self._now() - max(0.0, self._clock() - live.seen)),
                     "LastPlaybackCheckIn": iso(live.checked_in), "DeviceName": session.device,
                     "DeviceId": session.device_id, "ApplicationVersion": session.version, "IsActive": True,
                     "SupportsMediaControl": able["SupportsMediaControl"],
                     "SupportsRemoteControl": self.controllable(live), "NowPlayingQueue": [],
                     "HasCustomDeviceName": False, "ServerId": self.service.server_id,
                     "SupportedCommands": able["SupportedCommands"]}
            if live.paused_since is not None:
                found["LastPausedDate"] = iso(live.paused_since)
            if live.viewing is not None:
                found["NowViewingItem"] = live.viewing
            if playing is not None:
                told = playing.report
                state.update({key: told[key] for key in (*_STATE, "RepeatMode", "PlaybackOrder") if key in told},
                             PositionTicks=round(self.position(playing) * TICKS), CanSeek=told.get("CanSeek") is True,
                             IsPaused=playing.paused, IsMuted=told.get("IsMuted") is True)
                found.update(NowPlayingItem=playing.shown, NowPlayingQueue=told.get("NowPlayingQueue", []))
                if "PlaylistItemId" in told:
                    found["PlaylistItemId"] = told["PlaylistItemId"]
        return found


def _every(value: object) -> float:
    try:
        return min(60.0, max(1.0, float(str(value).split(",")[1]) / 1000))
    except (IndexError, ValueError):
        return 1.0


def _kept(told: dict) -> dict:
    """The parts of a report that are shown to other apps, checked and bounded."""
    kept: dict[str, Any] = {}
    for key in ("VolumeLevel", "AudioStreamIndex", "SubtitleStreamIndex"):
        if type(told.get(key)) is int and -1 <= told[key] < 1000:
            kept[key] = told[key]
    for key in ("MediaSourceId", "PlayMethod", "LiveStreamId", "PlaySessionId", "PlaylistItemId", "RepeatMode",
                "PlaybackOrder"):
        if isinstance(told.get(key), str) and len(told[key]) <= 128:
            kept[key] = told[key]
    for key in ("CanSeek", "IsMuted"):
        if isinstance(told.get(key), bool):
            kept[key] = told[key]
    queue = told.get("NowPlayingQueue")
    if isinstance(queue, list):
        kept["NowPlayingQueue"] = [{"Id": str(row.get("Id"))[:64], "PlaylistItemId": str(row.get("PlaylistItemId"))[:64]}
                                   for row in queue[:MAX_QUEUE] if isinstance(row, dict)]
    return kept


def _duration(service: Any, item: tv_apps_library.Item) -> float:
    value = service.library.facts(item).get("duration")
    return float(value) if isinstance(value, (int, float)) and 0 < value < 1e6 else 0.0


def _dto() -> Any:
    try:
        import tv_apps_dto                      # the browsing part; until it lands, the bare facts below
    except ImportError:
        return None
    return tv_apps_dto


def _shown(service: Any, session: Session, item: tv_apps_library.Item) -> dict:
    dto = _dto()
    if dto is not None:
        return dto.item_dto(service, session, item)
    return {"Name": item.name, "ServerId": service.server_id, "Id": item.id, "Type": item.kind, "MediaType": "Video",
            "IsFolder": False, "RunTimeTicks": round(_duration(service, item) * TICKS)}


def _user_data(service: Any, session: Session, item: tv_apps_library.Item) -> dict:
    dto = _dto()
    if dto is not None:
        return dto.user_data(service, session, item)
    play = service.store.play(session.user.id, item.saved_as)
    found = {"PlaybackPositionTicks": round(play.position * TICKS), "PlayCount": play.count,
             "IsFavorite": play.favourite, "Played": play.played, "Key": item.id, "ItemId": item.id}
    return found if play.last is None else {**found, "LastPlayedDate": iso(play.last)}


# -- routes ------------------------------------------------------------------
def _socket(service: Any, request: Request) -> Response:
    session = request.session
    return tv_apps_socket.accept(request, lambda link: service.sessions.serve(session, link))


def _capabilities(service: Any, request: Request) -> Response:
    service.sessions.set_capabilities(request.session, {
        "PlayableMediaTypes": request.q_list("playableMediaTypes"),
        "SupportedCommands": request.q_list("supportedCommands"),
        "SupportsMediaControl": request.q_bool("supportsMediaControl"),
        "SupportsPersistentIdentifier": request.q_bool("supportsPersistentIdentifier", True)})
    return empty()


def _capabilities_full(service: Any, request: Request) -> Response:
    service.sessions.set_capabilities(request.session, request.json())
    return empty()


def _reported(kind: str) -> tv_apps_http.Handler:
    def handler(service: Any, request: Request) -> Response:
        service.sessions.report(request.session, kind, request.json())
        return empty()
    return handler


def _ping(service: Any, request: Request) -> Response:
    if not request.q("playSessionId"):
        raise HttpError(400)
    service.sessions.note(request.session)
    return empty()


def _viewing(service: Any, request: Request) -> Response:
    item = service.library.item(request.q("itemId"))
    if item is None:
        raise HttpError(400)
    service.sessions.note(request.session).viewing = _shown(service, request.session, item)
    return empty()


def _list(service: Any, request: Request) -> Response:
    sessions = service.sessions
    sessions.note(request.session)
    rows, within = sessions.listing(), request.q_int("activeWithinSeconds")
    if request.q("deviceId"):
        rows = [live for live in rows if live.session.device_id == request.q("deviceId")]
    if request.q("controllableByUserId"):       # anyone in the house may control any app, as in the room
        rows = [live for live in rows if sessions.controllable(live)]
    if within:
        rows = [live for live in rows if sessions.idle_for(live) <= within]
    return reply([sessions.info(live) for live in rows])


def _logout(service: Any, request: Request) -> Response:
    service.auth.sign_out(request)
    service.sessions.end(request.session.id)
    return empty()


def register(router: tv_apps_http.Router) -> None:
    tv_apps_remote.register(router)
    router.add("GET", "/socket", _socket)
    router.add("GET", "/Sessions", _list)
    router.add("POST", "/Sessions/Capabilities", _capabilities)
    router.add("POST", "/Sessions/Capabilities/Full", _capabilities_full)
    router.add("POST", "/Sessions/Playing", _reported("start"))
    router.add("POST", "/Sessions/Playing/Progress", _reported("progress"))
    router.add("POST", "/Sessions/Playing/Stopped", _reported("stop"))
    router.add("POST", "/Sessions/Playing/Ping", _ping)
    router.add("POST", "/Sessions/Viewing", _viewing)
    router.add("POST", "/Sessions/Logout", _logout)
