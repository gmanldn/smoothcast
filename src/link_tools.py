"""The programs a magnet download needs on Linux: the system's, or our own pinned copies (#9905).

Packages get them from the distribution. A source install that lacks ``aria2c``, ``slirp4netns`` or
``bwrap`` fetches ours once from one exact commit of this repository (docs/LINK_TOOLS.md) and refuses
anything but the size and SHA-256 in ``scripts/link_tools.json``. One copy per version is kept outside
the installation, so updates and rollbacks share it. Starts no program.
"""
from __future__ import annotations

from collections.abc import Callable, Iterator
import contextlib
import errno
import hashlib
import http.client
import json
import lzma
import os
from pathlib import Path
import platform
import shutil
import stat
import sys
import threading
import time
from urllib.parse import urlsplit

import error_log
import frozen_runtime
import paths
import store

LIST = Path(__file__).resolve().parent.parent / "scripts" / "link_tools.json"
SOURCE = "https://raw.githubusercontent.com/gmanldn/smoothcast/{commit}/{machine}/{name}.xz"
OWN = ("aria2c", "slirp4netns", "bwrap")
# Ours comes first here, and the system's is used only where ours cannot be fetched.
OURS_FIRST = ("slirp4netns",)
PACKAGES = {"aria2c": "aria2", "bwrap": "bubblewrap", "unshare": "util-linux", "slirp4netns": "slirp4netns",
            "nft": "nftables", "ip": "iproute2"}
# Debian keeps nft here, outside a desktop user's and a user service's PATH.
ADMIN_DIRS = ("/usr/sbin", "/sbin")
MACHINES = {"x86_64": "x86_64", "amd64": "x86_64", "aarch64": "aarch64", "arm64": "aarch64"}
SPARE_DISK = 200 * 1024 * 1024  # left free for playback
FETCH_SECONDS = 600.0
_CHUNK = 64 * 1024
_checked: dict[str, tuple] = {}  # path -> the file facts under which its SHA-256 was right
_fetching = threading.Lock()
_not_fetched: set[str] = set()  # ours was asked for since the start and did not come


class FetchError(RuntimeError):
    """Nothing was kept. The text is one plain sentence for the host."""


def user_id() -> int:
    """Linux only, as everything that asks for it."""
    return os.geteuid()


def _list() -> dict:
    try:
        listed = json.loads(LIST.read_text(encoding="utf-8"))
        return listed if isinstance(listed, dict) else {}
    except (OSError, ValueError, RecursionError):
        return {}


def _row(name: str) -> dict:
    """What our copy of *name* must be here; empty where there is none."""
    if name not in OWN or frozen_runtime.is_frozen() or not sys.platform.startswith("linux"):
        return {}
    machine = MACHINES.get(platform.machine().lower(), "")
    row = _list().get("programs", {}).get(machine, {}).get(name)
    return {**row, "machine": machine} if isinstance(row, dict) else {}


def root() -> Path:
    return paths.data_dir() / "link-tools"


def _place(name: str, row: dict) -> Path:
    return root() / f"{name}-{row['version']}-{row['sha256'][:16]}" / name


def in_folders(name: str, folders) -> str | None:
    for folder in folders:
        path = Path(folder) / name
        if path.is_file() and os.access(path, os.X_OK):
            return str(path)
    return None


def system(name: str) -> str | None:
    return shutil.which(name) or in_folders(name, ADMIN_DIRS)


def own(name: str) -> str | None:
    """Our copy, when it is there and is still exactly the pinned file."""
    row = _row(name)
    if not row:
        return None
    path = _place(name, row)
    try:
        info = path.lstat()
        facts = (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns, row["sha256"])
        if not stat.S_ISREG(info.st_mode) or info.st_uid != user_id() or info.st_mode & 0o022:
            return None
        if _checked.get(str(path)) != facts:
            if info.st_size != row["size"] or hashlib.sha256(path.read_bytes()).hexdigest() != row["sha256"]:
                return None
            _checked[str(path)] = facts
    except OSError:
        return None
    return str(path)


def find(name: str) -> str | None:
    """The system's program first, so the distribution's security fixes count; but see ``OURS_FIRST``."""
    return (own(name) or system(name)) if name in OURS_FIRST else (system(name) or own(name))


def offered(name: str) -> bool:
    """Whether this computer can fetch our copy of *name*."""
    return bool(_row(name))


def to_fetch(names=OWN) -> list[str]:
    """Programs that only a download of our own copy can bring."""
    return [name for name in names if not find(name) and offered(name)]


def to_prefer() -> list[str]:
    """Programs for which the system's copy would do, but ours comes first and is not here."""
    return [name for name in OURS_FIRST if offered(name) and not own(name) and system(name)]


def awaited() -> bool:
    """Whether a new worker should wait for our copy rather than start with the system's."""
    return any(name not in _not_fetched for name in to_prefer())


def missing(names=tuple(PACKAGES)) -> list[str]:
    """Programs that neither the system nor our own copies can bring."""
    return [name for name in names if not find(name) and not offered(name)]


