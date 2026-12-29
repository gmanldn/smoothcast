"""Opt-in, bounded-memory media index; no GTK, network or automatic scanning.

Each file's SHA-256 is streamed, only changed files are rehashed, and index
pruning occurs only after a complete, error-free scan of the selected root.
"""
from __future__ import annotations

import argparse
import contextlib
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import stat
import subprocess
import sys
import threading
import uuid
import media_probe_runner
import media_tools
import paths
import sqlite_busy

EXTENSIONS = frozenset({".mp4", ".mkv", ".mov", ".avi", ".webm", ".m4v", ".ts", ".mpeg", ".mpg", ".wmv"})
CHUNK = 1024 * 1024
MAX_PROBE_BYTES = 256 * 1024
DEFAULT_DB = paths.legacy_cache_dir() / "library.sqlite3"


class IndexError(RuntimeError):
    """An index input cannot be safely processed."""


def _db_text(value: object) -> str:
    """Text sqlite can bind: valid names unchanged, lone surrogates escaped.

    Non-UTF-8 filenames decode with surrogateescape and cannot be bound. Such
    names get a reversible, injective escape (U+FDD0 marker, backslashes
    doubled, each surrogate as \\uXXXX), so distinct names never collide.
    """
    text = str(value)
    try:
        text.encode("utf-8")
        return text
    except UnicodeEncodeError:
        return "\ufdd0" + "".join(
            f"\\u{ord(c):04x}" if 0xD800 <= ord(c) <= 0xDFFF
            else "\\\\" if c == "\\" else c for c in text)


def _sqlite_file_id(value: int) -> int | str:
    """Store full Windows 64/128-bit file IDs without SQLite integer overflow.

    SQLite INTEGER is signed 64-bit, whereas Windows volume serials and inode
    numbers can be unsigned 64/128-bit. Prefix only out-of-range values with
    'u:' so INTEGER affinity cannot silently round or truncate them. Existing
    POSIX numeric IDs stay compatible with previously created indexes.
    """
    return value if -(1 << 63) <= value < (1 << 63) else f"u:{value}"


