"""HTTP routes for room screens, kept out of ``portal`` to keep that file small.

``route`` is called by the portal handler for every request. It returns ``True``
when it handled (and answered) the request. All state-changing routes need the
paired session cookie *and* the CSRF token, exactly like the rest of the room;
media and poll reads need the cookie only.
"""
from __future__ import annotations

from collections import OrderedDict
from ipaddress import IPv4Address
import re
import sys
import threading
import time
from urllib.parse import parse_qs, urlsplit

import paths
import portal_join
import portal_media
import portal_local_preview_http
import portal_screen_page
import portal_screens
import portal_routing

_SCREEN_ROUTE = re.compile(r"^/api/screens/([a-f0-9]{8})(?:/(poll|report|command|lyrics|music))?$")
_PREPARATION_ROUTE = "/api/screens/preparation"
_TV_CODE_ROUTE = "/api/screens/quick-connect"
_MEDIA_ROUTE = re.compile(r"^/api/media/([A-Za-z0-9_-]{1,64})$")
_PATH_TTL = 3.0
_PATH_CAPACITY = 64
_STREAM_TIMEOUT = 60.0


class _PathCache:
    """Tiny TTL cache so a ranged <video> does not hop to GTK for every chunk."""

    def __init__(self, clock=time.monotonic) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._items: OrderedDict[str, tuple[float, dict]] = OrderedDict()

    def get(self, item: str) -> dict | None:
        with self._lock:
            entry = self._items.get(item)
            if entry is None or entry[0] <= self._clock():
                self._items.pop(item, None)
                return None
            return entry[1]

    def put(self, item: str, value: dict) -> None:
        with self._lock:
            self._items[item] = (self._clock() + _PATH_TTL, value)
            self._items.move_to_end(item)
            while len(self._items) > _PATH_CAPACITY:
                self._items.popitem(last=False)

    def clear(self) -> None:
        with self._lock:
            self._items.clear()


def attach(server) -> None:
    """Give a portal server its screen registry and media-path cache."""
    server.screens = portal_screens.ScreenRegistry(
        clock=server.clock, can_transcode=portal_media.can_transcode)
    server.tv_apps = None       # set by tv_apps.attach, which only runs when the host switched it on
    server.songs = None         # made by _songs on first use
    server.preparer = None      # made by portal_screen_preparation on first use
    server.media_paths = _PathCache(clock=server.clock)
    server.local_renditions = portal_local_preview_http.Renditions()
    server.local_progressive = portal_local_preview_http.Progressive()
    if (paths.data_dir() / "karaoke" / "jobs.json").is_file():  # songs a restart interrupted
        import portal_screen_preparation
        portal_screen_preparation.resume(server, _songs)


def _room_url(server) -> str:
    """The stable join URL when the portal has claimed an entry name, else the bound endpoint."""
    getter = getattr(server, "join_url", None)
    if callable(getter):
        try:
            url = getter()
        except Exception:  # noqa: BLE001 - a URL getter failure means no URL
            url = None
        if portal_join.is_join_url(url):
            return url
    ip, port = server.server_address[:2]
    return f"http://{ip}:{port}/"


def _secure_url(server) -> str | None:
    """The room's HTTPS address (#340) while it is served, else None."""
    secure = getattr(server, "secure", None)
    return secure.state()["url"] if secure is not None else None


def _invite_url(handler) -> str:
    """What this page's QR encodes: a page opened over HTTPS invites others to HTTPS."""
    server = handler.server
    return (handler._secure() and _secure_url(server)) or _room_url(server)


def _invite_addresses(server, *, over_https: bool = False) -> dict:
    """Current shareable addresses; a loopback-only room cannot invite LAN guests."""
    secure = _secure_url(server)
    if secure and over_https:
        return {"url": secure, "direct_url": None, "secure_url": secure}
    ip, port = server.server_address[:2]
    direct = f"http://{ip}:{port}/"
    url = _room_url(server)
    try:
        lan = not IPv4Address(ip).is_loopback and portal_join.is_room_url(direct)
    except ValueError:
        lan = False
    # A real named entry is only established by LAN presence, never by Host input.
    return {"url": url if lan or (url != direct and portal_join.is_join_url(url)) else None,
            "direct_url": direct if lan else None, **({"secure_url": secure} if secure else {}),
            **({"local_url": server.local_url} if getattr(server, "local_url", None) else {})}


