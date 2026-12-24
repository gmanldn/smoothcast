"""Bounded, non-authoritative Torznab capability parsing (Refs #9184).

Capabilities describe a reviewed endpoint's protocol, never its rights,
network authority, credentials or acquisition readiness.
"""
from dataclasses import dataclass
from xml.etree import ElementTree

MAX_BYTES = 128 * 1024
MAX_ELEMENTS = 2048
_MODES = ("search", "tv-search", "movie-search", "audio-search", "book-search")
_PARAMETERS = frozenset(("q", "imdbid", "tmdbid", "tvdbid", "rid", "season", "ep", "artist", "album", "author", "title"))


@dataclass(frozen=True)
class Capabilities:
    modes: tuple[tuple[str, frozenset[str]], ...]

    def supports(self, mode: str, *parameters: str) -> bool:
        return any(name == mode and set(parameters) <= supported
                   for name, supported in self.modes)


def parse(raw: bytes) -> Capabilities:
    """Parse a UTF-8 caps document; refuse malformed, ambiguous or unsafe XML."""
    if not isinstance(raw, bytes) or not raw or len(raw) > MAX_BYTES:
        raise ValueError("Invalid Torznab capability size")
    try:
        text = raw.decode("utf-8-sig")
        if "\x00" in text or "<!DOCTYPE" in text or "<!ENTITY" in text:
            raise ValueError("Unsupported Torznab XML declaration")
        root = ElementTree.fromstring(text)
    except (UnicodeError, ElementTree.ParseError) as exc:
        raise ValueError("Invalid Torznab capability XML") from exc
    if root.tag != "caps" or sum(1 for _ in root.iter()) > MAX_ELEMENTS:
        raise ValueError("Invalid Torznab capability document")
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
    return Capabilities(tuple(modes))
