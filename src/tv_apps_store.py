"""Durable state for TV apps: people, app sign-ins, and what each person has watched.

One private SQLite file. Tokens are stored only as SHA-256 digests. Positions are keyed by the
library's content key, so a renamed or moved film keeps its place.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import sqlite3
import threading
import time
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, replace
from pathlib import Path

import sqlite_busy

MAX_USERS = 64
MAX_TOKENS = 512
SCHEMA = """
CREATE TABLE IF NOT EXISTS users (id TEXT PRIMARY KEY, name TEXT NOT NULL, folded TEXT NOT NULL UNIQUE,
    created REAL NOT NULL, seen REAL NOT NULL, config TEXT NOT NULL DEFAULT '{}');
CREATE TABLE IF NOT EXISTS tokens (digest TEXT PRIMARY KEY, user_id TEXT NOT NULL, device_id TEXT NOT NULL,
    device TEXT NOT NULL, client TEXT NOT NULL, version TEXT NOT NULL, created REAL NOT NULL, seen REAL NOT NULL);
CREATE TABLE IF NOT EXISTS plays (user_id TEXT NOT NULL, item TEXT NOT NULL, position REAL NOT NULL DEFAULT 0,
    played INTEGER NOT NULL DEFAULT 0, count INTEGER NOT NULL DEFAULT 0, favourite INTEGER NOT NULL DEFAULT 0,
    last REAL, audio INTEGER, subtitle INTEGER, PRIMARY KEY (user_id, item));
CREATE TABLE IF NOT EXISTS prefs (user_id TEXT NOT NULL, key TEXT NOT NULL, value TEXT NOT NULL,
    PRIMARY KEY (user_id, key));
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""


@dataclass(frozen=True)
class User:
    id: str                                     # 32 lower-case hex digits
    name: str
    created: float
    seen: float


@dataclass(frozen=True)
class Play:
    """One person's history with one item. ``position`` is in seconds; 0 means start again."""
    item: str
    position: float = 0.0
    played: bool = False
    count: int = 0
    favourite: bool = False
    last: float | None = None
    audio: int | None = None
    subtitle: int | None = None


def digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8", "surrogatepass")).hexdigest()


def user_id(name: str) -> str:
    return hashlib.sha256(b"tv-apps-user\0" + name.casefold().encode("utf-8", "surrogatepass")).hexdigest()[:32]


