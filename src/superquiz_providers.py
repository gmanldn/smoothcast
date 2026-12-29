"""SuperQuiz's public question sources, turned into one clean question shape (#9458).

Ported from the owner's actifix ``superquiz`` module 1.3.6 (GPL-3.0-or-later) and tightened:
every source's categories are folded into one small topic list, every text field is
length-capped and stripped of control characters, a question needs at least two wrong
answers that are real alternatives (never "None of the above" filler), and a source link
is kept only when it is https on that source's own host.

A source is a function ``(topic, count, get_json) -> list[dict]``; ``get_json(url)`` is
supplied by the caller, so nothing here opens a connection.

Licences of the live sources: Open Trivia DB CC BY-SA 4.0; The Trivia API CC BY-NC 4.0
(non-commercial; fetched for play, never shipped in the package); Wikipedia CC BY-SA;
Wikidata and Open Library data CC0; PokéAPI per its own fair-use terms.
"""
from __future__ import annotations

import html
import random
from dataclasses import dataclass
from typing import Callable, Optional
from urllib.parse import quote, urlencode, urlsplit

import superquiz_generators
import superquiz_languages
import superquiz_wikidata

JsonGetter = Callable[[str], object]
BATCH_LIMIT = 50   # also the most rows read from one reply: work per row grows with the rows
FILTERED_LIMIT = 10
LEVELS = ("easy", "medium", "hard")
_RNG = random.SystemRandom()

# One tidy topic list for the whole game. Keys are casefolded source labels.
TOPICS = ("General Knowledge", "Science", "History", "Geography", "Literature", "Mathematics", "Technology",
          "Art", "Sports", "Music", "Food", "Film & TV", "Games", "Animals", "Mythology", "Society",
          "Space & Astronomy", "Engineering")
# Headings for the topic picker (#9899). A topic listed nowhere here is shown under "Other".
GROUPS = (
    ("Visual rounds", ("Link Three", "Time Shuffle", "Turn Tracker")),
    ("Science & Nature", ("Science", "Physics", "Chemistry", "Chemical Elements", "Biology", "Medicine & Anatomy", "Space & Astronomy",
                          "Mathematics", "Animals", "Nature")),
    ("History & Places", ("History", "British History", "World History", "Geography", "World Capitals")),
    ("Arts & Culture", ("Art", "Literature", "Music", "Classical Music", "Food", "Languages", "Mythology", "World Traditions")),
    ("Language practice", tuple(superquiz_languages.WORDS)),
    ("Puzzles & Wordplay", ("Puzzle Ladder", "Missing Links", "Double Meanings", "What Connects?", "Word Meanings")),
    ("Screen & Games", ("Film & TV", "Film", "Television", "Games")),
    ("Sport", ("Sports", "Football", "Motor Sport")),
    ("Tech & Engineering", ("Technology", "Computing", "AI", "Engineering", "Architecture", "Transport")),
    ("Everyday Life", ("Everyday Skills", "World Flavours")),
    ("Life & Society", ("General Knowledge", "Society", "Philosophy", "Economics")),
)


def grouped(names: list[str]) -> list[tuple[str, list[str]]]:
    """``names`` under their headings, in heading order, with strays last under "Other"."""
    heading = {topic: group for group, topics in GROUPS for topic in topics}
    found: dict[str, list[str]] = {group: [] for group, _ in GROUPS}
    for name in names:
        found.setdefault(heading.get(name, "Other"), []).append(name)
    return [(group, topics) for group, topics in found.items() if topics]
_TOPIC_WORDS = (
    ("Film & TV", ("film", "television", "movie", "cartoon", "anime", "musicals", "celebrit", "tv")),
    ("Games", ("video games", "board games", "games", "comics", "pok")),
    ("Music", ("music",)),
    ("Literature", ("book", "literature")),
    ("Technology", ("computer", "gadget", "technology")),
    ("Mathematics", ("math", "number")),
    ("Science", ("science", "nature")),
    ("History", ("history",)),
    ("Geography", ("geography",)),
    ("Sports", ("sport",)),
    ("Art", ("art",)),
    ("Food", ("food", "drink")),
    ("Animals", ("animal",)),
    ("Mythology", ("mytholog",)),
    ("Society", ("politic", "society", "culture", "vehicle")),
)


