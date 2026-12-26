"""SuperQuiz "Daily 10": one deck per day for the whole house, with a small leaderboard (#9458).

The deck is drawn from the packaged catalogue with the date as the seed, so every device
on this SmoothCast gets the same ten questions and it works with no internet. Scores are
self-reported by the page (this is a family game, not a competition server), bounded, one
best entry per name, and only today's and yesterday's boards are kept.
"""
from __future__ import annotations

import datetime
import random
import threading
from pathlib import Path
from typing import Callable, Optional

import store
import superquiz_catalogue

LENGTH = 10
MAX_SCORE = LENGTH * 200
MAX_ENTRIES = 30
MAX_NAMES_PER_OWNER = 12   # a full table sharing one device
FILE = "daily.json"


def deck(day: str) -> list[dict[str, object]]:
    """Ten questions for a date: three easy, four medium, three hard, in a fixed order."""
    rng = random.Random(f"superquiz-daily-{day}")
    by_level: dict[str, list[dict[str, object]]] = {"easy": [], "medium": [], "hard": []}
    for question in superquiz_catalogue.DAILY_QUESTIONS:
        level = str(question.get("difficulty", "medium"))
        if level in by_level and len(question.get("incorrect_answers") or []) >= 3:   # type: ignore[arg-type]
            by_level[level].append(question)
    chosen: list[dict[str, object]] = []
    for level, count in (("easy", 3), ("medium", 4), ("hard", 3)):
        chosen.extend(dict(q, source="Daily 10") for q in rng.sample(by_level[level], min(count, len(by_level[level]))))
    return chosen


class Board:
    def __init__(self, directory: Optional[Path] = None, *,
                 today: Callable[[], datetime.date] = datetime.date.today) -> None:
        self._dir, self._today = directory, today
        self._lock = threading.Lock()
        self._days: dict[str, list[dict[str, object]]] = {}
        self._names: dict[tuple[str, str], set[str]] = {}   # (day, device) -> names; never stored
        stored = self._store().read().get("days") if directory is not None else None
        if isinstance(stored, dict):
            self._days = {str(day): [e for e in entries if isinstance(e, dict)][:MAX_ENTRIES]
                          for day, entries in stored.items() if isinstance(entries, list)}

    def _store(self) -> store.Store:
        return store.Store(self._dir / FILE)   # type: ignore[operator]

    def day(self) -> str:
        return self._today().isoformat()

    def _keep_locked(self) -> None:
        today = self._today()
        keep = {today.isoformat(), (today - datetime.timedelta(days=1)).isoformat()}
        self._days = {day: entries for day, entries in self._days.items() if day in keep}

    def scores(self) -> list[dict[str, object]]:
        with self._lock:
            return [dict(entry) for entry in self._days.get(self.day(), [])]

    def submit(self, name: object, score: object, correct: object, *,
               owner: str = "") -> list[dict[str, object]]:
        clean = " ".join(str(name or "").split())[:32]
        if not clean:
            raise ValueError("Enter a name for the daily board")
        if isinstance(score, bool) or not isinstance(score, int) or not 0 <= score <= MAX_SCORE:
            raise ValueError("score is out of range")
        if isinstance(correct, bool) or not isinstance(correct, int) or not 0 <= correct <= LENGTH:
            raise ValueError("correct is out of range")
        with self._lock:
            self._keep_locked()
            if owner:
                day = self.day()
                self._names = {key: names for key, names in self._names.items() if key[0] == day}
                names = self._names.setdefault((day, owner), set())
                if clean.casefold() not in names and len(names) >= MAX_NAMES_PER_OWNER:
                    raise ValueError("This device has added all its names to today's board")
                names.add(clean.casefold())
            entries = self._days.setdefault(self.day(), [])
            mine = next((e for e in entries if str(e.get("name", "")).casefold() == clean.casefold()), None)
            if mine is None:
                entries.append({"name": clean, "score": score, "correct": correct})
            elif score > int(mine.get("score", 0)):   # type: ignore[call-overload]
                mine.update(score=score, correct=correct)
            entries.sort(key=lambda e: -int(e.get("score", 0)))   # type: ignore[call-overload]
            del entries[MAX_ENTRIES:]
            if self._dir is not None:
                try:
                    self._dir.mkdir(parents=True, exist_ok=True, mode=0o700)
                    self._store().write({"days": self._days})
                except OSError:
                    pass   # the board still works for this run
            return [dict(entry) for entry in entries]
