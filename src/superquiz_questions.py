"""SuperQuiz deck building for the SmoothCast easter egg (#9442, #9458).

Ported from the owner's actifix ``superquiz`` module 1.3.6 (GPL-3.0-or-later). Decks are
drawn from two places: the live bank of questions gathered from public sources
(``superquiz_bank``) and the packaged catalogue, which always works with no internet.
"""
from __future__ import annotations

import hashlib
import random
import re
import secrets
from typing import Optional

import superquiz_bank
import superquiz_catalogue
import superquiz_deck
import superquiz_generators
import superquiz_languages
import superquiz_party
import superquiz_providers

VERSION = "2.0.0-sc2"
DEFAULT_QUESTION_COUNT = 12
MAX_TABLE_PLAYERS = 4
MAX_QUESTION_COUNT = 100

_CATEGORY_ALIAS_SETS = {
    "general": {"general", "general knowledge"},
    "science": {"science", "science & nature", "science: computers", "science: mathematics", "science: gadgets"},
    "history": {"history"},
    "geography": {"geography"},
    "sports": {"sports"},
    "art": {"art"},
    "animals": {"animals"},
    "vehicles": {"vehicles"},
    "entertainment": {
        "entertainment",
        "entertainment: books",
        "entertainment: film",
        "entertainment: music",
        "entertainment: musicals & theatres",
        "entertainment: television",
        "entertainment: video games",
        "entertainment: board games",
        "entertainment: comics",
        "entertainment: japanese anime & manga",
        "entertainment: cartoon & animations",
    },
    "numbers": {"numbers", "math"},
    "literature": {"literature", "books", "arts & literature", "entertainment: books"},
    "technology": {"technology", "computers", "science: computers", "science: gadgets"},
    "mathematics": {"mathematics", "math", "maths", "science: mathematics"},
    "music": {"music", "entertainment: music"},
    "food": {"food", "food & drink"},
}


def _load_local_question_catalog() -> list[dict[str, object]]:
    """The packaged question set, as a fresh list of the shared entries."""
    return [item for item in superquiz_catalogue.QUESTIONS if isinstance(item, dict)]


def _normalize_question(question: dict[str, object], source: str) -> dict[str, object]:
    """Return a UI/API-safe question object with required fields present."""
    normalized = dict(question)
    incorrect = normalized.get("incorrect_answers")
    if not isinstance(incorrect, list):
        incorrect = normalized.get("options")
    if not isinstance(incorrect, list):
        incorrect = []
    normalized["incorrect_answers"] = [str(item) for item in incorrect]
    normalized["options"] = [str(item) for item in normalized["incorrect_answers"]]
    normalized["question"] = str(normalized.get("question", "")).strip()
    normalized["answer"] = str(normalized.get("answer", "")).strip()
    normalized["category"] = str(normalized.get("category", "General")).strip() or "General"
    normalized["difficulty"] = str(normalized.get("difficulty", "medium")).strip() or "medium"
    normalized["source"] = str(normalized.get("source") or source).strip() or source
    return normalized


def _question_signature(question: dict[str, object]) -> tuple[str, str, str]:
    """Return a stable identity for deduplicating question batches."""
    return (
        str(question.get("question", "")).strip().casefold(),
        str(question.get("answer", "")).strip().casefold(),
        str(question.get("category", "General")).strip().casefold(),
    )


def _prompt_key(prompt: object) -> str:
    """One question is its wording, whatever its source, category or answer says (#9871)."""
    return " ".join(str(prompt or "").casefold().split())


def _prompts(signatures: Optional[set[tuple[str, str, str]]]) -> set[str]:
    return {_prompt_key(signature[0]) for signature in signatures or ()}