def topic_for(raw: object, default: str = "General Knowledge") -> str:
    """The game's topic for any source's category label."""
    key = str(raw or "").replace("_", " ").strip().casefold()
    if not key:
        return default
    for name in TOPICS:
        if key == name.casefold():
            return name
    for name, words in _TOPIC_WORDS:
        if any(word in key for word in words):
            return name
    return default


def _text(value: object, limit: int) -> str:
    cleaned = " ".join(html.unescape(str(value if value is not None else "")).split())
    cleaned = "".join(ch for ch in cleaned if ch.isprintable())
    return cleaned[:limit].strip()


def clean(question: object, source: str, host: str = "") -> Optional[dict[str, object]]:
    """One safe, playable question, or None when the source's entry is not good enough."""
    if not isinstance(question, dict):
        return None
    prompt, answer = _text(question.get("question"), 400), _text(question.get("answer"), 120)
    if len(prompt) < 8 or not answer:
        return None
    wrong: list[str] = []
    raw_wrong = question.get("incorrect_answers")
    for item in raw_wrong[:20] if isinstance(raw_wrong, list) else []:
        choice = _text(item, 120)
        if choice and choice.casefold() != answer.casefold() and choice.casefold() not in {w.casefold() for w in wrong}:
            wrong.append(choice)
    if len(wrong) < 2:
        return None
    difficulty = _text(question.get("difficulty"), 12).casefold()
    result: dict[str, object] = {
        "question": prompt, "answer": answer, "incorrect_answers": wrong[:5],
        "category": topic_for(question.get("category")),
        "difficulty": difficulty if difficulty in {"easy", "medium", "hard"} else "medium",
        "source": source, "online": True,
    }
    link = question.get("source_url")
    if isinstance(link, str) and len(link) <= 300 and host:
        parts = urlsplit(link)
        if parts.scheme == "https" and parts.netloc == host and all(32 < ord(c) < 127 for c in link):
            result["source_url"] = link
    return result


def _others(answer: str, pool: list[str], limit: int = 3) -> list[str]:
    seen, out = {answer.casefold()}, []
    for item in _RNG.sample(pool, len(pool)):
        value = str(item).strip()
        if value and value.casefold() not in seen:
            seen.add(value.casefold())
            out.append(value)
        if len(out) >= limit:
            break
    return out


# Every category the site lists (ids 9-32), folded into the game's topics.
_OPENTDB_IDS = {"General Knowledge": (9,), "Literature": (10,), "Film & TV": (11, 13, 14, 26, 31, 32), "Music": (12,),
                "Games": (15, 16, 29), "Science": (17,), "Technology": (18, 30), "Mathematics": (19,),
                "Mythology": (20,), "Sports": (21,), "Geography": (22,), "History": (23,), "Society": (24, 28),
                "Art": (25,), "Animals": (27,)}


class _OpenTdbSession:
    """The site's session token, which stops it serving a question twice. Kept in memory only."""
    token = ""

    def current(self, get_json: JsonGetter) -> str:
        if not self.token:
            try:
                reply = get_json("https://opentdb.com/api_token.php?command=request")
            except OSError:
                return ""   # questions without a token beat no questions
            value = reply.get("token") if isinstance(reply, dict) else None
            if isinstance(value, str) and 16 <= len(value) <= 128 and value.isascii() and value.isalnum():
                self.token = value
        return self.token


SESSION = _OpenTdbSession()


def opentdb(topic: Optional[str], count: int, get_json: JsonGetter,
            difficulty: Optional[str] = None) -> list[dict[str, object]]:
    params = {"amount": str(max(1, min(count, BATCH_LIMIT))), "type": "multiple"}
    if difficulty:   # the site returns nothing at all when a category holds fewer than asked
        params.update(difficulty=difficulty, amount=str(max(1, min(count, FILTERED_LIMIT))))
    if topic:
        if topic not in _OPENTDB_IDS:
            return []
        params["category"] = str(_RNG.choice(_OPENTDB_IDS[topic]))
    token = SESSION.current(get_json)
    if token:
        params["token"] = token
    payload = get_json(f"https://opentdb.com/api.php?{urlencode(params)}")
    # 3: the token expired. 4: it has served everything asked for. Either way, start a new one.
    if isinstance(payload, dict) and payload.get("response_code") in (3, 4):
        SESSION.token = ""
    rows = payload.get("results") if isinstance(payload, dict) else None
    return [{"question": row.get("question"), "answer": row.get("correct_answer"),
             "incorrect_answers": row.get("incorrect_answers"), "category": row.get("category"),
             "difficulty": row.get("difficulty")}
            for row in (rows[:BATCH_LIMIT] if isinstance(rows, list) else []) if isinstance(row, dict)]


