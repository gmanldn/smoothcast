"""Several topics in one SuperQuiz round (#9868): a balanced mix and per-topic counts.

The deck builders stay in ``superquiz_questions``; this only calls them once per
chosen topic and merges the results.
"""
from __future__ import annotations

import itertools
import random

import superquiz_bank
import superquiz_questions as questions

MAX_CHOSEN = 100
_counts: tuple[object, dict[str, int]] = (None, {})


def chosen(payload: dict) -> list[str]:
    """The topics one request asks for: ``categories``, else the single ``category``."""
    listed = payload.get("categories")
    if listed is not None and not (isinstance(listed, list) and len(listed) <= MAX_CHOSEN
                                   and all(isinstance(item, str) for item in listed)):
        raise ValueError("categories must be a list of topic names")
    if listed:
        known = {name.casefold(): name for name in questions.topic_names()}
        names = [known[item.strip().casefold()] for item in listed if item.strip().casefold() in known]
        if not names:
            raise ValueError("Those topics are not available right now")
        return list(dict.fromkeys(names))
    single = payload.get("category")
    return [single.strip()] if isinstance(single, str) and single.strip() else []


def label(names: list[str]) -> str | None:
    """What the room list shows for the chosen topics."""
    text = ", ".join(names)
    return (text if len(text) <= 80 else f"{len(names)} topics") or None


def draw(names: list[str], count: int, **filters) -> list[dict[str, object]]:
    """``get_questions`` over several topics, taking turns so each gets an even share.

    A topic that runs out drops from the rotation and the others fill its places.
    """
    if len(names) <= 1:
        return questions.get_questions(names[0] if names else None, count, **filters)
    order = random.SystemRandom().sample(names, len(names))
    piles = [questions.get_questions(name, count, **filters) for name in order]
    deck: dict[tuple[str, str, str], dict[str, object]] = {}
    for turn in itertools.zip_longest(*piles):
        for question in turn:
            if question is not None and len(deck) < count:
                deck.setdefault(questions._question_signature(question), question)
    mixed = list(deck.values())
    random.SystemRandom().shuffle(mixed)
    return mixed


def gather(names: list[str], count: int,
           excluded_signatures: set[tuple[str, str, str]] | None = None) -> list[dict[str, object]]:
    """A room deck: unseen questions from every chosen topic before any is repeated."""
    if len(names) <= 1:
        return questions.gather_questions(names[0] if names else None, count,
                                          excluded_signatures=excluded_signatures)
    excluded = excluded_signatures or set()
    deck = draw(names, count, excluded_signatures=excluded)
    if len(deck) < count and excluded:
        taken = {questions._question_signature(q) for q in deck}
        deck.extend(draw(names, count - len(deck), excluded_signatures=taken))
    return deck


def topic_counts() -> dict[str, int]:
    """Playable questions per offered topic; recounted only when the pool changes."""
    global _counts
    bank = superquiz_bank.shared()
    topics = questions.topic_names()
    key = (bank, bank.size(), bank.online, questions.catalogue_size(), tuple(topics))
    if _counts[0] != key:
        found: dict[str, set] = {}
        for question in [*questions._load_local_question_catalog(), *bank.all()]:
            found.setdefault(str(question.get("category", "")), set()).add(superquiz_bank.signature(question))
        _counts = (key, {topic: sum(len(marks) for name, marks in found.items()
                                    if questions._category_matches(topic, name)) for topic in topics})
    return _counts[1]
