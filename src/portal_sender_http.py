"""Source-tab metadata for opaque tab mirroring: ``/api/sender/*`` and ``/companion`` (#4241).

Chrome tab mirroring tells the receiver nothing about the film in the tab, so
the SmoothCast Companion browser extension reports the title and clock of the
one tab its user chose. These routes are that transport; ``sender_metadata``
remains the validator and lease owner.

Trust: the caller must hold a live room session cookie with ``room:write`` and
send that session's CSRF token, exactly like the room page. The page's
same-origin rule is widened only here, and only to a browser-extension origin,
which a web page cannot forge; ``GET /api/sender/session`` hands that caller
the CSRF token. A web page cannot reach these routes: its cross-site cookie is
withheld, its Origin is refused and no CORS answer lets it read the token.
Reports additionally need the unguessable lease token from ``bind``, which is
tied to one observed mirror session and expires without reports. Nothing here
can command a receiver, seek, or read playback back.
"""
from __future__ import annotations

import hmac
import html
import io
import re
from functools import lru_cache

import api_spec
import portal_commands
from portal_errors import PortalRequestError

SESSION = "/api/sender/session"
OPERATIONS = {"/api/sender/bind": "sender_bind", "/api/sender/report": "sender_report",
              "/api/sender/release": "sender_release"}
PAGE, ARCHIVE = "/companion", "/companion/smoothcast-companion.zip"
_EXTENSION_ORIGIN = re.compile(r"chrome-extension://[a-p]{32}")
_REPORT_FIELDS = ("title", "duration", "position", "paused", "rate", "levels")
# A healthy companion reports every two seconds; this leaves room for seeks and pauses.
_LIMITS = {"sender": (12.0, 2.0)}

NO_MIRROR = "No tab is being mirrored to a TV right now. Start casting the tab, then share it."
SESSION_CHANGED = "The cast changed. Share the tab again to keep showing its title."
LEASE_ENDED = "Sharing ended. Share the tab again to show its title."


def _origin_allowed(handler) -> bool:
    host = handler.headers.get("Host", "")
    if not handler.server.host_allowed(host):
        return False
    origin = handler.headers.get("Origin", "")
    return (not origin or _EXTENSION_ORIGIN.fullmatch(origin) is not None
            or handler.server.origin_allowed(origin, host))


def _limited(handler, participant: str) -> bool:
    limiter = getattr(handler.server, "sender_limiter", None)
    if limiter is None:
        limiter = handler.server.sender_limiter = portal_commands.ParticipantRateLimiter(
            clock=handler.server.clock, limits=_LIMITS)
    return limiter.retry_after(participant, "sender") > 0


def route(handler, method: str, path: str) -> bool:
    """Handle a companion route; False when the path belongs to another module."""
    if method == "GET" and path in (PAGE, ARCHIVE):
        if not _origin_allowed(handler):
            handler._error(400, "Invalid host")
        elif path == PAGE:
            host = handler.server.is_host_client(handler.client_address[0])
            handler._send(200, page(host=host).encode(), content_type="text/html; charset=utf-8")
        else:
            handler._send(200, archive(), content_type="application/zip", extra_headers={
                "Content-Disposition": 'attachment; filename="smoothcast-companion.zip"'})
        return True
    operation = OPERATIONS.get(path) if method == "POST" else None
    if operation is None and not (method == "GET" and path == SESSION):
        return False
    token = handler._cookie_token()
    server = handler.server
    participant = server.session_participant(token) if _origin_allowed(handler) else None
    csrf = server.session_csrf(token) if participant is not None else None
    supplied = handler.headers.get("X-CSRF-Token", "")
    if csrf is None or (operation is not None and not hmac.compare_digest(
            supplied.encode("utf-8", "ignore"), csrf.encode())):
        handler._discard_denied_body()
        handler._error(401, "Open SmoothCast in this browser and join the room first.",
                       code="portal.sender_session_required")
        return True
    if api_spec.required_capability(path, method) not in server.participant_capabilities(
            participant, host=server.session_is_host(token)):
        handler._discard_denied_body()
        handler._error(403, "This room does not let you share a tab's title.",
                       code="portal.missing_capability")
        return True
    if _limited(handler, participant):
        handler._discard_denied_body()
        handler._send(429, {"ok": False, "error": "Too many reports. Try again shortly.",
                            "code": "room.rate_limited"}, extra_headers={"Retry-After": "1"})
        return True
    if operation is None:
        handler._send(200, {"ok": True, "csrf": csrf, "sender_features": ["levels_v1"]})
        return True
    try:
        body = handler._body()
        result = server.dispatch(operation, {
            **{k: body.get(k) for k in ("token", "sequence", "expect", *_REPORT_FIELDS)},
            "_portal_auth_key": server._session_key(token or "")})
    except PortalRequestError as exc:
        handler._exception_error(exc)
        return True
    handler._send(200, {"ok": True, **(result if isinstance(result, dict) else {})})
    return True


