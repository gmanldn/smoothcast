"""The one place the daemon's local IPC, singleton lock and path rules split by OS (#2007). GTK-free.

POSIX (Linux/macOS): unchanged. A Unix socket in a 0700 directory, peer uid checked
with SO_PEERCRED/LOCAL_PEERCRED, singleton by ``flock``, ``/tmp/smoothcast-<uid>``
fallback.

Windows (UNVERIFIED on a real Windows host; exercised here only with faked
``msvcrt``/``ctypes`` and loopback sockets): there is no ``getuid``, no usable
``st_uid``/mode bits and AF_UNIX is not assumed, so

* the endpoint is a loopback TCP port on 127.0.0.1 (never a LAN interface) chosen by
  the OS, published with a per-start random token in a private endpoint file under
  ``%LOCALAPPDATA%\\<app dir>\\runtime`` (paths.runtime_dir) (user-only through the profile ACL it
  inherits, written atomically like every other private record);
* every connection must present that token first (``hmac.compare_digest``); a local
  process of another user cannot read the file, so it cannot authenticate;
* the singleton is ``msvcrt.locking`` on ``<endpoint>.lock``; Windows drops it when the
  holder dies, the same proof of staleness ``flock`` gives;
* liveness of a published pid uses ``OpenProcess``/``GetExitCodeProcess``. ``os.kill(pid, 0)``
  must never be used there: on Windows it terminates the process.

Everything platform specific is a function here that tests can drive by patching
``is_windows`` and the primitives (``msvcrt``, ``fcntl``, ``_kernel32``).
"""
from __future__ import annotations

import errno
import getpass
import os
import stat
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

try:
    import fcntl
except ImportError:  # Windows
    fcntl = None  # type: ignore[assignment]
msvcrt: Any
try:
    import msvcrt
except ImportError:  # POSIX
    msvcrt = None

MAX_SOCKET_PATH = 100  # AF_UNIX limit is ~104 (macOS) / 108 (Linux) bytes
TOKEN_BYTES = 32
_STILL_ACTIVE = 259
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_ERROR_ACCESS_DENIED = 5
_TH32CS_SNAPPROCESS = 0x2


class AlreadyRunning(RuntimeError):
    """Another live core holds this user's singleton lock."""


def is_windows() -> bool:
    return sys.platform == "win32" or os.name == "nt"


def current_user() -> int | str:
    """Stable per-user identity: the uid on POSIX, the account name where there is none."""
    getuid = getattr(os, "getuid", None)
    if getuid is not None and not is_windows():
        return int(getuid())
    try:
        return getpass.getuser()
    except Exception:  # noqa: BLE001 - getpass raises OSError/KeyError/ImportError when no account is known
        return os.environ.get("USERNAME", "") or "user"


def default_endpoint_path(env: Mapping[str, str] | None = None) -> Path:
    """Where the daemon's endpoint (Unix socket, or the token file on Windows) lives."""
    source: Mapping[str, str] = os.environ if env is None else env
    if is_windows():
        import paths
        base = source.get("LOCALAPPDATA")
        root = Path(base) / paths.APP_DIR / "runtime" if base and os.path.isabs(base) else paths.runtime_dir()
        return root / "core.sock"  # a token file here, not a socket; the name keeps the lock/endpoint siblings stable
    fallback = Path(f"/tmp/smoothcast-{current_user()}") / "smoothcast" / "core.sock"
    runtime = source.get("XDG_RUNTIME_DIR")
    path = Path(runtime) / "smoothcast" / "core.sock" if runtime else fallback
    # A long XDG_RUNTIME_DIR made bind() raise, so fall back to the private /tmp dir.
    return path if len(os.fsencode(path)) <= MAX_SOCKET_PATH else fallback


def check_private_dir(parent: Path, user: int | str) -> None:
    """Refuse a socket/endpoint directory another user could read or replace."""
    if is_windows():
        # No st_uid or mode bits: rely on the inherited per-user profile ACL, and
        # refuse a symlink (is_symlink) or junction (is_junction, Python 3.12+) that could
        # redirect the endpoint elsewhere. UNVERIFIED on a real host.
        is_junction = getattr(parent, "is_junction", lambda: False)
        if parent.is_symlink() or is_junction() or not parent.is_dir():
            raise PermissionError("endpoint directory must be a real directory")
        return
    info = parent.stat()
    if info.st_uid != user or info.st_mode & (stat.S_IRWXG | stat.S_IRWXO):
        raise PermissionError("socket directory must be private to the daemon user")
    # The /tmp/smoothcast-<uid> fallback (always used on macOS) has an intermediate directory
    # that anyone could have pre-created: its owner could rename our private leaf away.
    # Walk up to the first root-owned directory (/tmp, /run/user, /home); every directory
    # below it must be ours and closed to others (group bits are tolerated: umask 002 installs).
    for ancestor in parent.parents:
        above = ancestor.stat()
        if above.st_uid == 0:
            break
        if above.st_uid != user or above.st_mode & stat.S_IWOTH:
            raise PermissionError("a parent of the socket directory belongs to another user or is open to all")