def route(handler, method: str, path: str) -> bool:
    if path == "/join-info.json" and method == "GET":
        handler._send(200, _invite_addresses(handler.server, over_https=handler._secure()))
        return True
    if path == "/join-qr.png" and method == "GET":
        # The QR and copy link must use the same snapshot. Never encode client input.
        url = _invite_url(handler)
        expected = parse_qs(urlsplit(handler.path).query, keep_blank_values=True).get("url")
        if expected is not None and expected != [url]:
            handler._error(409, "Room address changed; refresh the invitation")
            return True
        try:
            png = (portal_join.draw_qr if url == _secure_url(handler.server) else portal_join.qr_png)(url)
        except (ValueError, ImportError):
            handler._error(503, "Room join QR unavailable on this network")
        else:
            handler._send(200, png, content_type="image/png")
        return True
    if path == "/join-slate.png" and method == "GET":
        # The TV idle slate keeps the numeric endpoint: it is the address the TV
        # itself reached, so a scanning phone on a no-mDNS network still works.
        ip, port = handler.server.server_address[:2]
        try:
            png = portal_join.render_join_slate(f"http://{ip}:{port}/", "SmoothCast")
        except (ValueError, ImportError):
            handler._error(503, "Room join slate unavailable on this network")
        else:
            handler._send(200, png, content_type="image/png")
        return True
    if path == "/screen" and method == "GET":
        # The handler's own module owns the page identity; reading it there avoids an import cycle.
        owner = sys.modules[type(handler).__module__]
        handler._send(200, portal_screen_page.screen_page(
            pin_required=handler.server.pin_required,
            client_schema=getattr(owner, "CLIENT_SCHEMA", 0),
            client_build=owner.page_build() if hasattr(owner, "page_build") else ""),
                      content_type="text/html; charset=utf-8")
        return True
    if path == "/api/screens" and method in {"GET", "POST"}:
        _guarded(handler, lambda: _list(handler) if method == "GET"
                 else _register(handler), method=method, path=path,
                 csrf=method == "POST")
        return True
    if path == _TV_CODE_ROUTE and method in {"GET", "POST"}:
        _guarded(handler, lambda: _tv_codes(handler) if method == "GET" else _tv_code(handler),
                 method=method, path=path, csrf=method == "POST")
        return True
    if path == _PREPARATION_ROUTE and method in {"GET", "POST"}:
        _guarded(handler, lambda: _singing(handler, method), method=method, path=path,
                 csrf=method == "POST")
        return True
    if path == "/api/subtitles/text" and method == "POST":
        import portal_film_subtitles  # first use: keep it off the start-up import path
        _guarded(handler, lambda: portal_film_subtitles.loaded(handler), method=method, path=path, csrf=True)
        return True
    match = _SCREEN_ROUTE.fullmatch(path)
    if match is not None:
        screen_id, verb = match.groups()
        if verb == "poll" and method == "GET":
            _guarded(handler, lambda: _poll(handler, screen_id), method=method, path=path)
        elif verb == "music" and method == "GET":
            _guarded(handler, lambda: _singing(handler, method, screen_id), method=method, path=path)
        elif verb == "lyrics" and method == "GET":
            _guarded(handler, lambda: _lyrics(handler, screen_id), method=method, path=path)
        elif verb == "lyrics" and method == "POST":
            _guarded(handler, lambda: _move_lyrics(handler, screen_id), method=method,
                     path=path, csrf=True)
        elif verb == "report" and method == "POST":
            _guarded(handler, lambda: _report(handler, screen_id), method=method,
                     path=path, csrf=True)
        elif verb == "command" and method == "POST":
            _guarded(handler, lambda: _command(handler, screen_id), method=method,
                     path=path, csrf=True)
        elif verb is None and method == "GET":
            _guarded(handler, lambda: _show(handler, screen_id), method=method, path=path)
        elif verb is None and method == "DELETE":
            _guarded(handler, lambda: _remove(handler, screen_id), method=method,
                     path=path, csrf=True)
        else:
            handler._error(405, "Method not allowed")
        return True
    match = _MEDIA_ROUTE.fullmatch(path)
    if match is not None and method in {"GET", "HEAD"}:
        _guarded(handler, lambda: _media(handler, match.group(1), method == "HEAD"),
                 method=method, path=path)
        return True
    return False


