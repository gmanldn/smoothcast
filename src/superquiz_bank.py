"""SuperQuiz's live question bank: public sources cached on disk, topped up while people play (#9458).

Replaces the original module's 100,000-question bank and its never-ending warm-up thread
with something a home media player can carry:

- a request for questions is answered at once from the bank plus the packaged catalogue;
  it never waits for the internet;
- a top-up runs in the background only when someone has just used the quiz, at most one
  at a time and never within half a minute of the last, and each visits every healthy
  source once, starting with a different one each time;
- a topic that is being played and runs thin is topped up soon however full the rest of
  the bank is (#9864);
- a source that fails is left alone for a growing interval (five minutes up to six hours);
- the bank is capped; when full, the oldest questions of the largest topic-and-difficulty
  groups make way, so a small topic is never pushed out by a big one;
- what made way is remembered, so a source cannot bring it back as new, and each source's
  turn, backoff and session token outlive a restart (#9864);
- one switch turns all of it off (the page's "Live sources" toggle, kept on disk, or
  ``SMOOTHCAST_SUPERQUIZ_ONLINE=0`` to force it off for this computer).
"""
from __future__ import annotations

import os
import threading
import time
from collections import Counter
from pathlib import Path
from typing import Callable, Optional
from urllib.parse import urlsplit

import store
import superquiz_deck
import superquiz_fetch
import superquiz_providers as providers

CAP = 10_000
TRIM = 1_000
REFILL_DEADLINE = 45.0
LANE_SECONDS = 8.0
MIN_INTERVAL = 30.0          # while the bank is small
SETTLED_INTERVAL = 600.0     # once it holds SETTLED questions
SETTLED = 1_500
ACTIVE_INTERVAL = 90.0       # shared by all players while questions advance
FULL_INTERVAL = 6 * 3600.0
THIN_TOPIC = 200             # fewer banked than this and a played topic is topped up early
DEMAND_SECONDS = 1800.0      # how long a played topic stays wanted
BACKOFF_FIRST, BACKOFF_MAX = 300.0, 6 * 3600.0
FILE, SETTINGS, SOURCES = "question_bank.json", "settings.json", "sources.json"
DROPPED_CAP = 20_000         # trimmed questions remembered, as short marks; the oldest go first
Signature = tuple[str, str, str]


class _Stopped(Exception):
    """The switch was turned off, or the pass cancelled, between two requests."""


def _group(question: dict[str, object]) -> tuple[str, str]:
    return str(question.get("category")), str(question.get("difficulty"))


def trimmed(questions: list[dict[str, object]], keep: int) -> list[dict[str, object]]:
    """About ``keep`` questions, order kept: the newest of each topic and difficulty, up to one
    shared quota, so only the largest groups lose anything."""
    sizes = sorted(Counter(map(_group, questions)).values())
    quota, room = 0, keep
    for index, size in enumerate(sizes):
        share = room // (len(sizes) - index)
        if size > share:
            quota = max(1, share)
            break
        quota, room = size, room - size
    held: Counter[tuple[str, str]] = Counter()
    newest = []
    for question in reversed(questions):
        group = _group(question)
        if held[group] < quota:
            held[group] += 1
            newest.append(question)
    return newest[::-1]


def signature(question: dict[str, object]) -> Signature:
    return (str(question.get("question", "")).strip().casefold(), str(question.get("answer", "")).strip().casefold(),
            str(question.get("category", "General")).strip().casefold())


