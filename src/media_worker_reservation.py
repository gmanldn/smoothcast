"""Crash-conservative exclusive local Cast worker reservations (#8269).

This is a cooperating same-profile reservation, not mesh ownership or network
authority. The worker reserves a *trusted discovery UUID* before importing
its engine or sending any receiver command. Use the receipt's worker token
as the isolated media namespace. A crash leaves the reservation in place:
process death alone does not prove the receiver or its helpers are idle.

No automatic stale-marker reclamation, context-manager release or signalling.
Production launch is wired in cast_real_worker; explicit orphan
reconciliation is the caller-verified `reconcile_orphan` below.
"""
from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import stat
import threading
from typing import Callable
import uuid

import cache_privacy
import ipc_platform
import paths
import store


class TargetReserved(RuntimeError):
    """A live or unresolved previous reservation exists."""


@dataclass(frozen=True)
class Receipt:
    target: str
    worker: str
    pid: int

    def encode(self) -> bytes:
        return json.dumps({"schema": 1, "target": self.target,
                           "worker": self.worker, "pid": self.pid},
                          sort_keys=True, separators=(",", ":")).encode("ascii") + b"\n"


def canonical_cast_uuid(value: str) -> str:
    """Accept UUID aliases, never endpoints, names or caller-supplied paths."""
    if not isinstance(value, str) or len(value) not in (32, 36):
        raise ValueError("trusted Cast UUID required")
    parsed = uuid.UUID(value)
    if parsed.int == 0:
        raise ValueError("trusted Cast UUID required")
    return parsed.hex


def _private_root(root: Path) -> None:
    if root.is_symlink() or getattr(root, "is_junction", lambda: False)():
        raise PermissionError("reservation directory must not be redirected")
    cache_privacy.ensure_private_directory(root)
    ipc_platform.check_private_dir(root, ipc_platform.current_user())


class Reservation:
    """Only the original claiming process can retire this exact reservation."""

    def __init__(self, path: Path, receipt: Receipt):
        self._path = path
        self.receipt = receipt
        self._lock = threading.Lock()
        self._retired = False

    def _matches(self) -> bool:
        try:
            info = self._path.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                return False
            if info.st_size != len(self.receipt.encode()):
                return False
            with self._path.open("rb") as handle:
                current = os.fstat(handle.fileno())
                return ((current.st_dev, current.st_ino) == (info.st_dev, info.st_ino)
                        and handle.read(512) == self.receipt.encode())
        except OSError:
            return False

    def is_current(self) -> bool:
        """Local receipt still belongs to this process; not receiver evidence."""
        with self._lock:
            return (not self._retired and os.getpid() == self.receipt.pid
                    and self._matches())

    def retire_after_verified_idle(self, verify: Callable[[Receipt], bool]) -> bool:
        """Release only after caller proves receiver and all owned helpers safe.

        The verifier must exclude concurrent dispatch and prove physical
        receiver idle/foreign and retirement of every owned helper. A
        missing/failed verifier or changed record is never permission to
        release. No automatic recovery of another process's reservation.
        """
        with self._lock:
            if self._retired or os.getpid() != self.receipt.pid or not self._matches():
                return False
            if verify(self.receipt) is not True or not self._matches():
                return False
            self._path.unlink()
            self._retired = True
            return True


def reserve_cast_target(target_uuid: str, *, root: Path | None = None) -> Reservation:
    """Publish an exclusive durable reservation before any physical effect.

    Atomic exclusive create, not check-then-write. Even a malformed or
    incomplete previous marker blocks takeover. Never unlink on collision.
    """
    target = canonical_cast_uuid(target_uuid)
    root = root if root is not None else paths.state_dir() / "media-reservations"
    _private_root(root)
    path = root / ("cast-" + target + ".json")
    receipt = Receipt(target, uuid.uuid4().hex, os.getpid())
    try:
        store.create_exclusive(path, receipt.encode(), durable=True, mode=0o600)
    except FileExistsError as exc:
        raise TargetReserved("Cast target has an unresolved reservation") from exc
    return Reservation(path, receipt)


def reconcile_orphan(target_uuid: str, verify: Callable[[Receipt], bool], *,
                     root: Path | None = None) -> bool:
    """Explicitly retire a dead worker's reservation, only on caller proof.

    The verifier receives the exact on-disk receipt and must prove the
    receiver is idle/foreign and every helper of that worker is retired.
    Malformed, foreign-type, own-process or changed records, and any verifier
    result other than True, leave the reservation untouched.
    """
    target = canonical_cast_uuid(target_uuid)
    root = root if root is not None else paths.state_dir() / "media-reservations"
    _private_root(root)
    path = root / ("cast-" + target + ".json")
    try:
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            return False
        with path.open("rb") as handle:
            current = os.fstat(handle.fileno())
            raw = handle.read(512)
        data = json.loads(raw)
        receipt = Receipt(data["target"], data["worker"], data["pid"])
        if ((current.st_dev, current.st_ino) != (info.st_dev, info.st_ino)
                or receipt.target != target or receipt.encode() != raw
                or receipt.pid == os.getpid()):
            return False
        if verify(receipt) is not True:
            return False
        after = path.lstat()
        if (after.st_dev, after.st_ino) != (info.st_dev, info.st_ino) or path.read_bytes() != raw:
            return False
        path.unlink()
        return True
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        return False
