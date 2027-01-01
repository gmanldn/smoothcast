"""Always-current local library index with a replication changelog (issue #408).

Video **and** audio, bounded tags, quick content keys and an append-only
changelog (``seq``) so peers can replicate the shared set
(docs/MESH_SEARCH.md sections 1-2). GTK-free; one writer thread per indexer.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import secrets
import sqlite3
import stat
import subprocess
import threading
import time
from typing import Callable

import fingerprint
import library_folders
import media_names
import media_probe_facts
import search_engine
import sqlite_busy
import media_probe_runner
import media_tools
import paths
import task_runtime

VIDEO_EXT = {".mkv", ".mp4", ".mov", ".avi", ".webm", ".m4v", ".ts", ".mpeg", ".mpg", ".wmv",
             ".m2ts", ".mts", ".vob", ".flv", ".ogv", ".3gp", ".3g2"}
AUDIO_EXT = {".mp3", ".m4a", ".aac", ".flac", ".ogg", ".opus", ".wav", ".aif", ".aiff", ".wma",
             ".oga", ".mka"}
MAX_ENTRIES = 200_000
SCAN_COMMIT_BATCH = 100  # each commit is a disk sync: a first scan must not pay one per file
MAX_STRING = 512
MISSING_GRACE_SECONDS = 24 * 3600
CHANGELOG_KEEP_ROWS = 100_000
CHANGELOG_KEEP_SECONDS = 7 * 24 * 3600
SCHEMA = 1
DEFAULT_DB = paths.legacy_cache_dir() / "library_v2.sqlite3"

ENTRY_COLUMNS = ("content_key", "folder_id", "rel_path", "kind", "title", "sort_title", "year",
                 "show", "season", "episode", "artist", "album_artist", "album", "disc", "track",
                 "genre", "duration", "width", "height", "langs", "size", "mtime_ns", "ino")


class StaleGeneration(RuntimeError):
    """The caller's epoch or sequence cannot be served incrementally."""


def _open(db: Path) -> sqlite3.Connection:
    db.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if db.is_symlink():
        raise RuntimeError("Refusing a symbolic link as the library database")
    connection = sqlite_busy.connect_bounded(db, "background", check_same_thread=False)
    try:
        _db_schema(connection, db)
    except BaseException:  # noqa: BLE001 - undo the partial work then re-raise
        connection.close()
        raise
    return connection


def _db_schema(connection: sqlite3.Connection, db: Path) -> None:
    if os.name == "posix":
        try:
            os.chmod(db, 0o600)
        except OSError:
            pass
    connection.executescript("""
        CREATE TABLE IF NOT EXISTS entries (
            content_key TEXT PRIMARY KEY, folder_id TEXT NOT NULL, rel_path TEXT NOT NULL,
            kind TEXT NOT NULL, title TEXT NOT NULL, sort_title TEXT NOT NULL, year INTEGER,
            show TEXT, season INTEGER, episode INTEGER, artist TEXT, album_artist TEXT, album TEXT,
            disc INTEGER, track INTEGER, genre TEXT, duration REAL, width INTEGER, height INTEGER,
            langs TEXT, size INTEGER NOT NULL, mtime_ns INTEGER NOT NULL, ino TEXT,
            updated_seq INTEGER NOT NULL);
        CREATE UNIQUE INDEX IF NOT EXISTS entries_path ON entries(folder_id, rel_path);
        CREATE TABLE IF NOT EXISTS changelog (
            seq INTEGER PRIMARY KEY AUTOINCREMENT, content_key TEXT NOT NULL,
            op TEXT NOT NULL, folder_id TEXT NOT NULL, at REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS folder_state (folder_id TEXT PRIMARY KEY, missing_since REAL);
        CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
    """)
    columns = {row[1] for row in connection.execute("PRAGMA table_info(entries)")}
    if "technical_facts" not in columns:
        connection.execute("ALTER TABLE entries ADD COLUMN technical_facts TEXT")
        connection.commit()


def _clip(value: object) -> str | None:
    return str(value).strip()[:MAX_STRING] if value not in (None, "") else None


def _num(value: object) -> int | None:
    try:
        return int(str(value).split("/")[0])
    except (TypeError, ValueError):
        return None


