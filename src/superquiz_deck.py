"""Choosing and ordering a party deck so every game feels new (#9867).

``Ledger`` remembers which questions this household has already been asked, as
fingerprints and dates only: never who played or how anyone answered. ``pick``
draws never-asked questions first, then the ones asked longest ago, spread across
topics. ``arrange`` orders the result so topics rotate and the difficulty climbs.
"""
from __future__ import annotations

import functools
import hashlib
import superquiz_meanings
import itertools
import random
import threading
import time
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

import store
import superquiz_languages
import superquiz_providers

FILE = "asked.json"
MAX_REMEMBERED = 8000
_RANK = {"easy": 0, "medium": 1, "hard": 2}
Signature = tuple[str, str, str]


@functools.lru_cache(maxsize=20_000)   # the packaged catalogue and a full live bank
def fingerprint(signature: Signature) -> str:
    """A short stable mark for one question; the question itself is not stored."""
    return hashlib.sha256("\x1f".join(str(part) for part in signature).encode("utf-8")).hexdigest()[:16]


class Ledger:
    """When each question was last put in a party deck on this computer."""

    def __init__(self, directory: Optional[Path] = None, *, clock: Callable[[], float] = time.time) -> None:
        self._dir, self._clock, self._lock = directory, clock, threading.Lock()
        self._asked: dict[str, int] = {}
        saved = self._store()
        if saved is not None:
            entries = saved.read().get("asked")
            if isinstance(entries, dict):
                self._asked = {str(key): int(value) for key, value in entries.items()
                               if isinstance(key, str) and len(key) == 16 and type(value) is int}

    def _store(self) -> Optional[store.Store]:
        if self._dir is None:
            return None
        try:
            self._dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        except OSError:
            return None
        return store.Store(self._dir / FILE)

    def asked(self) -> dict[str, int]:
        with self._lock:
            return dict(self._asked)

    def mark(self, signatures: Iterable[Signature]) -> None:
        """Record that these questions went into a deck now. Best effort on disk."""
        now = int(self._clock())
        with self._lock:
            for signature in signatures:
                self._asked[fingerprint(signature)] = now
            if len(self._asked) > MAX_REMEMBERED:   # forget the oldest; they are due to come round again
                keep = sorted(self._asked.items(), key=lambda item: item[1])[-MAX_REMEMBERED:]
                self._asked = dict(keep)
            snapshot = dict(self._asked)
        saved = self._store()
        if saved is not None:
            saved.write({"asked": snapshot})

    def forget(self) -> None:
        with self._lock:
            self._asked = {}
        saved = self._store()
        if saved is not None:
            saved.write({"asked": {}})


def _topic(question: dict[str, Any]) -> str:
    return str(question.get("category", "")).strip().casefold()


_FAMILY = {name.casefold(): title for title, names in superquiz_providers.GROUPS for name in names}


def _rotate(piles):
    return (q for row in itertools.zip_longest(*piles) for q in row if q is not None)


def pick(pool: list[dict[str, Any]], count: int, asked: dict[str, int], signature: Callable[[dict], Signature],
         *, rng: Optional[random.Random] = None, balance_groups: bool = False) -> list[dict[str, Any]]:
    """``count`` questions: never asked first, then longest ago, no topic hogging the deck."""
    if count <= 0 or not pool:
        return []
    rng = rng or random.SystemRandom()
    shuffled = list(pool)
    rng.shuffle(shuffled)
    # One fingerprint each, and none for a caller with no history: the pool holds thousands.
    marked = [(asked.get(fingerprint(signature(q)), 0) if asked else 0, q) for q in shuffled]
    marked.sort(key=lambda pair: pair[0])     # stable: ties stay shuffled
    fresh = [q for mark, q in marked if not mark]
    stale = [q for mark, q in marked if mark]
    chosen: list[dict[str, Any]] = []
    for tier in (fresh, stale):               # freshness always beats balance: a tier is used up before the next
        piles: dict[str, list[dict[str, Any]]] = {}
        for question in tier:
            piles.setdefault(_topic(question), []).append(question)
        vocabulary = superquiz_meanings.TOPIC.casefold()
        if tier is fresh and vocabulary in piles:
            by_word = {}
            for q in piles[vocabulary]:
                text = q["question"]
                by_word.setdefault(superquiz_meanings.HEADWORDS.get(text, text), []).append(q)
            piles[vocabulary] = [q for row in itertools.zip_longest(*by_word.values()) for q in row if q]
        order = list(piles.values())          # stale: the topic waiting longest goes first
        if tier is fresh:
            rng.shuffle(order)                # a big topic gets no better place in the queue
            for index, pile in enumerate(order):
                if pile[0].get("category") in superquiz_languages.WORDS:
                    concepts = {}
                    for q in pile:
                        prompt = str(q["question"])
                        concepts.setdefault(superquiz_languages.CONCEPT.get(prompt, prompt), []).append(q)
                    order[index] = list(_rotate(concepts.values()))
        if balance_groups and tier is fresh:
            # Shuffle families separately: a heading with many languages must
            # not be more likely to start than one with only three sports.
            families = {}
            for pile in order:
                families.setdefault(_FAMILY.get(_topic(pile[0]), "Other"), []).append(pile)
            order = [_rotate(group) for group in families.values()]
            rng.shuffle(order)
        chosen.extend(itertools.islice(_rotate(order), count - len(chosen)))
        if len(chosen) >= count:
            break
    return chosen[:count]


def arrange(questions: list[dict[str, Any]], *, rng: Optional[random.Random] = None) -> list[dict[str, Any]]:
    """Easy first, hard last, and never two from one topic in a row while another could go there."""
    rng = rng or random.SystemRandom()
    ordered = list(questions)
    rng.shuffle(ordered)
    ordered.sort(key=lambda q: _RANK.get(str(q.get("difficulty", "")).strip().casefold(), 1))
    for index in range(1, len(ordered)):
        if _topic(ordered[index]) != _topic(ordered[index - 1]):
            continue
        # Bring forward the nearest later question from another topic; nearest keeps the climb.
        for later in range(index + 1, len(ordered)):
            if _topic(ordered[later]) != _topic(ordered[index - 1]):
                ordered.insert(index, ordered.pop(later))
                break
    for _ in range(len(ordered)):             # a run left at the end: tuck each into the nearest gap that takes it
        clash = next((i for i in range(1, len(ordered)) if _topic(ordered[i]) == _topic(ordered[i - 1])), None)
        if clash is None:
            break
        moving = ordered.pop(clash)
        gaps = [j for j in range(len(ordered) + 1)
                if (j == 0 or _topic(ordered[j - 1]) != _topic(moving)) and (j == len(ordered) or _topic(ordered[j]) != _topic(moving))]
        if not gaps:
            ordered.insert(clash, moving)
            break
        ordered.insert(min(gaps, key=lambda j: abs(j - clash)), moving)
    return ordered


_SHARED: dict[str, Ledger] = {}
_SHARED_LOCK = threading.Lock()


def shared() -> Ledger:
    with _SHARED_LOCK:
        ledger = _SHARED.get("ledger")
        if ledger is None:
            import superquiz_fetch
            directory = None
            if not superquiz_fetch.under_test():
                import paths
                directory = paths.state_dir() / "superquiz"
            ledger = _SHARED["ledger"] = Ledger(directory)
        return ledger


def install(ledger: Optional[Ledger]) -> None:
    """Replace (or with None, forget) the shared ledger. For tests and embedding."""
    with _SHARED_LOCK:
        if ledger is None:
            _SHARED.pop("ledger", None)
        else:
            _SHARED["ledger"] = ledger
