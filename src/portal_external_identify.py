"""Typed title for an unrecognised external stream: ``/api/external/*`` (#4241).

``identify`` searches the film and TV catalogues for what a room member typed
and returns a few ranked candidates; ``confirm`` attaches the one they chose to
the stream now playing; ``forget`` removes it. Ordinary room routes: session
cookie, CSRF token, ``room:write``, the mutation rate limit.

The catalogue search runs on the request thread, never the playback owner.
Candidates stay on the host between the two calls, so ``confirm`` can only
apply something the catalogue returned for this session and this stream.
"""
from __future__ import annotations

import re
import secrets
import time
from urllib.parse import parse_qs, urlsplit

from portal_errors import PortalRequestError

OPERATIONS = frozenset({"external_identify_begin", "external_confirm", "external_forget"})
HANDLERS = frozenset({"external_identify", "external_confirm", "external_forget"})
SEARCH_SECONDS = 9.0
_KEEP = 64

NOTHING_PLAYING = "Nothing from another app is playing now."
LOOKUP_OFF = "Title lookup is switched off in Settings, so SmoothCast cannot search for this."
CHANGED = "What is playing changed. Search again."
NO_MATCH = "No film or show found with that name. Check the spelling, or add the year."


def _fetcher(provider, cancelled, deadline):
    """The pinned catalogue transport ``portal_catalogue_art.resolve`` uses."""
    import json

    import catalogue_https
    verified = getattr(provider, "_read_only_verified", None)
    curl = getattr(provider, "archive_curl", None)
    isolated = bool(callable(verified) and verified("curl", curl))

    def fetch(url):
        catalogue_https.endpoint(url)
        end = min(deadline, time.monotonic() + 3)
        if cancelled() or time.monotonic() >= end:
            return None
        if isolated:
            from link_acquisition import _archive_fetch
            return json.loads(_archive_fetch(provider.launcher, curl, url,
                                             catalogue_https.MAX_BYTES, cancelled, end))
        return catalogue_https.shared_json(url, cancelled, end)
    return fetch


def _public(candidate: dict) -> dict:
    public = {key: candidate.get(key) for key in ("label", "kind", "title", "year", "runtime")}
    token = candidate.get("_art_token")
    if token:
        public["artwork"] = "/api/external/artwork?token=" + token
    if candidate.get("remembered"):
        public["remembered"] = True
    return public


def _prepare(rows):
    from portal_catalogue_art import image_url
    prepared = []
    for row in rows[:4]:
        candidate = dict(row)
        if image_url(candidate.get("artwork")):
            candidate["_art_token"] = secrets.token_hex(16)
        prepared.append(candidate)
    return prepared


def get_art(handler, path):
    """Authenticated opaque receipt only; no client-supplied remote URL."""
    if not handler._authorized(path, "GET") or handler._throttle("read"):
        return
    server = handler.server
    key = server._session_key(handler._cookie_token() or "")
    try:
        fields = parse_qs(urlsplit(handler.path).query, max_num_fields=2)
    except ValueError:
        fields = {}
    tokens = fields.get("token", [])
    if set(fields) != {"token"} or len(tokens) != 1 or not re.fullmatch(r"[0-9a-f]{32}", tokens[0]):
        return handler._error(400, "Invalid artwork receipt.")
    with server.external_candidates_lock:
        batch = server.external_candidates.get(key)
        picked = (next((row for row in batch[1] if row.get("_art_token") == tokens[0]), None)
                  if batch and time.monotonic() < batch[4] else None)
    if picked is None:
        return handler._error(404, "Artwork is no longer available.")

    def cancelled():
        with server.external_candidates_lock:
            return (server.external_candidates.get(key) is not batch
                    or time.monotonic() >= batch[4])

    try:
        def current():
            return (not cancelled() and server.dispatch("external_identify_begin",
                    {"_portal_auth_key": key})["session"] == batch[0])
        if not current():
            return handler._error(404, "Artwork is no longer available.")
        from portal_catalogue_art import candidate_art
        art = candidate_art(picked.get("artwork"),
                            getattr(server, "link_readiness_provider", None), cancelled)
        if art is not None and current():
            return handler._send(200, art.data, content_type=art.mime)
    except PortalRequestError:
        pass
    return handler._error(404, "Artwork is no longer available.")