def probe_tags(path: Path) -> dict:
    """Bounded, network-disabled ffprobe; returns {} when unavailable."""
    if not media_tools.find_media_tool("ffprobe"):
        return {}
    args = [media_tools.resolve_media_tool("ffprobe"), "-v", "error", "-protocol_whitelist", "file,pipe",
            "-show_entries",
            "format=duration,size,bit_rate,format_name:format_tags:"
            "stream=index,codec_type,codec_name,profile,width,height,avg_frame_rate,"
            "pix_fmt,color_space,color_transfer,color_primaries,color_range,field_order,"
            "channels,channel_layout,sample_rate,sample_fmt,bit_rate,level,bits_per_raw_sample:"
            "stream_tags=language,title:stream_disposition=default,forced,attached_pic",
            "-of", "json", "-i", str(path)]
    try:
        result = media_probe_runner.in_background(
            media_probe_runner._ffprobe_cancellable, args, threading.Event(), timeout=12, max_stdout=256 * 1024, wait=60)
        if result.returncode:
            return {}
        data = json.loads(result.stdout)
    except media_probe_runner.ProbeBusy:
        raise                          # says nothing about the file: the scan leaves it for the next one
    except (OSError, media_probe_runner.StreamError, subprocess.TimeoutExpired, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def build_entry(folder: library_folders.LibraryFolder, rel: str, info: os.stat_result,
                key: str, probe: dict) -> dict:
    name = Path(rel).name
    suffix = Path(rel).suffix.lower()
    raw_fmt = probe.get("format")
    fmt: dict = raw_fmt if isinstance(raw_fmt, dict) else {}
    raw_tags = fmt.get("tags")
    tags = {str(k).lower(): v for k, v in raw_tags.items()} if isinstance(raw_tags, dict) else {}
    streams = [s for s in probe.get("streams", []) if isinstance(s, dict)]
    video = next((s for s in streams if s.get("codec_type") == "video"), {})
    langs = sorted({str((s.get("tags") or {}).get("language"))[:8] for s in streams
                    if isinstance(s.get("tags"), dict) and (s["tags"].get("language") or "") not in ("", "und")})
    kind = "music" if suffix in AUDIO_EXT else "video"
    parent = Path(rel).parent.name
    episode = media_names.parse_episode(name, parent) if kind == "video" else None
    title = _clip(tags.get("title")) or media_names.clean_title(name)
    duration: float | None
    try:
        duration = float(fmt["duration"]) if fmt.get("duration") is not None else None
    except (TypeError, ValueError):
        duration = None
    show = episode[0] if episode and episode[0] else (parent if episode else None)
    return {
        "content_key": key, "folder_id": folder.id, "rel_path": rel, "kind": kind,
        "title": title, "sort_title": title.casefold(),
        "year": _num(tags.get("date")) or media_names.parse_year(name),
        "show": _clip(show), "season": episode[1] if episode else None,
        "episode": episode[2] if episode else None,
        "artist": _clip(tags.get("artist")), "album_artist": _clip(tags.get("album_artist")),
        "album": _clip(tags.get("album")), "disc": _num(tags.get("disc")),
        "track": _num(tags.get("track")), "genre": _clip(tags.get("genre")),
        "duration": duration, "width": _num(video.get("width")), "height": _num(video.get("height")),
        "langs": ",".join(langs)[:MAX_STRING] or None, "size": info.st_size,
        "mtime_ns": info.st_mtime_ns, "ino": str(info.st_ino),
        "technical_facts": json.dumps(media_probe_facts.extract(probe), separators=(",", ":")),
    }


def _log_scan_failure() -> None:
    import error_log
    error_log.log_throttled("library.scan_file", error_log.site_tag("other")
                            + "Library scan skipped a file after an unexpected error",
                            code="runtime.background_job_failed")


class LibraryIndexer:
    def __init__(self, db: Path = DEFAULT_DB, *, clock: Callable[[], float] = time.time,
                 busy: Callable[[], bool] = lambda: False,
                 probe: Callable[[Path], dict] = probe_tags) -> None:
        self.db_path = Path(db)
        self.clock, self.busy, self.probe = clock, busy, probe
        self.extra_databases: list[Path] = []   # other databases the worker upkeeps (#5766)
        self._lock = threading.RLock()
        self._conn = _open(self.db_path)
        self._folders: list[library_folders.LibraryFolder] = []
        self._removed: set[str] = set()  # folder ids dropped while a scan may still hold them
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread: threading.Thread | None = None
        self._scope: task_runtime.Scope | None = None
        self.rescan_seconds = 15 * 60
        with self._lock:
            search_engine.ensure_schema(self._conn)
            if self._meta("epoch") is None:
                self._set_meta("epoch", secrets.token_hex(8))
                self._set_meta("origin_id", "o_" + secrets.token_hex(8))
                self._set_meta("oldest_seq", "0")

    # -- meta / generation ------------------------------------------------
    def _meta(self, key: str) -> str | None:
        row = self._conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return row[0] if row else None

    def _set_meta(self, key: str, value: str) -> None:
        self._conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES(?, ?)", (key, value))
        self._conn.commit()

    def generation(self) -> tuple[str, str, int]:
        with self._lock:
            seq = self._conn.execute("SELECT COALESCE(MAX(seq),0) FROM changelog").fetchone()[0]
            return str(self._meta("origin_id")), str(self._meta("epoch")), int(
                max(seq, int(self._meta("oldest_seq") or 0)))

    def count(self) -> int:
        with self._lock:
            return int(self._conn.execute("SELECT COUNT(*) FROM entries").fetchone()[0])

    def shared_roots(self) -> list[Path]:
        """Current folders whose files may be exposed to room guests."""
        with self._lock:
            return [Path(folder.path) for folder in self._folders if folder.shared]

    def _is_shared(self, folder_id: str) -> bool:
        folder = next((f for f in self._folders if f.id == folder_id), None)
        return bool(folder and folder.shared)

    def folder_label(self, folder_id: str) -> str:
        folder = next((f for f in self._folders if f.id == folder_id), None)
        return folder.label if folder else ""

    def _log(self, key: str, op: str, folder_id: str) -> int:
        if op == "upsert" and not self._is_shared(folder_id):
            return 0  # unshared entries never enter the replication stream
        cursor = self._conn.execute(
            "INSERT INTO changelog(content_key, op, folder_id, at) VALUES(?,?,?,?)",
            (key, op, folder_id, self.clock()))
        return int(cursor.lastrowid or 0)

    def search(self, text: object, limit: int = 50, cursor: str | None = None) -> dict:
        with self._lock:
            return search_engine.search(self._conn, text, limit, cursor)

    def resolve_path(self, key: object) -> Path | None:
        """Readable regular file for a shared entry, contained in its library root."""
        entry = self.entry(key) if isinstance(key, str) else None
        folder = next((f for f in self._folders if entry and f.id == entry["folder_id"]), None)
        if entry is None or folder is None or not folder.shared:
            return None
        try:
            root = Path(os.path.realpath(folder.path))
            path = Path(os.path.realpath(root / entry["rel_path"]))
            path.relative_to(root)
            info = path.stat()
        except (OSError, ValueError, TypeError):    # NUL bytes / non-text rel_path
            return None
        import stat as _stat
        return path if _stat.S_ISREG(info.st_mode) and os.access(path, os.R_OK) else None

    def revalidate(self, key: object) -> tuple[int, int] | None:
        """Return current size and only if a shared indexed file still hashes to its key."""
        if not isinstance(key, str):
            return None
        entry = self.entry(key)
        path = self.resolve_path(key)
        if entry is None or path is None:
            return None
        try:
            before = path.stat()
            current_key = fingerprint.quick_hash(path)
            after = path.stat()
        except OSError:
            return None
        if (current_key != key or before.st_size != after.st_size
                or before.st_mtime_ns != after.st_mtime_ns):
            return None
        return after.st_size, entry["folder_id"]

    def search_rows(self, text: object, limit: int = 50) -> list[dict]:
        """Ranked local rows (shared folders only) for peers' live queries."""
        with self._lock:
            rows, _partial = search_engine.run(self._conn, text, limit)
            return [r for r in rows[:limit] if self._is_shared(r["folder_id"])]

    # -- reads for replication / search ----------------------------------
    def entry(self, key: str) -> dict | None:
        if not isinstance(key, str):
            return None
        try:
            key.encode("utf-8")          # lone surrogates cannot be bound by sqlite
        except UnicodeEncodeError:
            return None
        with self._lock:
            row = self._conn.execute(
                f"SELECT {','.join(ENTRY_COLUMNS)} FROM entries WHERE content_key=?", (key,)).fetchone()
        return dict(zip(ENTRY_COLUMNS, row)) if row else None

    def technical_facts(self, key: str) -> dict:
        """Local-only probe evidence; not included in peer snapshots or search."""
        if not isinstance(key, str) or len(key) > 96:
            return {}
        try:
            with self._lock:
                row = self._conn.execute(
                    "SELECT technical_facts FROM entries WHERE content_key=?", (key,)).fetchone()
            raw = json.loads(row[0]) if row and row[0] else None
            return (media_probe_facts.extract({"format": raw, "streams": raw.get("streams")})
                    if isinstance(raw, dict) else {})
        except (sqlite3.Error, ValueError, TypeError, UnicodeError, RecursionError):
            return {}

    def changes_since(self, epoch: str, seq: int, limit: int = 5000) -> list[dict]:
        with self._lock:
            if epoch != self._meta("epoch") or seq < int(self._meta("oldest_seq") or 0):
                raise StaleGeneration("epoch changed or history compacted")
            rows = self._conn.execute(
                "SELECT seq, content_key, op FROM changelog WHERE seq>? ORDER BY seq LIMIT ?",
                (seq, max(1, min(limit, 5000)))).fetchall()
            return [{"seq": s, "op": op, "content_key": key,
                     **({"entry": self.entry(key)} if op == "upsert" else {})}
                    for s, key, op in rows]

    def snapshot_page(self, cursor: str | None, limit: int = 5000, *, shared_only: bool = False
                      ) -> tuple[list[dict], str | None, tuple[str, str, int]]:
        limit = max(1, min(limit, 5000))
        with self._lock:
            rows = self._conn.execute(
                f"SELECT {','.join(ENTRY_COLUMNS)} FROM entries WHERE content_key>? "
                "ORDER BY content_key LIMIT ?", (cursor or "", limit)).fetchall()
            items = [dict(zip(ENTRY_COLUMNS, row)) for row in rows]
            next_cursor = items[-1]["content_key"] if len(items) == limit else None
            if shared_only:
                items = [i for i in items if self._is_shared(i["folder_id"])]
            return items, next_cursor, self.generation()

    def compact(self) -> None:
        now = self.clock()
        with self._lock:
            newest = self._conn.execute("SELECT COALESCE(MAX(seq),0) FROM changelog").fetchone()[0]
            cutoff = newest - CHANGELOG_KEEP_ROWS
            cursor = self._conn.execute(
                "DELETE FROM changelog WHERE seq<=? AND at<?", (cutoff, now - CHANGELOG_KEEP_SECONDS))
            if cursor.rowcount:
                oldest = self._conn.execute("SELECT COALESCE(MIN(seq),1) FROM changelog").fetchone()[0] - 1
                self._set_meta("oldest_seq", str(max(oldest, int(self._meta("oldest_seq") or 0))))
            self._conn.commit()

    # -- scanning ---------------------------------------------------------
    def set_folders(self, folders: list[library_folders.LibraryFolder]) -> None:
        with self._lock:
            before = {f.id: f.shared for f in self._folders}
            self._folders = list(folders)
            new = {f.id for f in folders}
            self._removed = (self._removed | (set(before) - new)) - new
            for gone in set(before) - new:
                self._drop_folder(gone)
            for folder in folders:
                if folder.id in before and before[folder.id] != folder.shared:
                    op = "upsert" if folder.shared else "delete"
                    for (key,) in self._conn.execute(
                            "SELECT content_key FROM entries WHERE folder_id=?", (folder.id,)).fetchall():
                        self._conn.execute(
                            "INSERT INTO changelog(content_key, op, folder_id, at) VALUES(?,?,?,?)",
                            (key, op, folder.id, self.clock()))
                    self._conn.commit()
        self._wake.set()

    def _drop_folder(self, folder_id: str) -> None:
        rows = self._conn.execute(
            "SELECT content_key FROM entries WHERE folder_id=?", (folder_id,)).fetchall()
        for (key,) in rows:
            self._conn.execute("DELETE FROM entries WHERE content_key=?", (key,))
            self._log(key, "delete", folder_id)
        self._conn.execute("DELETE FROM folder_state WHERE folder_id=?", (folder_id,))
        self._conn.commit()

    def scan_all(self) -> dict:
        totals = {"added": 0, "removed": 0, "skipped": 0, "missing": 0}
        for folder in list(self._folders):
            if self._stop.is_set():
                break
            result = self.scan_folder(folder)
            for k in totals:
                totals[k] += result.get(k, 0)
        self.compact()
        return totals

    def _walk(self, root: Path) -> tuple[list[tuple[str, os.stat_result]], bool]:
        found: list[tuple[str, os.stat_result]] = []
        complete = True
        stack = [root]
        visited: set[tuple[int, int]] = set()
        while stack:
            directory = stack.pop()
            try:
                # A bind mount (or a Windows reparse point) can re-enter an
                # ancestor as an ordinary directory: never walk the same
                # directory twice, or the walk never ends. 0 means the
                # filesystem reports no stable identity, so do not dedupe on it.
                here = os.stat(directory)
                if here.st_ino:
                    identity = (here.st_dev, here.st_ino)
                    if identity in visited:
                        continue
                    visited.add(identity)
                with os.scandir(directory) as entries:
                    for item in entries:
                        try:
                            if item.is_symlink():
                                continue
                            if item.is_dir(follow_symlinks=False):
                                stack.append(Path(item.path))
                            elif item.is_file(follow_symlinks=False) and \
                                    Path(item.name).suffix.lower() in VIDEO_EXT | AUDIO_EXT:
                                # Windows DirEntry.stat omits inode/device identity.
                                # Use the same stat contract as the post-hash/probe
                                # checks, without following a replaced symlink.
                                info = os.stat(item.path, follow_symlinks=False)
                                if stat.S_ISREG(info.st_mode):
                                    found.append((os.path.relpath(item.path, root).replace(os.sep, "/"),
                                                  info))
                        except OSError:
                            complete = False
            except OSError:
                complete = False
        return found, complete

    def scan_folder(self, folder: library_folders.LibraryFolder) -> dict:
        result = {"added": 0, "removed": 0, "skipped": 0, "missing": 0}
        root = Path(folder.path)
        now = self.clock()
        with self._lock:
            if folder.id in self._removed:
                return result
            if not root.is_dir():
                row = self._conn.execute(
                    "SELECT missing_since FROM folder_state WHERE folder_id=?", (folder.id,)).fetchone()
                since = row[0] if row and row[0] is not None else now
                self._conn.execute("INSERT OR REPLACE INTO folder_state VALUES(?,?)", (folder.id, since))
                self._conn.commit()
                if now - since > MISSING_GRACE_SECONDS:
                    self._drop_folder(folder.id)
                result["missing"] = 1
                return result
            self._conn.execute("INSERT OR REPLACE INTO folder_state VALUES(?,NULL)", (folder.id,))
            known = {r[0]: tuple(r[1:]) for r in self._conn.execute(
                "SELECT rel_path, size, mtime_ns, ino, content_key, technical_facts IS NOT NULL "
                "FROM entries WHERE folder_id=?",
                (folder.id,))}
        found, complete = self._walk(root)
        seen: set[str] = set()
        pending = 0
        total = self.count()  # cap check without a COUNT(*) per new file
        for rel, info in found:
            if self._stop.is_set():
                with self._lock:
                    self._conn.commit()  # a stopped scan keeps what it indexed
                return result
            try:
                rel.encode("utf-8")
            except UnicodeEncodeError:  # non-UTF-8 filename: sqlite cannot store it
                result["skipped"] += 1
                continue
            seen.add(rel)
            old = known.get(rel)
            unchanged = bool(old and old[:3] == (info.st_size, info.st_mtime_ns, str(info.st_ino)))
            if old is not None and unchanged and old[4]:
                result["skipped"] += 1
                continue
            if not unchanged and total >= MAX_ENTRIES and (total := self.count()) >= MAX_ENTRIES:
                break
            while self.busy() and not self._stop.wait(0.5):
                pass
            path = root / rel
            try:
                key = old[3] if old is not None and unchanged else fingerprint.quick_hash(path)
                after = path.stat()
                def signature(s):
                    return (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns)

                if signature(after) != signature(info):
                    continue
                entry = build_entry(folder, rel, info, key, self.probe(path))
                if signature(path.stat()) != signature(info):
                    continue  # do not attach facts to bytes changed during probing
            except media_probe_runner.ProbeBusy:
                continue
            except Exception as exc:  # noqa: BLE001 - one bad file must not abort the folder scan
                if not isinstance(exc, OSError):
                    _log_scan_failure()
                continue
            with self._lock:
                if folder.id in self._removed:
                    self._conn.commit()
                    return result  # removed mid-scan: never resurrect its entries
                if unchanged:
                    self._conn.execute("UPDATE entries SET technical_facts=? WHERE content_key=?",
                                       (entry["technical_facts"], key))
                    pending += 1
                else:
                    self._upsert(entry, old[3] if old else None, batched=True)
                    pending += 1
                    total += 1
                if pending >= SCAN_COMMIT_BATCH:
                    self._conn.commit()
                    pending = 0
            result["skipped" if unchanged else "added"] += 1
        if complete:
            with self._lock:
                if folder.id in self._removed:
                    return result
                for rel, (_s, _m, _i, key, _harvested) in known.items():
                    if rel not in seen:
                        self._conn.execute("DELETE FROM entries WHERE content_key=?", (key,))
                        self._log(key, "delete", folder.id)
                        result["removed"] += 1
                self._conn.commit()
        return result

    def _upsert(self, entry: dict, old_key: str | None, *, batched: bool = False) -> None:
        try:
            self._upsert_locked(entry, old_key, batched=batched)
        except BaseException:  # noqa: BLE001 - undo the partial work then re-raise
            self._conn.rollback()  # entry and changelog row commit together or not at all
            raise

    def _upsert_locked(self, entry: dict, old_key: str | None, *, batched: bool = False) -> None:
        if old_key and old_key != entry["content_key"]:
            self._conn.execute("DELETE FROM entries WHERE content_key=?", (old_key,))
            self._log(old_key, "delete", entry["folder_id"])
        incumbent = self._conn.execute(
            "SELECT folder_id, rel_path FROM entries WHERE content_key=?", (entry["content_key"],)).fetchone()
        # Titles left by a folder no longer configured must not hide the same files in one that is.
        if incumbent and any(folder.id == incumbent[0] for folder in self._folders) \
                and tuple(incumbent) != (entry["folder_id"], entry["rel_path"]) \
                and tuple(incumbent) < (entry["folder_id"], entry["rel_path"]):
            if not batched:
                self._conn.commit()
            return  # identical bytes elsewhere: the lowest path keeps the entry
        seq = self._log(entry["content_key"], "upsert", entry["folder_id"])
        columns = (*ENTRY_COLUMNS, "updated_seq", "technical_facts")
        self._conn.execute(
            f"INSERT OR REPLACE INTO entries({','.join(columns)}) VALUES({','.join('?' * len(columns))})",
            (*[entry[c] for c in ENTRY_COLUMNS], seq, entry.get("technical_facts")))
        if not batched:
            self._conn.commit()

    # -- service ----------------------------------------------------------
    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._scope = task_runtime.shared().scope()
        self._thread = task_runtime.shared().spawn_daemon(
            "library-indexer", self._scope, self._run, thread_name="library-indexer")

    def _run(self, scope: task_runtime.Scope) -> None:
        while not self._stop.is_set() and not scope.cancelled:
            try:
                self.scan_all()
            except Exception:  # Never let indexing take the app down.  # noqa: BLE001 - indexing must never take the app down
                import error_log
                error_log.log_throttled("library.scan", error_log.site_tag("other")
                                        + "Library scan failed", code="runtime.background_job_failed")
            self.housekeep()
            waited = 0.0
            while (waited < self.rescan_seconds and not self._wake.is_set()
                   and not scope.cancelled and not self._stop.is_set()):
                self._wake.wait(min(1.0, self.rescan_seconds - waited))
                waited += 1.0
            self._wake.clear()
        self._stop.set()

    def housekeep(self) -> None:
        """Bounded backup/maintenance on the worker thread; deferred under playback (#5766)."""
        try:
            import sqlite_housekeeping
            sqlite_housekeeping.housekeep(
                self.db_path, self.db_path.parent / "backups", busy=self.busy, wall=self.clock)
            if self.extra_databases:
                sqlite_housekeeping.housekeep_many(
                    self.extra_databases, busy=self.busy, wall=self.clock)
        except Exception:  # noqa: BLE001 - upkeep is best effort and must not stop indexing
            import error_log
            error_log.log_throttled("library.housekeep", error_log.site_tag("other")
                                    + "Library backup/maintenance failed",
                                    code="runtime.background_job_failed")

    def stop(self, timeout: float = 5.0) -> None:
        self._stop.set()
        self._wake.set()
        if self._scope is not None:
            self._scope.cancel()
        if self._thread:
            self._thread.join(timeout)