class Bank:
    def __init__(self, directory: Optional[Path] = None, *, get_json: Optional[Callable[[str, float], object]] = None,
                 clock: Callable[[], float] = time.monotonic, spawn: Optional[Callable[[Callable[[], None]], bool]] = None,
                 lanes: tuple[providers.Lane, ...] = providers.LANES, wall: Callable[[], float] = time.time) -> None:
        self._dir, self._get, self._clock, self._spawn, self._lanes = directory, get_json, clock, spawn, lanes
        self._wall = wall   # for what must still mean something after a restart
        self._dropped: dict[str, None] = {}   # marks of trimmed questions, oldest first
        self._lock = threading.RLock()
        self._questions: list[dict[str, object]] = []
        self._seen: set[Signature] = set()
        self._online = True
        self._running = False
        self._last_refill = float("-inf")
        self._turn = 0                                  # which source the next pass starts with
        self._wanted: dict[str, dict[str, float]] = {}  # played topics only, so bounded by TOPICS
        self._levels: dict[str, Optional[str]] = {}   # the difficulty a short topic lacked
        self._lane_state: dict[str, dict[str, object]] = {
            lane.key: {"state": "idle", "added": 0, "retry_at": 0.0, "wait": 0.0, "note": ""} for lane in lanes}
        self._load()

    # ---- disk (atomic, owner-only records through the shared Store) ----------------------
    def _store(self, name: str) -> Optional[store.Store]:
        if self._dir is None:
            return None
        try:
            self._dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        except OSError:
            return None
        return store.Store(self._dir / name)

    def _load(self) -> None:
        settings, saved = self._store(SETTINGS), self._store(FILE)
        if settings is not None:
            self._online = settings.read().get("online", True) is not False
        record = saved.read() if saved is not None else {}
        entries, dropped = record.get("questions"), record.get("dropped")
        for mark_ in (dropped if isinstance(dropped, list) else [])[-DROPPED_CAP:]:
            if isinstance(mark_, str) and len(mark_) == 16:
                self._dropped[mark_] = None
        for entry in (entries if isinstance(entries, list) else [])[-CAP:]:
            question = providers.clean(entry, str(entry.get("source", "Online")) if isinstance(entry, dict) else "")
            if question is None:
                continue
            link = entry.get("source_url")
            if isinstance(link, str) and len(link) <= 300 and link.isascii() and link.isprintable() \
                    and link.startswith("https://") and urlsplit(link).netloc in superquiz_fetch.HOSTS:
                question["source_url"] = link
            mark = signature(question)
            if mark not in self._seen:
                self._seen.add(mark)
                self._questions.append(question)
        self._load_sources()

    def _load_sources(self) -> None:
        """Where each source had got to. Only reads disk; anything malformed is ignored."""
        saved = self._store(SOURCES)
        record = saved.read() if saved is not None else {}

        def number(value: object, most: float) -> float:
            return min(most, max(0.0, float(value))) if isinstance(value, (int, float)) else 0.0
        turn, token = record.get("turn"), record.get("token")
        self._turn = turn % max(1, len(self._lanes)) if isinstance(turn, int) else 0
        if isinstance(token, str) and 16 <= len(token) <= 128 and token.isascii() and token.isalnum():
            providers.SESSION.token = providers.SESSION.token or token
        away = number(self._wall() - number(record.get("saved_at"), 1e12), 1e12)
        lanes = record.get("lanes")
        for key, state in self._lane_state.items():
            entry = lanes.get(key) if isinstance(lanes, dict) else None
            if not isinstance(entry, dict):
                continue
            state["wait"] = number(entry.get("wait"), BACKOFF_MAX)
            left = number(number(entry.get("retry_in"), BACKOFF_MAX) - away, BACKOFF_MAX)
            if left:
                state.update(state="down", retry_at=self._clock() + left)

    def _save_sources_locked(self) -> None:
        saved = self._store(SOURCES)
        if saved is not None:
            now = self._clock()
            saved.write({"turn": self._turn, "token": providers.SESSION.token, "saved_at": self._wall(),
                         "lanes": {key: {"wait": state["wait"],
                                         "retry_in": max(0.0, float(state["retry_at"]) - now)}  # type: ignore[arg-type]
                                   for key, state in self._lane_state.items()}})

    def _save_locked(self) -> None:
        saved = self._store(FILE)
        if saved is not None:
            saved.write({"questions": self._questions, "dropped": list(self._dropped)})   # a failed write leaves the old file; memory still serves

    # ---- contents -----------------------------------------------------------------------
    def add(self, questions: list[dict[str, object]]) -> int:
        with self._lock:
            fresh = []
            for question in questions:
                mark = signature(question)
                if mark not in self._seen and superquiz_deck.fingerprint(mark) not in self._dropped:
                    self._seen.add(mark)
                    fresh.append(question)
            self._questions.extend(fresh)
            if len(self._questions) > CAP:
                self._questions = trimmed(self._questions, CAP - TRIM)
                kept = {signature(q) for q in self._questions}
                for mark in self._seen - kept:
                    self._dropped[superquiz_deck.fingerprint(mark)] = None
                for old in list(self._dropped)[:max(0, len(self._dropped) - DROPPED_CAP)]:
                    del self._dropped[old]
                self._seen = kept
            if fresh:
                self._save_locked()
            return len(fresh)

    def size(self) -> int:
        with self._lock:
            return len(self._questions)

    def all(self, topic: Optional[str] = None) -> list[dict[str, object]]:
        """Copies of the banked questions, for one topic or all of them."""
        with self._lock:
            if not self.online:
                return []
            return [dict(q) for q in self._questions if not topic or q["category"] == topic]

    def topics(self) -> dict[str, int]:
        with self._lock:
            counts: dict[str, int] = {}
            for question in self._questions if self.online else []:
                counts[str(question["category"])] = counts.get(str(question["category"]), 0) + 1
            return counts

    # ---- the switch ---------------------------------------------------------------------
    @property
    def forced_off(self) -> bool:
        return os.environ.get("SMOOTHCAST_SUPERQUIZ_ONLINE", "").strip().lower() in {"0", "off", "false", "no"}

    @property
    def online(self) -> bool:
        return self._online and not self.forced_off

    def set_online(self, value: bool) -> None:
        with self._lock:
            self._online = bool(value)
            settings = self._store(SETTINGS)
            if settings is not None:
                settings.write({"online": self._online})

    # ---- top-up -------------------------------------------------------------------------
    def _can_fetch(self) -> bool:
        return self._get is not None or not superquiz_fetch.under_test()

    def _interval(self) -> float:
        size = len(self._questions)
        return FULL_INTERVAL if size >= CAP - TRIM else SETTLED_INTERVAL if size >= SETTLED else MIN_INTERVAL

    def _count(self, topic: str) -> int:
        return sum(1 for question in self._questions if question["category"] == topic)

    def _short(self, topic: str) -> bool:
        """Too few banked, or the last deck asked for more unseen ones than there were."""
        return self._count(topic) < THIN_TOPIC or bool(self._wanted[topic].get("shortfall"))

    def _due(self, asked: Optional[str], now: float) -> Optional[str]:
        """The wanted topic that has waited longest: any thin one, or the one asked for now."""
        due = []
        for topic, want in self._wanted.items():
            thin = self._short(topic)
            if now - want["asked"] > DEMAND_SECONDS or not (thin or topic == asked):
                continue
            # A thin topic no source can add to is asked for less and less often.
            gap = (min(SETTLED_INTERVAL, MIN_INTERVAL * 2 ** min(want["misses"], 8)) if thin
                   else min(SETTLED_INTERVAL, self._interval()))
            if now - want["passed"] >= gap:
                due.append((want["passed"], topic != asked, topic))
        return min(due)[2] if due else None

    def request_refill(self, topic: Optional[str] = None, difficulty: Optional[str] = None, shortfall: int = 0,
                       *, playing: bool = False) -> bool:
        """Start one background top-up if it is due. Never blocks; True when one was started.

        ``topic`` records that it is being played; a later call without one can still serve it.
        ``shortfall`` is how many unseen questions a deck lacked: it shortens the wait, never
        below ``MIN_INTERVAL`` or a source's backoff. ``difficulty`` is what it lacked.
        """
        with self._lock:
            now = self._clock()
            if not self.online or not self._can_fetch():
                return False
            if topic in providers.TOPICS:
                want = self._wanted.setdefault(topic, {"passed": float("-inf"), "misses": 0.0})
                want["asked"] = now
                if shortfall > 0:
                    want["shortfall"] = float(shortfall)
                    self._levels[topic] = difficulty
            if self._running or now - self._last_refill < MIN_INTERVAL:
                return False
            chosen = self._due(topic, now)
            interval = min(ACTIVE_INTERVAL, self._interval()) if playing else self._interval()
            if chosen is None and shortfall <= 0 and now - self._last_refill < interval:
                return False
            self._running, self._last_refill = True, now
            level = difficulty if shortfall > 0 else None
            if chosen is not None:
                self._wanted[chosen]["passed"] = now
                level = self._levels.pop(chosen, None)
                self._wanted[chosen].pop("shortfall", None)
        def work() -> None:
            self.refill(chosen, difficulty=level)
        started = False
        try:
            started = bool((self._spawn or _spawn)(work))
        finally:
            if not started:
                with self._lock:
                    self._running = False
        return started

    def refill(self, topic: Optional[str] = None, *, difficulty: Optional[str] = None,
               cancelled: Callable[[], bool] = lambda: False) -> int:
        """Visit each healthy source once. Runs on the caller's thread; returns questions added."""
        added = gained = 0
        deadline = time.monotonic() + REFILL_DEADLINE
        get = self._get or superquiz_fetch.fetch_json
        with self._lock:
            start = self._turn % max(1, len(self._lanes))
            self._turn += 1
        try:
            for lane in self._lanes[start:] + self._lanes[:start]:
                state = self._lane_state[lane.key]
                if cancelled() or not self.online or time.monotonic() >= deadline:
                    break
                if self._clock() < float(state["retry_at"]):   # type: ignore[arg-type]
                    continue
                lane_deadline = min(deadline, time.monotonic() + LANE_SECONDS)
                asked: list[str] = []

                def fetch(url: str, d: float = lane_deadline, asked: list[str] = asked) -> object:
                    if cancelled() or not self.online:
                        raise _Stopped
                    asked.append(url)
                    return get(url, d)
                try:
                    batch = providers.pull(lane, topic, fetch, difficulty=difficulty)
                    wanted = bool(topic and (asked or batch))   # offline sources answer without a request
                    if topic and not wanted:   # a source without that topic still gets its general visit
                        batch = providers.pull(lane, None, fetch, difficulty=difficulty)
                except _Stopped:
                    break
                except Exception as exc:  # noqa: BLE001 - any failure of a public source is the same: skip it for a while
                    wait = min(BACKOFF_MAX, max(BACKOFF_FIRST, float(state["wait"]) * 2))   # type: ignore[arg-type]
                    state.update(state="down", wait=wait, retry_at=self._clock() + wait,
                                 note="timed out" if isinstance(exc, TimeoutError) else "unreachable"
                                 if isinstance(exc, OSError) else "unusable reply")
                    continue
                count = self.add(batch)
                added += count
                gained += count if wanted else 0
                state.update(state="ok", wait=0.0, retry_at=0.0, note="", added=int(state["added"]) + count)  # type: ignore[call-overload]
        finally:
            with self._lock:
                self._running = False
                self._save_sources_locked()
                if topic in self._wanted:
                    self._wanted[topic]["misses"] = 0.0 if gained else self._wanted[topic]["misses"] + 1
        return added

    def status(self) -> dict[str, object]:
        with self._lock:
            now = self._clock()
            return {
                "online": self.online, "forced_off": self.forced_off, "available": self._can_fetch(),
                "bank_size": len(self._questions), "bank_cap": CAP, "refilling": self._running,
                "thin_topics": sorted(t for t, w in self._wanted.items()
                                      if now - w["asked"] <= DEMAND_SECONDS and self._count(t) < THIN_TOPIC),
                "sources": [{"key": lane.key, "label": lane.label, "host": lane.host,
                             "state": self._lane_state[lane.key]["state"] if self.online else "off",
                             "added": self._lane_state[lane.key]["added"], "note": self._lane_state[lane.key]["note"],
                             "retry_in": max(0, round(float(self._lane_state[lane.key]["retry_at"]) - now))}  # type: ignore[arg-type]
                            for lane in self._lanes],
            }


def _spawn(work: Callable[[], None]) -> bool:
    import task_runtime
    runtime = task_runtime.shared()
    return runtime.spawn_daemon("superquiz-refill", runtime.scope(deadline=REFILL_DEADLINE + 15.0),
                                lambda _scope: work()) is not None


_SHARED: dict[str, Bank] = {}
_SHARED_LOCK = threading.Lock()


def shared() -> Bank:
    with _SHARED_LOCK:
        bank = _SHARED.get("bank")
        if bank is None:
            directory = None
            if not superquiz_fetch.under_test():
                import paths
                directory = paths.state_dir() / "superquiz"
            bank = _SHARED["bank"] = Bank(directory)
        return bank


def install(bank: Optional[Bank]) -> None:
    """Replace (or with None, forget) the shared bank. For tests and embedding."""
    with _SHARED_LOCK:
        if bank is None:
            _SHARED.pop("bank", None)
        else:
            _SHARED["bank"] = bank
