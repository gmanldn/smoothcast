"""Bundled reviewed catalogue definitions, not executable indexer plugins.

The dispatch key selects a built-in adapter. Origins describe reviewed sources;
they never authorise a URL supplied by a manifest, query or remote result.
"""
from dataclasses import dataclass


@dataclass(frozen=True)
class Provider:
    key: str
    origin: str
    budget: int | None = None
    default_enabled: bool = True


# Dispatch order remains unchanged. None inherits the shared search deadline.
PROVIDERS = (
    Provider("webtorrent", "https://webtorrent.io", 6),
    Provider("archive", "https://archive.org"),
    Provider("archive_texts", "https://archive.org"),
)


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
