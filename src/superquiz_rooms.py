"""Small in-memory rooms for local-network SuperQuiz matches (#9442).

Ported from the owner's actifix ``superquiz`` module 1.3.6 (GPL-3.0-or-later). Standard
library only; bounded and thread-safe. Changed for #9458: an optional answer timer the
server enforces and reveals by itself, points for speed and streaks, and a snapshot that
carries nothing an answer could be read from until the reveal.
"""
from __future__ import annotations

import re
import secrets
import threading
import time
import unicodedata
from typing import Any

import superquiz_board

ROOM_TTL_SECONDS = 3 * 60 * 60
MAX_ROOMS = 100
MAX_ROOMS_PER_OWNER = 8   # one device's next room replaces its own oldest
MAX_PLAYERS = 12
REVEAL_MIN_SECONDS = 3.0  # 1.4s guest polling + >=1s reading time.
REVEAL_MAX_SECONDS = 10
_CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
TIMER_CHOICES = (0, 10, 15, 20, 30, 45, 60)
TIMER_GRACE_SECONDS = 1.5   # a tap made on the last tick still counts after its network trip
POINTS_CORRECT, POINTS_SPEED, POINTS_STREAK_STEP, POINTS_STREAK_MAX = 100, 50, 10, 50
FINALE_MULTIPLIER, FINALE_MIN_QUESTIONS = 2, 3   # the last question of a game of three or more counts double


AUTO_ADVANCE_PAUSE_SECONDS = 4   # after the reading time, hands-free hosting waits this long on the standings


def _finale(room: dict[str, Any], index: int) -> bool:
    return (room.get("finale_on", True) and len(room["questions"]) >= FINALE_MIN_QUESTIONS
            and index == len(room["questions"]) - 1)


_HIDDEN_UNTIL_REVEAL = frozenset({"answer", "explanation", "incorrect_answers", "source_url"})


def _answer_key(value: object) -> str:
    return " ".join("".join(char.lower() if char.isalnum() else " " for char in str(value or "")).split())


_LETTERS = str.maketrans({"ø": "o", "ł": "l", "đ": "d", "ı": "i", "ß": "ss", "æ": "ae", "œ": "oe"})


def _keyboard(value: object) -> str:
    """Lower case as a plain keyboard types it: é is e and ² is 2. Other scripts keep every mark."""
    out = []
    for char in unicodedata.normalize("NFC", str(value or "")).lower().translate(_LETTERS):
        plain = "".join(c for c in unicodedata.normalize("NFKD", char) if not unicodedata.combining(c))
        out.append(plain if plain and plain[0].isascii() else char)
    return re.sub(r"(?<=\d),(?=\d{3}(?!\d))", "", "".join(out))   # 1,024 is 1024


def _typed_key(value: object) -> str:
    words = _answer_key(_keyboard(value)).split()
    return " ".join(words[1:] if len(words) > 1 and words[0] in {"the", "a", "an"} else words)


def _exact_parts(key: str) -> list[str]:
    """Words where one character is the whole answer: numbers, initials and regnal numerals."""
    return [word for word in key.split() if len(word) == 1 or set(word) <= set("ivx") or any(c.isdigit() for c in word)]


def _clock_padded(given: object, wanted: object) -> object:
    """1:15 is the time 01:15; the zero is only supplied when the answer itself is written with one."""
    typed = str(given or "").strip()
    is_clock = re.fullmatch(r"0[0-9]:[0-5][0-9]", str(wanted or "").strip())
    return "0" + typed if is_clock and re.fullmatch(r"[0-9][:.][0-5][0-9]", typed) else given


