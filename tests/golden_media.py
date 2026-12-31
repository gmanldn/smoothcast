"""The owner's golden media examples, shared by every test that wants real titles (#9006).

Film: Dogma. Book: The Running Grave (a Strike novel). Music: Hypnotize by The
Notorious B.I.G. Picture: the UK Union Jack. These are permanent: they must
always produce a properly formed result, so add assertions here, never weaken
them. ``fixtures/golden_media/replies.json`` holds trimmed real replies from the
public catalogues, keyed by the exact request URL.
"""
from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import struct
import sys
import time
from types import SimpleNamespace
from urllib.parse import urlsplit
import zlib

REPLIES = Path(__file__).parent / "fixtures" / "golden_media" / "replies.json"


@dataclass(frozen=True)
class Golden:
    query: str
    kind: str = ""       # expected group: film, book or music; "" expects no particular work
    title: str = ""      # without bracketed edition notes
    creator: str = ""    # the artist or author the page shows; films show none
    year: int = 0
    suggests: bool = False  # search completion offers it (films and series only)
    never: tuple = ()  # creators whose works share words with the query but are not it
    artwork: bool = False  # a keyless catalogue offers its cover (films need the TMDB key)
    also: tuple = ()  # independently identified cross-media works: (kind, title, identity)
    never_titles: tuple = ()  # provider near matches which are not the named work


DOGMA = dict(kind="film", title="Dogma", year=1999)
GRAVE = dict(kind="book", title="The Running Grave", creator="Robert Galbraith", year=2023, artwork=True)
HYPNOTIZE = dict(kind="music", title="Hypnotize", creator="The Notorious B.I.G.", year=1997, artwork=True)
OTHER_HYPNOTIZE = ("System Of A Down", "The White Stripes")

EXAMPLES = (
    Golden("dogma", suggests=True, **DOGMA),
    Golden("dogma kevin smith", **DOGMA),
    Golden("strike running grave", never=("Richard Denham",), also=(("show", "Strike", "tvmaze:show:22390"),),
           never_titles=("Strike!",), **GRAVE),
    Golden("the running grave", also=(("show", "Strike", "tvmaze:show:22390"),),
           never_titles=("Strike!",), **GRAVE),
    Golden("big hypnotise", never=OTHER_HYPNOTIZE, **HYPNOTIZE),
    Golden("b.i.g hypnotise", never=OTHER_HYPNOTIZE, **HYPNOTIZE),
    Golden("notorious big hypnotize", never=OTHER_HYPNOTIZE, **HYPNOTIZE),
    Golden("uk union jack", never=("Val McDermid",)),  # a picture, not the book "Union Jack"
)
PICTURE_NAME = "UK Union Jack.png"

_GARBLED = re.compile("\ufffd|\u00c3|\u00e2\u20ac|&(?:amp|lt|gt|quot|#\\d+);|<[^>]*>")
_HOSTS = {"itunes.apple.com", "music.apple.com", "books.apple.com", "www.tvmaze.com"}


def replies() -> dict:
    return json.loads(REPLIES.read_text(encoding="utf-8"))


class Replay:
    """Strict offline transport: an unrecorded request is noted and refused."""

    def __init__(self):
        self.recorded, self.missing = replies(), []

    def __call__(self, url):
        if url not in self.recorded:
            self.missing.append(url)
            raise OSError("unrecorded golden request")
        return json.loads(json.dumps(self.recorded[url]))


def clean_text(value) -> bool:
    return (isinstance(value, str) and 0 < len(value) <= 200 and value.isprintable()
            and value == value.strip() and not _GARBLED.search(value))


def _words(text: str) -> set[str]:
    """Words as a person reads them: B.I.G. is "big", hypnotise is Hypnotize."""
    text = re.sub(r"\b(?:[a-z]\.){2,}[a-z]?", lambda m: m[0].replace(".", ""), text.casefold())
    return {re.sub(r"ise$", "ize", word) for word in re.findall(r"[^\W_]{2,}", text)}


def assert_well_formed(query: str, works: list, related_identities=()) -> None:
    """Every row the page would draw: known group, related, readable, safe, listed once."""
    import external_identify

    shown = set()
    related_identities = set(related_identities)
    for work in works:
        assert work["kind"] in ("film", "show", "music", "book"), work
        assert clean_text(work["title"]), work
        creator = work.get("artist") or work.get("author")
        if work["kind"] in ("music", "book"):
            assert clean_text(creator), work
        if "year" in work:
            assert type(work["year"]) is int and 1800 <= work["year"] <= 2199, work
        if "matched_person" in work:
            assert clean_text(work["matched_person"]), work
        for key, value in work.items():
            if key == "catalogue_url":
                parts = urlsplit(value)
                assert parts.scheme == "https" and parts.netloc in _HOSTS, work
                assert external_identify.catalogue_page(work["identity_id"], value) == value, work
            elif key == "poster":
                assert value.startswith("/api/external/artwork?token="), work
            elif key != "description" and isinstance(value, str):
                assert "://" not in value, work
        assert (_words(query) & _words(f"{work['title']} {creator or ''}")
                or work.get("identity_id") in related_identities), f"unrelated: {work}"
        row = (work["kind"], work["title"].casefold(), work.get("year"), (creator or "").casefold())
        assert row not in shown, f"listed twice: {row}"
        shown.add(row)


