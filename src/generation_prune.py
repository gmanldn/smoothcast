"""Retention for frozen HLS worker snapshots (``hls-generation-<digest>``)."""
from __future__ import annotations

from contextlib import contextmanager
import os
from pathlib import Path
import re
import secrets
import shutil
import time

import ipc_platform

KEEP_NEWEST = 3
_NAME = re.compile(r"hls-generation-[0-9a-f]{12}")
_PIN_NAME = re.compile(r"(hls-generation-[0-9a-f]{12})\.[0-9a-f]{32}\.pin")
RETENTION_DIR = ".hls-retention"
# Kernel releases these descriptors on exit. Do not release when a cast stops:
# this parent can launch its memoised generation again later.
_parent_pins: dict[tuple[int, Path], int] = {}


@contextmanager
def _retention_guard(cache_root: Path, *, wait: bool = False):
    root = Path(cache_root) / RETENTION_DIR
    root.mkdir(mode=0o700, exist_ok=True)
    if root.is_symlink() or not root.is_dir():
        raise OSError("invalid retention directory")
    ipc_platform.check_private_dir(root, ipc_platform.current_user())
    gate = root / "gate.lock"
    if gate.is_symlink() or (gate.exists() and not gate.is_file()):
        raise OSError("invalid retention lock")
    deadline = time.monotonic() + 0.5
    while True:
        try:
            fd = ipc_platform.acquire_lock(gate)
            break
        except ipc_platform.AlreadyRunning:
            if not wait or time.monotonic() >= deadline:
                raise
            time.sleep(0.025)
    if fd is None:
        raise OSError("retention locking unavailable")
    try:
        yield root
    finally:
        ipc_platform.release_lock(fd)


def pin_snapshot(snapshot: Path, cache_root: Path) -> bool:
    """Protect a selected worker for this parent's remaining lifetime."""
    path = Path(snapshot).absolute()
    cache_root = Path(cache_root).absolute()
    if (path.parent.parent != cache_root or not _NAME.fullmatch(path.parent.name)
            or path.name != "server.py"):
        return False
    key = (os.getpid(), path)
    try:
        if key in _parent_pins:
            # The still-held kernel pin excludes cooperating retirement, so a
            # repeated launch does not need to contend for the retention gate.
            return not path.parent.is_symlink() and not path.is_symlink() and path.is_file()
        with _retention_guard(cache_root, wait=True) as root:
            # The retirement guard closes the gap between existence evidence
            # and publication of the lifetime pin. A vanished generation is
            # not permission to substitute the current checkout.
            if path.parent.is_symlink() or path.is_symlink() or not path.is_file():
                return False
            if key in _parent_pins:
                return True
            # Reap abandoned records even when only one generation exists.
            # Unknown evidence still inhibits retirement, not a new pin.
            _pinned_generations(root)
            pin = root / f"{path.parent.name}.{secrets.token_hex(16)}.pin"
            if pin.exists() or pin.is_symlink():
                return False
            fd = ipc_platform.acquire_lock(pin)
            if fd is None:
                return False
            _parent_pins[key] = fd
            return True
    except (OSError, ipc_platform.AlreadyRunning):
        return False


def _pinned_generations(root: Path) -> set[str] | None:
    """Under the guard, observe pins before scanning child processes."""
    pinned = set()
    try:
        for pin in root.iterdir():
            if pin.name == "gate.lock":
                continue
            match = _PIN_NAME.fullmatch(pin.name)
            if match is None or pin.is_symlink() or not pin.is_file():
                return None
            try:
                fd = ipc_platform.acquire_lock(pin)
            except ipc_platform.AlreadyRunning:
                pinned.add(match[1])
                continue
            if fd is None:
                return None
            ipc_platform.release_lock(fd)
            # No cooperating parent can acquire or create a pin while the
            # guard is held. A stale unlocked record can be reaped.
            pin.unlink()
    except OSError:
        return None
    return pinned


def referenced_generations(proc: Path = Path("/proc")) -> set[str] | None:
    """Observed generation names, or None if process inspection is incomplete."""
    found: set[str] = set()
    try:
        for entry in proc.iterdir():
            if not entry.name.isascii() or not entry.name.isdecimal():
                continue
            try:
                found.update(_NAME.findall(
                    (entry / "cmdline").read_bytes().decode("utf-8", "replace")))
            except (FileNotFoundError, ProcessLookupError):
                # Only a vanished PID is benign. A live PID with unavailable
                # cmdline is not evidence that its generation is unused.
                try:
                    entry.stat()
                except FileNotFoundError:
                    continue
                return None
    except OSError:
        return None
    return found


def _candidates(cache_root: Path, keep: Path | None) -> list[Path]:
    dirs = sorted((d for d in Path(cache_root).iterdir()
                   if _NAME.fullmatch(d.name) and d.is_dir() and not d.is_symlink()),
                  key=lambda d: d.stat().st_mtime, reverse=True)
    protected = {d.name for d in dirs[:KEEP_NEWEST]} | {Path(keep).name if keep else ""}
    return [d for d in dirs if d.name not in protected]


def prune_generations(cache_root: Path, keep: Path | None = None) -> list[str]:
    """Retire only generations with neither a parent pin nor a live child.

    Best effort, never raises; uncertain lock or process evidence prevents
    retirement. Registration and deletion share the same kernel guard.
    """
    removed = []
    try:
        if not _candidates(cache_root, keep):
            return []
        with _retention_guard(cache_root) as root:
            stale = _candidates(cache_root, keep)
            pinned = _pinned_generations(root)
            if pinned is None:
                return []
            # Scan after observing pins: a parent that exited before its pin
            # was probed may have left a live child behind.
            live = referenced_generations()
            if live is None:
                return []
            for d in stale:
                if d.name in pinned or d.name in live:
                    continue
                try:
                    shutil.rmtree(d)
                except OSError:
                    continue
                removed.append(d.name)
    except (OSError, ipc_platform.AlreadyRunning):
        return removed
    return removed
