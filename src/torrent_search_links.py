"""The host's torrent search links (#9139). The browser opens them; this process never fetches one."""
from __future__ import annotations

from pathlib import Path
from urllib.parse import urlsplit

import find_extras
import paths
from store import Store

MAX_SEARCH_LINKS = 24
MAX_LINK_NAME = 60
MAX_LINK_URL = 512
# Open and lawful catalogues only, all ticked (owner, #9139). Each form was read on 2026-12-24 from the
# operator's own help page or search form.
_ARCHIVE_SEARCH = "https://www.archive.org/search.php?query={query}"
DEFAULT_SEARCH_LINKS = (
    ("Internet Archive", _ARCHIVE_SEARCH),
    ("Internet Archive feature films", _ARCHIVE_SEARCH + "%20AND%20collection%3Afeature_films"),
    ("Prelinger Archives films", _ARCHIVE_SEARCH + "%20AND%20collection%3Aprelinger"),
    ("Live Music Archive", _ARCHIVE_SEARCH + "%20AND%20collection%3Aetree"),
    ("LibriVox audiobooks", _ARCHIVE_SEARCH + "%20AND%20collection%3Alibrivoxaudio"),
    ("Academic Torrents", "https://academictorrents.com/browse.php?search={query}"),
    ("LinuxTracker", "https://linuxtracker.org/torrents/?q={query}"),
    ("FOSS Torrents", "https://fosstorrents.com/search/?query={query}"),
)
_PUBLIC_URLS = frozenset(url for _, url in DEFAULT_SEARCH_LINKS)


def _search_url(value: object) -> str:
    """An http(s) template with ``{query}`` after the host and no credentials."""
    bad = ValueError("Use an http or https search link containing {query} after the site name, "
                     "without credentials or spaces.")
    if (not isinstance(value, str) or not 1 <= len(value) <= MAX_LINK_URL
            or any(not 32 < ord(c) < 127 for c in value) or "\\" in value):
        raise bad
    try:
        url = urlsplit(value)
        _ = url.port  # raises for a malformed port
    except ValueError:
        raise bad from None
    rest = value.replace("{query}", "")
    if (url.scheme not in ("http", "https") or not url.hostname or any(c in url.netloc for c in "@{}%")
            or "{query}" not in value or "{" in rest or "}" in rest):
        raise bad
    return value


def validate_search_links(value: object) -> list[dict]:
    if not isinstance(value, list) or len(value) > MAX_SEARCH_LINKS:
        raise ValueError(f"Supply no more than {MAX_SEARCH_LINKS} torrent search links.")
    clean: dict[str, dict] = {}
    for item in value:
        if (not isinstance(item, dict) or set(item) - {"guests"} != {"name", "url", "on"}
                or any(type(item[key]) is not bool for key in ("on", "guests") if key in item)):
            raise ValueError("Each torrent search link needs a name, a link and a tick box.")
        name = item["name"].strip() if isinstance(item["name"], str) else ""
        if not 1 <= len(name) <= MAX_LINK_NAME or not name.isprintable():
            raise ValueError(f"Name each torrent search link in 1 to {MAX_LINK_NAME} characters.")
        url = _search_url(item["url"])
        # An address of the owner's own may carry a passkey: guests see it only once ticked for them.
        clean.setdefault(url, {"name": name, "url": url, "on": item["on"],
                               "guests": item.get("guests", url in _PUBLIC_URLS)})
    return list(clean.values())


class SearchLinks:
    """The host's link list, kept apart from the discovery policy so neither can reset the other."""

    def __init__(self, path: Path | None = None):
        self.store = Store(path if path is not None else paths.state_dir() / "torrent-search-links.json")

    def read(self) -> list[dict]:
        """A saved list is authoritative (removed rows stay removed); otherwise the pre-fill."""
        try:
            return validate_search_links(self.store.read().get("links"))
        except ValueError:
            return [{"name": name, "url": url, "on": True, "guests": True}
                    for name, url in DEFAULT_SEARCH_LINKS]

    def save(self, value: list[dict]) -> bool:
        return self.store.write({"links": value})


def shared_snapshot() -> dict:
    """What anyone who may search sees: ticked links shown to guests, list switches and release titles.

    Editing, source health and the upstream notice stay with the host, and reading starts no check.
    """
    return {"search_links": [{key: link[key] for key in ("name", "url", "on")}
                             for link in SearchLinks().read() if link["on"] and link["guests"]],
            "find_features": {name: on for name, on in find_extras.Features().read().items() if name != "health"},
            "find_daily": {"releases": find_extras.snapshot()["releases"]}}