def apply(external, operation: str, payload: dict) -> dict:
    """Run one companion operation against the host's ``ExternalPlayback`` (owner thread)."""
    if operation == "sender_bind":
        session = external.sender_session()
        expect = payload.get("expect")
        if session is None:
            raise PortalRequestError(409, NO_MIRROR, code="portal.sender_no_mirror")
        if expect is not None and expect != session:
            raise PortalRequestError(409, SESSION_CHANGED, code="portal.sender_session_changed")
        token = external.bind_sender()
        if token is None:
            raise PortalRequestError(409, NO_MIRROR, code="portal.sender_no_mirror")
        return {"token": token, "session": session}
    if operation == "sender_report":
        report = {name: payload.get(name) for name in _REPORT_FIELDS}
        if not external.report_sender(payload.get("token"), payload.get("sequence"), report):
            raise PortalRequestError(410, LEASE_ENDED, code="portal.sender_lease_ended")
        return {}
    if operation == "sender_release":
        token = payload.get("token")
        if isinstance(token, str) and token:
            external.revoke_sender(token)
        return {}
    raise PortalRequestError(400, "Unsupported action")


@lru_cache(maxsize=1)
def archive() -> bytes:
    """The unpacked extension as one deterministic zip, built from packaged source."""
    import sender_companion_files
    out = io.BytesIO()
    import zipfile  # first use: only the extension download needs it (#9302)
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as bundle:
        for name, data in sorted(sender_companion_files.files().items()):
            info = zipfile.ZipInfo("smoothcast-companion/" + name, date_time=(2026, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            bundle.writestr(info, data)
    return out.getvalue()


def store_url(extension_id: object) -> str | None:
    """Only a pinned Chrome extension ID can produce a customer install link."""
    if not isinstance(extension_id, str) or not re.fullmatch(r"[a-p]{32}", extension_id):
        return None
    return "https://chromewebstore.google.com/detail/" + extension_id


def page(*, host: bool = False) -> str:
    """Customer guide with a separate engineering disclosure."""
    import sender_companion_files
    guide = sender_companion_files.GUIDE_HTML
    url = store_url(sender_companion_files.WEB_STORE_ID)
    if url:
        start = guide.index("<!--SC_COMPANION_STORE-->")
        end = guide.index("<!--/SC_COMPANION_STORE-->") + len("<!--/SC_COMPANION_STORE-->")
        guide = (guide[:start] + '<li><h2>Install the Companion</h2><p><a class="button" href="'
                 + html.escape(url, quote=True) + '" rel="noopener noreferrer">Install SmoothCast Companion'
                 + '</a></p><p>Install from the Chrome Web Store, then pin the Companion in your toolbar.</p></li>'
                 + guide[end:])
    if not host:  # the folder path names this computer's account: never shown to other devices
        return guide
    try:
        folder = sender_companion_files.local_folder()
        if not (folder / "manifest.json").is_file():
            return guide
        sender_companion_files.write(folder)  # keep an already loaded copy current after updates
    except OSError:
        return guide
    start, end = guide.index("<!--SC_COMPANION_GET-->"), guide.index("<!--/SC_COMPANION_GET-->")
    return (guide[:start] + "<li><h2>It is already on this computer</h2><p>The installer put the "
            "Companion in this folder:</p><p><code>" + html.escape(str(folder)) + "</code></p></li>"
            + guide[end:])
