"""SuperQuiz easter egg served by the portal under ``/superquiz/`` (#9442, #9458).

Began as a port of the owner's actifix ``superquiz`` module 1.3.6 (GPL-3.0-or-later): solo,
table and Wi-Fi room play, reached from a quiet link at the foot of Settings. #9458 rebuilt
the page and brought back the public question sources.

Boundaries:
- LAN peers only (the request handler refuses anything else before routing) and a valid
  ``Host``; every mutation must be a same-origin JSON request, so a hostile web page in a
  guest's browser cannot drive a room.
- One device cannot crowd out the others: rooms, nearby entries and daily-board names are
  capped per peer address, and writes and deck building are rate limited per peer.
- No SmoothCast session is needed and none is touched: quiz identity is a per-room bearer
  token in a request header. Nothing here can reach the queue, receivers, settings or media.
- The internet is reached only by ``superquiz_fetch`` (fixed public hosts, HTTPS, bounded),
  only from the background top-up in ``superquiz_bank``, and never while a request waits.
  The switch for it is ``/api/sources``, which only this computer may set. State on disk is the question bank, that switch
  and the Daily 10 board, under the per-user state directory.
"""
from __future__ import annotations

import html
import ipaddress
import json
import re
import socket
import threading
import time
from collections import OrderedDict
from functools import lru_cache

import superquiz_bank
import superquiz_deck
import superquiz_daily
import superquiz_fetch
import superquiz_mix
import superquiz_page
import superquiz_presence
import superquiz_providers
import superquiz_questions as questions
import superquiz_rooms

PREFIX = "/superquiz"
MAX_BODY = 16 * 1024
MAX_QUESTIONS_BODY = 768 * 1024   # the page's seen list is bounded to 640 KiB
_ROOM = re.compile(r"/api/rooms/([A-Za-z0-9]{1,12})(?:/([a-z]+))?")
_POSTS = frozenset({"/api/questions", "/api/rooms", "/api/presence", "/api/presence/leave", "/api/sources",
                    "/api/daily"})
_ROOM_POSTS = frozenset({"answer", "close", "invite", "join", "leave", "next", "react", "ready", "remove", "replay",
                         "reveal", "start"})
BODY_SECONDS = 10.0               # total time a request body may take to arrive
MAX_TRACKED_PEERS = 512
# kind: (burst, tokens per second), per peer; far above what one device's page sends
RATES = {"deck": (60, 0.5), "room": (20, 0.2), "presence": (120, 2.0), "daily": (30, 0.5)}
_LOCK = threading.Lock()
_STORES: dict[str, object] = {}
_NO_CACHE = {"Cache-Control": "no-store, no-cache, must-revalidate, max-age=0", "Pragma": "no-cache", "Expires": "0"}


def room_store() -> superquiz_rooms.RoomStore:
    with _LOCK:
        return _STORES.setdefault("rooms", superquiz_rooms.RoomStore())  # type: ignore[return-value]


def presence_store() -> superquiz_presence.PresenceStore:
    with _LOCK:
        return _STORES.setdefault("presence", superquiz_presence.PresenceStore())  # type: ignore[return-value]


def daily_board() -> superquiz_daily.Board:
    with _LOCK:
        board = _STORES.get("daily")
        if board is None:
            directory = None
            if not superquiz_fetch.under_test():
                import paths
                directory = paths.state_dir() / "superquiz"
            board = _STORES["daily"] = superquiz_daily.Board(directory)
        return board  # type: ignore[return-value]


class Limiter:
    """Bounded per-peer token buckets."""

    def __init__(self, *, clock=time.monotonic) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._buckets: OrderedDict[tuple[str, str], tuple[float, float]] = OrderedDict()

    def allow(self, kind: str, peer: str) -> bool:
        burst, rate = RATES[kind]
        with self._lock:
            now = self._clock()
            tokens, then = self._buckets.pop((kind, peer), (float(burst), now))
            tokens = min(float(burst), tokens + (now - then) * rate)
            allowed = tokens >= 1
            self._buckets[(kind, peer)] = (tokens - 1 if allowed else tokens, now)
            while len(self._buckets) > MAX_TRACKED_PEERS * len(RATES):
                self._buckets.popitem(last=False)
            return allowed


