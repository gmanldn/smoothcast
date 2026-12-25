"""SuperQuiz's live question bank: public sources cached on disk, topped up while people play (#9458).

Replaces the original module's 100,000-question bank and its never-ending warm-up thread
with something a home media player can carry:

- a request for questions is answered at once from the bank plus the packaged catalogue;
  it never waits for the internet;
- a top-up runs in the background only when someone has just used the quiz, at most one
  at a time, at most once per interval, and each visits every healthy source once;
- a source that fails is left alone for a growing interval (five minutes up to six hours);
- the bank is capped; when full, the oldest questions make way for new ones;
- one switch turns all of it off (the page's "Live sources" toggle, kept on disk, or
  ``SMOOTHCAST_SUPERQUIZ_ONLINE=0`` to force it off for this computer).
"""
from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path
from typing import Callable, Optional
from urllib.parse import urlsplit

import superquiz_fetch
import superquiz_providers as providers

CAP = 20_000
TRIM = 2_000
REFILL_DEADLINE = 45.0
LANE_SECONDS = 8.0
MIN_INTERVAL = 30.0          # while the bank is small
SETTLED_INTERVAL = 600.0     # once it holds SETTLED questions
SETTLED = 1_500
FULL_INTERVAL = 6 * 3600.0
BACKOFF_FIRST, BACKOFF_MAX = 300.0, 6 * 3600.0
FILE, SETTINGS = "question_bank.jsonl", "settings.json"
Signature = tuple[str, str, str]


def signature(question: dict[str, object]) -> Signature:
    return (str(question.get("question", "")).strip().casefold(), str(question.get("answer", "")).strip().casefold(),
            str(question.get("category", "General")).strip().casefold())


def _write(path: Path, text: str) -> None:
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(text, encoding="utf-8")
    os.replace(temporary, path)


