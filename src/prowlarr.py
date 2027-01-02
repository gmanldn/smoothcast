"""Prowlarr by the link a person has: its address in the browser and its API key (#10479).

Checked against Prowlarr's own source (develop, 30 December 2026): ``GET /api/v1/indexer``
lists every site with its protocol and capabilities, ``/{id}/api`` is the Torznab address of
one site, and both take the key in the ``X-Api-Key`` header. ``/api/v1/search`` is not used:
it answers a failed site with an empty list, which would read as "no torrents".
"""
from __future__ import annotations

import json
import re
from urllib.parse import parse_qs, urlsplit

import torznab
from torznab import Fault

MAX_LIST_BYTES = 8 * 1024 * 1024   # each site brings its whole settings form
MAX_LISTED = 100
MAX_PAGE_BYTES = 256 * 1024
_PAGE = re.compile(r"/(?:add|api|history|indexers|login|search|settings|system)(?:/.*)?\Z")
_ONE_SITE = re.compile(r"/([1-9][0-9]{0,6})(?:/(?:api|download))?\Z")
_PASTE = "Paste the address you see at the top of the browser when Prowlarr is open, such as http://localhost:9696."


def parse_link(value: object) -> tuple[torznab.Address, int | None]:
    """The address of a Prowlarr, and the one site a pasted Torznab Url names.

    Takes what a browser shows: any page of Prowlarr, with or without a path in front.
    No message repeats the text, because it can hold the key.
    """
    text = value.strip() if isinstance(value, str) else ""
    if not text or len(text) > torznab.MAX_ADDRESS:
        raise ValueError(_PASTE)
    if re.fullmatch(r"[0-9A-Za-z]{24,}", text):
        raise ValueError("That looks like the API key. It goes in the API key box. " + _PASTE)
    if "://" not in text:   # browsers hide http://, and people leave it out
        host = re.split(r"[:/?#]", text, maxsplit=1)[0].lower()
        text = ("https://" if torznab.host_scope(host) == "internet" else "http://") + text
    try:
        url = urlsplit(text)
        path, asked = url.path.rstrip("/"), parse_qs(url.query, max_num_fields=50)
    except ValueError:
        raise ValueError(_PASTE) from None
    if any(name.casefold() == "apikey" for name in asked):
        raise ValueError("The address has the API key in it. Put the key in the API key box, "
                         "and leave out everything from the ? onwards in the address.")
    site = _ONE_SITE.search(path)
    path = path[:site.start()] if site else _PAGE.sub("", path)
    return torznab.parse_address(f"{url.scheme}://{url.netloc}{path}"), int(site.group(1)) if site else None


def _caps(value: object) -> dict | None:
    """What one site can do, in the form ``torznab.parse_caps`` gives; None when nothing here is of use."""
    caps = value if isinstance(value, dict) else {}
    modes = {}
    for name, mode in (("searchParams", "search"), ("movieSearchParams", "movie"), ("tvSearchParams", "tvsearch")):
        given = caps.get(name)
        listed = {str(one).casefold() for one in given} if isinstance(given, list) else set()
        if usable := [one for one in torznab.PARAMETERS if one in listed]:
            modes[mode] = usable
    tree = caps.get("categories")
    numbers = {one.get("id") for one in tree if isinstance(one, dict)} if isinstance(tree, list) else set()
    kinds = {n // 1000 * 1000 for n in numbers if type(n) is int and 1000 <= n < 10000}
    offered = [n for n in torznab.CATEGORIES if n in kinds]
    if not modes or (kinds and not offered):   # it cannot be searched, or lists only what is always left out
        return None
    most = caps.get("limitsMax")
    return {"app": "Prowlarr", "modes": modes, "categories": offered,
            "limit": min(torznab.MAX_ROWS, most) if type(most) is int and most > 0 else torznab.MAX_ROWS}


def parse_sites(raw: bytes) -> dict:
    """``{"sites": [(id, name, caps)], "usenet": n, "off": n, "other": n}`` from Prowlarr's list.

    The answer also holds each site's own sign-in settings. Nothing but these facts is kept.
    """
    try:
        rows = json.loads(raw.decode("utf-8-sig"))
    except (ValueError, RecursionError):
        raise Fault("format") from None
    if not isinstance(rows, list) or not all(
            isinstance(row, dict) and type(row.get("id")) is int and "protocol" in row for row in rows):
        raise Fault("format")
    found: dict = {"sites": [], "usenet": 0, "off": 0, "other": 0}
    for row in rows:
        caps = _caps(row.get("capabilities"))
        if row["protocol"] != "torrent":
            found["usenet"] += 1
        elif row.get("enable") is not True:
            found["off"] += 1
        elif not 0 < row["id"] < 10 ** 7 or row.get("supportsSearch") is False or caps is None:
            found["other"] += 1
        else:
            found["sites"].append((row["id"], torznab.label(row.get("name"), 60) or f"Site {row['id']}", caps))
    return found


def find_sites(address: torznab.Address, key: str, cancelled, deadline: float, **wire) -> dict:
    """The torrent sites switched on in this Prowlarr, or ``Fault`` naming what is missing."""
    found = parse_sites(torznab.ask_json(address, "/api/v1/indexer", key, MAX_LIST_BYTES, cancelled, deadline, **wire))
    if not found["sites"]:
        raise Fault("all_off" if found["off"] else "usenet_only" if found["usenet"] and not found["other"]
                    else "no_use" if found["other"] else "no_sites")
    return found


def recognise(address: torznab.Address, cancelled, deadline: float, **wire) -> torznab.Address | None:
    """The address of the Prowlarr that answers here, with the path it uses, or None. No key is sent (#10779).

    Its sign-in page is open to everyone and names it. With a "URL base" set, every other path is
    answered with a redirect to the same path below it: that path is read, and asked once.
    """
    for _ in range(2):
        try:
            status, headers, body = torznab._get(address, address.path + "/login", MAX_PAGE_BYTES, cancelled, deadline, **wire)
        except Fault:
            return None
        if status == 200:
            return address if re.search(rb"<title>[^<]{0,40}\bProwlarr\b", body) else None
        moved = re.fullmatch(r"((?:/[A-Za-z0-9._~-]{1,60}){1,5})/login(?:\?.*)?", headers.get("Location") or "")
        if status != 307 or moved is None or address.path:
            return None
        try:
            address = torznab.parse_address(address.origin + moved.group(1))
        except ValueError:
            return None
    return None