_TRIVIA_API_SLUGS = {"General Knowledge": "general_knowledge", "Science": "science", "History": "history",
                     "Geography": "geography", "Literature": "arts_and_literature", "Art": "arts_and_literature",
                     "Sports": "sport_and_leisure", "Music": "music", "Food": "food_and_drink",
                     "Film & TV": "film_and_tv", "Society": "society_and_culture"}


def trivia_api(topic: Optional[str], count: int, get_json: JsonGetter,
               difficulty: Optional[str] = None) -> list[dict[str, object]]:
    params = {"limit": str(max(1, min(count, BATCH_LIMIT)))}
    if difficulty:
        params["difficulties"] = difficulty
    if topic:
        if topic not in _TRIVIA_API_SLUGS:
            return []
        params["categories"] = _TRIVIA_API_SLUGS[topic]
    payload = get_json(f"https://the-trivia-api.com/v2/questions?{urlencode(params)}")
    out = []
    for row in payload[:BATCH_LIMIT] if isinstance(payload, list) else []:
        if not isinstance(row, dict):
            continue
        prompt = row.get("question")
        if isinstance(prompt, dict):
            prompt = prompt.get("text")
        out.append({"question": prompt, "answer": row.get("correctAnswer"),
                    "incorrect_answers": row.get("incorrectAnswers"),
                    # Arts & literature is one bucket there; keep what the player asked for.
                    "category": topic or row.get("category"), "difficulty": row.get("difficulty")})
    return out


def wikipedia(topic: Optional[str], count: int, get_json: JsonGetter) -> list[dict[str, object]]:
    if topic and topic != "General Knowledge":
        return []
    params = urlencode({"action": "query", "generator": "random", "grnnamespace": 0,
                        "grnlimit": min(10, max(4, count)), "prop": "description", "format": "json", "formatversion": 2})
    payload = get_json(f"https://en.wikipedia.org/w/api.php?{params}")
    query = payload.get("query") if isinstance(payload, dict) else None
    pages = query.get("pages") if isinstance(query, dict) else None
    rows = [page for page in (pages[:BATCH_LIMIT] if isinstance(pages, list) else [])
            if isinstance(page, dict) and page.get("title") and page.get("description")]
    titles = [str(page["title"]) for page in rows]
    out = []
    for page in rows:
        title, clue = str(page["title"]), _text(page.get("description"), 200)
        if title.casefold() in clue.casefold():   # the clue would give the answer away
            continue
        out.append({"question": f"Which Wikipedia article is described as: “{clue}”?", "answer": title,
                    "incorrect_answers": _others(title, titles), "category": "General Knowledge", "difficulty": "hard",
                    "source_url": "https://en.wikipedia.org/wiki/" + quote(title.replace(" ", "_"), safe="_()")})
    return out


MIN_EDITIONS = 15   # fewer published editions usually means a title nobody can answer
_BOOK_SUBJECTS = {"Science": ["science"], "History": ["history"], "Geography": ["geography"], "Art": ["art"],
                  "Literature": ["fantasy", "biography", "classics"]}


