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

import time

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
    return {key: candidate.get(key) for key in ("label", "kind", "title", "year", "runtime")}


def post(handler, name: str, body: dict) -> None:
    server = handler.server
    key = server._session_key(handler._cookie_token() or "")
    kept = getattr(server, "external_candidates", None)
    if kept is None:
        kept = server.external_candidates = {}
    try:
        if name == "external_forget":
            server.dispatch("external_forget", {"_portal_auth_key": key})
            return handler._send(200, {"ok": True})
        if name == "external_identify":
            import external_identify
            if external_identify.parse(body.get("query")) is None:
                raise PortalRequestError(400, "Type the name of the film or show.")
            begun = server.dispatch("external_identify_begin", {"_portal_auth_key": key})
            deadline = time.monotonic() + SEARCH_SECONDS
            search = getattr(server, "external_identify_search", None)  # tests supply a catalogue
            # Never let a failed new search confirm the previous result list.
            kept.pop(key, None)
            def cancelled():
                return time.monotonic() >= deadline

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
            if not found:
                if failed or cancelled():
                    raise PortalRequestError(
                        503, "Film or TV catalogue lookup is temporarily unavailable. Try again.",
                        code="portal.external_lookup_unavailable")
                raise PortalRequestError(404, NO_MATCH, code="portal.external_no_match")
            while len(kept) >= _KEEP:
                kept.pop(next(iter(kept)))
            kept[key] = (begun["session"], found)
            return handler._send(200, {"ok": True, "candidates": [_public(c) for c in found]})
        session, found = kept.get(key, (None, []))
        choice, position = body.get("choice"), body.get("position")
        if type(choice) is not int or not 0 <= choice < len(found):
            raise PortalRequestError(409, CHANGED, code="portal.external_changed")
        if position is not None and (type(position) not in (int, float) or not 0 <= position <= 7 * 86400):
            raise PortalRequestError(400, "The position must be a time within the film.")
        picked = found[choice]
        server.dispatch("external_confirm", {
            "_portal_auth_key": key, "session": session, "position": position,
            **{k: picked.get(k) for k in ("title", "query", "runtime", "artwork")}})
        kept.pop(key, None)
        return handler._send(200, {"ok": True, **_public(picked)})
    except PortalRequestError as exc:
        return handler._exception_error(exc)


def apply(external, cfg: dict, operation: str, payload: dict) -> dict:
    """Owner-thread half: no network, only the host's ``ExternalPlayback``."""
    if operation == "external_forget":
        external.forget_identity()
        return {}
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
