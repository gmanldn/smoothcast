"""Whole-file verification of a peer copy, and the errors a copy reports (#9318). GTK-free.

``house_fetch`` resumes and names files by their content key, which samples
three windows: a large copy damaged between them still matches it. A holder that
advertises ``X-SmoothCast-Digest`` is asked for its SHA-256 before the copy is
published; ``<part>.sha256`` remembers that across a restart.
"""
from __future__ import annotations

import hashlib
from http.client import HTTPException
from pathlib import Path
import re

import egress

CHUNK = 1024 * 1024
DIGEST_TIMEOUT = 900.0        # the holder hashes the whole film first: its own limit, mesh_files
MARK = ".sha256"
_SHA256 = re.compile(r"[0-9a-f]{64}")


class FetchError(Exception):
    """A user-presentable reason the file could not be fetched."""


class Interrupted(FetchError):
    """The other computer went away or is busy: the partial copy is kept for later."""


def marker(part: Path) -> Path:
    return part.with_name(part.name + MARK)


def discard(part: Path) -> None:
    part.unlink(missing_ok=True)
    marker(part).unlink(missing_ok=True)


def note(part: Path, reply) -> None:
    """Remember whether the computer now sending this file can vouch for all of it."""
    if reply.getheader("X-SmoothCast-Digest") == "sha256":
        marker(part).touch()
    elif reply.status == 206 and marker(part).exists():
        # A resumed copy inherits the original whole-file verification
        # requirement. A legacy holder cannot downgrade it.
        raise Interrupted("The other computer cannot confirm this resumed copy yet.")
    else:
        marker(part).unlink(missing_ok=True)


def verify(url: str, key: str, part: Path, connect) -> None:
    """Compare every byte with the holder's SHA-256 when the copy is marked for it."""
    if not marker(part).exists():
        return
    conn = None
    try:
        target = egress.check_url(url, schemes=("http",), allow_lan=True, allow_loopback=True,
                                  allow_public=False)
        conn = connect(target.host, target.port, timeout=DIGEST_TIMEOUT)
        host = f"[{target.host}]" if ":" in target.host else target.host
        conn.request("HEAD", f"/mesh/file/{key}", headers={
            "Host": f"{host}:{target.port}", "X-SmoothCast-Hop": "1",
            "X-SmoothCast-Want-Digest": "sha256"})
        reply = conn.getresponse()
        expected = reply.getheader("X-SmoothCast-SHA256") or ""
        if reply.status != 200 or not _SHA256.fullmatch(expected):
            raise Interrupted("The other computer could not confirm the copy yet.")
        hasher = hashlib.sha256()
        with open(part, "rb") as handle:
            while chunk := handle.read(CHUNK):
                hasher.update(chunk)
    except (OSError, ValueError, HTTPException) as exc:
        raise Interrupted("The copy could not be confirmed with the other computer.") from exc
    finally:
        if conn is not None:
            conn.close()
    if hasher.hexdigest() != expected:
        discard(part)
        raise FetchError("The copy arrived damaged and was discarded; try again.")