def acquire_lock(path: Path) -> int | None:
    """Exclusive non-blocking lock fd on ``path``; raise AlreadyRunning if another process holds it."""
    if is_windows():
        return _acquire_windows(path)
    if fcntl is None:
        return None
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_CLOEXEC | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        raise AlreadyRunning("smoothcast core is already running for this user") from None
    except OSError:
        os.close(fd)
        raise
    return fd


def _acquire_windows(path: Path) -> int:
    """``msvcrt.locking`` of byte 0; a second handle (even in this process) cannot take it."""
    if msvcrt is None:
        raise OSError(errno.ENOSYS, "msvcrt is unavailable; cannot take the singleton lock")
    flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOINHERIT", 0)
    fd = os.open(path, flags, 0o600)
    try:
        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
    except OSError as exc:
        os.close(fd)
        if exc.errno in (errno.EACCES, errno.EDEADLK, errno.EAGAIN):  # a held byte range
            raise AlreadyRunning("smoothcast core is already running for this user") from None
        raise
    return fd


def release_lock(fd: int | None) -> None:
    """Drop a lock taken by ``acquire_lock`` (closing the handle is what really releases it)."""
    if fd is None:
        return
    if is_windows() and msvcrt is not None:
        try:
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        except OSError:
            pass
    try:
        os.close(fd)
    except OSError:
        pass


def _kernel32():  # pragma: no cover - only a real Windows host reaches this
    import ctypes
    from ctypes import wintypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.OpenProcess.restype = wintypes.HANDLE  # pointer-sized: the default c_int truncates it
    k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k32.GetExitCodeProcess.restype = wintypes.BOOL
    k32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    k32.CloseHandle.restype = wintypes.BOOL
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    return k32


def _last_error() -> int:  # pragma: no cover - only a real Windows host reaches this
    import ctypes
    return int(ctypes.get_last_error())  # type: ignore[attr-defined]


def pid_alive(pid: int) -> bool:
    """Is ``pid`` a running process? Never signals it on Windows."""
    if not is_windows():
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except OSError:  # EPERM: exists, another user's process
            return True
        return True
    try:
        kernel32 = _kernel32()
        handle = kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not handle:
            return _last_error() == _ERROR_ACCESS_DENIED  # denied = exists; invalid parameter = gone
        try:
            import ctypes
            from ctypes import wintypes
            code = wintypes.DWORD()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return True
            return code.value == _STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    except (OSError, AttributeError, ValueError):
        return True  # cannot tell: do not invent a dead owner


def _windows_parents() -> dict[int, int]:  # pragma: no cover - only a real Windows host reaches this
    """Every process's parent, from the system's own list (no psutil, no handle to the process)."""
    import ctypes
    from ctypes import wintypes

    class Entry(ctypes.Structure):
        _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD),
                    ("th32ProcessID", wintypes.DWORD), ("th32DefaultHeapID", ctypes.c_size_t),
                    ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
                    ("th32ParentProcessID", wintypes.DWORD), ("pcPriClassBase", wintypes.LONG),
                    ("dwFlags", wintypes.DWORD), ("szExeFile", wintypes.WCHAR * 260)]

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
    k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    k32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    for call in (k32.Process32FirstW, k32.Process32NextW):
        call.restype = wintypes.BOOL
        call.argtypes = [wintypes.HANDLE, ctypes.POINTER(Entry)]
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    snapshot = k32.CreateToolhelp32Snapshot(_TH32CS_SNAPPROCESS, 0)
    if snapshot in (None, wintypes.HANDLE(-1).value):
        raise OSError(_last_error(), "the process list could not be read")
    try:
        entry, parents = Entry(), {}
        entry.dwSize = ctypes.sizeof(Entry)
        more = k32.Process32FirstW(snapshot, ctypes.byref(entry))
        while more:
            parents[int(entry.th32ProcessID)] = int(entry.th32ParentProcessID)
            more = k32.Process32NextW(snapshot, ctypes.byref(entry))
        return parents
    finally:
        k32.CloseHandle(snapshot)


def started_as(pid: int, started: int) -> bool:
    """Is ``pid`` the process that starting ``started`` gave us?

    On Windows a virtual environment's ``python.exe`` only starts the real Python as its
    child and waits for it, so the program's own pid is not the one ``Popen`` returned.
    """
    if pid == started:
        return True
    if not is_windows():
        return False
    try:
        return _windows_parents().get(pid) == started
    except (OSError, AttributeError, ValueError):
        return False  # unproven