def limiter() -> Limiter:
    with _LOCK:
        return _STORES.setdefault("limiter", Limiter())  # type: ignore[return-value]


def _peer(handler) -> str:
    """The accepted TCP peer; no header is trusted."""
    return str(handler.client_address[0]).split("%", 1)[0].removeprefix("::ffff:")


def _throttled(handler, kind: str) -> bool:
    """True after refusing a peer that is over its rate; its body is never read."""
    if limiter().allow(kind, _peer(handler)):
        return False
    _fail(handler, "Too many requests from this device. Wait a moment and try again.", 429)
    return True


def reset_for_tests() -> None:
    with _LOCK:
        _STORES.clear()
    superquiz_bank.install(None)
    superquiz_deck.install(None)
    page_html.cache_clear()


def _cache_buster() -> str:
    return f"superquiz-{questions.VERSION}"


@lru_cache(maxsize=1)
def page_html() -> str:
    """The single-page UI. Topics and everything else arrive over the API."""
    return superquiz_page.HTML.replace("__VERSION__", html.escape(questions.VERSION))


def _lan_host() -> str:
    """The address on the default IPv4 route; no packet is sent by a UDP connect."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.connect(("192.0.2.1", 9))
            address = probe.getsockname()[0]
            if address and not address.startswith("127."):
                return address
    except OSError:
        pass
    return "127.0.0.1"


def network_details(bind_host: str, port: int) -> dict[str, object]:
    """A share address built from this computer's own LAN address, never from a Host header."""
    try:
        lan_enabled = bind_host in {"0.0.0.0", "::", ""} or not ipaddress.ip_address(bind_host).is_loopback
    except ValueError:
        lan_enabled = False
    advertised = _lan_host() if bind_host in {"0.0.0.0", "::", ""} else bind_host
    try:
        address = ipaddress.ip_address(advertised)
        available = lan_enabled and isinstance(address, ipaddress.IPv4Address) and any(
            address in ipaddress.IPv4Network(net) for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))
    except ValueError:
        available = False
    base = f"http://{advertised}:{port}{PREFIX}/?room="
    return {"lan_enabled": lan_enabled, "lan_address_available": available, "host": advertised, "port": port,
            "join_path": PREFIX + "/", "join_url": base if available or not lan_enabled else ""}


def _network(handler) -> dict[str, object]:
    host, port = handler.server.server_address[:2]
    return network_details(str(host), int(port))


def _version() -> dict[str, object]:
    size = questions.catalogue_size()
    return {"module": "smoothcast.superquiz", "version": questions.VERSION, "cache_buster": _cache_buster(),
            "cache_policy": "no-store", "cache_size": size, "cache_target_size": size}


def _sources(handler) -> dict[str, object]:
    status = superquiz_bank.shared().status()
    status["can_switch"] = handler.server.is_host_client(handler.client_address[0])
    status.update(catalogue_size=questions.catalogue_size(), topics=questions.topic_names(),
                  topic_counts=superquiz_mix.topic_counts(), version=questions.VERSION)
    status["topic_groups"] = superquiz_providers.grouped(status["topics"])
    return status


def _json(handler, payload: object, status: int = 200, *, cookie: str | None = None) -> None:
    handler._send(status, payload, cookie=cookie, extra_headers=_NO_CACHE)  # type: ignore[arg-type]


def _fail(handler, message: str, status: int) -> None:
    _json(handler, {"error": message}, status)