def answer_matches(given: object, wanted: object, wrong: object = ()) -> bool:
    """Typed answers: ignore case, accents, punctuation and a leading article; forgive one slip in a
    longer word, but never in a number or a numeral, nor when it spells one of the ``wrong`` answers."""
    given = _clock_padded(given, wanted)
    a, b = _typed_key(given), _typed_key(wanted)
    literal = [str(value or "").strip().casefold().replace("\u2212", "-") for value in (given, wanted)]
    if literal[0] == literal[1]:
        return bool(a)
    if bool(re.match(r"-\d", literal[0])) != bool(re.match(r"-\d", literal[1])):
        return False   # punctuation is ignored, but a minus sign is part of a number
    for other in wrong if isinstance(wrong, list) else ():
        key = _typed_key(other)
        if literal[0] == str(other).strip().casefold().replace("\u2212", "-") or (a == key and key != b):
            return False
    if a == b:
        return bool(a)
    if a.replace(" ", "") == b.replace(" ", "") and not any(c.isdigit() for c in a):
        return True   # "x ray" for "X-ray"
    if min(len(a), len(b)) < 5 or abs(len(a) - len(b)) > 1 or _exact_parts(a) != _exact_parts(b):
        return False
    if len(a) == len(b):   # one wrong letter, or two neighbours swapped
        diff = [i for i in range(len(a)) if a[i] != b[i]]
        return len(diff) == 1 or (len(diff) == 2 and diff[1] == diff[0] + 1 and a[diff[0]] == b[diff[1]] and a[diff[1]] == b[diff[0]])
    short, long = (a, b) if len(a) < len(b) else (b, a)   # one missing letter
    return any(long[:i] + long[i + 1:] == short for i in range(len(long)))


def _choice_matches(given: str, wanted: object, options: object) -> bool:
    """Preserve displayed choice identity before forgiving legacy spelling."""
    correct = str(wanted or "").strip()
    if isinstance(options, list) and options:
        choices = {str(option).strip() for option in options}
        if given in choices:
            return given == correct
        key = _answer_key(given)
        matches = {choice for choice in choices if _answer_key(choice) == key}
        return bool(key) and matches == {correct}
    return _answer_key(given) == _answer_key(wanted)


