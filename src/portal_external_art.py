"""Catalogue transport, candidate shaping and artwork receipts for external identify (#4241).

Split out of ``portal_external_identify`` to keep that module inside the
complexity baseline. Artwork is served only for an opaque receipt the host
issued for this session; no client-supplied remote URL is ever fetched.
"""
from __future__ import annotations

import re
import secrets
import time
from urllib.parse import parse_qs, urlsplit

from portal_errors import PortalRequestError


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
            # Wikimedia refuses anonymous clients.
            options = ({"user_agent": catalogue_https.USER_AGENT}
                       if url.startswith("https://www.wikidata.org/") else {})
            return json.loads(_archive_fetch(provider.launcher, curl, url,
                                             catalogue_https.MAX_BYTES, cancelled, end, **options))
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
        import portal_find_watch
        return portal_find_watch.send_art(handler, key, tokens[0])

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