def _body(handler, limit: int = MAX_BODY):
    """The JSON object of a same-origin mutation, or None after answering the refusal."""
    kind = handler.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
    if kind != "application/json":
        _fail(handler, "Requests must be JSON", 415)
        return None
    try:
        length = int(handler.headers.get("Content-Length") or "0")
    except ValueError:
        length = -1
    if length < 0:
        return _fail(handler, "Request could not be read. Retry the action.", 400)
    if length > limit:
        return _fail(handler, "Request is too large", 413)
    raw = _read(handler, length)
    if raw is None:
        return _fail(handler, "The request took too long to arrive. Retry the action.", 408)
    try:
        value = json.loads(raw.decode("utf-8") if raw else "{}")
    except (ValueError, UnicodeDecodeError, RecursionError):
        return _fail(handler, "Request must be JSON", 400)
    if not isinstance(value, dict):
        return _fail(handler, "Request must be a JSON object", 400)
    return value


def _read(handler, length: int) -> bytes | None:
    """``length`` body bytes, or None when they do not all arrive within ``BODY_SECONDS``.

    The socket timeout alone restarts on every byte, so a trickled body would hold a
    connection slot for hours.
    """
    deadline = time.monotonic() + BODY_SECONDS
    previous = handler.connection.gettimeout()
    data = bytearray()
    try:
        while len(data) < length:
            budget = deadline - time.monotonic()
            if budget <= 0:
                return None
            handler.connection.settimeout(budget if previous is None else min(budget, previous))
            chunk = handler.rfile.read1(length - len(data))
            if not chunk:
                break   # a short body fails to parse
            data += chunk
    except OSError:
        return None
    finally:
        handler.connection.settimeout(previous)
    return bytes(data)


def _cookie(handler, name: str) -> str:
    for part in handler.headers.get("Cookie", "").split(";"):
        key, _, value = part.strip().partition("=")
        if key == name:
            return value
    return ""


def _questions(handler) -> None:
    if _throttled(handler, "deck"):
        return
    payload = _body(handler, MAX_QUESTIONS_BODY)
    if payload is None:
        return
    count = payload.get("count", questions.DEFAULT_QUESTION_COUNT)
    if isinstance(count, bool) or not isinstance(count, int) or count <= 0:
        return _fail(handler, "count must be a positive integer", 400)
    count = min(count, questions.MAX_QUESTION_COUNT)
    try:
        topics = superquiz_mix.chosen(payload)
    except ValueError as exc:
        return _fail(handler, str(exc), 400)
    raw = payload.get("difficulty")
    if raw is None or raw == "" or raw == "mixed":
        difficulty = None
    elif isinstance(raw, str) and raw in questions._QUIZ_DIFFICULTIES:
        difficulty = raw
    else:
        return _fail(handler, "difficulty must be challenge, mixed, easy, medium or hard", 400)
    excluded = questions._parse_excluded_question_signatures(payload.get("exclude_questions"))
    questions._exclude_seen_ids(payload.get("exclude_questions"), excluded)
    deck = superquiz_mix.draw(topics, count, excluded_signatures=excluded, difficulty=difficulty)
    previous = {_cookie(handler, questions._LAST_OPENING_COOKIE)}
    last = payload.get("last_opening")
    if isinstance(last, str) and 0 < len(last) <= 4096:
        previous.add(questions._opening_key(last))
    previous = {value for value in previous if len(value) == 64}
    if previous and deck:
        def alternates():
            blocked = {questions._question_signature(q) for q in deck}
            openings = previous | {questions._opening_key(q["question"]) for q in deck}
            return superquiz_mix.draw(topics, 1, excluded_signatures=blocked | excluded,
                                      excluded_openings=openings, difficulty=difficulty)
        deck = questions._avoid_previous_opening(deck, previous, alternates)
    size = questions.catalogue_size()
    cookie = None
    if deck:
        cookie = (f"{questions._LAST_OPENING_COOKIE}={questions._opening_key(deck[0]['question'])}; "
                  f"Max-Age=2592000; HttpOnly; SameSite=Lax; Path={PREFIX}/")
    _json(handler, {
        "questions": questions._with_seen_ids(deck), "count": len(deck), "available_questions": len(deck),
        "difficulty": difficulty or "mixed", "question_memory_reset": False,
        "unseen_count": len(deck), "reused_count": 0,   # seen prompts are never recycled (#9871)
        "opening_repeated": bool(deck and questions._opening_key(deck[0]["question"]) in previous),
        "version": questions.VERSION, "cache_buster": _cache_buster(),
        "cache_size": size, "cache_target_size": size}, cookie=cookie)