def assert_expected(example: Golden, works: list, classification: dict) -> None:
    """The example's own work is in its group, and Find never names a wrong group."""
    allowed = {example.kind, "unknown"} if example.kind else {"unknown"}
    assert classification["kind"] in allowed, classification
    creators = {work.get("artist") or work.get("author") for work in works}
    assert not creators & set(example.never), f"{example.query!r} listed another work: {works}"
    titles = {work.get("title", "").casefold() for work in works}
    assert not titles & {title.casefold() for title in example.never_titles}, works
    if not example.kind:
        return
    found = [work for work in works if work["kind"] == example.kind
             and re.sub(r"\s*[(\[].*$", "", work["title"]) == example.title
             and work.get("year") == example.year
             and (work.get("artist") or work.get("author") or "") == example.creator]
    assert found, f"{example.query!r} did not find {example.title!r}: {works}"
    for kind, title, identity in example.also:
        assert any((work.get("kind"), work.get("title"), work.get("identity_id")) == (kind, title, identity)
                   for work in works), works
    # #9188: the original leads its group, above any tribute, karaoke or cover.
    first = next(work for work in works if work["kind"] == example.kind)
    assert first in found, f"{example.query!r} listed {first} above the original"
    if example.artwork:
        assert first.get("poster", "").startswith("/api/external/artwork?token="), first


def union_jack_png(width: int = 60, height: int = 30) -> bytes:
    """A small Union Jack drawn here, so no test downloads a picture."""
    blue, white, red = b"\x01\x21\x69", b"\xff\xff\xff", b"\xc8\x10\x2e"

    def pixel(x, y):
        across, down = abs(x + 0.5 - width / 2), abs(y + 0.5 - height / 2)
        if across < 3 or down < 3:
            return red
        if across < 5 or down < 5:
            return white
        slant = abs(across * height / width - down)
        return red if slant < 1 else white if slant < 3 else blue

    raw = b"".join(b"\0" + b"".join(pixel(x, y) for x in range(width)) for y in range(height))

    def chunk(name, data):
        return struct.pack(">I", len(data)) + name + data + struct.pack(">I", zlib.crc32(name + data))

    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(raw))
            + chunk(b"IEND", b""))


def assert_suggestions(example: Golden, suggestions: list) -> None:
    for row in suggestions:
        assert clean_text(row["title"]) and row["kind"] in ("film", "show"), row
        assert row["year"] is None or 1800 <= row["year"] <= 2199, row
    assert len({(r["title"].casefold(), r["year"]) for r in suggestions}) == len(suggestions)
    if example.suggests:
        assert (example.title, example.year) in [(r["title"], r["year"]) for r in suggestions]


def live() -> int:
    """The same assertions against the real public catalogues, one example at a time."""
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
    import catalogue_https
    import find_classify
    import find_lookup
    import find_suggest
    import portal_find_watch

    host = SimpleNamespace(title_lookup_enabled=lambda: True)

    catalogue_https.USER_AGENT = "media-catalogue-test/1"
    failed = 0
    for example in EXAMPLES:
        refused = []

        def fetch(url, refused=refused):
            try:
                reply = catalogue_https.shared_json(url, lambda: False, time.monotonic() + 8)
            except (OSError, ValueError) as exc:
                refused.append(f"{urlsplit(url).netloc}: {exc}")
                raise
            if isinstance(reply, dict) and "error" in reply:
                refused.append(f"{urlsplit(url).netloc}: error reply")
            return reply

        def lookup(name):
            return find_lookup.with_live_fallback(
                None, lambda n, stopped, deadline: find_lookup.live_candidates(n, fetch, stopped, deadline),
                lambda: False, broad=True)(name)

        classification, _, works = find_classify.classify_with_works(example.query, lookup)
        works = portal_find_watch.catalogue_art(host, "live", works)
        try:
            url = find_suggest.wikidata_url(example.query)
            suggestions = find_suggest.merge([], find_suggest.wikidata_rows(fetch(url)))
        except (OSError, ValueError):
            suggestions = []
        try:
            assert_well_formed(example.query, works,
                               (identity for _kind, _title, identity in example.also))
            assert_expected(example, works, classification)
            assert_suggestions(example, suggestions)
            verdict = "PASS" + (f" (with refusals: {sorted(set(refused))})" if refused else "")
        except AssertionError as exc:
            failed += not refused
            verdict = (f"UNVERIFIED (refused: {sorted(set(refused))}) " if refused else "FAIL ") + str(exc)[:300]
        print(f"{example.query!r}: {verdict}", flush=True)
        time.sleep(30)  # the public catalogues rate-limit bursts
    return 1 if failed else 0


if __name__ == "__main__":
    if os.environ.get("SMOOTHCAST_GOLDEN_LIVE") != "1":
        print("set SMOOTHCAST_GOLDEN_LIVE=1 to ask the real catalogues")
        raise SystemExit(0)
    raise SystemExit(live())