def _guarded(handler, action, *, method: str, path: str, csrf: bool = False) -> None:
    # Authorize through the central capability check (#702, #2888); HEAD is the
    # read of the same resource, so it carries the GET capability.
    policy = portal_routing.match(method, path)
    if policy is None or policy.auth:
        csrf = policy.csrf if policy is not None else csrf
        if not handler._authorized(path, "GET" if method == "HEAD" else method, csrf=csrf):
            return
    if policy is not None:
        # POST is throttled by do_POST; GET and DELETE arrive here first.
        if method != "POST" and policy.throttle and handler._throttle(policy.throttle):
            return
    try:
        action()
    except portal_screens.ScreenError as exc:
        handler._error(exc.status, exc.message)
    except portal_media.MediaError as exc:
        handler._error(exc.status, exc.message)
    except Exception as exc:  # noqa: BLE001 - anything but the typed errors is an internal failure; sent as such
        # portal.PortalRequestError (raised by the GTK owner) carries a safe
        # status and message; anything else is an internal failure.
        code = getattr(exc, "status", None)
        text = getattr(exc, "message", None)
        if isinstance(code, int) and isinstance(text, str):
            return handler._error(code, text)
        handler._error(503, "SmoothCast could not complete that request. Try again.", code="internal.unexpected")


def _key(handler) -> str:
    return handler.server._session_key(handler._cookie_token() or "")


def _participant(handler) -> str:
    return handler.server.session_participant(handler._cookie_token()) or ""


def _list(handler) -> None:
    handler._send(200, {"ok": True, "screens": handler.server.screens.snapshot()})


def _tv_codes(handler) -> None:
    """Whether Jellyfin apps can sign in here, and which TVs show a code. Never the codes."""
    apps = handler.server.tv_apps
    handler._send(200, {"ok": True, "on": apps is not None,
                        "waiting": apps.sessions.quick_connect.pending() if apps is not None else []})


def _tv_code(handler) -> None:
    """Sign in the TV that shows this code, as the person who typed it."""
    apps = handler.server.tv_apps
    if apps is None:
        raise portal_screens.ScreenError(404, "Jellyfin apps are switched off in this room")
    person = handler.server.room.touch(_participant(handler)).name
    done = apps.sessions.quick_connect.approve(handler._body().get("code"), person)
    handler._send(200, {"ok": True, **done})


def _register(handler) -> None:
    body = handler._body()
    screen = handler.server.screens.register(
        _key(handler), _participant(handler), body.get("name"),
        body.get("capabilities"), claim=body.get("claim"))
    handler._send(200, {"ok": True, "screen": {
        "id": screen.id, "name": screen.name, "seq": screen.seq,
        "play_seq": screen.play_seq}})


def _query(handler) -> dict[str, list[str]]:
    try:
        return parse_qs(urlsplit(handler.path).query, max_num_fields=8)
    except ValueError:
        return {}


def _int_arg(handler, name: str, default: int, upper: int) -> int:
    values = _query(handler).get(name)
    try:
        return max(0, min(int(values[0]), upper)) if values else default
    except ValueError:
        return default


def _poll(handler, screen_id: str) -> None:
    since = _int_arg(handler, "since", 0, 2**31)
    wait = _int_arg(handler, "wait", 0, int(portal_screens.POLL_WAIT_MAX))
    result = handler.server.screens.poll(screen_id, _key(handler), since, float(wait))
    handler._send(200, {"ok": True, **result, **_queue_hint(handler)})