def _create_room(handler) -> None:
    if _throttled(handler, "room"):
        return
    payload = _body(handler)
    if payload is None:
        return
    count = payload.get("count", 12)
    if isinstance(count, bool) or not isinstance(count, int) or not 1 <= count <= 30:
        return _fail(handler, "count must be an integer between 1 and 30", 400)
    reveal = payload.get("reveal_seconds", 3)
    if isinstance(reveal, bool) or not isinstance(reveal, int) or not 3 <= reveal <= 10:
        return _fail(handler, "Answer reading time must be 3–10 seconds", 400)
    listed = payload.get("listed", True)
    if not isinstance(listed, bool):
        return _fail(handler, "listed must be true or false", 400)
    timer = payload.get("timer_seconds", 0)
    if isinstance(timer, bool) or timer not in superquiz_rooms.TIMER_CHOICES:
        return _fail(handler, "The answer timer must be off or 10, 15, 20, 30, 45 or 60 seconds", 400)
    hands_free, finale = payload.get("auto_advance", False), payload.get("finale", True)
    if not isinstance(hands_free, bool) or not isinstance(finale, bool):
        return _fail(handler, "Hands-free hosting and the finale must each be on or off", 400)
    try:
        topics = superquiz_mix.chosen(payload)
    except ValueError as exc:
        return _fail(handler, str(exc), 400)
    gathered = superquiz_mix.gather(topics, count)
    batch = questions._room_question_batch(gathered, payload.get("formats"))
    if not batch:
        return _fail(handler, "No questions are available right now", 503)
    network = _network(handler)
    room = room_store().create(
        batch, str(payload.get("host_name", "Host")), join_url_base=str(network["join_url"]),
        lan_enabled=bool(network["lan_enabled"]), lan_address_available=bool(network["lan_address_available"]),
        reveal_seconds=reveal, listed=listed, timer_seconds=timer, auto_advance=hands_free, finale=finale,
        settings={"count": count,
                  "category": (superquiz_mix.label(topics) or "")[:80] or None, "categories": topics,
                  "formats": questions._normalize_room_formats(payload.get("formats"))},
        seen_signatures=questions._room_origin_signatures(gathered), owner=_peer(handler))
    questions.remember_asked(gathered)
    _json(handler, room, 201)


def _guarded(handler, call, *, created: bool = False, forbidden_value_error: bool = False) -> None:
    """Run one store call and map its errors exactly as the original routes did."""
    try:
        result = call()
    except KeyError as exc:
        return _fail(handler, str(exc).strip("'"), 404)
    except PermissionError as exc:
        return _fail(handler, str(exc), 403)
    except ValueError as exc:
        return _fail(handler, str(exc), 403 if forbidden_value_error else 409)
    _json(handler, result, 201 if created else 200)


