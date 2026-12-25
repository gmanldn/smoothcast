"""The owner's settings for their own Torznab indexers (Refs #9184, #9483, #9489).

Browser face of the private registry the terminal command manages. The same
rules hold: explicit Prowlarr or Jackett endpoints on this computer only, a
write-only key, no network when settings change. A connection test is its own
explicit action. Nothing here gives an indexer any authority over what Find
may show or download; see ``torznab_search``. The one exception is the
owner's own off-by-default switch for listing results marked unverified, which
only the host's Find asks for (Refs #9754).
"""
from __future__ import annotations

import re
import time

import torznab_caps
import torznab_enrollment
import torznab_search
from torznab_enrollment import MAX_ENDPOINTS, Registry
from torznab_transport import LocalEndpoint, RequestFailed

ACTIONS = ("enrol", "rotate", "enable", "disable", "remove", "test")
UNVERIFIED_ACTIONS = ("unverified", "search")   # the opt-in switch and its host-only results
SERVICES = ("prowlarr", "jackett", "torznab")   # "torznab": any other app at /<name>/api
DEFAULT_PORTS = {"prowlarr": 9696, "jackett": 9117}
TEST_SECONDS = 4.0
SEARCH_SECONDS = 8.0
_PLACEHOLDER_KEY = "0" * 16   # identity-only actions never read or change the stored key

_KEY_HELP = ("The API key should be 16 to 128 letters and digits with no spaces. "
             "Copy it again from the app; nothing was saved.")


def snapshot(registry: Registry | None = None) -> dict:
    """What the settings page may know: identities and switches, never a key."""
    registry = registry if registry is not None else Registry()
    try:
        rows = list(registry.summary())
    except (OSError, ValueError):
        return {"available": False, "endpoints": [], "limit": MAX_ENDPOINTS, "ports": DEFAULT_PORTS,
                "problem": "The private indexer list on this computer could not be read safely, "
                           "so no indexer is used. Check that only your account can open it."}
    opted = {"show_unverified": True} if registry.show_unverified() else {}  # absent means off
    return {"available": True, **opted, "endpoints": rows, "limit": MAX_ENDPOINTS, "ports": DEFAULT_PORTS}


_FIELDS = frozenset(("action", "service", "indexer", "port", "api_key"))


def _identity(body: dict) -> tuple[str, str, int]:
    if not isinstance(body, dict) or not set(body) <= _FIELDS:
        raise ValueError("That request has a field this setting does not take. Nothing was saved.")
    service, indexer, port = body.get("service"), body.get("indexer"), body.get("port")
    if service not in SERVICES:
        raise ValueError("Choose Prowlarr, Jackett or another Torznab app.")
    if type(port) is not int or not 1024 <= port <= 65535:
        raise ValueError("The port must be a whole number from 1024 to 65535. "
                         "Prowlarr normally uses 9696 and Jackett 9117.")
    indexer = indexer.strip() if isinstance(indexer, str) else ""
    if service == "prowlarr" and not re.fullmatch(r"[1-9][0-9]{0,8}", indexer):
        raise ValueError("For Prowlarr, give the indexer's number, for example 3. "
                         "It is the number before /api in that indexer's Torznab address.")
    if service == "jackett" and indexer == "all":
        raise ValueError("Jackett's combined \"all\" feed is not accepted. "
                         "Connect each indexer by its own name.")
    if service == "jackett" and not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", indexer):
        raise ValueError("For Jackett, give the indexer's short name in small letters, for example "
                         "internetarchive. It follows /indexers/ in that indexer's Torznab address.")
    if service == "torznab" and not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", indexer):
        raise ValueError("For another Torznab app, give the name that comes just before /api in its "
                         "Torznab address, in small letters, for example torznab.")
    return service, indexer, port


def _key(body: dict, optional: bool = False) -> str:
    key = body.get("api_key")
    key = key.strip() if isinstance(key, str) else ""
    if key == "" and optional and body.get("api_key") in ("", None):
        return ""   # some Torznab apps have no key at all
    if not re.fullmatch(r"[A-Za-z0-9]{16,128}", key):
        raise ValueError(_KEY_HELP)   # never echo what was typed
    return key


def apply(body: dict, registry: Registry | None = None) -> dict:
    """Carry out one change and return the new redacted list. No network."""
    registry = registry if registry is not None else Registry()
    action = body.get("action") if isinstance(body, dict) else None
    if action not in ACTIONS or action == "test":
        raise ValueError("Choose what to do with this indexer.")
    service, indexer, port = _identity(body)
    needs_key = action in ("enrol", "rotate")
    target = LocalEndpoint(service, indexer, port,
                           _key(body, service == "torznab") if needs_key else _PLACEHOLDER_KEY)

    def change(current):
        known = any((e.endpoint.service, e.endpoint.indexer, e.endpoint.port) == (service, indexer, port)
                    for e in current)
        if action == "enrol" and known:
            raise ValueError("This indexer is already connected. Use Change key to replace its key.")
        if action == "enrol" and len(current) >= MAX_ENDPOINTS:
            raise ValueError(f"You can connect up to {MAX_ENDPOINTS} indexers. Remove one first.")
        if action != "enrol" and not known:
            raise ValueError("That indexer is no longer in the list. Reload the page.")
        changed = torznab_enrollment.change(current, action, target)
        # Off until a test passes: the page then turns it on, or the owner does.
        return torznab_enrollment.change(changed, "disable", target) if action == "enrol" else changed

    registry.edit(change)
    torznab_search.forget_unverified()
    return snapshot(registry)


