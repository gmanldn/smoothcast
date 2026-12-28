"""Journals for a second copy of the owner's files on another mesh computer (#9124).

Two private records. ``Journal`` (on the computer that has the file) remembers
which of the owner's uploads and torrents need a copy and where one was
verified. ``Store`` (on the computer keeping the copy) holds backups in their
own folder, at most ``CAP_BYTES``, and never removes anything except a backup
whose owner removed the file. No network code here.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
import shutil
import threading

import paths
import store

SETTING_KEY = "mesh_backups"  # off by default; governs making backups, not holding them
CAP_BYTES = 20 * 1024 ** 3
HEADROOM_BYTES = 2 * 1024 ** 3  # free disk that must remain after a backup arrives
MAX_ROWS = 256
_SUFFIX = re.compile(r"\.[a-z0-9]{1,8}\Z")


def enabled(path: Path | None = None) -> bool:
    import cache_policy
    import config_read
    raw = config_read.read_config(path or cache_policy.config_path())
    return isinstance(raw, dict) and raw.get(SETTING_KEY) is True


def journal_path() -> Path:
    return paths.data_dir() / "mesh-backup-journal.json"


def backup_dir() -> Path:
    return paths.data_dir() / "mesh-backups"


class Journal:
    """Bounded durable map of JSON rows; a damaged file starts empty."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.lock = threading.RLock()
        self.rows: dict[str, dict] = {}
        try:
            raw = json.loads(self.path.read_text("utf-8"))
            self.rows = {key: row for key, row in raw["rows"].items() if isinstance(row, dict)}
        except FileNotFoundError:
            pass
        except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
            store.quarantine(self.path, ".bad")

    def get(self, key: str) -> dict | None:
        with self.lock:
            row = self.rows.get(key)
            return dict(row) if row is not None else None

    def put(self, key: str, row: dict) -> None:
        """Commit one row durably; raises OSError and keeps the old one on failure."""
        with self.lock:
            if key not in self.rows and len(self.rows) >= MAX_ROWS:
                raise OSError("backup journal is full")
            self._commit({**self.rows, key: dict(row)})

    def drop(self, key: str) -> None:
        with self.lock:
            if key in self.rows:
                self._commit({k: v for k, v in self.rows.items() if k != key})

    def _commit(self, rows: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        store.replace_bytes(self.path, json.dumps({"rows": rows}, separators=(",", ":")).encode(),
                            durable=True, mode=0o600)
        self.rows = rows


def prepare_removal_offline(ledger, public_id: str, entry: dict) -> bool:
    """Owe the backup its removal even while mesh networking is not running."""
    row = Journal(journal_path()).get(entry.get("upload_id", ""))
    if row is None or ledger is None or not row.get("node"):
        return False
    return ledger.remove_with_revocation(
        public_id, row["node"], entry.get("source_digest", "")) is not None


class Store:
    """Backups held for other computers, identified by (owner node, upload, SHA-256)."""

    def __init__(self, directory: Path, *, cap: int = CAP_BYTES,
                 headroom: int = HEADROOM_BYTES, disk_usage=shutil.disk_usage) -> None:
        self.directory, self.cap, self.headroom = Path(directory), cap, headroom
        self._disk_usage = disk_usage
        self.journal = Journal(self.directory / "index.json")

    @staticmethod
    def key(origin: str, upload: str, sha256: str) -> str:
        return hashlib.sha256(f"{origin}\n{upload}\n{sha256}".encode()).hexdigest()

    def path(self, key: str, suffix: str) -> Path:
        return self.directory / (key + (suffix if _SUFFIX.fullmatch(suffix) else ".bin"))

    def complete(self, key: str) -> bool:
        row = self.journal.get(key)
        if row is None or row.get("state") != "complete":
            return False
        try:
            info = self.path(key, row["suffix"]).lstat()
        except OSError:
            return False
        return [info.st_size, info.st_mtime_ns] == row.get("stat")

    def low_on_disk(self) -> bool:
        try:
            return self._disk_usage(self.directory).free < self.headroom
        except OSError:
            return True

    def reserve(self, key: str, row: dict, *, commit: bool = True) -> bool:
        """Count the whole file against the cap before any byte of it arrives.

        ``commit=False`` only asks whether it would fit: an offer alone holds no space.
        """
        with self.journal.lock:
            others = sum(held.get("size", 0) for k, held in self.journal.rows.items() if k != key)
            if others + row["size"] > self.cap:
                return False
            try:
                self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
                part = self.path(key, row["suffix"])
                part = part.with_name(part.name + ".part")
                have = part.stat().st_size if part.is_file() else 0
                if self._disk_usage(self.directory).free - (row["size"] - have) < self.headroom:
                    return False
                if commit:
                    self.journal.put(key, {**row, "state": "receiving"})
            except OSError:
                return False
            return True

    def finish(self, key: str) -> None:
        with self.journal.lock:
            row = self.journal.get(key)
            if row is None:
                return
            info = self.path(key, row["suffix"]).lstat()
            self.journal.put(key, {**row, "state": "complete",
                                   "stat": [info.st_size, info.st_mtime_ns]})

    def forget(self, key: str) -> bool:
        """Delete one backup and its partial; False when it could not be removed."""
        with self.journal.lock:
            row = self.journal.get(key)
            if row is None:
                return True
            final = self.path(key, row["suffix"])
            part = final.with_name(final.name + ".part")
            try:
                for item in (final, part, part.with_suffix(".json")):
                    item.unlink(missing_ok=True)
                self.journal.drop(key)
            except OSError:
                return False
            return True
