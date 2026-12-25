"""Bounded, non-authoritative Torznab capability parsing (Refs #9184).

Capabilities describe a reviewed endpoint's protocol, never its rights,
network authority, credentials or acquisition readiness.
"""
from dataclasses import dataclass
from xml.etree import ElementTree

MAX_BYTES = 128 * 1024
MAX_ELEMENTS = 2048
MAX_CATEGORIES = 200   # shown to the owner; the rest are only counted
# Film, audio, TV, books and "other": never console, PC software or adult (Refs #9184).
MEDIA_CATEGORIES = (2000, 3000, 5000, 7000, 8000)
_MODES = ("search", "tv-search", "movie-search", "audio-search", "book-search")
_PARAMETERS = frozenset(("q", "imdbid", "tmdbid", "tvdbid", "rid", "season", "ep", "artist", "album", "author", "title"))


@dataclass(frozen=True)
class Capabilities:
    modes: tuple[tuple[str, frozenset[str]], ...]
    categories: tuple[int, ...] = ()  # advertised media categories only, in fixed order

    def supports(self, mode: str, *parameters: str) -> bool:
        return any(name == mode and set(parameters) <= supported
                   for name, supported in self.modes)


def parse(raw: bytes) -> Capabilities:
    """Parse a UTF-8 caps document; refuse malformed, ambiguous or unsafe XML."""
    return _modes(_root(raw))


def _root(raw: bytes, tags=("caps",)):
    if not isinstance(raw, bytes) or not raw or len(raw) > MAX_BYTES:
        raise ValueError("Invalid Torznab capability size")
    try:
        text = raw.decode("utf-8-sig")
        if "\x00" in text or "<!DOCTYPE" in text or "<!ENTITY" in text:
            raise ValueError("Unsupported Torznab XML declaration")
        root = ElementTree.fromstring(text)
    except (UnicodeError, ElementTree.ParseError) as exc:
        raise ValueError("Invalid Torznab capability XML") from exc
    if root.tag not in tags or sum(1 for _ in root.iter()) > MAX_ELEMENTS:
        raise ValueError("Invalid Torznab capability document")
    return root


def _modes(root) -> Capabilities:
    sections = root.findall("searching")
    if len(sections) != 1:
        raise ValueError("Missing or ambiguous Torznab searching section")
    modes = []
    for mode in _MODES:
        nodes = sections[0].findall(mode)
        if len(nodes) > 1:
            raise ValueError("Duplicate Torznab search mode")
        if not nodes or nodes[0].get("available") != "yes":
            continue
        params = frozenset(p.strip() for p in nodes[0].get("supportedParams", "").split(","))
        modes.append((mode, params & _PARAMETERS))
    advertised = {_count(node.get("id")) for node in root.findall("categories/category")}
    return Capabilities(tuple(modes), tuple(n for n in MEDIA_CATEGORIES if n in advertised))


def _label(value: object, most: int = 60) -> str:
    """An indexer's own words, cut down to one short printable line. Still untrusted."""
    text = " ".join(str(value or "").split())
    return "".join(ch for ch in text if ch.isprintable())[:most]


def _count(value: object) -> int | None:
    text = str(value or "")
    return int(text) if text.isascii() and text.isdigit() and len(text) <= 6 else None


def describe(raw: bytes) -> dict:
    """What an endpoint says about itself, for the owner's settings page only.

    ``{"kind": "caps", ...}`` for a capability document, or ``{"kind": "error",
    "code": n}`` for a Torznab error reply (100 to 199 mean the key or account was
    refused). Every string is the indexer's own, bounded and never authoritative.
    """
    root = _root(raw, ("caps", "error"))
    if root.tag == "error":
        return {"kind": "error", "code": _count(root.get("code")) or 0}
    caps = _modes(root)
    server = root.find("server")
    limits = root.find("limits")
    categories: list[dict] = []
    total = 0
    for node in root.findall("categories/category"):
        total += 1
        number = _count(node.get("id"))
        if number is not None and len(categories) < MAX_CATEGORIES:
            categories.append({"id": number, "name": _label(node.get("name")),
                               "subs": len(node.findall("subcat"))})
    return {"kind": "caps",
            "server": _label(server.get("title")) if server is not None else "",
            "version": _label(server.get("version"), 20) if server is not None else "",
            "limit_max": _count(limits.get("max")) if limits is not None else None,
            "limit_default": _count(limits.get("default")) if limits is not None else None,
            "modes": [{"mode": mode, "params": sorted(params)} for mode, params in caps.modes],
            "text_search": caps.supports("search", "q"),
            "categories": categories, "category_count": total}