class Store:
    def __init__(self, path: Path, *, clock: Callable[[], float] = time.time) -> None:
        self._clock = clock
        self._lock = threading.RLock()
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        if path.is_symlink():
            raise RuntimeError("Refusing a symbolic link as the TV app database")
        self._db = sqlite_busy.connect_bounded(path, "background", check_same_thread=False)
        try:
            if os.name == "posix":
                os.chmod(path, 0o600)
            self._db.executescript(SCHEMA)
        except BaseException:  # noqa: BLE001 - close the half-open database, then re-raise
            self._db.close()
            raise

    def close(self) -> None:
        with self._lock:
            self._db.close()

    @contextlib.contextmanager
    def transaction(self, *, write: bool = True) -> Iterator[sqlite3.Connection]:
        """Several statements as one: all of them land or none, and nobody else changes anything between.

        Inside, change things only through the connection given: this class's own writing methods commit.
        """
        with self._lock, self._db as db:         # commits at the end, rolls back on any error
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield db

    # -- meta ------------------------------------------------------------
    def meta(self, key: str, make: Callable[[], str]) -> str:
        """A value created once and then kept, such as this server's id."""
        with self._lock, self._db:
            self._db.execute("INSERT OR IGNORE INTO meta VALUES (?,?)", (key, make()))
            return self._db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()[0]

    def set_meta(self, key: str, value: str) -> None:
        with self._lock, self._db:
            self._db.execute("INSERT OR REPLACE INTO meta VALUES (?,?)", (key, value))

    # -- people ----------------------------------------------------------
    def users(self) -> list[User]:
        with self._lock:
            return [User(*row) for row in
                    self._db.execute("SELECT id,name,created,seen FROM users ORDER BY folded")]

    def user(self, uid: str) -> User | None:
        with self._lock:
            row = self._db.execute("SELECT id,name,created,seen FROM users WHERE id=?",
                                   (uid.replace("-", "").lower(),)).fetchone()
        return User(*row) if row else None

    def ensure_user(self, name: str) -> User | None:
        """The person with this name, created on first sign-in; None when the house list is full."""
        uid, now = user_id(name), self._clock()
        with self._lock, self._db:
            known = self._db.execute("SELECT 1 FROM users WHERE id=?", (uid,)).fetchone()
            if not known and self._db.execute("SELECT count(*) FROM users").fetchone()[0] >= MAX_USERS:
                return None
            self._db.execute("INSERT INTO users(id,name,folded,created,seen) VALUES (?,?,?,?,?) "
                             "ON CONFLICT(id) DO UPDATE SET seen=excluded.seen",
                             (uid, name, name.casefold(), now, now))
        return self.user(uid)

    # -- app sign-ins ----------------------------------------------------
    def add_token(self, token: str, uid: str, app: dict[str, str]) -> None:
        now = self._clock()
        with self._lock, self._db:
            if app.get("deviceid"):              # signing in again on the same app replaces its old token
                self._db.execute("DELETE FROM tokens WHERE device_id=? AND client=? AND user_id=?",
                                 (app["deviceid"], app.get("client", ""), uid))
            self._db.execute("INSERT INTO tokens VALUES (?,?,?,?,?,?,?,?)",
                             (digest(token), uid, app.get("deviceid", ""), app.get("device", ""),
                              app.get("client", ""), app.get("version", ""), now, now))
            self._db.execute("DELETE FROM tokens WHERE digest NOT IN "
                             "(SELECT digest FROM tokens ORDER BY seen DESC LIMIT ?)", (MAX_TOKENS,))

    def token(self, token: str) -> dict | None:
        if not token or len(token) > 256:
            return None
        with self._lock:
            row = self._db.execute("SELECT digest,user_id,device_id,device,client,version,seen FROM tokens "
                                   "WHERE digest=?", (digest(token),)).fetchone()
            if row is None:
                return None
            now = self._clock()
            if now - row[6] > 300:
                with self._db:
                    self._db.execute("UPDATE tokens SET seen=? WHERE digest=?", (now, row[0]))
        return dict(zip(("digest", "user_id", "device_id", "device", "client", "version", "seen"), row))

    def drop_token(self, token_digest: str) -> None:
        with self._lock, self._db:
            self._db.execute("DELETE FROM tokens WHERE digest=?", (token_digest,))

    def drop_all_tokens(self) -> None:
        with self._lock, self._db:
            self._db.execute("DELETE FROM tokens")

    # -- watching --------------------------------------------------------
    _PLAY = "item,position,played,count,favourite,last,audio,subtitle"

    @staticmethod
    def _play(row: tuple) -> Play:
        return Play(row[0], row[1], bool(row[2]), row[3], bool(row[4]), row[5], row[6], row[7])

    def play(self, uid: str, item: str) -> Play:
        with self._lock:
            row = self._db.execute(f"SELECT {self._PLAY} FROM plays WHERE user_id=? AND item=?",
                                   (uid, item)).fetchone()
        return self._play(row) if row else Play(item)

    def plays(self, uid: str) -> dict[str, Play]:
        with self._lock:
            rows = self._db.execute(f"SELECT {self._PLAY} FROM plays WHERE user_id=?", (uid,)).fetchall()
        return {row[0]: self._play(row) for row in rows}

    def put_play(self, uid: str, play: Play) -> None:
        self.put_plays(uid, (play,))

    def put_plays(self, uid: str, plays: Iterable[Play]) -> None:
        """All of them or none, so an interrupted import never leaves half a history."""
        with self._lock, self._db:
            self._db.executemany(
                f"INSERT OR REPLACE INTO plays(user_id,{self._PLAY}) VALUES (?,?,?,?,?,?,?,?,?)",
                [(uid, p.item, max(0.0, p.position), int(p.played), p.count, int(p.favourite),
                  p.last, p.audio, p.subtitle) for p in plays])

    def update_play(self, uid: str, item: str, **changes) -> Play:
        with self._lock:
            play = replace(self.play(uid, item), **changes)
            self.put_play(uid, play)
        return play

    # -- app preferences (opaque to us) ----------------------------------
    def pref(self, uid: str, key: str) -> dict:
        with self._lock:
            row = self._db.execute("SELECT value FROM prefs WHERE user_id=? AND key=?", (uid, key)).fetchone()
        return json.loads(row[0]) if row else {}

    def set_pref(self, uid: str, key: str, value: dict) -> None:
        text = json.dumps(value)
        if len(text) > 64 * 1024 or len(key) > 256:
            raise ValueError("App preferences are too large")
        with self._lock, self._db:
            self._db.execute("INSERT OR REPLACE INTO prefs VALUES (?,?,?)", (uid, key, text))
