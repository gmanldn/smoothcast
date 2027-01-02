"""Plain words for update waiting and failure reasons (#5677). GTK-free, no I/O.

The update runners decide; this module only names their decisions for people who
do not maintain SmoothCast. Stable reason codes stay in the snapshot and the log.
No sentence here carries exception text, a path or a revision.
"""
from __future__ import annotations

import errno

CASTING = "Waiting for playback and transfers to finish; playback is not interrupted."
NO_RESTART = "Installing in the background without restarting. Playback continues."
READY = "Update ready; checking that a restart is safe."
# These reasons are shown even while something plays: playback is not what holds them.
FIRST = {
    "restart_unproven": "Checking how this update needs to be installed.",
    "not_wired": "Automatic restart is unavailable; check the registered installation.",
    "candidate_changed": "A newer update has just arrived; checking it.",
    "no_candidate": "Checking the update again.",
}
WAITING = {
    "uptime": "SmoothCast restarted a moment ago. The update installs in a couple of minutes.",
    "grouped": "Updates install together, at most once every 30 minutes.",
    "prepare_refused": "Getting the update ready. This is retried automatically.",
    "prepare_busy": "Getting the update ready now that the room is free.",
    "page_open": "Waiting for open SmoothCast pages to close; installs after 1 hour without playback or transfers at the latest.",
    "admission_busy": "Waiting for playback and transfers to finish.",
    "admission_changed": "Something started in the room; waiting for it to finish.",
    "claim_refused": "Waiting for a safe moment to restart.",
    "preparation_stale": "Getting the update ready again after a change.",
    "settlement_pending": "Finishing the update in the background.",
    "bounce_error": "The restart could not be started; trying again shortly.",
}

CHECK_UNREACHABLE = "Could not reach the update server. Check this computer's internet connection."
STAGE_DISK = "There is not enough disk space to download the update. Free some space, then check again."
STAGE_READONLY = "The update folder is read-only, so the update could not be downloaded. Make it writable, then check again."
STAGE_SIGNATURE = "The update is not signed by a trusted key, so it was not installed."
STAGE_NETWORK = "The update could not be downloaded. SmoothCast will try again."
STAGE_OTHER = "The update was downloaded but could not be prepared. SmoothCast will try again."
_NETWORK_TYPES = ("FetchError", "RateLimitError", "URLError", "HTTPError", "TimeoutError",
                  "ConnectionError", "ConnectionResetError", "ConnectionRefusedError")
# Staging errors of these types carry fixed, path-free text written for diagnostics.
_SAFE_REASON_TYPES = ("StageError", "FetchError", "SourceError")
_REASON_ALLOWED = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789 .,:;()-")


def deferred(reason: object, *, casting: bool, needs_restart: bool) -> str:
    """One sentence for a verified update that has not been installed yet."""
    if not needs_restart:
        return NO_RESTART
    code = reason if isinstance(reason, str) else ""  # a malformed code is simply unknown
    if code in FIRST:
        return FIRST[code]
    if casting:
        return CASTING
    return WAITING.get(code, READY)


def _chain(exc: BaseException | None):
    seen = 0
    while exc is not None and seen < 8:
        yield exc
        exc, seen = exc.__cause__ or exc.__context__, seen + 1


def _tool_says(links, *phrases: str) -> bool:
    """Whether a failed helper process (git, with LC_ALL=C) named a storage condition.

    A subprocess carries no errno, so its captured stderr is the only evidence.
    The text is matched, never shown (#5144).
    """
    for link in links:
        if type(link).__name__ == "CalledProcessError":
            text = getattr(link, "stderr", None)
            if isinstance(text, bytes):
                text = text.decode("utf-8", "replace")
            if isinstance(text, str) and any(p in text.lower() for p in phrases):
                return True
    return False


def stage_failure(exc: BaseException) -> str:
    """Why a newer build could not be made ready, without the exception's own text."""
    links = list(_chain(exc))
    if (any(isinstance(link, OSError) and link.errno in (errno.ENOSPC, errno.EDQUOT) for link in links)
            or _tool_says(links, "no space left on device", "disk quota exceeded")):
        return STAGE_DISK
    if (any(isinstance(link, OSError) and link.errno == errno.EROFS for link in links)
            or _tool_says(links, "read-only file system")):
        return STAGE_READONLY
    if any("signature" in str(link).lower() for link in links
           if type(link).__name__ in _SAFE_REASON_TYPES):
        return STAGE_SIGNATURE
    if any(type(link).__name__ in _NETWORK_TYPES or isinstance(link, (TimeoutError, ConnectionError))
           for link in links):
        return STAGE_NETWORK
    return STAGE_OTHER


def technical_reason(exc: BaseException) -> str:
    """A short diagnostic for the details panel: fixed staging text, else only the type."""
    name = type(exc).__name__
    text = " ".join(str(exc).split())[:120]
    if name in _SAFE_REASON_TYPES and text and set(text) <= _REASON_ALLOWED and "/" not in text:
        return text
    return name if name.isidentifier() else "error"