def openlibrary(topic: Optional[str], count: int, get_json: JsonGetter) -> list[dict[str, object]]:
    if topic and topic not in _BOOK_SUBJECTS and topic != "General Knowledge":
        return []
    subject = _RNG.choice(_BOOK_SUBJECTS.get(topic or "", ["fantasy", "classics", "science", "history", "biography"]))
    # Most-published works first, from a bounded random offset: well-known books make answerable questions.
    params = urlencode({"q": f"subject:{subject}", "sort": "editions", "offset": _RNG.randint(0, 150),
                        "limit": min(50, max(12, count * 3)), "fields": "key,title,author_name,edition_count"})
    payload = get_json(f"https://openlibrary.org/search.json?{params}")
    docs = payload.get("docs") if isinstance(payload, dict) else None
    rows = [d for d in (docs[:BATCH_LIMIT] if isinstance(docs, list) else [])
            if isinstance(d, dict) and d.get("title") and isinstance(d.get("author_name"), list) and d["author_name"]
            and not (isinstance(d.get("edition_count"), int) and d["edition_count"] < MIN_EDITIONS)]
    authors = [str(d["author_name"][0]) for d in rows]
    out = []
    for doc in rows:
        key = str(doc.get("key") or "")
        entry = {"question": f"Who wrote “{_text(doc['title'], 160)}”?", "answer": str(doc["author_name"][0]),
                 "incorrect_answers": _others(str(doc["author_name"][0]), authors),
                 "category": "Literature", "difficulty": "medium"}
        if key.startswith("/works/OL") and key.endswith("W") and key[9:-1].isdigit():
            entry["source_url"] = "https://openlibrary.org" + key
        out.append(entry)
    return out


def pokeapi(topic: Optional[str], count: int, get_json: JsonGetter) -> list[dict[str, object]]:
    if topic and topic != "Games":
        return []
    # One small list page: each entry's address carries its stable National Pokédex number.
    params = urlencode({"limit": min(50, max(12, count * 3)), "offset": _RNG.randint(0, 1000)})
    payload = get_json(f"https://pokeapi.co/api/v2/pokemon?{params}")
    items = payload.get("results") if isinstance(payload, dict) else None
    rows = []
    for item in items[:BATCH_LIMIT] if isinstance(items, list) else []:
        if not isinstance(item, dict):
            continue
        name, link = str(item.get("name") or ""), str(item.get("url") or "")
        tail = link.rstrip("/").rsplit("/", 1)[-1]
        if name and tail.isdigit() and 0 < int(tail) <= 1025:
            rows.append((name.replace("-", " ").title(), int(tail)))
    names = [name for name, _ in rows]
    return [{"question": f"Which Pokémon is number {number} in the National Pokédex?", "answer": name,
             "incorrect_answers": _others(name, names), "category": "Games", "difficulty": "hard",
             "source_url": f"https://pokeapi.co/api/v2/pokemon/{number}/"} for name, number in rows]


def generated(topic: Optional[str], count: int, get_json: JsonGetter) -> list[dict[str, object]]:
    return superquiz_generators.generate(topic, count)   # offline: get_json is never called


@dataclass(frozen=True)
class Lane:
    key: str
    label: str
    host: str
    fetch: Callable[..., list[dict[str, object]]]   # (topic, count, get_json[, difficulty])
    share: int   # questions asked for in one top-up pass
    by_difficulty: bool = False   # the source can be asked for one difficulty


# Shares are deliberately level, so no one source (least of all a narrow one) fills the bank.
NETWORK_LANES: tuple[Lane, ...] = (
    Lane("opentdb", "Open Trivia DB", "opentdb.com", opentdb, 40, True),
    Lane("trivia_api", "The Trivia API", "the-trivia-api.com", trivia_api, 40, True),
    Lane("wikidata", superquiz_wikidata.LABEL, superquiz_wikidata.HOST, superquiz_wikidata.fetch, 20),
    Lane("wikipedia", "Wikipedia", "en.wikipedia.org", wikipedia, 4),
    Lane("openlibrary", "Open Library", "openlibrary.org", openlibrary, 10),
    Lane("pokeapi", "PokéAPI", "pokeapi.co", pokeapi, 3),
)
# The generators have no host: they open no connection.
LANES: tuple[Lane, ...] = (*NETWORK_LANES, Lane("generated", superquiz_generators.LABEL, "", generated, 12))


def pull(lane: Lane, topic: Optional[str], get_json: JsonGetter, count: Optional[int] = None,
         difficulty: Optional[str] = None) -> list[dict[str, object]]:
    """One source's cleaned questions for a topic. Raises whatever the transport raised."""
    level = {"difficulty": difficulty} if lane.by_difficulty and difficulty in LEVELS else {}
    raw = lane.fetch(topic, count or lane.share, get_json, **level)
    cleaned = [clean(item, lane.label, lane.host) for item in (raw if isinstance(raw, list) else [])]
    return [q for q in cleaned if q is not None and (not topic or q["category"] == topic)]
