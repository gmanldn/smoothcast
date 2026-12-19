"""Offline, fail-closed staging of one candidate source generation (#580).

Only a caller that independently authenticates an exact-channel manifest may use
this primitive. It never selects, installs, activates or deletes a generation.
No network, subprocess, GTK, pip, current/previous mutation or user-data access.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import tempfile
import time
import unicodedata

MAX_FILES = 100_000
MAX_MANIFEST_BYTES = 16 << 20
MAX_FILE_BYTES = 1 << 30
MAX_TOTAL_BYTES = 4 << 30
BUFFER = 1 << 20
BUILD_MARKER = "src/.smoothcast-build"
_COMMIT = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z")
_DISPLAY_DATE = re.compile(r"\d{4}-\d{2}-\d{2} \d{4}(?:\d{2})?\Z")
_HASH = re.compile(r"[0-9a-f]{64}\Z")


class StageError(ValueError):
    """Candidate is not safe or complete; existing installation is unchanged."""


def _directory(path: Path) -> None:
    if path.is_symlink():
        raise StageError("Refusing a linked release directory")
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not path.is_dir() or path.is_symlink():
        raise StageError("Release directory is not a private directory")
    if os.name != "nt":
        info = path.stat()
        if info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise StageError("Release directory must be owned and private")


def _safe_name(name: object) -> str:
    if not isinstance(name, str) or not 0 < len(name) <= 512:
        raise StageError("Invalid manifest path")
    if any(c in name for c in ("\\", ":", "\x00")):
        raise StageError("Non-portable manifest path")
    # APFS/HFS+ may treat canonically equivalent Unicode spellings as one
    # filename. Enforce the archive reader's portable NFC rule here too, since
    # callers can supply manifests to this staging primitive directly.
    if unicodedata.normalize("NFC", name) != name:
        raise StageError("Manifest path is not NFC-normalised")
    path = PurePosixPath(name)
    if (path.is_absolute() or not path.parts or any(p in ("", ".", "..") for p in name.split("/"))
            or "/".join(path.parts) != name):
        raise StageError("Unsafe manifest path")
    for part in path.parts:
        # Win32 aliases trailing dots/spaces and treats these device names
        # as special even with an extension. Reject them on every platform.
        stem = part.split(".", 1)[0].rstrip(" ").upper()
        if (part.endswith((".", " ")) or any(ord(ch) < 32 or ch in '<>"|?*' for ch in part)
                or stem in {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"}
                or re.fullmatch(r"(?:COM|LPT)[1-9¹²³]", stem)):
            raise StageError("Non-portable manifest path")
    return name


def _manifest(entries: object) -> list[tuple[str, int, str]]:
    if not isinstance(entries, dict) or not 0 < len(entries) <= MAX_FILES:
        raise StageError("Empty or oversized generation manifest")
    planned: list[tuple[str, int, str]] = []
    names: set[str] = set()
    components: dict[str, str] = {}
    directories: set[str] = set()
    total = 0
    for raw_name, attributes in entries.items():
        name = _safe_name(raw_name)
        # Windows and portable macOS filesystems may be case-insensitive.
        folded = name.casefold()
        if folded in names:
            raise StageError("Duplicate or case-colliding manifest paths")
        if folded in directories:
            raise StageError("Manifest file collides with a directory")
        names.add(folded)
        parts = name.split("/")
        for i in range(1, len(parts) + 1):
            prefix = "/".join(parts[:i])
            if i < len(parts):
                directory = prefix.casefold()
                if directory in names:
                    raise StageError("Manifest file collides with a directory")
                directories.add(directory)
            prior = components.setdefault(prefix.casefold(), prefix)
            if prior != prefix:
                raise StageError("Directory names collide by case")
        if folded.split("/", 1)[0] == "stage-manifest.json":
            raise StageError("Candidate uses reserved stage manifest path")
        if not isinstance(attributes, dict):
            raise StageError("Invalid file metadata")
        size, digest = attributes.get("size"), attributes.get("sha256")
        if type(size) is not int or not 0 <= size <= MAX_FILE_BYTES:
            raise StageError("Invalid file size")
        if not isinstance(digest, str) or not _HASH.fullmatch(digest):
            raise StageError("Invalid SHA-256 digest")
        total += size
        if total > MAX_TOTAL_BYTES:
            raise StageError("Generation exceeds staging byte budget")
        planned.append((name, size, digest))
    return sorted(planned)


def _open_source_file(source: Path, *, single_link: bool = True) -> int:
    """Open one ordinary source file without following its final link.

    POSIX uses ``O_NOFOLLOW``. Windows opens the reparse point itself and
    inspects the resulting handle before transferring it to a CRT descriptor;
    path-only checks are not enough for an archive or checkout that can change
    between validation and open.
    """
    if os.name != "nt":
        flags = os.O_RDONLY | os.O_NOFOLLOW | getattr(os, "O_NONBLOCK", 0)
        return os.open(source, flags)

    import ctypes
    import msvcrt
    from ctypes import wintypes

    class _ByHandleFileInformation(ctypes.Structure):
        _fields_ = [
            ("attributes", wintypes.DWORD),
            ("creation_time_low", wintypes.DWORD), ("creation_time_high", wintypes.DWORD),
            ("access_time_low", wintypes.DWORD), ("access_time_high", wintypes.DWORD),
            ("write_time_low", wintypes.DWORD), ("write_time_high", wintypes.DWORD),
            ("volume_serial", wintypes.DWORD), ("size_high", wintypes.DWORD),
            ("size_low", wintypes.DWORD), ("links", wintypes.DWORD),
            ("file_index_high", wintypes.DWORD), ("file_index_low", wintypes.DWORD),
        ]

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    create_file = kernel32.CreateFileW
    create_file.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                            wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD,
                            wintypes.HANDLE)
    create_file.restype = wintypes.HANDLE
    close_handle = kernel32.CloseHandle
    close_handle.argtypes = (wintypes.HANDLE,)
    close_handle.restype = wintypes.BOOL
    handle = create_file(str(source), 0x80000000, 0x1, None, 3,
                         0x00200000 | 0x08000000, None)  # OPEN_REPARSE_POINT | SEQUENTIAL_SCAN
    invalid = ctypes.c_void_p(-1).value
    if handle == invalid:
        error = ctypes.get_last_error()
        raise ctypes.WinError(error)

    try:
        information = _ByHandleFileInformation()
        get_information = kernel32.GetFileInformationByHandle
        get_information.argtypes = (wintypes.HANDLE,
                                    ctypes.POINTER(_ByHandleFileInformation))
        get_information.restype = wintypes.BOOL
        if not get_information(handle, ctypes.byref(information)):
            error = ctypes.get_last_error()
            raise ctypes.WinError(error)
        if information.attributes & 0x400 or (single_link and information.links != 1):
            raise StageError("Source is a reparse point or hard link")
        return msvcrt.open_osfhandle(int(handle), os.O_RDONLY | getattr(os, "O_BINARY", 0))
    except BaseException:
        close_handle(handle)
        raise


def _copy_one(source: Path, dest: Path, size: int, digest: str) -> None:
    # Validate every parent component before opening a source path. On Windows,
    # lstat exposes junction/reparse attributes as well as symbolic links.
    for parent in (source, *source.parents):
        try:
            linked = parent.is_symlink()
            if os.name == "nt":
                linked = linked or bool(parent.lstat().st_file_attributes & 0x400)
        except OSError as exc:
            raise StageError("Cannot safely inspect candidate path") from exc
        if linked:
            raise StageError("Source contains a symbolic-link component")
    # A FIFO can block in open() before fstat can reject it. Regular files
    # ignore O_NONBLOCK, so POSIX validates the descriptor without waiting.
    try:
        fd = _open_source_file(source)
        with os.fdopen(fd, "rb") as reader:
            info = os.fstat(reader.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise StageError("Source is not an ordinary private file")
            dest.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            calculated = hashlib.sha256()
            read = 0
            with dest.open("xb") as writer:
                while True:
                    block = reader.read(min(BUFFER, size + 1 - read))
                    if not block:
                        break
                    read += len(block)
                    if read > size:
                        raise StageError("Source grew beyond declared size")
                    calculated.update(block)
                    writer.write(block)
                if os.name != "nt":
                    os.fchmod(writer.fileno(), 0o700 if info.st_mode & 0o100 else 0o600)
                writer.flush()
                os.fsync(writer.fileno())
            if read != size or not hmac.compare_digest(calculated.hexdigest(), digest):
                raise StageError("Candidate file changed or failed SHA-256 verification")
    except OSError as exc:
        raise StageError(f"Cannot stage candidate file: {exc.strerror or type(exc).__name__}") from exc


def _sync_dir(path: Path) -> None:
    if os.name == "nt":
        return  # Windows durable directory publication needs native qualification.
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


ABANDONED_STAGING_AGE_S = 3600.0


def _sweep_abandoned_staging(releases: Path, now: float | None = None) -> None:
    """Remove ``.staging-*`` scratch left by a killed or power-lost stage (never a recent one).

    A stamp far in the future is as untrustworthy as an old one. Best effort: published
    releases never match the prefix, and a sweep failure never blocks staging.
    """
    now = time.time() if now is None else now
    try:
        entries = list(releases.glob(".staging-*"))
    except OSError:
        return
    for entry in entries:
        try:
            info = entry.lstat()
            if not stat.S_ISDIR(info.st_mode) or abs(now - info.st_mtime) <= ABANDONED_STAGING_AGE_S:
                continue
        except OSError:
            continue
        shutil.rmtree(entry, ignore_errors=True)


def stage_local_snapshot(root: Path, source: Path, commit: str, entries: object,
                         commit_date: str | None = None) -> Path:
    """Stage a locally supplied candidate; NEVER switch the active generation.

    The manifest/signature trust decision belongs to the future downloader.
    The returned path is a checksum-verified, non-activated release directory.
    ``commit_date`` ("YYYY-MM-DD HHMMSS", legacy HHMM accepted) is recorded beside the SHA so the running
    app can show the commit time; anything malformed is dropped, never invented.
    """
    # Require a race-resistant final-component open on every platform.
    if os.name != "nt" and not hasattr(os, "O_NOFOLLOW"):
        raise StageError("Secure source staging requires no-follow file handles")
    if not isinstance(commit, str) or not _COMMIT.fullmatch(commit):
        raise StageError("Candidate commit must be an immutable lowercase SHA")
    planned = _manifest(entries)  # Reject unsafe names before any source I/O.
    stamp = commit_date if isinstance(commit_date, str) and _DISPLAY_DATE.fullmatch(commit_date) else None
    marker = (commit + "\n" + (stamp + "\n" if stamp else "")).encode("ascii")
    marker_entry = (len(marker), hashlib.sha256(marker).hexdigest())
    # Older Windows archive writers translated LF to CRLF. Accept only the
    # exact same SHA/date encoded with those line endings, then regenerate
    # the canonical LF marker. Every other supplied marker remains forbidden.
    legacy_marker = marker.replace(b"\n", b"\r\n")
    legacy_entry = (len(legacy_marker), hashlib.sha256(legacy_marker).hexdigest())
    planned = [item for item in planned
               if not (item[0] == BUILD_MARKER and item[1:] in (marker_entry, legacy_entry))]
    for name, _size, _digest in planned:
        folded = name.casefold()
        if (folded == BUILD_MARKER or folded.startswith(BUILD_MARKER + "/")
                or BUILD_MARKER.startswith(folded + "/")
                or (folded.startswith("src/") and not name.startswith("src/"))):
            raise StageError("Candidate conflicts with the reserved build marker")
    byte_count = sum(size for _name, size, _digest in planned)
    if len(planned) + 1 > MAX_FILES:
        raise StageError("Build marker makes an oversized generation manifest")
    if byte_count + len(marker) > MAX_TOTAL_BYTES:
        raise StageError("Generation exceeds staging byte budget including build marker")
    payload = {name: {"size": size, "sha256": digest}
               for name, size, digest in planned}
    payload[BUILD_MARKER] = {"size": len(marker),
                             "sha256": hashlib.sha256(marker).hexdigest()}
    manifest = json.dumps({"commit": commit, "files": payload}, sort_keys=True).encode("ascii")
    if len(manifest) > MAX_MANIFEST_BYTES:
        raise StageError("Generation manifest exceeds activation size limit")
    root, source = Path(root), Path(source)
    if root.is_symlink() or source.is_symlink():
        raise StageError("Refusing a linked root/source")
    # Canonicalise benign platform aliases such as macOS /tmp -> /private/tmp.
    root, source = root.resolve(), source.resolve()
    if root == source or root in source.parents:
        raise StageError("Cannot stage from within the installation")
    releases = root / "releases"
    _directory(root)
    _directory(releases)
    _sweep_abandoned_staging(releases)
    target = releases / commit
    if target.exists() or target.is_symlink():
        raise StageError("Generation already exists; never overwrite a verified release")
    if shutil.disk_usage(releases).free < (byte_count + len(marker) + len(manifest)) * 2:
        raise StageError("Insufficient free space to stage and preserve rollback")
    temporary = Path(tempfile.mkdtemp(prefix=".staging-", dir=releases))
    published = False
    try:
        for name, size, digest in planned:
            _copy_one(source.joinpath(*name.split("/")),
                      temporary.joinpath(*name.split("/")), size, digest)
        # Record the generation identity that src/version.py reads on launch.
        marker_path = temporary / BUILD_MARKER
        marker_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        # The build marker is part of the verified generation, not just
        # metadata. Flush its bytes before publishing the release directory.
        with os.fdopen(os.open(marker_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL
                                    | getattr(os, "O_BINARY", 0), 0o600), "wb") as output:
            output.write(marker)
            output.flush()
            os.fsync(output.fileno())
        manifest_file = temporary / "stage-manifest.json"
        with manifest_file.open("xb") as output:
            output.write(manifest)
            output.flush()
            os.fsync(output.fileno())
        if os.name != "nt":
            manifest_file.chmod(0o600)
        for directory in sorted((p for p in temporary.rglob("*") if p.is_dir()),
                                key=lambda p: len(p.parts), reverse=True):
            _sync_dir(directory)
        _sync_dir(temporary)
        if target.exists() or target.is_symlink():
            raise StageError("Generation appeared during staging")
        temporary.rename(target)
        published = True
        _sync_dir(releases)
        return target
    except BaseException:
        # A failed parent-directory sync must not leave an apparently staged
        # generation whose durable publication is uncertain.
        if published:
            shutil.rmtree(target, ignore_errors=True)
        shutil.rmtree(temporary, ignore_errors=True)
        raise