def _parse_excluded_question_signatures(raw_questions: object) -> set[tuple[str, str, str]]:
    """Parse question-signature payloads from the UI into a stable exclusion set."""
    excluded: set[tuple[str, str, str]] = set()
    if not isinstance(raw_questions, list):
        return excluded

    for raw_question in raw_questions:
        if isinstance(raw_question, dict):
            normalized = _normalize_question(raw_question, str(raw_question.get("source", "Local")))
            if normalized["question"] and normalized["answer"]:
                excluded.add(_question_signature(normalized))
            continue

        if isinstance(raw_question, (list, tuple)) and len(raw_question) >= 3:
            excluded.add(
                (
                    str(raw_question[0]).strip().casefold(),
                    str(raw_question[1]).strip().casefold(),
                    str(raw_question[2]).strip().casefold(),
                )
            )
            continue

        if isinstance(raw_question, str):
            parts = [part.strip().casefold() for part in raw_question.split("\u241f")]
            if len(parts) >= 3:
                excluded.add((parts[0], parts[1], parts[2]))

    return excluded


def _exclude_seen_ids(raw: object, excluded: set[tuple[str, str, str]]) -> None:
    """Turn the short ids the page remembers back into signatures of questions still in the pool."""
    ids = {value for value in raw if isinstance(value, str) and len(value) == 16} if isinstance(raw, list) else set()
    if ids:
        excluded.update(mark for mark in map(_question_signature, _pool(None, set()))
                        if superquiz_deck.fingerprint(mark) in ids)


def _with_seen_ids(deck: list[dict[str, object]]) -> list[dict[str, object]]:
    """Name each pooled question by a short id; generated ones cannot be looked up again, so have none."""
    return [q if q.get("source") == superquiz_generators.LABEL
            else {**q, "sid": superquiz_deck.fingerprint(_question_signature(q))} for q in deck]


def _randomize_unique_questions(
    questions: list[dict[str, object]],
    count: int,
    *,
    excluded_signatures: Optional[set[tuple[str, str, str]]] = None,
    ready: bool = False,
) -> list[dict[str, object]]:
    """Deduplicate questions and return a randomized batch without repeats.

    ``ready`` says they are already normalized, which is most of the cost for a whole pool.
    """
    if count <= 0:
        return []
    unique = _unique_questions(questions, excluded_signatures, ready=ready)
    random.SystemRandom().shuffle(unique)
    return unique[:count]


def _unique_questions(questions: list[dict[str, object]], excluded_signatures: Optional[set[tuple[str, str, str]]],
                      *, ready: bool) -> list[dict[str, object]]:
    """Playable questions with each prompt once, in the order given."""
    unique: list[dict[str, object]] = []
    seen = _prompts(excluded_signatures)
    for question in questions:
        if not isinstance(question, dict):
            continue
        normalized = question if ready else _normalize_question(question, str(question.get("source", "Local")))
        if not normalized["question"] or not normalized["answer"]:
            continue
        prompt = _prompt_key(normalized["question"])
        if prompt in seen:
            continue
        seen.add(prompt)
        unique.append(normalized)
    return unique


_normalized: tuple[list[dict[str, object]], list[dict[str, object]]] = ([], [])


def _normalized_catalogue() -> list[dict[str, object]]:
    """The catalogue made UI-safe once, not once per deck. Rebuilt if its entries change."""
    global _normalized
    source = _load_local_question_catalog()
    kept, ready = _normalized
    if len(kept) != len(source) or any(old is not new for old, new in zip(kept, source)):
        ready = [q for q in (_normalize_question(item, "Local") for item in source) if q["question"] and q["answer"]]
        _normalized = (source, ready)
    return ready


def _local_matches(category: Optional[str]) -> list[dict[str, object]]:
    """Normalized packaged questions for a topic, in catalogue order. Shared: copy before changing one."""
    ready = _normalized_catalogue()
    return [question for question in ready if _category_matches(category, str(question["category"]))] if category else ready[:]


def _local_questions(
    category: Optional[str],
    count: int,
    excluded_signatures: Optional[set[tuple[str, str, str]]] = None,
) -> list[dict[str, object]]:
    """Return local fallback questions, optionally filtered by category."""
    if count <= 0:
        return []
    selected = _local_matches(category)
    return _randomize_unique_questions(selected, count, excluded_signatures=excluded_signatures, ready=True)