def _db_open(db: Path) -> sqlite3.Connection:
    # Local media paths and fingerprints are private. Never leave new cache
    # files world-readable under a permissive umask or follow a cache symlink.
    db.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if db.is_symlink():
        raise IndexError("Refusing a symbolic link as the library database")
    flags = os.O_RDWR | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(db, flags | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        fd = os.open(db, flags | getattr(os, "O_NONBLOCK", 0))
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise IndexError("Library database must be a regular file")
        if os.name == "posix":
            os.fchmod(fd, 0o600)
    finally:
        os.close(fd)
    connection = sqlite_busy.connect_bounded(db, "background")
    try:
        _db_schema(connection)
    except BaseException:  # noqa: BLE001 - close the connection then re-raise
        connection.close()
        raise
    return connection


def _db_schema(connection: sqlite3.Connection) -> None:
    connection.execute("""CREATE TABLE IF NOT EXISTS media (
        path TEXT NOT NULL, root TEXT NOT NULL, size INTEGER NOT NULL,
        mtime_ns INTEGER NOT NULL, ctime_ns INTEGER NOT NULL, dev INTEGER NOT NULL, inode INTEGER NOT NULL,
        sha256 TEXT NOT NULL, metadata TEXT NOT NULL,
        probed INTEGER NOT NULL DEFAULT 0, scan_id TEXT NOT NULL,
        indexed_at TEXT NOT NULL, PRIMARY KEY (root, path)
    )""")
    # Upgrade early snapshots without dropping an existing personal index.
    columns = {row[1] for row in connection.execute("PRAGMA table_info(media)")}
    if "ctime_ns" not in columns:
        connection.execute("ALTER TABLE media ADD COLUMN ctime_ns INTEGER NOT NULL DEFAULT 0")
    connection.execute("CREATE INDEX IF NOT EXISTS media_root_idx ON media(root)")


def _fingerprint(path: Path, expected: os.stat_result) -> str:
    """Hash regular file bytes without following symlinks or buffering media."""
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NONBLOCK", 0)
    flags |= getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
    if path.is_symlink():
        raise IndexError("Refusing a symbolic link")
    fd = os.open(path, flags)
    try:
        before = os.fstat(fd)
        if not stat.S_ISREG(before.st_mode):
            raise IndexError("Refusing nonregular media")
        if (before.st_size, before.st_mtime_ns, before.st_dev, before.st_ino) != (
                expected.st_size, expected.st_mtime_ns, expected.st_dev, expected.st_ino):
            raise IndexError("Media changed before hashing")
        hasher = hashlib.sha256()
        while True:
            block = os.read(fd, CHUNK)
            if not block:
                break
            hasher.update(block)
        after = os.fstat(fd)
        if (after.st_size, after.st_mtime_ns, after.st_ctime_ns) != (
                before.st_size, before.st_mtime_ns, before.st_ctime_ns):
            raise IndexError("Media changed while hashing")
        return hasher.hexdigest()
    finally:
        os.close(fd)


def _probe(path: Path) -> tuple[dict, bool]:
    """Optional local-only FFprobe; bound runtime and output, never a shell."""
    if not media_tools.find_media_tool("ffprobe"):
        return {"probe_error": "ffprobe not installed"}, False
    args = [media_tools.resolve_media_tool("ffprobe"), "-v", "error", "-protocol_whitelist", "file,pipe",
            "-show_entries", "format=duration,format_name:stream=codec_type,codec_name,width,height,channels",
            "-of", "json", "-i", str(path)]
    try:
        result = media_probe_runner.in_background(
            media_probe_runner._ffprobe_cancellable, args, threading.Event(), timeout=12, max_stdout=MAX_PROBE_BYTES, wait=60)
        if result.returncode:
            return {"probe_error": "decoder did not recognise this file"}, False
        decoded = json.loads(result.stdout)
        if not isinstance(decoded, dict):
            raise ValueError("expected an object")
        return {"format": decoded.get("format", {}),
                "streams": decoded.get("streams", [])}, True
    except media_probe_runner.ProbeBusy:
        raise                          # says nothing about the file: scan() leaves it for the next run
    except media_probe_runner.StreamPreparationError as exc:
        if getattr(exc, "code", "") == "media.probe_limit":
            return {"probe_error": "decoder metadata exceeded output limit"}, False
        return {"probe_error": "decoder metadata unavailable"}, False
    except (OSError, media_probe_runner.StreamError, subprocess.TimeoutExpired, UnicodeError, ValueError, TypeError):
        return {"probe_error": "decoder metadata unavailable"}, False


def scan(root: Path, db: Path, *, probe: bool = False, max_files: int = 10000,
         max_dirs: int = 10000, max_depth: int = 16) -> dict:
    """Incremental scan; incomplete scans must never delete cached entries."""
    if min(max_files, max_dirs) < 1 or max_depth < 0:
        raise IndexError("Scan limits must be positive and depth nonnegative")
    root = Path(root).expanduser().resolve(strict=True)
    if not root.is_dir():
        raise IndexError("Scan root must be a directory")
    root_key = _db_text(root)
    ident = uuid.uuid4().hex
    counts = dict(hashed=0, reused=0, probed=0, errors=0, removed=0, skipped_symlinks=0,
                  files_seen=0, directories_seen=0, complete=True)
    connection = _db_open(Path(db).expanduser())
    try:
        stack = [(root, 0)]
        while stack:
            if counts["directories_seen"] >= max_dirs:
                counts["complete"] = False
                break
            directory, depth = stack.pop()
            counts["directories_seen"] += 1
            try:
                with os.scandir(directory) as entries:
                    for entry in entries:
                        try:
                            if (entry.is_symlink() or
                                    (getattr(entry, "is_junction", lambda: False)())):
                                # NTFS junctions are reparse points, not always
                                # classified as symbolic links. Never recurse
                                # into an unapproved directory through one.
                                counts["skipped_symlinks"] += 1
                                continue
                            if entry.is_dir(follow_symlinks=False):
                                if depth < max_depth:
                                    stack.append((Path(entry.path), depth + 1))
                                else:
                                    counts["complete"] = False
                                continue
                            if not entry.is_file(follow_symlinks=False):
                                continue
                            path = Path(entry.path)
                            path_key = _db_text(path)
                            if path.suffix.lower() not in EXTENSIONS:
                                continue
                            if counts["files_seen"] >= max_files:
                                counts["complete"] = False
                                break
                            counts["files_seen"] += 1
                            # On Windows DirEntry.stat() reports zero for
                            # st_dev/st_ino even for normal files. Comparing
                            # that cached snapshot with os.fstat(fd) then
                            # rejects *every* film as changed. A fresh path
                            # stat gives the real file identity on all OSes.
                            info = os.stat(path, follow_symlinks=False)
                            if not stat.S_ISREG(info.st_mode):
                                counts["skipped_symlinks"] += 1
                                continue
                            prior = connection.execute(
                                "SELECT size,mtime_ns,ctime_ns,dev,inode,sha256,metadata,probed FROM media WHERE path=? AND root=?",
                                (path_key, root_key)).fetchone()
                            disk_id = (_sqlite_file_id(info.st_dev),
                                       _sqlite_file_id(info.st_ino))
                            unchanged = (prior is not None and prior[:5] == (
                                info.st_size, info.st_mtime_ns, info.st_ctime_ns,
                                *disk_id))
                            if unchanged:
                                digest, previous_json, probed = prior[5:]
                                metadata = json.loads(previous_json)
                                counts["reused"] += 1
                            else:
                                digest = _fingerprint(path, info)
                                metadata = {}
                                probed = 0
                                counts["hashed"] += 1
                            if probe and not probed:
                                with contextlib.suppress(media_probe_runner.ProbeBusy):
                                    metadata, probed = _probe(path)
                                counts["probed"] += int(bool(probed))
                            connection.execute("""INSERT INTO media (
                                path,root,size,mtime_ns,ctime_ns,dev,inode,sha256,metadata,probed,scan_id,indexed_at
                            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
                            ON CONFLICT(root,path) DO UPDATE SET
                                root=excluded.root,size=excluded.size,mtime_ns=excluded.mtime_ns,
                                ctime_ns=excluded.ctime_ns,
                                dev=excluded.dev,inode=excluded.inode,sha256=excluded.sha256,
                                metadata=excluded.metadata,probed=excluded.probed,
                                scan_id=excluded.scan_id,indexed_at=excluded.indexed_at""",
                                (path_key, root_key, info.st_size, info.st_mtime_ns,
                                 info.st_ctime_ns, *disk_id, digest,
                                 json.dumps(metadata, separators=(",", ":")),
                                 int(bool(probed)), ident, datetime.now(timezone.utc).isoformat()))
                        except (OSError, ValueError, sqlite3.DatabaseError, IndexError):
                            counts["errors"] += 1
                            counts["complete"] = False
                    if not counts["complete"] and counts["files_seen"] >= max_files:
                        break
            except OSError:
                counts["errors"] += 1
                counts["complete"] = False
            connection.commit()  # preserve progress if a later directory is unreadable
        if counts["complete"] and counts["errors"] == 0:
            cursor = connection.execute("DELETE FROM media WHERE root=? AND scan_id!=?",
                                        (root_key, ident))
            counts["removed"] = max(0, cursor.rowcount)
        connection.commit()
    finally:
        connection.close()
    return counts | {"root": root_key, "database": str(db)}


def list_media(db: Path, *, limit: int = 100, offset: int = 0) -> list[dict]:
    if not 1 <= limit <= 1000 or offset < 0:
        raise IndexError("List limit must be 1–1000 and offset nonnegative")
    connection = _db_open(Path(db).expanduser())
    try:
        rows = connection.execute(
            "SELECT path,size,mtime_ns,sha256,metadata FROM media ORDER BY path LIMIT ? OFFSET ?",
            (limit, offset)).fetchall()
        return [dict(path=p, size=s, mtime_ns=m, sha256=h, metadata=json.loads(j))
                for p, s, m, h, j in rows]
    finally:
        connection.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=DEFAULT_DB, help="SQLite cache path")
    commands = parser.add_subparsers(dest="command", required=True)
    scan_parser = commands.add_parser("scan", help="Explicitly index a directory; no network or GUI")
    scan_parser.add_argument("directory", type=Path)
    scan_parser.add_argument("--probe", action="store_true", help="Also run offline FFprobe on changed/unprobed media")
    scan_parser.add_argument("--max-files", type=int, default=10000)
    scan_parser.add_argument("--max-dirs", type=int, default=10000)
    scan_parser.add_argument("--max-depth", type=int, default=16)
    list_parser = commands.add_parser("list", help="List cached entries without opening media")
    list_parser.add_argument("--limit", type=int, default=100)
    list_parser.add_argument("--offset", type=int, default=0)
    args = parser.parse_args(argv)
    try:
        if args.command == "scan":
            result = scan(args.directory, args.db, probe=args.probe,
                          max_files=args.max_files, max_dirs=args.max_dirs,
                          max_depth=args.max_depth)
        else:
            result = list_media(args.db, limit=args.limit, offset=args.offset)
        print(json.dumps(result, ensure_ascii=False))
        return 0 if args.command != "scan" or result["complete"] else 1
    except (OSError, sqlite3.DatabaseError, IndexError) as exc:
        print(f"Library index: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