class Bank:
    def __init__(self, directory: Optional[Path] = None, *, get_json: Optional[Callable[[str, float], object]] = None,
                 clock: Callable[[], float] = time.monotonic, spawn: Optional[Callable[[Callable[[], None]], bool]] = None,
                 lanes: tuple[providers.Lane, ...] = providers.LANES) -> None:
        self._dir, self._get, self._clock, self._spawn, self._lanes = directory, get_json, clock, spawn, lanes
        self._lock = threading.RLock()
        self._questions: list[dict[str, object]] = []
        self._seen: set[Signature] = set()
        self._online = True
        self._running = False
        self._last_refill = float("-inf")
        self._lane_state: dict[str, dict[str, object]] = {
            lane.key: {"state": "idle", "added": 0, "retry_at": 0.0, "wait": 0.0, "note": ""} for lane in lanes}
        self._load()

    # ---- disk ---------------------------------------------------------------------------
    def _load(self) -> None:
        if self._dir is None:
            return
        try:
            settings = json.loads((self._dir / SETTINGS).read_text(encoding="utf-8"))
            self._online = bool(settings.get("online", True)) if isinstance(settings, dict) else True
        except (OSError, ValueError):
            pass
        try:
            lines = (self._dir / FILE).read_text(encoding="utf-8").splitlines()
        except OSError:
            return
        for line in lines[-CAP:]:
            try:
                entry = json.loads(line)
            except ValueError:
                continue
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
        if len(lines) > CAP:
            self._rewrite_locked()

    def _rewrite_locked(self) -> None:
        if self._dir is None:
            return
        try:
            self._dir.mkdir(parents=True, exist_ok=True, mode=0o700)
            _write(self._dir / FILE, "".join(json.dumps(q, ensure_ascii=True, sort_keys=True) + "\n"
                                             for q in self._questions))
        except OSError:
            pass   # the bank still works from memory; the next top-up tries the disk again

    def _append_locked(self, fresh: list[dict[str, object]]) -> None:
        if self._dir is None or not fresh:
            return
        try:
            self._dir.mkdir(parents=True, exist_ok=True, mode=0o700)
            with open(self._dir / FILE, "a", encoding="utf-8") as handle:
                handle.writelines(json.dumps(q, ensure_ascii=True, sort_keys=True) + "\n" for q in fresh)
        except OSError:
            pass

    # ---- contents -----------------------------------------------------------------------
    def add(self, questions: list[dict[str, object]]) -> int:
        with self._lock:
            fresh = []
            for question in questions:
                mark = signature(question)
                if mark not in self._seen:
                    self._seen.add(mark)
                    fresh.append(question)
            self._questions.extend(fresh)
            if len(self._questions) > CAP:
                drop = self._questions[:len(self._questions) - CAP + TRIM]
                self._questions = self._questions[len(drop):]
                self._seen -= {signature(q) for q in drop}
                self._rewrite_locked()
            else:
                self._append_locked(fresh)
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
            if self._dir is None:
                return
            try:
                self._dir.mkdir(parents=True, exist_ok=True, mode=0o700)
                _write(self._dir / SETTINGS, json.dumps({"online": self._online}))
            except OSError:
                pass

    # ---- top-up -------------------------------------------------------------------------
    def _can_fetch(self) -> bool:
        return self._get is not None or not superquiz_fetch.under_test()

    def _interval(self) -> float:
        size = len(self._questions)
        return FULL_INTERVAL if size >= CAP - TRIM else SETTLED_INTERVAL if size >= SETTLED else MIN_INTERVAL

    def request_refill(self, topic: Optional[str] = None) -> bool:
        """Start one background top-up if it is due. Never blocks; True when one was started."""
        with self._lock:
            now = self._clock()
            if (not self.online or self._running or not self._can_fetch()
                    or now - self._last_refill < self._interval()):
                return False
            self._running, self._last_refill = True, now
        started = False
        try:
            started = bool((self._spawn or _spawn)(lambda: self.refill(topic)))
        finally:
            if not started:
                with self._lock:
                    self._running = False
        return started

    def refill(self, topic: Optional[str] = None, *, cancelled: Callable[[], bool] = lambda: False) -> int:
        """Visit each healthy source once. Runs on the caller's thread; returns questions added."""
        added = 0
        deadline = time.monotonic() + REFILL_DEADLINE
        get = self._get or superquiz_fetch.fetch_json
        try:
            for lane in self._lanes:
                state = self._lane_state[lane.key]
                if cancelled() or not self.online or time.monotonic() >= deadline:
                    break
                if self._clock() < float(state["retry_at"]):   # type: ignore[arg-type]
                    continue
                lane_deadline = min(deadline, time.monotonic() + LANE_SECONDS)
                try:
                    batch = providers.pull(lane, topic, lambda url, d=lane_deadline: get(url, d))
                    if topic and not batch:   # a source without that topic still gets a general visit
                        batch = providers.pull(lane, None, lambda url, d=lane_deadline: get(url, d))
                except Exception as exc:  # noqa: BLE001 - any failure of a public source is the same: skip it for a while
                    wait = min(BACKOFF_MAX, max(BACKOFF_FIRST, float(state["wait"]) * 2))   # type: ignore[arg-type]
                    state.update(state="down", wait=wait, retry_at=self._clock() + wait,
                                 note="timed out" if isinstance(exc, TimeoutError) else "unreachable"
                                 if isinstance(exc, OSError) else "unusable reply")
                    continue
                count = self.add(batch)
                added += count
                state.update(state="ok", wait=0.0, retry_at=0.0, note="", added=int(state["added"]) + count)  # type: ignore[call-overload]
        finally:
            with self._lock:
                self._running = False
        return added

    def status(self) -> dict[str, object]:
        with self._lock:
            now = self._clock()
            return {
                "online": self.online, "forced_off": self.forced_off, "available": self._can_fetch(),
                "bank_size": len(self._questions), "bank_cap": CAP, "refilling": self._running,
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