def _quiz_category_names() -> list[str]:
    """Return the distinct local category names used in the quiz UI."""
    categories = {str(q.get("category", "")).strip() for q in _load_local_question_catalog() if str(q.get("category", "")).strip()}
    return sorted(categories, key=str.lower)


def _category_matches(requested: Optional[str], actual: Optional[str]) -> bool:
    """Return True when a requested category should include the actual category."""
    if not requested:
        return True
    requested_key = str(requested).strip().casefold()
    actual_key = str(actual or "").strip().casefold()
    if not requested_key:
        return True
    if requested_key == actual_key:
        return True
    requested_aliases = _CATEGORY_ALIAS_SETS.get(requested_key, {requested_key})
    actual_aliases = _CATEGORY_ALIAS_SETS.get(actual_key, {actual_key})
    return actual_key in requested_aliases or requested_key in actual_aliases


def _count_available_local_questions(
    category: Optional[str],
    excluded_signatures: Optional[set[tuple[str, str, str]]] = None,
) -> int:
    """Return the number of unique local questions remaining after exclusions."""
    excluded = excluded_signatures or set()
    seen: set[tuple[str, str, str]] = set()
    available = 0
    for question in _load_local_question_catalog():
        if not _category_matches(category, str(question.get("category", ""))):
            continue
        normalized = _normalize_question(question, "Local")
        if not normalized["question"] or not normalized["answer"]:
            continue
        signature = _question_signature(normalized)
        if signature in seen or signature in excluded:
            continue
        seen.add(signature)
        available += 1
    return available


ROOM_FORMATS = ("multiple_choice", "true_false", "short_answer")
PARTY_EXTRAS = ("duel", "anagram", "missing_letters")


def _normalize_room_formats(formats: object = None) -> list[str]:
    """Return the ordered, de-duplicated supported formats for a room.

    No selection means every format; a selection with no supported entry falls
    back to multiple choice. The result is what a rematch reuses.
    """
    if not isinstance(formats, list):
        return list(ROOM_FORMATS)
    selected = [str(item) for item in formats if str(item) in ROOM_FORMATS + PARTY_EXTRAS]
    return list(dict.fromkeys(selected)) or ["multiple_choice"]


_ASKS_OF_A_LIST = re.compile(r"\b(?:of|from) these\b|\bthe following\b", re.IGNORECASE)


def _party_variant(question, style):
    """Use existing wire types so a TV or phone on an older build can still play."""
    answer = question["answer"]
    # Keep numerical, symbolic and non-Latin answers playable on a phone.
    if style != "duel" and answer.isascii() and answer.isalpha() and 4 <= len(answer) <= 18:
        word = answer.upper()
        if len(set(word)) > 1:
            if style == "anagram":
                letters = list(word)
                random.SystemRandom().shuffle(letters)
                clue = "".join(letters)
                if clue == word:
                    clue = word[1:] + word[:1]
                hint = "Unscramble " + clue
            else:
                hint = "Fill the gaps: " + "".join(c if i % 2 == 0 else "_" for i, c in enumerate(word))
            question["question"] = f"{hint} · Type the whole word. {question['question']}"
            question["style"] = style
            return "short_answer"
    wrong = [s for s in question["incorrect_answers"] if s.strip() and s.casefold() != answer.casefold()]
    if not wrong:
        return "short_answer"
    question["incorrect_answers"] = [secrets.choice(wrong)]
    question["question"] = "Duel · " + question["question"]
    question["style"] = "duel"
    return "multiple_choice"


def _room_origin_signatures(questions: list[dict[str, object]]) -> set[tuple[str, str, str]]:
    """Identity of each gathered question *before* format rewriting.

    True/false rewriting changes the prompt, so repeats must be judged on the
    original prompt/answer/category. These stay server-side in the room.
    """
    return {
        _question_signature(_normalize_question(question, str(question.get("source", "SuperQuiz"))))
        for question in questions
    }