def _failure(error: RequestFailed, port: int, service: str = "") -> tuple[str, str]:
    if error.stage == "connect":
        return "unreachable", (f"Nothing answered on port {port} of this computer. "
                               "Check that the app is running and that the port is right.")
    if error.stage == "status" and error.status in (401, 403):
        return "key_refused", "The app refused the saved key. Use Change key and paste the current one."
    if error.stage == "status" and error.status == 500 and service == "jackett":
        return "wrong_indexer", ("Jackett has no indexer with that name. Copy the name again from "
                                 "Copy Torznab Feed on the indexer.")
    if error.stage == "status" and error.status == 404:
        return "wrong_indexer", ("The app answered, but it has no indexer at this address. "
                                 "Check the indexer number or name.")
    if error.stage == "status":
        return "refused", (f"The app answered with status {error.status} and no Torznab reply. "
                           "Check the indexer and the key.")
    return "slow", (f"The app did not answer within {TEST_SECONDS:g} seconds. Try again; if it repeats, "
                    "open the app and check it is not busy or stuck.")


def check(body: dict, registry: Registry | None = None, *, seconds: float = TEST_SECONDS,
         clock=time.monotonic) -> dict:
    """Ask one enrolled endpoint what it can do. The only request this module makes."""
    registry = registry if registry is not None else Registry()
    service, indexer, port = _identity(body)
    try:
        matches = [entry.endpoint for entry in registry.read()
                   if (entry.endpoint.service, entry.endpoint.indexer, entry.endpoint.port)
                   == (service, indexer, port)]
    except (OSError, ValueError):
        raise OSError("Torznab enrollment unavailable") from None
    if not matches:
        raise ValueError("That indexer is no longer in the list. Reload the page.")
    result: dict = {"service": service, "indexer": indexer, "port": port, "ok": False}
    try:
        raw = matches[0].fetch({"t": "caps"}, torznab_caps.MAX_BYTES, lambda: False, clock() + seconds,
                               clock=clock)
        detail = torznab_caps.describe(raw)
    except RequestFailed as error:
        state, message = _failure(error, port, service)
        if state == "key_refused" and matches[0].api_key == "":
            message = "The app asked for a key and none is saved. Use Change key and paste it."
        return {**result, "state": state, "message": message}
    except (OSError, ValueError):
        return {**result, "state": "not_torznab",
                "message": "Something answered, but not with a Torznab capability reply. "
                           "Check the port and the name before /api."}
    if detail["kind"] == "error":
        code = detail["code"]
        if 100 <= code <= 199:
            return {**result, "state": "key_refused",
                    "message": "The app refused the saved key. Use Change key and paste the current one."}
        if code == 201:
            return {**result, "state": "not_configured",
                    "message": "The app knows this indexer but it is not set up there yet. "
                               "Add and configure it in the app, then test again."}
        return {**result, "state": "refused",
                "message": f"The app answered with Torznab error {code}. Check the indexer in the app."}
    if not detail["text_search"]:
        return {**result, "state": "no_text_search", "detail": detail,
                "message": "Reachable, but this indexer does not offer plain text search, "
                           "so SmoothCast cannot ask it for titles."}
    return {**result, "ok": True, "state": "reachable", "detail": detail,
            "message": "Reachable and ready. SmoothCast will ask it on each Find search while it is on."}


def set_unverified(body: dict, registry: Registry | None = None) -> dict:
    """The owner's switch for listing unverified results. No network."""
    registry = registry if registry is not None else Registry()
    if not set(body) <= {"action", "enabled"} or type(body.get("enabled")) is not bool:
        raise ValueError("Choose whether to show unverified results. Nothing was saved.")
    registry.set_show_unverified(body["enabled"])
    torznab_search.forget_unverified()
    return snapshot(registry)


def unverified_results(body: dict, registry: Registry | None = None, *, cancelled=lambda: False,
                       seconds: float = SEARCH_SECONDS, clock=time.monotonic) -> dict:
    """What the host's Find may list as unverified. Off: nothing is contacted."""
    registry = registry if registry is not None else Registry()
    query = body.get("q")
    if (not set(body) <= {"action", "q"} or not isinstance(query, str)
            or not 3 <= len(query.strip()) <= 200 or not query.isprintable()):
        raise ValueError("Enter a search of 3 to 200 characters.")
    off = {"enabled": False, "unverified": [], "complete": True}
    if not registry.show_unverified():
        return off
    try:
        endpoints = registry.active()
        rows, complete = torznab_search.search_unverified(
            query, endpoints, cancelled, clock() + seconds, clock=clock) if endpoints else ((), True)
        # Switched off or an indexer changed while asking: discard the answer.
        if not registry.show_unverified() or registry.active() != endpoints:
            return off
    except ValueError:
        raise OSError("Torznab enrollment unavailable") from None
    return {"enabled": True, "unverified": list(rows), "complete": complete}


def read(handler) -> None:
    """``GET /api/settings/torznab``: the redacted list."""
    return handler._send(200, {"ok": True, **snapshot()})


def save(handler, body: dict) -> None:
    """``POST /api/settings/torznab``: one change, or one explicit connection test."""
    try:
        if isinstance(body, dict) and body.get("action") == "test":
            return handler._send(200, {"ok": True, "test": check(body), **snapshot()})
        if isinstance(body, dict) and body.get("action") == "unverified":
            return handler._send(200, {"ok": True, **set_unverified(body)})
        if isinstance(body, dict) and body.get("action") == "search":
            return handler._send(200, {"ok": True, **unverified_results(body)})
        return handler._send(200, {"ok": True, **apply(body)})
    except ValueError as exc:
        return handler._error(400, str(exc))
    except OSError:
        return handler._error(503, "Could not use the private indexer list on this computer.")
