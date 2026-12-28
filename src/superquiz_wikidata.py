"""SuperQuiz questions from Wikidata's structured facts (CC0 1.0), by fixed templates (#9863).

One bounded query per call to the public query service; no user text goes into it. A
subject with more than one recorded answer is dropped, so the correct answer is unique
in the data, and the wrong answers are other answers from the same query, so they are
always the same kind of thing.
"""
from __future__ import annotations

import random
import re
from dataclasses import dataclass
from typing import Callable, Optional
from urllib.parse import urlencode

HOST = "query.wikidata.org"
LABEL = "Wikidata"
MAX_ROWS = 400
_RNG = random.SystemRandom()
_SERVICE = 'SERVICE wikibase:label { bd:serviceParam wikibase:language "en". }'


@dataclass(frozen=True)
class Template:
    topic: str
    prompt: str          # "{}" is the subject
    where: str           # binds ?subject and ?answer
    difficulty: str = "medium"

    def url(self) -> str:
        query = f"SELECT DISTINCT ?subject ?subjectLabel ?answerLabel WHERE {{ {self.where} {_SERVICE} }} LIMIT {MAX_ROWS}"
        return f"https://{HOST}/sparql?{urlencode({'format': 'json', 'query': query})}"


TEMPLATES: tuple[Template, ...] = (
    Template("Geography", "What is the capital of {}?",
             "?subject wdt:P31 wd:Q3624078; wdt:P36 ?answer. FILTER NOT EXISTS { ?subject wdt:P576 ?ended. }", "easy"),
    Template("Science", "What is the chemical symbol for {}?",
             "?subject wdt:P31 wd:Q11344; wdt:P1086 ?number; wdt:P246 ?answer. FILTER(?number <= 94)"),
    Template("Space & Astronomy", "Which planet does the moon {} orbit?",
             "VALUES ?answer { wd:Q2 wd:Q111 wd:Q319 wd:Q193 wd:Q324 wd:Q332 } ?subject wdt:P397 ?answer; "
             "wdt:P31/wdt:P279* wd:Q2537; wikibase:sitelinks ?links. FILTER(?links > 30)", "hard"),
)


def _value(row: dict[str, object], name: str) -> str:
    cell = row.get(name)
    value = cell.get("value") if isinstance(cell, dict) else None
    return " ".join(value.split()) if isinstance(value, str) else ""


def facts(payload: object) -> list[tuple[str, str]]:
    """``(subject, answer)`` pairs that are unambiguous in this reply."""
    results = payload.get("results") if isinstance(payload, dict) else None
    rows = results.get("bindings") if isinstance(results, dict) else None
    if not isinstance(rows, list) or len(rows) >= MAX_ROWS:   # a cut-off reply could hide a second answer
        return []
    answers: dict[str, set[str]] = {}
    names: dict[str, str] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        key, name, answer = _value(row, "subject"), _value(row, "subjectLabel"), _value(row, "answerLabel")
        if key and name and answer:
            answers.setdefault(key, set()).add(answer)
            names[key] = name
    shared = [name.casefold() for name in names.values()]
    out = []
    for key, found in answers.items():
        name = names[key]
        if len(found) != 1 or shared.count(name.casefold()) != 1:
            continue
        answer = next(iter(found))
        # A bare item id means there is no English name; a shared name gives the answer away.
        if any(re.fullmatch(r"Q\d+", text) for text in (name, answer)) \
                or name.casefold() in answer.casefold() or answer.casefold() in name.casefold().split():
            continue
        out.append((name, answer))
    return out


def fetch(topic: Optional[str], count: int, get_json: Callable[[str], object]) -> list[dict[str, object]]:
    choices = [t for t in TEMPLATES if not topic or t.topic == topic]
    if not choices:
        return []
    template = _RNG.choice(choices)
    pairs = facts(get_json(template.url()))
    pool = sorted({answer for _, answer in pairs})
    out = []
    for name, answer in _RNG.sample(pairs, min(max(1, count), len(pairs))):
        others = [a for a in pool if a.casefold() != answer.casefold()]
        out.append({"question": template.prompt.format(name), "answer": answer,
                    "incorrect_answers": _RNG.sample(others, min(3, len(others))),
                    "category": template.topic, "difficulty": template.difficulty})
    return out