def _room_question_batch(
    questions: list[dict[str, object]], formats: object = None,
) -> list[dict[str, object]]:
    """Apply a varied, server-scored format mix to one randomized batch."""
    selected = _normalize_room_formats(formats)
    # The deck arrives in playing order (topics rotating, difficulty climbing), so that
    # order is kept; the formats are dealt evenly across it in a shuffled sequence.
    format_order = [selected[i % len(selected)] for i in range(max(1, len(questions)))]
    random.SystemRandom().shuffle(format_order)
    result: list[dict[str, object]] = []
    for index, original in enumerate(questions):
        question = _normalize_question(original, str(original.get("source", "SuperQuiz")))
        question["question"] = str(question["question"])[:500]
        question["answer"] = str(question["answer"])[:200]
        question["category"] = str(question["category"])[:80]
        question["source"] = str(question["source"])[:80]
        question["incorrect_answers"] = [str(value)[:200] for value in question.get("incorrect_answers", [])[:6]]
        kind = format_order[index % len(format_order)]
        if kind == "short_answer" and question["question"] in superquiz_languages.CONCEPT:
            if question["difficulty"] == "medium":
                # A guest need not install a different keyboard to play.
                terms = [question["answer"], *question["incorrect_answers"]]
                random.SystemRandom().shuffle(terms)
                labels = " / ".join(f"{i} · {term}" for i, term in enumerate(terms, 1))
                question["question"] += f" Type the number: {labels}"
                question["answer"] = str(terms.index(question["answer"]) + 1)
            elif question["difficulty"] == "hard":
                question["question"] += " Separate the English words with ‘and’."
        if kind == "true_false":
            choices = [str(value) for value in question.get("incorrect_answers", []) if str(value).strip()]
            if not choices:
                kind = "short_answer"
            else:
                truthful = secrets.choice([True, False])
                shown_answer = question["answer"] if truthful else secrets.choice(choices)
                prompt = str(question["question"]).strip()
                if prompt[-1:] not in "?.!":
                    prompt += "?"
                question["question"] = f"{prompt} True or false: {str(shown_answer).strip().rstrip('.')}."
                question["explanation"] = (f"True: it is {question['answer']}." if truthful
                                           else f"False: it is {question['answer']}, not {shown_answer}.")
                if original.get("explanation"):
                    question["explanation"] += " " + str(original["explanation"])
                question["answer"] = "True" if truthful else "False"
        if kind in PARTY_EXTRAS:
            kind = _party_variant(question, kind)
        question["type"] = kind
        if kind == "multiple_choice":
            options = [str(question["answer"]), *[str(item) for item in question.get("incorrect_answers", [])]]
            unique_options = list(dict.fromkeys(item for item in options if item.strip()))
            random.SystemRandom().shuffle(unique_options)
            question["options"] = unique_options
        else:
            if kind == "short_answer" and not question.get("style") and (
                    question["category"] == "Word Meanings" or _ASKS_OF_A_LIST.search(str(question["question"]))):
                # Synonyms are rarely unique, and "which of these" means nothing without the list.
                # Let phone players submit the number instead of an exact dictionary definition.
                choices = [question["answer"], *question["incorrect_answers"]]
                random.SystemRandom().shuffle(choices)
                labels = " / ".join(f"{i}. {term}" for i, term in enumerate(choices, 1))
                question["question"] += f" Type the number: {labels}"
                question["answer"] = str(choices.index(question["answer"]) + 1)
            question["options"] = []
        if kind == "short_answer" and question["category"] == "Time Shuffle":
            title, *events = question["question"].split(" · ")
            if len(events) == 4 and question["answer"] in events:
                number = events.index(question["answer"]) + 1
                question["question"] = " · ".join([title + " Type 1–4."] +
                                                    [f"{i}. {event}" for i, event in enumerate(events, 1)])
                question["explanation"] = f"{number}. {question['answer']} — {question.get('explanation', '')}"
                question["answer"] = str(number)
        if kind == "short_answer" and question["category"] == "Link Three":
            # "bird" or "clouds" is as good as our own name for the group, so ask for a number.
            # The list goes in the title: quizClue draws every later part as a clue tile.
            choices = [question["answer"], *question["incorrect_answers"]]
            random.SystemRandom().shuffle(choices)
            title, *clues = question["question"].split(" · ")
            labels = " / ".join(f"{i}. {name}" for i, name in enumerate(choices, 1))
            question["question"] = " · ".join([f"{title} Type the number: {labels}", *clues])
            number = str(choices.index(question["answer"]) + 1)
            question["explanation"] = f"{number}. {question.get('explanation', '')}"
            question["answer"] = number
        result.append(question)
    return result