def _cached_queue_state(handler) -> dict | None:
    """Read the last room snapshot without calling the GTK thread."""
    snapshot = handler.server.status_snapshot
    try:
        state = snapshot() if snapshot is not None else None
    except Exception:  # noqa: BLE001 - status snapshot is optional
        return None
    return state if isinstance(state, dict) else None


def _cached_queue(handler) -> list | None:
    """Read the last queue snapshot without calling the GTK thread."""
    state = _cached_queue_state(handler)
    queue = state.get("queue") if state is not None else None
    return queue if isinstance(queue, list) else None


def _queue_hint(handler) -> dict:
    """Omit the hint when unknown so the screen keeps its default layout."""
    queue = _cached_queue(handler)
    return {"queue_empty": not queue} if queue is not None else {}


def _report(handler, screen_id: str) -> None:
    body = handler._body()
    result = handler.server.screens.report(screen_id, _key(handler), body)
    item = result["advance"]
    if item:
        _advance(handler, screen_id, item, result["play_seq"])
    handler._send(200, {"ok": True, "play_seq": result["play_seq"]})


def _queue_rows(handler) -> list[dict]:
    state = handler.server.dispatch("status", {})
    rows = state.get("queue") if isinstance(state, dict) else None
    return [row for row in rows if isinstance(row, dict)
            and isinstance(row.get("id"), str)] if isinstance(rows, list) else []


def _resolve(handler, item: str, *, allow_cached: bool = True, cache_result: bool = True) -> dict:
    """Ask the GTK owner for a queue item's path; validate it before use."""
    if allow_cached:
        cached = handler.server.media_paths.get(item)
        if cached is not None:
            return cached
    # Nobody asked when the queue moves on by itself: the room reads its own queue, under no session.
    asked = {} if isinstance(handler, _Room) else {"_portal_auth_key": _key(handler)}
    info = handler.server.dispatch("media_path", {"id": item, **asked})
    if (not isinstance(info, dict) or not isinstance(info.get("path"), str)
            or not info["path"]):
        raise portal_media.MediaError(404, "That item is no longer in the queue")
    if cache_result:
        handler.server.media_paths.put(item, info)
    return info


def _songs(server):
    if server.songs is None:
        import portal_screen_lyrics  # first use: keep it off the start-up import path
        server.songs = portal_screen_lyrics.Songs()
    return server.songs


def _loaded_song(handler, screen_id: str, item: object, generation: int):
    """The path of the song this session's own screen has loaded, and a check that it still has."""
    owner = _key(handler)

    def check() -> None:
        screen = handler.server.screens.get(screen_id)
        if screen is None or screen.owner_key != owner:
            raise portal_screens.ScreenError(404, "This screen is no longer registered")
        if not screen.item or screen.item != item or screen.play_seq != generation:
            raise portal_screens.ScreenError(409, "Playback changed; find lyrics again")

    check()
    return _resolve(handler, str(item), allow_cached=False, cache_result=False)["path"], check


def _asked_song(handler, screen_id: str):
    """The song a GET of the owning screen names: item, playback generation, path and re-check."""
    args = _query(handler)
    item, seq = args.get("item"), args.get("play_seq")
    if not item or not seq or not re.fullmatch(r"[0-9]{1,16}", seq[0]):
        raise portal_screens.ScreenError(400, "Current item and playback generation required")
    generation = int(seq[0])
    return item[0], generation, *_loaded_song(handler, screen_id, item[0], generation)


def _lyrics(handler, screen_id: str) -> None:
    """Only the owning screen can ask for lyrics of its exact loaded item."""
    item, generation, media, check = _asked_song(handler, screen_id)
    result = _songs(handler.server).lyrics(media)
    check()
    handler._send(200, {"ok": True, "item": item, "play_seq": generation, **result})