def post(handler, name: str, body: dict) -> None:
    server = handler.server
    key = server._session_key(handler._cookie_token() or "")
    kept = server.external_candidates
    lock = server.external_candidates_lock
    memory = server.external_matches
    try:
        if name == "external_forget":
            forgotten = server.dispatch("external_forget", {"_portal_auth_key": key})
            memory.forget(forgotten.get("session"))
            with lock:
                kept.pop(key, None)
            return handler._send(200, {"ok": True})
        if name == "external_identify":
            import external_identify
            if external_identify.parse(body.get("query")) is None:
                with lock:
                    kept.pop(key, None)
                raise PortalRequestError(400, "Type the name of the film or show.")
            begun = server.dispatch("external_identify_begin", {"_portal_auth_key": key})
            deadline = time.monotonic() + SEARCH_SECONDS
            search = getattr(server, "external_identify_search", None)  # tests supply a catalogue
            # A new search invalidates the preceding candidate and artwork receipts.
            epoch = memory.generation()
            pending = (begun["session"], [], body["query"], epoch, deadline)
            with lock:
                while len(kept) >= _KEEP:
                    kept.pop(next(iter(kept)))
                kept[key] = pending

            def cancelled():
                with lock:
                    return time.monotonic() >= deadline or kept.get(key) is not pending

            failed = False
            if search is not None:
                found = search(body["query"])
            else:
                fetch = _fetcher(getattr(server, "link_readiness_provider", None),
                                 cancelled, deadline)

                def observed_fetch(url):
                    nonlocal failed
                    try:
                        result = fetch(url)
                    except Exception:  # noqa: BLE001 - catalogue failures are not empty results
                        failed = True
                        return None
                    # A valid empty catalogue response is a list or a results list,
                    # not None, a malformed payload or an upstream error object.
                    if (not isinstance(result, (dict, list))
                            or (isinstance(result, dict) and
                                ("error" in result or
                                 (url.startswith("https://itunes.apple.com/search?") and
                                  not isinstance(result.get("results"), list))))
                            or (url.startswith("https://api.tvmaze.com/search/shows?") and not isinstance(result, list))):
                        failed = True
                    return result

                found = external_identify.candidates(body["query"], observed_fetch, cancelled)
            remembered = memory.find(body["query"])
            if remembered:
                identity = external_identify.canonical_identity(remembered)
                found = [dict(remembered, remembered=True)] + [
                    row for row in found if external_identify.canonical_identity(row) != identity]
            if not found:
                if failed or cancelled():
                    raise PortalRequestError(
                        503, "Film or TV catalogue lookup is temporarily unavailable. Try again.",
                        code="portal.external_lookup_unavailable")
                raise PortalRequestError(404, NO_MATCH, code="portal.external_no_match")
            prepared = _prepare(found)
            with lock:
                if kept.get(key) is not pending or epoch != memory.generation():
                    raise PortalRequestError(409, CHANGED, code="portal.external_changed")
                kept[key] = (begun["session"], prepared, body["query"], epoch, time.monotonic() + 300)
            return handler._send(200, {"ok": True, "candidates": [_public(c) for c in prepared]})
        with lock:
            batch = kept.get(key)
        session, found, typed, epoch, expires = batch or (None, [], None, -1, 0)
        choice, position = body.get("choice"), body.get("position")
        if (type(choice) is not int or not 0 <= choice < len(found)
                or time.monotonic() >= expires or epoch != memory.generation()):
            raise PortalRequestError(409, CHANGED, code="portal.external_changed")
        if position is not None and (type(position) not in (int, float) or not 0 <= position <= 7 * 86400):
            raise PortalRequestError(400, "The position must be a time within the film.")
        picked = found[choice]
        with lock:
            if kept.get(key) is not batch:
                raise PortalRequestError(409, CHANGED, code="portal.external_changed")
            kept.pop(key, None)
        server.dispatch("external_confirm", {
            "_portal_auth_key": key, "session": session, "position": position,
            **{k: picked.get(k) for k in ("title", "query", "runtime", "artwork")}})
        memory.remember(typed, picked, session, epoch)
        return handler._send(200, {"ok": True, **_public({k: v for k, v in picked.items() if k != "_art_token"})})
    except PortalRequestError as exc:
        return handler._exception_error(exc)


def apply(external, cfg: dict, operation: str, payload: dict) -> dict:
    """Owner-thread half: no network, only the host's ``ExternalPlayback``."""
    if operation == "external_forget":
        session = external.identity_session()
        external.forget_identity()
        return {"session": session}
    if operation == "external_identify_begin":
        from settings import ExternalLookupSettings
        session = external.identity_session()
        if session is None:
            raise PortalRequestError(409, NOTHING_PLAYING, code="portal.external_none")
        if not ExternalLookupSettings.from_config(cfg or {}).title:
            raise PortalRequestError(403, LOOKUP_OFF, code="portal.external_lookup_off")
        return {"session": session}
    if operation == "external_confirm":
        if not external.confirm_identity(payload.get("session"), payload.get("title"), payload.get("query"),
                                         payload.get("runtime"), payload.get("artwork"),
                                         payload.get("position")):
            raise PortalRequestError(409, CHANGED, code="portal.external_changed")
        return {}
    raise PortalRequestError(400, "Unsupported action")