_QUIZ_DIFFICULTIES = frozenset({"easy", "medium", "hard", "challenge"})


def _difficulty_matches(requested: Optional[str], question: dict[str, object]) -> bool:
    """Mixed accepts every provider label; strict rounds never relax their filter."""
    return not requested or str(question.get("difficulty", "")).strip().casefold() == requested


_LAST_OPENING_COOKIE = "superquiz_last_opening"


def _opening_key(prompt: object) -> str:
    """Opaque, stable prompt identity, irrespective of answer or source."""
    return hashlib.sha256(_prompt_key(prompt).encode("utf-8")).hexdigest()


def _avoid_previous_opening(questions, previous, alternatives):
    """Keep the deck intact when possible, and avoid repeating its first prompt."""
    if not questions or _opening_key(questions[0]["question"]) not in previous:
        return questions
    for index, question in enumerate(questions[1:], 1):
        if _opening_key(question["question"]) not in previous:
            return [question, *questions[1:index], questions[0], *questions[index + 1:]]
    for question in alternatives():
        if _opening_key(question["question"]) not in previous:
            return [question, *questions[1:]]
    return questions

def _specialist_names() -> list[str]:
    """Catalogue categories the public sources have no topic for, in authored order (#9862)."""
    return list(dict.fromkeys(str(q["category"]) for q in superquiz_catalogue.QUESTIONS
                              if q["category"] not in superquiz_providers.TOPICS))


def _topic(category: Optional[str]) -> Optional[str]:
    name = str(category or "").strip()
    if not name:
        return None
    # A specialist subject keeps its own name: word matching would file "Classical Music" under Music.
    for specialist in _specialist_names():
        if name.casefold() == specialist.casefold():
            return specialist
    return superquiz_providers.topic_for(name, default=name)


def _request_refill(category: Optional[str], difficulty: Optional[str] = None, shortfall: int = 0) -> None:
    """Top up for next time; a specialist subject no source offers asks for a general mix."""
    topic = _topic(category)
    superquiz_bank.shared().request_refill(None if topic in _specialist_names() else topic, difficulty, shortfall)


def _generated(category: Optional[str], count: int, taken: set[tuple[str, str, str]],
               difficulty: Optional[str] = None, openings: Optional[set[str]] = None) -> list[dict[str, object]]:
    """Locally generated questions fill a shortfall. No network, so the live switch does not apply."""
    if count <= 0:
        return []
    topic = _topic(category)
    if topic == superquiz_party.LADDER or topic in superquiz_languages.WORDS:
        candidates = (superquiz_party.extra(count * 3, difficulty) if topic == superquiz_party.LADDER
                      else superquiz_languages.extra(topic, count * 3, difficulty))
        made = [_normalize_question(q, superquiz_generators.LABEL) for q in candidates
                if not openings or _opening_key(q["question"]) not in openings]
        return _randomize_unique_questions(made, count, excluded_signatures=taken)
    # Over-asked because difficulty is fixed per kind of question, so a strict round keeps only some.
    made = [_normalize_question(q, superquiz_generators.LABEL)
            for q in superquiz_generators.generate(_topic(category), count * 12) if _difficulty_matches(difficulty, q)]
    if openings:
        made = [q for q in made if _opening_key(q["question"]) not in openings]
    return _randomize_unique_questions(made, count, excluded_signatures=taken)


def availability(category: Optional[str] = None) -> dict[str, int]:
    """Unique playable questions per difficulty right now: the live bank plus the catalogue."""
    counts = {"easy": 0, "medium": 0, "hard": 0}
    for question in _randomize_unique_questions(_pool(category, set()), 10**9, ready=True):
        level = str(question["difficulty"]).casefold()
        if level in counts:
            counts[level] += 1
    return counts