class RoomStore:
    """Thread-safe, bounded room state owned by one SuperQuiz server process."""

    def __init__(self, *, clock=time.monotonic, token_factory=None) -> None:
        # An elapsed-time clock prevents NTP/wall-clock jumps from shortening
        # the mandatory answer-reading hold or extending ephemeral room TTLs.
        self._clock = clock
        self._token_factory = token_factory or (lambda size=24: secrets.token_urlsafe(size))
        self._lock = threading.RLock()
        self._rooms: dict[str, dict[str, Any]] = {}

    def _prune_locked(self) -> None:
        now = self._clock()
        self._rooms = {
            code: room for code, room in self._rooms.items()
            if now - room["updated_at"] <= ROOM_TTL_SECONDS
        }
        if len(self._rooms) > MAX_ROOMS:
            oldest = sorted(self._rooms, key=lambda code: self._rooms[code]["updated_at"])
            for code in oldest[: len(self._rooms) - MAX_ROOMS]:
                self._rooms.pop(code, None)

    def create(
        self, questions: list[dict[str, Any]], host_name: str = "Host",
        *, join_url_base: str = "", lan_enabled: bool = False,
        lan_address_available: bool = False, reveal_seconds: int = 3,
        settings: dict[str, Any] | None = None, listed: bool = True,
        seen_signatures: set[tuple[str, str, str]] | None = None, timer_seconds: int = 0,
        owner: str = "", auto_advance: bool = False, finale: bool = True,
    ) -> dict[str, Any]:
        if not isinstance(auto_advance, bool) or not isinstance(finale, bool):
            raise ValueError("Hands-free hosting and the finale must each be on or off")
        if isinstance(timer_seconds, bool) or timer_seconds not in TIMER_CHOICES:
            raise ValueError("The answer timer must be off or 10, 15, 20, 30, 45 or 60 seconds")
        if isinstance(reveal_seconds, bool) or not isinstance(reveal_seconds, int) or not 3 <= reveal_seconds <= REVEAL_MAX_SECONDS:
            raise ValueError("Answer reading time must be 3–10 seconds")
        if not questions:
            raise ValueError("A room needs at least one question")
        clean_host_name = " ".join(str(host_name or "Host").split())[:32] or "Host"
        with self._lock:
            self._prune_locked()
            if owner:
                mine = sorted((code for code, room in self._rooms.items() if room["owner"] == owner),
                              key=lambda code: self._rooms[code]["updated_at"])
                for old in mine[:max(0, len(mine) - MAX_ROOMS_PER_OWNER + 1)]:
                    del self._rooms[old]
            for _ in range(20):
                code = "".join(secrets.choice(_CODE_ALPHABET) for _ in range(6))
                if code not in self._rooms:
                    break
            else:
                raise RuntimeError("Could not allocate a room code")
            host_token = self._token_factory()
            host_player_id = self._token_factory(12)
            now = self._clock()
            self._rooms[code] = {
                "owner": owner,
                "host_token": host_token,
                "host_player_id": host_player_id,
                "round": 1,
                "listed": bool(listed),
                # Normalised create-time options kept so a rematch reuses them.
                "settings": dict(settings) if settings else {
                    "count": len(questions), "category": None, "formats": []},
                # Prompts already played in this room (origin signatures, never sent to clients).
                "seen_signatures": {tuple(signature) for signature in (seen_signatures or ())},
                "state": "waiting",
                "players": {host_player_id: self._player(clean_host_name, ready=True)},
                "timer_seconds": timer_seconds,
                "shown_at": None,
                "questions": [dict(question) for question in questions],
                "question_index": 0,
                "revealed": False,
                "revealed_at": None,
                "reveal_seconds": reveal_seconds,
                "auto_advance": auto_advance,     # hands-free hosting: reveal when all are in, move on by itself
                "finale_on": finale,
                "join_url": join_url_base + code if join_url_base else "",
                "lan_enabled": bool(lan_enabled),
                "lan_address_available": bool(lan_address_available),
                "scored_questions": set(),
                "updated_at": now,
                "created_at": now,
            }
            return {
                "code": code, "host_token": host_token, "host_player_id": host_player_id,
                "join_url": self._rooms[code]["join_url"],
                "lan_enabled": self._rooms[code]["lan_enabled"],
                "lan_address_available": self._rooms[code]["lan_address_available"],
            }

    @staticmethod
    def _player(name: str, *, ready: bool) -> dict[str, Any]:
        return {"name": name, "score": 0, "answers": {}, "ready": ready, "streak": 0, "best_streak": 0, "correct": 0}

    def _time_left_locked(self, room: dict[str, Any]) -> float | None:
        """Seconds left to answer, or None when this question has no clock running."""
        if not room.get("timer_seconds") or room["state"] != "playing" or room["revealed"] or room.get("shown_at") is None:
            return None
        return room["timer_seconds"] - (self._clock() - room["shown_at"])

    def _reveal_locked(self, room: dict[str, Any]) -> None:
        """Score the current question once and show its answer."""
        index = room["question_index"]
        if index not in room["scored_questions"]:
            limit = room.get("timer_seconds") or 0
            for player in room["players"].values():
                record = player["answers"].get(index)
                if record and record["correct"]:
                    player["streak"] += 1
                    player["best_streak"] = max(player["best_streak"], player["streak"])
                    player["correct"] += 1
                    speed = round(POINTS_SPEED * max(0.0, 1 - record.get("seconds", limit) / limit)) if limit else 0
                    streak = min(POINTS_STREAK_MAX, POINTS_STREAK_STEP * (player["streak"] - 1))
                    record["points"] = (POINTS_CORRECT + speed + streak) * (FINALE_MULTIPLIER if _finale(room, index) else 1)
                    player["score"] += record["points"]
                else:
                    player["streak"] = 0
                    if record:
                        record["points"] = 0
            room["scored_questions"].add(index)
        if not room["revealed"]:
            room["revealed_at"] = self._clock()
        room["revealed"] = True
        room["updated_at"] = self._clock()

    def _expire_locked(self, room: dict[str, Any]) -> None:
        """When the clock has run out, reveal without waiting for the host's device."""
        left = self._time_left_locked(room)
        if left is not None and left <= -TIMER_GRACE_SECONDS:
            self._reveal_locked(room)
        if room["state"] != "playing" or not room.get("auto_advance"):
            return
        if not room["revealed"]:
            index = room["question_index"]
            if room["players"] and all(index in player["answers"] for player in room["players"].values()):
                self._reveal_locked(room)          # everyone is in: no reason to wait for the clock or the host
        elif self._auto_advance_left_locked(room) <= 0:
            self._advance_locked(room)

    def _auto_advance_left_locked(self, room: dict[str, Any]) -> float:
        shown = room.get("revealed_at")
        return (room["reveal_seconds"] + AUTO_ADVANCE_PAUSE_SECONDS) - (self._clock() - shown) if shown is not None else 0.0

    def _advance_locked(self, room: dict[str, Any]) -> None:
        room["question_index"] += 1
        room["revealed"] = False
        room["revealed_at"] = None
        if room["question_index"] >= len(room["questions"]):
            room["state"] = "finished"
        room["shown_at"] = room["updated_at"] = self._clock()

    def join(self, code: str, name: str) -> dict[str, str]:
        normalized_code = str(code or "").strip().upper()
        clean_name = " ".join(str(name or "").split())[:32]
        if not clean_name:
            raise ValueError("Enter a player name")
        with self._lock:
            room = self._room_locked(normalized_code)
            if room["state"] != "waiting":
                raise ValueError("This game has already started")
            if len(room["players"]) >= MAX_PLAYERS:
                raise ValueError("This room is full")
            if any(player["name"].casefold() == clean_name.casefold() for player in room["players"].values()):
                raise ValueError("That name is already in this room")
            player_id = self._token_factory(12)
            room["players"][player_id] = self._player(clean_name, ready=False)
            room["updated_at"] = self._clock()
            return {"player_id": player_id, "name": clean_name}

    def set_ready(self, code: str, player_id: str, ready: bool) -> dict[str, Any]:
        """Set only a joined player's lobby readiness, before the game starts."""
        if type(ready) is not bool:
            raise ValueError("Ready must be true or false")
        with self._lock:
            room = self._room_locked(code)
            if room["state"] != "waiting":
                raise ValueError("Ready status can only change before the game starts")
            player = room["players"].get(player_id)
            if player is None:
                raise PermissionError("Join this room before changing ready status")
            player["ready"] = ready
            room["updated_at"] = self._clock()
            return {"ready": ready, "ready_count": sum(p["ready"] for p in room["players"].values())}

    def list_open(self) -> list[dict[str, Any]]:
        """Joinable rooms for discovery: waiting, host-listed and not full.

        Exposes only what a guest needs to pick a room. Never a token, player
        id, join URL or any answer data. Oldest first for a stable order.
        """
        with self._lock:
            self._prune_locked()
            rooms = []
            for code, room in sorted(self._rooms.items(), key=lambda item: item[1]["created_at"]):
                if (not room.get("listed", True) or room["state"] != "waiting"
                        or len(room["players"]) >= MAX_PLAYERS):
                    continue
                host = room["players"].get(room.get("host_player_id"), {})
                settings = room.get("settings", {})
                rooms.append({
                    "code": code,
                    "host_name": host.get("name", "Host"),
                    "player_count": len(room["players"]),
                    "max_players": MAX_PLAYERS,
                    "question_count": len(room["questions"]),
                    "category": settings.get("category"),
                })
            return rooms

    def invite_target(self, code: str, host_token: str = "", player_id: str = "") -> dict[str, str]:
        """Facts needed to invite someone: the room code and the inviter's name.

        The inviter is the host (valid ``host_token``) or any joined player
        (``player_id``); anyone else gets PermissionError. Only open (waiting,
        non-full) rooms can invite, so an invitation never points at a game that
        cannot be joined.
        """
        with self._lock:
            room = self._room_locked(code)
            if self._is_host(room, host_token):
                inviter = room["players"].get(room.get("host_player_id"), {})
            elif player_id and player_id in room["players"]:
                inviter = room["players"][player_id]
            else:
                raise PermissionError("Host or player access required")
            if room["state"] != "waiting":
                raise ValueError("Invitations can only be sent before the game starts")
            if len(room["players"]) >= MAX_PLAYERS:
                raise ValueError("This room is full")
            return {"code": str(code).strip().upper(), "host_name": inviter.get("name", "Host")}

    def remove_player(self, code: str, host_token: str, player_id: str) -> dict[str, Any]:
        """Host removes a guest from the lobby, freeing the slot and the name.

        Host is checked first, so an unauthorised caller learns nothing. Removal is
        lobby-only (it would corrupt scores mid-game), cannot target the host's own
        player and is idempotent for an id that has already gone.
        """
        with self._lock:
            room = self._room_locked(code)
            self._authorize_host(room, host_token)
            if room["state"] != "waiting":
                raise ValueError("Players can only be removed before the game starts")
            if player_id == room.get("host_player_id"):
                raise ValueError("The host cannot be removed")
            removed = room["players"].pop(str(player_id), None) is not None
            room["updated_at"] = self._clock()
            return {"removed": removed, "player_count": len(room["players"])}

    def close(self, code: str, host_token: str) -> dict[str, Any]:
        """Host ends the room: the code stops working for everyone.

        Host is verified first. A room that is already gone is a 404 (KeyError)
        like every other route, so the caller learns nothing extra.
        """
        with self._lock:
            room = self._room_locked(code)
            self._authorize_host(room, host_token)
            self._rooms.pop(str(code).strip().upper(), None)
            return {"closed": True}

    def leave(self, code: str, player_id: str) -> dict[str, Any]:
        """A guest leaves the lobby. The host player cannot leave (close the room instead)."""
        with self._lock:
            room = self._room_locked(code)
            if player_id not in room["players"]:
                raise PermissionError("Join this room before leaving it")
            if player_id == room.get("host_player_id"):
                raise ValueError("The host cannot leave their own room")
            if room["state"] != "waiting":
                raise ValueError("You can only leave before the game starts")
            del room["players"][player_id]
            room["updated_at"] = self._clock()
            return {"left": True, "player_count": len(room["players"])}

    @staticmethod
    def _check_round(room: dict[str, Any], round_id: object) -> None:
        """Reject writes that belong to another round of a reused room.

        Rooms that have never been replayed accept legacy calls without a round;
        once a room has been reused every write must name the current round.
        """
        current = room["round"]
        if round_id is None:
            if current > 1:
                raise ValueError("This room has started a new round. Refresh to continue.")
            return
        if isinstance(round_id, bool) or not isinstance(round_id, int):
            raise ValueError("round must be an integer")
        if round_id != current:
            raise ValueError("That action belongs to a previous round.")

    def start(self, code: str, host_token: str, *, round_id: int | None = None) -> dict[str, Any]:
        with self._lock:
            room = self._room_locked(code)
            self._authorize_host(room, host_token)
            self._check_round(room, round_id)
            if not room["players"]:
                raise ValueError("At least one player must join before starting")
            if room["state"] != "waiting":
                raise ValueError("This game has already started")
            room["state"] = "playing"
            room["shown_at"] = room["updated_at"] = self._clock()
            return self._snapshot(room, is_host=True)

    def answer(self, code: str, player_id: str, answer: object, *, question_index: int | None = None,
               round_id: int | None = None) -> dict[str, Any]:
        with self._lock:
            room = self._room_locked(code)
            self._check_round(room, round_id)
            self._expire_locked(room)
            if room["state"] != "playing" or room["revealed"]:
                raise ValueError("Answers are not being accepted right now")
            player = room["players"].get(player_id)
            if player is None:
                raise ValueError("Player is not in this room")
            index = room["question_index"]
            if question_index is not None and question_index != index:
                raise ValueError("The question has changed. Answer the current question.")
            if index in player["answers"]:
                raise ValueError("You have already answered this question")
            question = room["questions"][index]
            normalized = str(answer or "").strip()[:200]
            if not normalized:
                raise ValueError("Enter an answer before locking it in")
            typed = str(question.get("type") or "") == "short_answer"
            if typed and question.get("style") in {"anagram", "missing_letters"}:
                # A transposition can be the unsolved clue itself.
                correct = normalized.casefold() == str(question["answer"]).casefold()
            elif typed:
                correct = answer_matches(normalized, question.get("answer"), question.get("incorrect_answers"))
            else:
                correct = _choice_matches(normalized, question.get("answer"), question.get("options"))
            taken = self._clock() - room["shown_at"] if room.get("shown_at") is not None else 0.0
            player["answers"][index] = {"answer": normalized, "correct": correct, "seconds": max(0.0, taken)}
            room["updated_at"] = self._clock()
            # Correctness is private until host reveal; this endpoint must not
            # leak it to a guest before the shared answer panel is visible.
            return {"accepted": True, "answered": len(player["answers"])}

    def react(self, code: str, player_id: str, emoji: object) -> dict[str, Any]:
        """One reaction from a seated player, for the TV board to show once."""
        with self._lock:
            room = self._room_locked(code)
            return superquiz_board.add_reaction(room, player_id, emoji, self._clock())

    def board(self, code: str) -> dict[str, Any]:
        """The read-only view a TV shows. Knowing the room code is the same admission as
        joining, and it sees what a guest sees: nothing hidden until the reveal."""
        with self._lock:
            room = self._room_locked(code)
            self._expire_locked(room)
            room["updated_at"] = self._clock()
            view = self._snapshot(room, is_host=False)
            view["code"] = code
            view["reactions"] = list(room.get("reactions", ()))
            if room["state"] == "finished":
                view["podium"] = superquiz_board.podium(room["players"])
                view["awards"] = superquiz_board.awards(room["players"])
            return view

    def reveal(self, code: str, host_token: str, *, round_id: int | None = None) -> dict[str, Any]:
        with self._lock:
            room = self._room_locked(code)
            self._authorize_host(room, host_token)
            self._check_round(room, round_id)
            if room["state"] != "playing":
                raise ValueError("The game is not in progress")
            self._reveal_locked(room)
            return self._snapshot(room, is_host=True)

    def advance(self, code: str, host_token: str, *, round_id: int | None = None) -> dict[str, Any]:
        with self._lock:
            room = self._room_locked(code)
            self._authorize_host(room, host_token)
            self._check_round(room, round_id)
            if room["state"] != "playing" or not room["revealed"]:
                raise ValueError("Reveal the answer before advancing")
            shown_at = room.get("revealed_at")
            if shown_at is None or self._clock() - shown_at < room["reveal_seconds"]:
                raise ValueError("Give everyone a second to read the correct answer")
            self._advance_locked(room)
            return self._snapshot(room, is_host=True)

    def snapshot(self, code: str, *, player_id: str = "", host_token: str = "") -> dict[str, Any]:
        with self._lock:
            room = self._room_locked(code)
            is_host = self._is_host(room, host_token)
            if not is_host and player_id not in room["players"]:
                raise ValueError("Join this room to see the game")
            self._expire_locked(room)
            room["updated_at"] = self._clock()
            return self._snapshot(room, is_host=is_host, viewer_player_id=player_id)

    def replay_plan(self, code: str, host_token: str, round_id: object) -> dict[str, Any]:
        """Validate a rematch and return what the caller needs to load the next deck.

        Mutates nothing, so provider work can run outside the store lock. The host
        is checked first, then the round: a request naming a round that was already
        replayed is reported as ``already_replayed`` (idempotent double click) and
        any other stale round, or a round still in play, is refused.
        """
        with self._lock:
            room = self._room_locked(code)
            self._authorize_host(room, host_token)
            if isinstance(round_id, bool) or not isinstance(round_id, int):
                raise ValueError("round must be an integer")
            if round_id == room["round"] - 1:
                return {"already_replayed": True}
            if round_id != room["round"]:
                raise ValueError("That action belongs to a previous round.")
            if room["state"] != "finished":
                raise ValueError("The round is still in progress")
            return {
                "already_replayed": False, "round": room["round"],
                "settings": dict(room["settings"]), "seen_signatures": set(room["seen_signatures"]),
            }

    def replay(self, code: str, host_token: str, round_id: int, questions: list[dict[str, Any]],
               signatures: set[tuple[str, str, str]] | None = None) -> dict[str, Any]:
        """Commit a loaded deck: put the same roster back in a fresh waiting lobby.

        Host, finished state and round are re-checked under the lock, so of several
        concurrent rematch requests for one finished round exactly one swaps the
        deck. The others see the round already advanced and get the current
        snapshot with ``replayed: False``. Room code, link, player identities and
        host authorisation are preserved; scores, answers and reveal state reset.
        """
        if not questions:
            raise ValueError("A round needs at least one question")
        with self._lock:
            room = self._room_locked(code)
            self._authorize_host(room, host_token)
            if isinstance(round_id, bool) or not isinstance(round_id, int):
                raise ValueError("round must be an integer")
            if round_id == room["round"] - 1:
                snapshot = self._snapshot(room, is_host=True)
                snapshot["replayed"] = False
                return snapshot
            if round_id != room["round"]:
                raise ValueError("That action belongs to a previous round.")
            if room["state"] != "finished":
                raise ValueError("The round is still in progress")
            host_player_id = room.get("host_player_id")
            for player_id, player in room["players"].items():
                player.update(score=0, answers={}, streak=0, best_streak=0, correct=0)
                player["ready"] = player_id == host_player_id
            room["questions"] = [dict(question) for question in questions]
            room["seen_signatures"] |= {tuple(signature) for signature in (signatures or ())}
            room["question_index"] = 0
            room["revealed"] = False
            room["revealed_at"] = None
            room["scored_questions"] = set()
            room["shown_at"] = None
            room["state"] = "waiting"
            room["round"] += 1
            room["updated_at"] = self._clock()
            snapshot = self._snapshot(room, is_host=True)
            snapshot["replayed"] = True
            return snapshot

    def review(self, code: str, *, player_id: str = "", host_token: str = "") -> dict[str, Any]:
        """Return the finished round's questions plus the caller's own entries.

        Read-only and deliberately separate from the polled snapshot. Membership
        (a player or the host) is checked *before* the room state so that an
        unauthorised caller learns nothing, and answers are released only once the
        round is finished. Cards follow play order. Only the requesting player's
        own entry is included; a host identity without a valid player id gets the
        questions alone. No other player's entry and no credential is returned.

        Raises KeyError (missing room), PermissionError (not a member/host) or
        ValueError (round not finished) for the route to map to 404/403/409.
        """
        with self._lock:
            room = self._room_locked(code)
            is_host = self._is_host(room, host_token)
            player = room["players"].get(player_id) if player_id else None
            if not is_host and player is None:
                raise PermissionError("Join this room to review the round")
            if room["state"] != "finished":
                raise ValueError("The round is not finished yet")
            room["updated_at"] = self._clock()
            summary = {"correct": 0, "incorrect": 0, "unanswered": 0}
            cards: list[dict[str, Any]] = []
            for index, question in enumerate(room["questions"]):
                card: dict[str, Any] = {
                    "index": index + 1,
                    "prompt": str(question.get("question", "")),
                    "format": str(question.get("type") or "multiple_choice"),
                    "correct_answer": str(question.get("answer", "")),
                }
                for key in ("explanation", "source", "source_url"):
                    if question.get(key):
                        card[key] = str(question[key])
                if player is not None:
                    record = player["answers"].get(index)
                    result = ("unanswered" if record is None
                              else "correct" if record["correct"] else "incorrect")
                    summary[result] += 1
                    card["entry"] = {"answer": record["answer"] if record else None, "result": result}
                cards.append(card)
            return {
                "state": "finished",
                "round": room["round"],
                "question_count": len(cards),
                "personal": player is not None,
                "summary": summary if player is not None else None,
                "cards": cards,
            }

    def _room_locked(self, code: str) -> dict[str, Any]:
        self._prune_locked()
        room = self._rooms.get(str(code or "").strip().upper())
        if room is None:
            raise KeyError("Room not found or expired")
        return room

    @staticmethod
    def _is_host(room: dict[str, Any], token: str) -> bool:
        """Compared as bytes: ``compare_digest`` raises on text outside ASCII."""
        return bool(token) and secrets.compare_digest(
            room["host_token"].encode(), str(token).encode("utf-8", "replace"))

    def _authorize_host(self, room: dict[str, Any], token: str) -> None:
        if not self._is_host(room, token):
            raise PermissionError("Host access required")

    def _snapshot(self, room: dict[str, Any], *, is_host: bool, viewer_player_id: str = "") -> dict[str, Any]:
        index = room["question_index"]
        # Nothing of the first question leaves the lobby: a head start would spoil a timed round.
        question = (room["questions"][index]
                    if room["state"] != "waiting" and index < len(room["questions"]) else None)
        safe_question = None
        if question is not None:
            safe_question = {
                key: value for key, value in question.items()
                if key not in _HIDDEN_UNTIL_REVEAL or room["revealed"]
            }
        revealed_at = room.get("revealed_at")
        remaining = (max(0, round(1000 * (room["reveal_seconds"] - (self._clock() - revealed_at))))
                     if room["revealed"] and revealed_at is not None else 0)
        left = self._time_left_locked(room)
        return {
            "state": room["state"],
            "round": room["round"],
            "timer_seconds": room.get("timer_seconds", 0),
            "time_remaining_ms": None if left is None else max(0, round(1000 * left)),
            "join_url": room.get("join_url", ""),
            "lan_enabled": bool(room.get("lan_enabled", False)),
            "lan_address_available": bool(room.get("lan_address_available", False)),
            "reveal_remaining_ms": remaining,
            "reveal_seconds": room["reveal_seconds"],
            "auto_advance": bool(room.get("auto_advance")),
            "advance_in_ms": (max(0, round(1000 * self._auto_advance_left_locked(room)))
                              if room.get("auto_advance") and room["state"] == "playing" and room["revealed"] else None),
            "ready_count": sum(p["ready"] for p in room["players"].values()),
            "answered_count": sum(index in p["answers"] for p in room["players"].values()),
            "all_answered": bool(
                room["state"] == "playing" and not room["revealed"] and room["players"]
                and all(index in p["answers"] for p in room["players"].values())),
            "question_index": index,
            "question_count": len(room["questions"]),
            "revealed": room["revealed"],
            "fastest": superquiz_board.fastest(room["players"], index) if room["revealed"] else None,
            "finale": room["state"] == "playing" and _finale(room, index),
            "question": safe_question,
            "players": [
                {
                    # Guest snapshots must not expose another player's bearer id.
                    "id": player_id if is_host or player_id == viewer_player_id else None,
                    "name": player["name"],
                    "is_host_player": player_id == room.get("host_player_id"),
                    "ready": player["ready"],
                    "score": player["score"],
                    "streak": player["streak"],
                    "best_streak": player["best_streak"],
                    "correct_count": player["correct"],
                    "gained": player["answers"].get(index, {}).get("points") if room["revealed"] else None,
                    "answered": index in player["answers"],
                    "answer": player["answers"].get(index, {}).get("answer") if room["revealed"] else None,
                    "correct": player["answers"].get(index, {}).get("correct") if room["revealed"] else None,
                }
                for player_id, player in room["players"].items()
            ],
            "is_host": is_host,
        }