def own_words(*names: str) -> list[str]:
    """How the launcher is told about our copies; empty where the system has its own."""
    words = []
    for name in names:
        path = own(name) if name in OURS_FIRST or not system(name) else None
        if path:
            words += ["--own", f"{name}={_row(name)['sha256']}={path}"]
    return words


@contextlib.contextmanager
def _open(url: str, timeout: float) -> Iterator[http.client.HTTPResponse]:
    """Over the catalogue's connection: public addresses only, checked and pinned, no proxy, no redirect."""
    from catalogue_https import _PinnedHTTPS
    parts = urlsplit(url)
    connection = _PinnedHTTPS(parts.hostname, time.monotonic() + FETCH_SECONDS, lambda: False)
    try:
        connection.connect()
        connection.sock.settimeout(timeout)
        connection.request("GET", parts.path, headers={"User-Agent": "SmoothCast", "Connection": "close"})
        reply = connection.getresponse()
        if reply.status != 200:
            raise OSError(f"the server answered {reply.status}")
        yield reply
    finally:
        connection.close()


def _download(url: str, size: int, cancelled: Callable[[], bool], opener) -> bytes:
    end, parts, got = time.monotonic() + FETCH_SECONDS, [], 0
    with opener(url, 30.0) as reply:
        while got <= size:
            if cancelled():
                raise FetchError("The download was stopped.")
            if time.monotonic() > end:
                raise FetchError("The download took too long.")
            part = reply.read(min(_CHUNK, size + 1 - got))
            if not part:
                break
            parts.append(part)
            got += len(part)
    return b"".join(parts)


def _unwritable(exc: OSError) -> FetchError:
    """The host reads no path, because it holds the account's name; the log on this computer has it."""
    error_log.log(f"Download tools folder {root()} cannot be used: {exc}", code="cast.backend_failure")
    return FetchError("SmoothCast cannot write to its data folder on this computer. Check its permissions and the disk.")


def _make_room(place: Path, size: int) -> None:
    try:
        place.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        free = shutil.disk_usage(place.parent).free
    except OSError as exc:
        raise _unwritable(exc) from exc
    if free < SPARE_DISK + size:
        raise FetchError("There is too little free disk space for the download tools.")


def _keep(name: str, place: Path, content: bytes) -> None:
    """A whole file or nothing. Another SmoothCast may do the same at the same moment: both write the same bytes."""
    try:
        store.replace_bytes(place, content, mode=0o500)
    except OSError as exc:
        if exc.errno in (errno.ENOSPC, errno.EDQUOT):
            raise FetchError(f"SmoothCast could not save {name}. Check the free disk space.") from exc
        raise _unwritable(exc) from exc


def fetch(name: str, *, cancelled: Callable[[], bool] = lambda: False, opener=None) -> str:
    """Download, check and keep our copy of *name*. Half a file or a wrong one is never visible."""
    with _fetching:
        row = _row(name)
        if not row:
            raise FetchError(f"SmoothCast has no {name} for this computer.")
        if found := own(name):
            return found
        place = _place(name, row)
        _make_room(place, row["size"])
        try:
            packed = _download(SOURCE.format(commit=_list()["commit"], machine=row["machine"], name=name),
                               row["packed_size"], cancelled, opener or _open)
            if len(packed) != row["packed_size"] or hashlib.sha256(packed).hexdigest() != row["packed_sha256"]:
                raise FetchError(f"The download of {name} was not the expected file.")
            content = lzma.LZMADecompressor().decompress(packed, max_length=row["size"] + 1)
            if len(content) != row["size"] or hashlib.sha256(content).hexdigest() != row["sha256"]:
                raise FetchError(f"The download of {name} was not the expected file.")
            _keep(name, place, content)
        except (OSError, http.client.HTTPException, lzma.LZMAError, KeyError) as exc:
            raise FetchError(f"SmoothCast could not download {name}. Check the internet connection.") from exc
        found = own(name)
        if not found:
            raise FetchError(f"SmoothCast could not keep {name} on this computer's disk.")
        return found


def fetch_missing(names=OWN, cancelled: Callable[[], bool] = lambda: False) -> None:
    for name in to_fetch(names):
        fetch(name, cancelled=cancelled)
    if set(names) & set(OURS_FIRST):
        fetch_preferred(cancelled)


def fetch_preferred(cancelled: Callable[[], bool] = lambda: False) -> bool:
    """Bring ours where it comes first. False when the system's copy has to do for now."""
    for name in to_prefer():
        try:
            fetch(name, cancelled=cancelled)
        except FetchError as exc:
            if not cancelled():
                _not_fetched.add(name)
                error_log.log(f"The system's {name} is used for now: {exc}", code="cast.backend_failure")
            return False
    return True


def prune() -> None:
    """Keep each program's current version and the one before it, which a rollback would use."""
    for name in OWN:
        row = _row(name)
        if not row or not own(name):
            continue
        current = _place(name, row).parent
        try:
            old = sorted((folder for folder in root().iterdir() if folder.name.startswith(name + "-")
                          and folder != current and folder.is_dir() and not folder.is_symlink()),
                         key=lambda folder: folder.stat().st_mtime, reverse=True)
        except OSError:
            continue
        for folder in old[1:]:
            shutil.rmtree(folder, ignore_errors=True)