def _replay(handler, code: str, payload: dict) -> None:
    round_id = payload.get("round")
    if isinstance(round_id, bool) or not isinstance(round_id, int):
        return _fail(handler, "round must be an integer", 400)
    token = str(payload.get("host_token", ""))
    store = room_store()

    def run():
        plan = store.replay_plan(code, token, round_id)
        if plan["already_replayed"]:
            snapshot = store.snapshot(code, host_token=token)
            snapshot["replayed"] = False
            return snapshot
        settings = plan["settings"]
        topics = settings.get("categories") or ([settings["category"]] if settings.get("category") else [])
        gathered = superquiz_mix.gather(topics, int(settings.get("count") or 1),
                                        excluded_signatures=plan["seen_signatures"])
        batch = questions._room_question_batch(gathered, settings.get("formats")) if gathered else []
        if not batch:
            raise LookupError
        replayed = store.replay(code, token, round_id, batch, questions._room_origin_signatures(gathered))
        questions.remember_asked(gathered)
        return replayed
    try:
        _guarded(handler, run)
    except LookupError:
        _fail(handler, "No unseen questions are left for this mix. The results are unchanged; try other topics.", 503)


def _room_post(handler, code: str, action: str) -> None:
    player = handler.headers.get("X-SuperQuiz-Player", "")
    store = room_store()
    if action == "leave":   # identity comes only from the session header, never from the body
        if not player:
            return _fail(handler, "A valid player session is required", 403)
        return _guarded(handler, lambda: store.leave(code, player))
    payload = _body(handler)
    if payload is None:
        return
    token = str(payload.get("host_token", ""))
    if action == "join":
        return _guarded(handler, lambda: store.join(code, payload.get("name", "")), created=True)
    if action in ("ready", "answer", "react"):
        player_id = str(payload.get("player_id", ""))
        if not player_id or player != player_id:   # player ids are bearer secrets, not roster names
            return _fail(handler, "A valid player session is required", 403)
        if action == "react":
            return _guarded(handler, lambda: store.react(code, player_id, payload.get("emoji")))
        if action == "ready":
            return _guarded(handler, lambda: store.set_ready(code, player_id, payload.get("ready")))
        return _guarded(handler, lambda: store.answer(
            code, player_id, payload.get("answer", ""), question_index=payload.get("question_index"),
            round_id=payload.get("round")))
    if action == "invite":
        def invite():
            target = store.invite_target(code, token, player)
            if not presence_store().invite(str(payload.get("target_id", "")), target["code"], target["host_name"]):
                raise KeyError("That player is no longer nearby")
            return {"invited": True}
        return _guarded(handler, invite)
    if action == "start":
        return _guarded(handler, lambda: store.start(code, token, round_id=payload.get("round")))
    if action == "remove":
        return _guarded(handler, lambda: store.remove_player(code, token, str(payload.get("player_id", ""))))
    if action == "close":
        return _guarded(handler, lambda: store.close(code, token))
    if action == "reveal":
        return _guarded(handler, lambda: store.reveal(code, token, round_id=payload.get("round")))
    if action == "next":
        return _guarded(handler, lambda: store.advance(code, token, round_id=payload.get("round")))
    if action == "replay":
        if _throttled(handler, "deck"):
            return
        return _replay(handler, code, payload)
    _fail(handler, "Not found", 404)


def _get(handler, rest: str) -> None:
    if rest in ("/", "/index.html"):
        return handler._send(200, page_html().encode("utf-8"), content_type="text/html; charset=utf-8",
                             extra_headers=_NO_CACHE)
    if rest == "/tv":   # the big-screen board: a page only, its data needs a room code
        import superquiz_tv_page
        return handler._send(200, superquiz_tv_page.html(questions.VERSION).encode("utf-8"),
                             content_type="text/html; charset=utf-8", extra_headers=_NO_CACHE)
    if rest == "/health":
        return _json(handler, {"status": "ok", "module": "smoothcast.superquiz", "version": questions.VERSION})
    if rest == "/api/version":
        return _json(handler, _version())
    if rest == "/api/network":
        return _json(handler, _network(handler))
    if rest == "/api/lan":   # the original's own UDP discovery is not ported; SmoothCast's mesh finds computers
        return _json(handler, {"enabled": False, "servers": []})
    if rest == "/api/sources":
        superquiz_bank.shared().request_refill()
        return _json(handler, _sources(handler))
    if rest == "/api/daily":
        board = daily_board()
        return _json(handler, {"day": board.day(), "questions": superquiz_daily.deck(board.day()),
                               "scores": board.scores(), "max_score": superquiz_daily.MAX_SCORE})
    if rest == "/api/rooms":
        return _json(handler, {"rooms": room_store().list_open()})
    if rest == "/api/presence":
        return _json(handler, {"players": presence_store().nearby()})
    match = _ROOM.fullmatch(rest)
    if match and match.group(2) == "board":
        return _guarded(handler, lambda: room_store().board(match.group(1)))
    if match and match.group(2) in (None, "review"):
        code = match.group(1)
        ids = {"player_id": handler.headers.get("X-SuperQuiz-Player", ""),
               "host_token": handler.headers.get("X-SuperQuiz-Host", "")}
        if match.group(2) == "review":
            return _guarded(handler, lambda: room_store().review(code, **ids))
        return _guarded(handler, lambda: room_store().snapshot(code, **ids), forbidden_value_error=True)
    _fail(handler, "Not found", 404)