def _pool(category: Optional[str], excluded: set[tuple[str, str, str]]) -> list[dict[str, object]]:
    """Every playable question for a topic: the live bank first, then the packaged catalogue.

    Neither shuffled nor deduplicated: every deck builder does both once, over the whole pool.
    """
    banked = [_normalize_question(q, str(q.get("source", "Online"))) for q in superquiz_bank.shared().all(_topic(category))]
    played = _prompts(excluded)
    return [q for q in banked + _local_matches(category)
            if not played or _prompt_key(q["question"]) not in played]


def gather_questions(category: Optional[str], count: int,
                     excluded_signatures: Optional[set[tuple[str, str, str]]] = None) -> list[dict[str, object]]:
    """A randomised, duplicate-free room deck from the live bank and the packaged catalogue.

    Excluded prompts are never dealt again: an exhausted mix gives a shorter or empty
    deck. Never waits for the internet: a top-up is only requested for next time.
    """
    if count <= 0:
        return []
    excluded = excluded_signatures or set()
    ledger = superquiz_deck.shared()

    def fresh_first(pool, wanted):   # never asked in this household first, then asked longest ago
        unseen = _unique_questions(pool, excluded, ready=True)   # pick shuffles
        return superquiz_deck.pick(unseen, wanted, ledger.asked(), _question_signature, balance_groups=not category)

    gathered = fresh_first(_pool(category, excluded), count)
    shortfall = count - len(gathered)
    gathered.extend(_generated(category, shortfall, excluded | {_question_signature(q) for q in gathered}))
    _request_refill(category, shortfall=shortfall)
    return [dict(q) for q in superquiz_deck.arrange(gathered)]


def remember_asked(gathered: list[dict[str, object]]) -> None:
    """Note that this deck has been dealt, so the next room draws other questions first."""
    superquiz_deck.shared().mark(_room_origin_signatures(gathered))


def get_questions(category: Optional[str], count: int, *,
                  excluded_signatures: Optional[set[tuple[str, str, str]]] = None,
                  excluded_openings: Optional[set[str]] = None,
                  difficulty: Optional[str] = None) -> list[dict[str, object]]:
    """Solo and table decks. ``challenge`` stays the curated packaged deck, as in the original."""
    excluded = excluded_signatures or set()
    if difficulty == "challenge":
        pool = [q for q in _local_questions(category, len(_load_local_question_catalog()), excluded_signatures=excluded)
                if str(q.get("difficulty", "")).strip().casefold() in {"medium", "hard"}]
    else:
        pool = _pool(category, excluded)
        if difficulty:
            pool = [q for q in pool if _difficulty_matches(difficulty, q)]
    if excluded_openings:
        pool = [q for q in pool if _opening_key(q["question"]) not in excluded_openings]
    drawn = _randomize_unique_questions(pool, len(pool), excluded_signatures=excluded, ready=True)
    shortfall = max(0, count - len(drawn))
    _request_refill(category, None if difficulty == "challenge" else difficulty, shortfall)
    # Balanced by topic, so "Any topic" is not ruled by whichever subjects hold the most questions.
    if _topic(category) == superquiz_party.LADDER:
        if shortfall and difficulty != "challenge":
            taken = excluded | {_question_signature(q) for q in drawn}
            drawn.extend(_generated(category, shortfall, taken, difficulty, excluded_openings))
        return [dict(q) for q in superquiz_party.climb(drawn, max(0, count))]
    deck = superquiz_deck.pick(drawn, count, {}, _question_signature, balance_groups=not category)
    if difficulty != "challenge":
        taken = excluded | {_question_signature(q) for q in drawn}
        deck.extend(_generated(category, shortfall, taken, difficulty, excluded_openings))
    return [dict(q) for q in deck]


def catalogue_size() -> int:
    return len(_load_local_question_catalog())


def topic_names() -> list[str]:
    """Topics with something to play, in the game's own order."""
    have = set(_quiz_category_names()) | set(superquiz_bank.shared().topics())
    return [name for name in superquiz_providers.TOPICS if name in have] + _specialist_names()
