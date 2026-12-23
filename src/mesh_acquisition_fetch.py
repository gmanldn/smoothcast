"""Receiving side of an acquisition transfer: verified, resumable, cancellable (#589).

Split from ``mesh_acquisition_transfer`` (#5527). :func:`fetch` streams one
ticketed file from a LAN worker to a private temp file, bounds size and time,
and publishes it only when the byte count and SHA-256 both match. A partial or
mismatching file is never published and never left behind.

GTK-free; LAN addresses only (``mesh_model.is_lan_address``); no redirects.
"""
from __future__ import annotations

from collections.abc import Callable
import hashlib
import http.client
import os
from pathlib import Path
import re
import time

import mesh_acquisition_assignment as core
import mesh_model
import store

CHUNK = 1 << 20
SEND_CHUNK = 64 << 10


class TransferError(RuntimeError):
    """The file did not arrive intact; nothing was published."""


class TransferCancelled(TransferError):
    """The receiving owner cancelled; no partial file may be published."""


def _discard(part: Path) -> None:
    """Best-effort removal of a partial; failing to delete it must not replace the transfer's own error."""
    try:
        part.unlink(missing_ok=True)
    except OSError:
        pass


def _check_cancelled(cancelled: Callable[[], bool]) -> None:
    if cancelled():
        raise TransferCancelled("transfer cancelled")


def fetch(host: str, port: int, job: str, token: str, destination: Path, *,
          expect_size: int, expect_sha: str, timeout: float = 10.0,
          deadline: float = 3600.0, attempts: int = 3,
          clock: Callable[[], float] = time.monotonic,
          cancelled: Callable[[], bool] = lambda: False) -> Path:
    """Download to *destination* (atomic) only if size and SHA-256 both match."""
    if not mesh_model.is_lan_address(host) or type(port) is not int or not 1 <= port <= 65535:
        raise TransferError("transfer endpoint is not a LAN address")
    if not (type(expect_size) is int and 0 < expect_size <= core.MAX_BYTES
            and re.fullmatch(r"[0-9a-f]{64}", expect_sha or "")):
        raise TransferError("invalid transfer expectations")
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    part = destination.with_name(destination.name + ".part")
    end = clock() + deadline
    last: Exception | None = None
    try:
        for _ in range(max(1, attempts)):
            _check_cancelled(cancelled)
            have = part.stat().st_size if part.exists() else 0
            if have > expect_size:
                part.unlink()
                have = 0
            conn = http.client.HTTPConnection(host, port, timeout=timeout)
            try:
                headers = {"Range": f"bytes={have}-"} if 0 < have < expect_size else {}
                conn.request("GET", f"/acq/{job}/{token}", headers=headers)
                response = conn.getresponse()
                if response.status not in (200, 206) or (headers and response.status != 206):
                    last = TransferError(f"worker refused the transfer ({response.status})")
                    if response.status in (404, 403, 405):
                        break
                    continue
                mode = "ab" if response.status == 206 else "wb"
                if response.status == 200:
                    have = 0
                fd = os.open(part, os.O_WRONLY | os.O_CREAT | getattr(os, "O_BINARY", 0)
                             | (os.O_APPEND if mode == "ab" else os.O_TRUNC), 0o600)
                with os.fdopen(fd, mode) as out:
                    while True:
                        _check_cancelled(cancelled)
                        # read1 returns what has arrived; read() would wait for a full
                        # slice and let a trickling sender outlast the deadline (#3034).
                        chunk = response.read1(SEND_CHUNK)
                        _check_cancelled(cancelled)
                        if not chunk:
                            break
                        have += len(chunk)
                        if have > expect_size or clock() > end:
                            raise TransferError("transfer exceeded its size or time bound")
                        out.write(chunk)
                    out.flush()
                    os.fsync(out.fileno())
                if have == expect_size:
                    break
                last = TransferError("transfer ended early")
            except (OSError, http.client.HTTPException, ValueError) as exc:  # incl. non-ASCII URL
                last = exc
            finally:
                conn.close()
        _check_cancelled(cancelled)
        if not part.exists() or part.stat().st_size != expect_size:
            raise TransferError(str(last) if last else "incomplete transfer")
        digest = hashlib.sha256()
        with open(part, "rb") as stream:
            while block := stream.read(CHUNK):
                _check_cancelled(cancelled)
                digest.update(block)
        if digest.hexdigest() != expect_sha:
            raise TransferError("transferred content does not match its hash")
        _check_cancelled(cancelled)
        store.promote_file(part, destination)
        return destination
    except TransferError:
        _discard(part)
        raise
    except OSError as exc:
        _discard(part)
        raise TransferError(str(exc)) from exc