def _post(handler, rest: str) -> None:
    if rest == "/api/questions":
        return _questions(handler)
    if rest == "/api/rooms":
        return _create_room(handler)
    if rest == "/api/presence":
        if _throttled(handler, "presence"):
            return
        payload = _body(handler)
        if payload is None:
            return
        try:
            reply = presence_store().heartbeat(
                handler.headers.get("X-SuperQuiz-Presence", ""), payload.get("name"), payload.get("dismiss"),
                owner=_peer(handler))
        except ValueError as exc:
            return _fail(handler, str(exc), 400)
        if payload.get("playing") is True:
            superquiz_bank.shared().request_refill(playing=True)
        return _json(handler, reply)
    if rest == "/api/sources":
        if not handler.server.is_host_client(handler.client_address[0]):
            return _fail(handler, "Only the computer running SmoothCast can change the question sources", 403)
        payload = _body(handler)
        if payload is None:
            return
        if not isinstance(payload.get("online"), bool):
            return _fail(handler, "online must be true or false", 400)
        bank = superquiz_bank.shared()
        bank.set_online(payload["online"])
        bank.request_refill()
        return _json(handler, _sources(handler))
    if rest == "/api/daily":
        if _throttled(handler, "daily"):
            return
        payload = _body(handler)
        if payload is None:
            return
        try:
            return _json(handler, {"scores": daily_board().submit(
                payload.get("name"), payload.get("score"), payload.get("correct"), owner=_peer(handler))})
        except ValueError as exc:
            return _fail(handler, str(exc), 400)
    if rest == "/api/presence/leave":
        presence_store().leave(handler.headers.get("X-SuperQuiz-Presence", ""))
        return _json(handler, {"left": True})
    match = _ROOM.fullmatch(rest)
    if match and match.group(2):
        return _room_post(handler, match.group(1), match.group(2))
    _fail(handler, "Not found", 404)


def is_post(path: str) -> bool:
    """Whether *path*, exactly as it was asked for, is one of the quiz's own changing routes."""
    if not path.startswith(PREFIX + "/"):
        return False
    rest = path[len(PREFIX):]
    match = _ROOM.fullmatch(rest)
    return rest in _POSTS or (match is not None and match.group(2) in _ROOM_POSTS)


def route(handler, method: str, path: str) -> bool:
    """Serve ``/superquiz`` and everything beneath it; False for any other path."""
    if path == PREFIX:
        if method != "GET":
            return False
        handler._send(308, b"", content_type="text/plain; charset=utf-8", extra_headers={"Location": PREFIX + "/"})
        return True
    if not path.startswith(PREFIX + "/"):
        return False
    rest = path[len(PREFIX):]
    if method == "GET":
        _get(handler, rest)
    elif method == "POST":
        if is_post(path):       # a route that is not listed there answers nobody
            _post(handler, rest)
        else:
            _fail(handler, "Not found", 404)
    else:
        return False
    return True