def _move_lyrics(handler, screen_id: str) -> None:
    """Keep the timing somebody corrected, for this exact recording and these exact lines."""
    body = handler._body()
    generation = body.get("play_seq")
    if type(generation) is not int:
        raise portal_screens.ScreenError(400, "Current item and playback generation required")
    media, _check = _loaded_song(handler, screen_id, body.get("item"), generation)
    if not _songs(handler.server).move(media, body.get("revision"), body.get("delay")):
        raise portal_screens.ScreenError(409, "This timing could not be kept on the SmoothCast computer")
    handler._send(200, {"ok": True})


def _singing(handler, method: str, screen_id: str = "") -> None:
    import portal_screen_preparation  # first use, like _songs
    portal_screen_preparation.answer(handler, method, screen_id, sys.modules[__name__])


def _advance(handler, screen_id: str, finished: str, expected_play_seq: int) -> None:
    """A following screen finished an item: start the next one in the queue."""
    try:
        rows = _queue_rows(handler)
    except Exception:  # noqa: BLE001 - queue read failure stops auto-advance
        return
    ids = [row["id"] for row in rows]
    if finished not in ids:
        return
    for row in rows[ids.index(finished) + 1:ids.index(finished) + 6]:
        try:
            _play(handler, screen_id, row["id"], follow=True, rows=rows,
                  expected_play_seq=expected_play_seq)
            return
        except portal_screens.ScreenError as exc:
            if exc.status == 409:
                return  # a manual order or stop superseded this auto-advance
            continue
        except portal_media.MediaError:
            continue          # skip an unplayable entry rather than stall
        except Exception:  # noqa: BLE001 - stop auto-advance on any other failure
            return


class _Room:
    """Stands in for a request when the queue moves on by itself."""

    def __init__(self, server) -> None:
        self.server = server


def advance(server, screen_id: str, finished: str, expected_play_seq: int) -> None:
    """The same for an app, whose reports do not come through this server."""
    _advance(_Room(server), screen_id, finished, expected_play_seq)


def _order(handler, screen_id: str, action: str, **given) -> dict:
    """Accept one order; a browser screen polls for it, an app is handed it now."""
    screens = handler.server.screens
    receipt = screens.command(screen_id, action, **given)
    if screens.apps is not None:
        screens.apps.deliver(screen_id)
    return receipt


def _queue_item(rows: list, item: str) -> dict:
    return next((row for row in rows if isinstance(row, dict) and row.get("id") == item), {})


def _play(handler, screen_id: str, item: str, *, follow: bool, start: float = 0.0,
          command_id: object = None, rows: list[dict] | None = None,
          expected_play_seq: int | None = None) -> dict:
    # A new order must revalidate membership and access. The short path
    # cache is for repeat HTTP range reads of an already requested resource.
    info = _resolve(handler, item, allow_cached=False)
    screens = handler.server.screens
    screen = screens.get(screen_id) if screens.apps is not None else None
    media = screens.apps.find(info["path"], screen) if screen is not None and screen.app is not None else ""
    title = info.get("title")
    duration = info.get("duration")
    if not isinstance(title, str) or not title.strip():
        title = ""
    if isinstance(duration, bool) or not isinstance(duration, (int, float)) or not 0 < duration < float("inf"):
        duration = 0.0
    row = _queue_item(rows or [], item)
    if rows is None and (not title or not duration):
        row = _queue_item(_cached_queue(handler) or [], item)
        if not (title or row.get("title")) or not (duration or row.get("duration")):
            row = _queue_item(_queue_rows(handler), item) or row
    title = title or row.get("title") or "Untitled"
    duration = row.get("duration") or duration
    return _order(
        handler, screen_id, "play", command_id=command_id, item=item, title=title,
        duration=duration if isinstance(duration, (int, float)) else 0.0,
        suffix=portal_media.safe_suffix(info["path"]), follow=follow, start=start,
        expected_play_seq=expected_play_seq, media=media)


