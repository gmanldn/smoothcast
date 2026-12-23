"""Renewable, per-profile launcher-tab lease; never a browser-control credential."""
from __future__ import annotations

import hmac
import os
from pathlib import Path
import re
import secrets
import store
import sys
import time
from collections.abc import Callable, Mapping
from urllib.parse import urlsplit, urlunsplit

BROWSER_FREE_ENV = "SMOOTHCAST_NO_BROWSER"
MARKER_NAME = "browser-open.json"
OPEN_TTL_S = 120.0
RENEWED_TTL_S = 300.0  # established tab: tolerate browser throttling and update downtime
_TOKEN = re.compile(r"[0-9a-f]{32}")


def marker_path() -> Path:
    import paths
    return paths.state_dir() / MARKER_NAME


def _valid_token(token: object) -> bool:
    return isinstance(token, str) and _TOKEN.fullmatch(token) is not None


def _live(record: dict, now: float, ttl: float) -> bool:
    try:
        return 0 <= now - float(record["at"]) < ttl and _valid_token(record["token"])
    except (ValueError, KeyError, TypeError, OverflowError):
        return False


def _launch_url(url: str, token: str) -> str:
    parts = urlsplit(url)
    return urlunsplit(parts._replace(fragment="sc-launch=" + token))


def heartbeat(token: str, *, marker=None, clock=time.time) -> str | None:
    """A local tab possessing the random lease token may renew and read its request."""
    if not _valid_token(token):
        return None
    record = store.Store(marker if marker is not None else marker_path(), schema=None)
    snapshot = record.read()
    saved = snapshot.get("token")
    if not _valid_token(saved) or not hmac.compare_digest(saved, token):
        return None
    request = None

    def renew(data):
        nonlocal request
        saved = data.get("token")
        if _valid_token(saved) and hmac.compare_digest(saved, token):
            data["at"] = clock()
            data["seen"] = True
            request = data.get("request", "")

    return request if record.update(renew) and isinstance(request, str) else None


def release(token: object, *, marker=None) -> bool:
    """A closing tab frees its own lease at once; only the matching token can.

    The record keeps its token with ``at=0``: a launch sees an expired lease and
    opens a fresh tab, while a reload (which also fires ``pagehide``) revives it
    with its next heartbeat. A stale token never touches a newer lease.
    """
    if not _valid_token(token):
        return False
    record = store.Store(marker if marker is not None else marker_path(), schema=None)
    freed = False

    def free(data):
        nonlocal freed
        saved = data.get("token")
        if _valid_token(saved) and hmac.compare_digest(saved, token):
            data["at"] = 0.0
            freed = True

    return bool(record.update(free)) and freed


def single_open(opener: Callable[[str], bool], *, marker=None, ttl: float = OPEN_TTL_S,
                renewed_ttl: float = RENEWED_TTL_S,
                clock: Callable[[], float] = time.time,
                env: Mapping[str, str] | None = None) -> Callable[[str], bool]:
    """Reserve before opening, renew from the actual tab, refresh on later launches.

    Unconfirmed opens expire quickly; a tab that has proved possession gets a
    bounded restart/throttling grace. A browser refusing the open releases its reservation. The token is only a tab-refresh capability.
    """
    environment = os.environ if env is None else env

    def guarded(url: str) -> bool:
        if environment.get(BROWSER_FREE_ENV):
            print(f"SmoothCast web UI: {url}", file=sys.stderr, flush=True)
            return False
        record = store.Store(marker if marker is not None else marker_path(), schema=None)
        now, token = clock(), secrets.token_hex(16)
        reuse = False

        def reserve(data):
            nonlocal reuse
            # A local owner launch must not refresh an old LAN/guest tab.
            local = urlsplit(url).hostname == "127.0.0.1"
            lease_ttl = max(ttl, renewed_ttl) if data.get("seen") is True else ttl
            if _live(data, now, lease_ttl) and (not local or data.get("url") == url):
                reuse = True
                data["request"] = token
            else:
                data.clear()
                data.update(at=now, token=token, request="", url=url)

        if not record.update(reserve):
            # Without a durable reservation there is no safe way to know whether
            # another launcher already owns the tab. Fail closed instead of
            # bypassing the singleton and spawning a duplicate.
            print("SmoothCast: browser tab reservation failed "
                  f"({record.last_detail or record.last_error}); automatic open skipped. "
                  f"Open this URL manually: {url}", file=sys.stderr, flush=True)
            return False
        if reuse:
            print(f"SmoothCast: refresh requested in existing tab. Web UI: {url}",
                  file=sys.stderr, flush=True)
            return True
        opened = opener(_launch_url(url, token))
        if not opened:
            def release(data):
                if data.get("token") == token:
                    data.clear()
            record.update(release)
        return opened

    return guarded
