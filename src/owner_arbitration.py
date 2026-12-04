"""Single-owner arbitration between the sc-core daemon and the GTK app (#2007). GTK-free.

Exactly one process may own the user's receivers: the windowless daemon or the
GTK app, never both. Each side holds its own kernel ``flock`` (dropped when the
holder dies, so a crash never leaves a stale owner) and then probes the other
side's lock, refusing when it is held:

* the daemon holds ``core.sock.lock`` (taken by ``LocalApiServer.start``) and then
  asks ``gtk_owns``;
* the GTK app holds ``gtk.lock`` and then asks ``core_owns``.

Those two locks live in the runtime dir, so they cannot see an owner started
with another ``XDG_RUNTIME_DIR`` (an SSH session, a ``/tmp`` fallback) for the
same profile. The receivers and the saved queue belong to the profile, so each
side also takes ``owner.lock`` in the config dir (``claim_owner``): the daemon
at start, the GTK app in ``claim_gtk``. A daemon that finds it held stays up
without a receiver or the profile's checkpoint and refuses playback honestly.

Because each side takes its own lock before probing, a simultaneous start makes
at most both refuse; it can never make both proceed. Ownership is never shared.
Where ``fcntl`` is missing (Windows) the probes report free, as the core lock does.
"""
from __future__ import annotations

import os
import sys
from collections.abc import Mapping
from pathlib import Path

import paths
from local_api_guard import AlreadyRunning, _acquire_lock

MAX_SOCKET_PATH = 100
GTK_LOCK_NAME = "gtk.lock"
OWNER_LOCK_NAME = "owner.lock"
_held: list[int] = []  # GTK-side lock fds, kept open for the life of the process


def socket_path(env: Mapping[str, str] | None = None) -> Path:
    source: Mapping[str, str] = os.environ if env is None else env
    fallback = Path(f"/tmp/smoothcast-{os.getuid()}") / "smoothcast" / "core.sock"
    runtime = source.get("XDG_RUNTIME_DIR")
    path = Path(runtime) / "smoothcast" / "core.sock" if runtime else fallback
    # AF_UNIX paths are limited (~104 bytes on macOS, 108 on Linux): a long
    # XDG_RUNTIME_DIR made bind() raise, so fall back to the private /tmp dir.
    return path if len(os.fsencode(path)) <= MAX_SOCKET_PATH else fallback


def core_lock_path(sock: Path | None = None) -> Path:
    path = sock or socket_path()
    return path.with_name(path.name + ".lock")


def gtk_lock_path(sock: Path | None = None) -> Path:
    return (sock or socket_path()).with_name(GTK_LOCK_NAME)


def owner_lock_path(config: Path | None = None) -> Path:
    """Per-profile receiver-owner lock, keyed on the config dir, not the runtime dir."""
    return (config or paths.config_dir()) / OWNER_LOCK_NAME


def claim_owner(config: Path | None = None) -> int | None:
    """Take the profile's owner lock; raise AlreadyRunning while another process owns it.

    Returns the fd to keep open for as long as this process owns receivers (close it
    with ``release``), or None where no lock can be taken (no ``fcntl``, or the
    config dir is unwritable: reported, and the runtime-dir locks still guard).
    """
    path = owner_lock_path(config)
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        return _acquire_lock(path)  # AlreadyRunning (not an OSError) propagates
    except OSError as exc:
        print(f"smoothcast: cannot take the owner lock {path}: {exc}", file=sys.stderr)
        return None


def release(fd: int | None) -> None:
    if fd is not None:
        os.close(fd)


def _held_by_other(path: Path) -> bool:
    """True when another live process holds ``path``; a free lock is released at once."""
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = _acquire_lock(path)
    except AlreadyRunning:
        return True
    except OSError:
        return False  # cannot probe: do not invent an owner (the real lock still guards)
    if fd is not None:
        os.close(fd)
    return False


def gtk_owns(sock: Path | None = None) -> bool:
    """Daemon side, after taking the core lock: is a GTK app live for this user?"""
    return _held_by_other(gtk_lock_path(sock))


def core_owns(sock: Path | None = None) -> bool:
    """GTK side, after taking the GTK lock: is a daemon live for this user?"""
    return _held_by_other(core_lock_path(sock))


def claim_gtk(sock: Path | None = None, config: Path | None = None) -> bool:
    """Take the GTK lock for this process, then refuse (False) if a daemon is live
    or another process (any runtime dir) owns this profile's receivers.

    A busy GTK lock means another GTK instance is primary, which GApplication
    forwards to and which holds the owner lock, so only the daemon probe can
    refuse. A refusal releases nothing that another GTK holds and keeps nothing
    for this process.
    """
    path = gtk_lock_path(sock)
    fd: int | None = None
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = _acquire_lock(path)
    except AlreadyRunning:
        pass
    except OSError:
        pass
    if core_owns(sock):
        release(fd)
        return False
    if fd is not None:
        try:
            owner_fd = claim_owner(config)
        except AlreadyRunning:
            release(fd)
            return False
        _held.append(fd)
        if owner_fd is not None:
            _held.append(owner_fd)
    return True


REFUSE_GTK = ("smoothcast core or another SmoothCast app already owns this user's receivers; "
              "stop it before opening the app")
REFUSE_CORE = "the SmoothCast app is already running for this user; close it before starting the core"
REFUSE_OWNER = ("another SmoothCast process owns this profile's receivers and queue; this core "
                "attaches no receiver and saves nothing; restart it once that process has exited")