def _command(handler, screen_id: str) -> None:
    body = handler._body()
    action = body.get("action")
    command_id = body.get("command_id")
    if action == "play":
        item = body.get("item")
        if not isinstance(item, str):
            raise portal_screens.ScreenError(400, "Choose something from the queue")
        receipt = _play(handler, screen_id, item, follow=bool(body.get("follow")),
                        start=body.get("start") or 0.0, command_id=command_id)
    else:
        receipt = _order(
            handler, screen_id, action if isinstance(action, str) else "",
            command_id=command_id, value=body.get("value"),
            guest=not handler.server.session_is_host(handler._cookie_token()))
    handler.server.room.record(_participant(handler), "screen",
                               {"action": action, "screen": screen_id})
    handler._send(202, receipt)


def _show(handler, screen_id: str) -> None:
    """One screen's public state (the same row ``GET /api/screens`` lists)."""
    for row in handler.server.screens.snapshot():
        if row.get("id") == screen_id:
            handler._send(200, {"ok": True, "screen": row})
            return
    raise portal_screens.ScreenError(404, "That screen is no longer registered")


def _remove(handler, screen_id: str) -> None:
    if not handler.server.screens.remove(screen_id, _key(handler)):
        raise portal_screens.ScreenError(404, "That screen is no longer registered")
    handler._send(200, {"ok": True})


def _media(handler, item: str, head: bool) -> None:
    try:
        query = parse_qs(urlsplit(handler.path).query, keep_blank_values=True, max_num_fields=8)
    except ValueError:
        raise portal_media.MediaError(400, "Invalid media request") from None
    local = "preview" in query
    if not local and set(query) & {"prepare", "rendition", "generation", "retry"}:
        raise portal_media.MediaError(400, "Local preview flag required")
    info = _resolve(handler, item, allow_cached=not local, cache_result=not local)
    if "subtitles" in query:
        import portal_film_subtitles  # first use: keep it off the start-up import path
        return portal_film_subtitles.serve(handler, info["path"], query, head=head)
    import guest_upload_tidy  # first use: keep it off the start-up import path
    with guest_upload_tidy.serving(getattr(handler.server, "uploads", None), info["path"]):
        _send_media(handler, info, query, local, head)


def _media_headers(handler):
    def write_headers(status: int, headers: dict) -> None:
        handler.send_response(status)
        for name, value in headers.items():
            handler.send_header(name, value)
        handler.send_header("Cache-Control", "private, no-store")
        handler.send_header("X-Content-Type-Options", "nosniff")
        handler.send_header("Cross-Origin-Resource-Policy", "same-origin")
        handler.send_header("Content-Disposition", "inline")
        handler.send_header("Connection", "close")
        handler.end_headers()
    return write_headers


def _prepare_stream(handler) -> None:
    # A paused or buffering browser stops reading; allow it to idle without the
    # short request timeout used for ordinary API calls.
    handler.connection.settimeout(_STREAM_TIMEOUT)
    handler.close_connection = True


def _send_media(handler, info: dict, query: dict, local: bool, head: bool) -> None:
    path = info["path"]
    suffix = portal_media.safe_suffix(path)
    mode = (query.get("mode") or [""])[0]
    start = 0.0
    try:
        start = float((query.get("start") or ["0"])[0])
    except ValueError:
        raise portal_media.MediaError(400, "Start position is invalid") from None
    if not 0 <= start <= portal_media.MAX_START_SECONDS:
        raise portal_media.MediaError(400, "Start position is out of range")
    kind = portal_screens.media_kind(suffix)
    if kind is None:
        raise portal_media.MediaError(415, "That file type cannot be played on a screen")

    write_headers = _media_headers(handler)
    _prepare_stream(handler)
    if local:
        portal_local_preview_http.serve(handler, info, query, head=head, write_headers=write_headers)
        return
    with portal_media.stream_slot():
        if mode == "transcode":
            mime = "video/mp4" if kind == "video" else "audio/mp4"
            portal_media.serve_transcode(handler, path, kind, start, mime,
                                         write_headers=write_headers, head=head)
            return
        mime = portal_screens.direct_mime(suffix)
        if not mime:
            raise portal_media.MediaError(
                415, "This format needs the host to convert it for your screen")
        portal_media.serve_direct(handler, path, mime, head=head,
                                  write_headers=write_headers)
