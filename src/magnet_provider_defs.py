"""Bundled reviewed catalogue definitions, not executable indexer plugins.

The dispatch key selects a built-in adapter. Origins describe reviewed sources;
they never authorise a URL supplied by a manifest, query or remote result.
"""
from dataclasses import dataclass


SCHEMA = 1
MAX_BUDGET = 60
CAPABILITIES = frozenset(("audio", "film", "text"))
# The built-in adapters and the one origin reviewed for each. A definition
# document can describe these; it can never add one or point one elsewhere.
_REVIEWED = {
    "webtorrent": "https://webtorrent.io",
    "archive": "https://archive.org",
    "archive_texts": "https://archive.org",
}


@dataclass(frozen=True)
class Provider:
    key: str                      # also the built-in adapter identity
    origin: str
    capabilities: tuple[str, ...]
    provenance: str               # why this source may be searched
    budget: int | None = None
    default_enabled: bool = True


def parse(document: object) -> tuple[int, tuple[Provider, ...]]:
    """Validate a whole definition document; one bad entry refuses all of it."""
    if not isinstance(document, dict) or set(document) != {"schema", "revision", "providers"}:
        raise ValueError("Definitions need exactly schema, revision and providers")
    if type(document["schema"]) is not int or document["schema"] != SCHEMA:
        raise ValueError("Unsupported definition schema")
    revision, entries = document["revision"], document["providers"]
    if type(revision) is not int or revision < 1:
        raise ValueError("Definition revision must be a positive whole number")
    if not isinstance(entries, list) or not 1 <= len(entries) <= len(_REVIEWED):
        raise ValueError("Definitions must list the reviewed sources only")
    found = {}
    for entry in entries:
        if not isinstance(entry, dict) or set(entry) != set(Provider.__dataclass_fields__):
            raise ValueError("A source definition has missing or unknown fields")
        key, budget, caps = entry["key"], entry["budget"], entry["capabilities"]
        if not isinstance(key, str) or key not in _REVIEWED or key in found:
            raise ValueError("Source identity is unreviewed or repeated")
        if entry["origin"] != _REVIEWED[key]:
            raise ValueError("Source origin differs from the reviewed origin")
        if (not isinstance(caps, list) or not caps or not all(isinstance(c, str) for c in caps)
                or not CAPABILITIES.issuperset(caps) or len(set(caps)) != len(caps)):
            raise ValueError("Source capabilities are invalid")
        provenance = entry["provenance"]
        if not isinstance(provenance, str) or not 1 <= len(provenance.strip()) <= 200:
            raise ValueError("Source provenance is required")
        if budget is not None and (type(budget) is not int or not 1 <= budget <= MAX_BUDGET):
            raise ValueError("Source budget is out of range")
        if type(entry["default_enabled"]) is not bool:
            raise ValueError("Source default must be on or off")
        found[key] = Provider(**{**entry, "capabilities": tuple(caps)})
    return revision, tuple(found.values())


def check_update(current: object, candidate: object) -> None:
    """Refuse a replayed or older candidate, or one that switches a source on.

    Comparison only: nothing here loads, stores or activates a candidate.
    """
    old_revision, old = parse(current)
    revision, new = parse(candidate)
    if revision <= old_revision:
        raise ValueError("Definition revision is not newer than the current one")
    enabled = {p.key for p in old if p.default_enabled}
    if any(p.default_enabled and p.key not in enabled for p in new):
        raise ValueError("An update cannot switch a source on")


# Dispatch order is list order. A None budget inherits the shared search deadline.
BUNDLED = {"schema": SCHEMA, "revision": 1, "providers": [
    {"key": "webtorrent", "origin": "https://webtorrent.io", "capabilities": ["film"],
     "provenance": "Publisher-authorised open films, pinned infohashes", "budget": 6,
     "default_enabled": True},
    {"key": "archive", "origin": "https://archive.org", "capabilities": ["film", "audio"],
     "provenance": "Internet Archive items that state a licence", "budget": None,
     "default_enabled": True},
    {"key": "archive_texts", "origin": "https://archive.org", "capabilities": ["text"],
     "provenance": "Internet Archive texts that state a licence, lending items excluded",
     "budget": None, "default_enabled": True},
]}
PROVIDERS = parse(BUNDLED)[1]


def origins() -> dict[str, str]:
    return {p.key: p.origin for p in sorted(PROVIDERS, key=lambda p: p.key)}


def defaults() -> dict[str, bool]:
    return {p.key: p.default_enabled for p in sorted(PROVIDERS, key=lambda p: p.key)}


def search_plan(policy: dict, shared_seconds: int) -> tuple[tuple[str, int], ...]:
    """Schedule only enrolled built-ins, never keys supplied by a caller."""
    if type(shared_seconds) is not int or shared_seconds <= 0:
        raise ValueError("Search budget must be positive seconds")
    return tuple((p.key, min(p.budget or shared_seconds, shared_seconds))
                 for p in PROVIDERS if policy.get(p.key) is True)
