"""Persistent, bounded, privacy-safe mesh metadata cache (ticket #401, "M8").

Remembers peers and targets so the UI can show the whole home instantly at
start (as *cached*, never actionable until confirmed live) and so routing can
prefer targets that have worked. SQLite in WAL mode, mode 0600 in a 0700
directory, schema-versioned, TTL- and LRU-bounded.

Never stored: PINs, cookies, session or CSRF tokens, media paths or titles,
guest/client names, addresses, shared-source summaries. Peers keep only a name,
version and capability names; targets keep identity, name, model, formats and
reliability counters.

Calls are synchronous and lock-protected: run them on ``task_runtime``, never on
the GTK thread. GTK-free. Design: docs/MESH_DESIGN.md.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import glob
import os
from pathlib import Path
import sqlite3
import threading
import time

import mesh_model as mm
from mesh_state import MeshView
from sqlite_busy import connect_bounded
from store import is_sqlite_corruption

SCHEMA_VERSION = 1
PEER_TTL_S = 7 * 86400
TARGET_TTL_S = 30 * 86400
MAX_PEERS = 512
MAX_TARGETS = 2048
MAX_EDGES = 8192
MAX_QUARANTINED = 2
MIN_RELIABILITY_SAMPLES = 3
PRUNE_EVERY_WRITES = 200
MAX_ROUTES = 4096
ROUTE_TTL_S = 14 * 86400
ROUTE_FRESH_S = 6 * 3600
ROUTE_SOURCES = ("measured", "probe", "playback")
_ROUTE_KEY_LEN = 64

_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS peers (
  node_id TEXT PRIMARY KEY, name TEXT NOT NULL, version TEXT NOT NULL,
  capabilities TEXT NOT NULL, first_seen INTEGER NOT NULL, last_seen INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS targets (
  target_id TEXT PRIMARY KEY, kind TEXT NOT NULL, name TEXT NOT NULL, model TEXT NOT NULL,
  formats TEXT NOT NULL, last_state TEXT NOT NULL, first_seen INTEGER NOT NULL,
  last_seen INTEGER NOT NULL, ok_count INTEGER NOT NULL DEFAULT 0,
  fail_count INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS edges (
  node_id TEXT NOT NULL, target_id TEXT NOT NULL, ok_count INTEGER NOT NULL DEFAULT 0,
  fail_count INTEGER NOT NULL DEFAULT 0, rtt_ms INTEGER, last_seen INTEGER NOT NULL,
  PRIMARY KEY (node_id, target_id));
CREATE TABLE IF NOT EXISTS route_outcomes (
  node_id TEXT NOT NULL, target_id TEXT NOT NULL, route TEXT NOT NULL,
  ok_count INTEGER NOT NULL DEFAULT 0, fail_count INTEGER NOT NULL DEFAULT 0,
  last_ok INTEGER, last_fail INTEGER, rtt_ms INTEGER, source TEXT NOT NULL,
  last_seen INTEGER NOT NULL, PRIMARY KEY (node_id, target_id, route));
CREATE INDEX IF NOT EXISTS route_outcomes_seen ON route_outcomes(last_seen);
CREATE INDEX IF NOT EXISTS peers_seen ON peers(last_seen);
CREATE INDEX IF NOT EXISTS targets_seen ON targets(last_seen);
CREATE INDEX IF NOT EXISTS edges_seen ON edges(last_seen);
"""


@dataclass(frozen=True)
class CachedPeer:
    node_id: str
    name: str
    version: str
    capabilities: tuple[str, ...]
    first_seen: int
    last_seen: int
    cached: bool = True


@dataclass(frozen=True)
class CachedTarget:
    target_id: str
    kind: str
    name: str
    model: str
    formats: tuple[str, ...]
    last_state: str
    last_seen: int
    reliability: float | None
    cached: bool = True


@dataclass(frozen=True)
class RouteOutcome:
    """Measured result of one route (``node_id`` reaching ``target_id`` via ``route``).

    ``fresh`` is False once the newest sample is older than ``ROUTE_FRESH_S``;
    stale history is context only and must not drive a route choice.
    """
    node_id: str
    target_id: str
    route: str
    ok_count: int
    fail_count: int
    last_ok: int | None
    last_fail: int | None
    rtt_ms: int | None
    source: str
    last_seen: int
    fresh: bool


@dataclass(frozen=True)
class CachedMesh:
    peers: tuple[CachedPeer, ...]
    targets: tuple[CachedTarget, ...]
    last_primary: str


class _Unusable(sqlite3.DatabaseError):
    """The file opened but this cache found it damaged or from a newer release."""


def _is_unusable(exc: sqlite3.DatabaseError) -> bool:
    """Quarantine only on positive evidence; full disk, read-only and permission
    failures leave a healthy cache where it is."""
    return isinstance(exc, _Unusable) or is_sqlite_corruption(exc)


class MeshCache:
    def __init__(self, path: str | os.PathLike[str], *,
                 wall: Callable[[], float] = time.time) -> None:
        self.path = Path(path)
        self._wall = wall
        self._lock = threading.RLock()
        self._db: sqlite3.Connection | None = None
        self._writes = 0
        self.recovered = False          # True when a corrupt file was quarantined

    # -- lifecycle ----------------------------------------------------------
    def open(self) -> MeshCache:
        with self._lock:
            if self._db is not None:
                return self
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self._chmod(self.path.parent, 0o700)
            try:
                self._db = self._connect()
            except sqlite3.DatabaseError as exc:
                if not _is_unusable(exc):
                    raise  # lock, full disk, permissions: never quarantine a healthy file
                self._quarantine()
                self._db = self._connect()
            self._prune_locked()
            return self

    def close(self) -> None:
        with self._lock:
            if self._db is not None:
                try:
                    self._db.close()
                finally:
                    self._db = None

    def _connect(self) -> sqlite3.Connection:
        db = connect_bounded(self.path, "background", check_same_thread=False)
        try:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA synchronous=NORMAL")
            if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise _Unusable("integrity check failed")
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version > SCHEMA_VERSION:
                raise _Unusable("cache is from a newer SmoothCast")
            db.executescript(_SCHEMA)
            db.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
            db.commit()
        except BaseException:  # noqa: BLE001 - close the database then re-raise
            db.close()
            raise
        for suffix in ("", "-wal", "-shm"):
            self._chmod(Path(str(self.path) + suffix), 0o600)
        return db

    @staticmethod
    def _chmod(path: Path, mode: int) -> None:
        if os.name == "posix":
            try:
                os.chmod(path, mode)
            except OSError:
                pass

    def _quarantine(self) -> None:
        self.recovered = True
        stamp = int(self._wall())
        for suffix in ("", "-wal", "-shm"):
            source = Path(str(self.path) + suffix)
            if source.exists():
                try:
                    if suffix == "":
                        source.rename(self.path.with_name(f"{self.path.name}.corrupt-{stamp}"))
                    else:
                        source.unlink()
                except OSError:
                    pass
        old = sorted(self.path.parent.glob(glob.escape(self.path.name) + ".corrupt-*"))
        for stale in old[:-MAX_QUARANTINED]:
            try:
                stale.unlink()
            except OSError:
                pass

    def _conn(self) -> sqlite3.Connection:
        if self._db is None:
            raise RuntimeError("mesh cache is not open")
        return self._db

    # -- writes ---------------------------------------------------------------
    def record_view(self, view: MeshView) -> None:
        """Upsert peers, targets and edge statistics from a live view."""
        now = int(self._wall())
        with self._lock:
            db = self._conn()
            for record in view.nodes:
                if record.node_id == view.local_id:
                    continue
                db.execute(
                    "INSERT INTO peers(node_id,name,version,capabilities,first_seen,last_seen)"
                    " VALUES(?,?,?,?,?,?) ON CONFLICT(node_id) DO UPDATE SET name=excluded.name,"
                    " version=excluded.version, capabilities=excluded.capabilities,"
                    " last_seen=excluded.last_seen",
                    (record.node_id, record.name, record.version,
                     ",".join(record.capabilities), now, now))
            edges = {(r.node_id, e.peer): e for r in view.nodes for e in r.edges
                     if e.peer_kind == "target"}
            for node_id, target in view.targets():
                ok = 1 if target.state == "ready" else 0
                bad = 1 if target.state == "unreachable" else 0
                db.execute(
                    "INSERT INTO targets(target_id,kind,name,model,formats,last_state,"
                    "first_seen,last_seen,ok_count,fail_count) VALUES(?,?,?,?,?,?,?,?,?,?)"
                    " ON CONFLICT(target_id) DO UPDATE SET kind=excluded.kind,"
                    " name=excluded.name, model=excluded.model, formats=excluded.formats,"
                    " last_state=excluded.last_state, last_seen=excluded.last_seen,"
                    " ok_count=ok_count+?, fail_count=fail_count+?",
                    (target.id, target.kind, target.name, target.model,
                     ",".join(target.formats), target.state, now, now, ok, bad, ok, bad))
                edge = edges.get((node_id, target.id))
                db.execute(
                    "INSERT INTO edges(node_id,target_id,ok_count,fail_count,rtt_ms,last_seen)"
                    " VALUES(?,?,?,?,?,?) ON CONFLICT(node_id,target_id) DO UPDATE SET"
                    " ok_count=ok_count+?, fail_count=fail_count+?,"
                    " rtt_ms=COALESCE(excluded.rtt_ms, rtt_ms), last_seen=excluded.last_seen",
                    (node_id, target.id, ok, bad, edge.rtt_ms if edge else None, now, ok, bad))
            db.commit()
            self._writes += 1
            if self._writes % PRUNE_EVERY_WRITES == 0:
                self._prune_locked()
            else:
                self._cap_locked()

    def record_route_outcome(self, node_id: str, target_id: str, route: str, ok: bool, *,
                             rtt_ms: int | None = None, source: str = "measured") -> bool:
        """Persist one measured route result; returns False for rejected input.

        Only identifiers, a short route label, counters, rtt and provenance are
        kept. Unknown provenance is rejected so guesses are never stored as facts.
        """
        if (source not in ROUTE_SOURCES
                or not all(isinstance(v, str) and 0 < len(v) <= _ROUTE_KEY_LEN
                           for v in (node_id, target_id, route))):
            return False
        if rtt_ms is not None and (type(rtt_ms) is not int or not 0 <= rtt_ms < 2**31):
            rtt_ms = None
        now = int(self._wall())
        good, bad = (1, 0) if ok else (0, 1)
        with self._lock:
            db = self._conn()
            db.execute(
                "INSERT INTO route_outcomes(node_id,target_id,route,ok_count,fail_count,"
                "last_ok,last_fail,rtt_ms,source,last_seen) VALUES(?,?,?,?,?,?,?,?,?,?)"
                " ON CONFLICT(node_id,target_id,route) DO UPDATE SET"
                " ok_count=ok_count+?, fail_count=fail_count+?,"
                " last_ok=COALESCE(excluded.last_ok, last_ok),"
                " last_fail=COALESCE(excluded.last_fail, last_fail),"
                " rtt_ms=COALESCE(excluded.rtt_ms, rtt_ms), source=excluded.source,"
                " last_seen=excluded.last_seen",
                (node_id, target_id, route, good, bad, now if ok else None,
                 None if ok else now, rtt_ms, source, now, good, bad))
            db.commit()
            self._writes += 1
            if self._writes % PRUNE_EVERY_WRITES == 0:
                self._prune_locked()
            else:
                self._cap_locked()
        return True

    def route_outcomes(self, target_id: str) -> tuple[RouteOutcome, ...]:
        """Remembered outcomes for a target, newest first, each marked fresh or stale."""
        now = int(self._wall())
        with self._lock:
            rows = self._conn().execute(
                "SELECT node_id,target_id,route,ok_count,fail_count,last_ok,last_fail,rtt_ms,"
                "source,last_seen FROM route_outcomes WHERE target_id=?"
                " ORDER BY last_seen DESC, node_id, route", (target_id,)).fetchall()
        return tuple(
            RouteOutcome(
                node_id=row[0],
                target_id=row[1],
                route=row[2],
                ok_count=row[3],
                fail_count=row[4],
                last_ok=row[5],
                last_fail=row[6],
                rtt_ms=row[7],
                source=row[8],
                last_seen=row[9],
                fresh=now - row[9] <= ROUTE_FRESH_S,
            )
            for row in rows
        )

    def invalidate_routes(self, *, target_id: str | None = None,
                          node_id: str | None = None) -> int:
        """Drop route history after a topology change; at least one key is required."""
        clauses, args = [], []
        for column, value in (("target_id", target_id), ("node_id", node_id)):
            if value is not None:
                clauses.append(f"{column}=?")
                args.append(value)
        if not clauses:
            return 0
        with self._lock:
            db = self._conn()
            removed = db.execute("DELETE FROM route_outcomes WHERE " + " AND ".join(clauses),
                                 args).rowcount
            db.commit()
            return removed

    def route_count(self) -> int:
        with self._lock:
            return self._conn().execute("SELECT COUNT(*) FROM route_outcomes").fetchone()[0]

    def set_last_primary(self, node_id: str) -> None:
        if not isinstance(node_id, str) or len(node_id) != 32:
            return
        with self._lock:
            db = self._conn()
            db.execute("INSERT INTO meta(key,value) VALUES('last_primary',?)"
                       " ON CONFLICT(key) DO UPDATE SET value=excluded.value", (node_id,))
            db.commit()

    def forget(self) -> None:
        """Forget network: delete the database and every sidecar file atomically."""
        with self._lock:
            self.close()
            for suffix in ("", "-wal", "-shm"):
                try:
                    Path(str(self.path) + suffix).unlink()
                except FileNotFoundError:
                    pass
            for stale in self.path.parent.glob(glob.escape(self.path.name) + ".corrupt-*"):
                try:
                    stale.unlink()
                except OSError:
                    pass

    # -- bounds ------------------------------------------------------------------
    def _prune_locked(self) -> None:
        db = self._conn()
        now = int(self._wall())
        db.execute("DELETE FROM peers WHERE last_seen < ?", (now - PEER_TTL_S,))
        db.execute("DELETE FROM targets WHERE last_seen < ?", (now - TARGET_TTL_S,))
        db.execute("DELETE FROM edges WHERE last_seen < ?", (now - TARGET_TTL_S,))
        db.execute("DELETE FROM route_outcomes WHERE last_seen < ?", (now - ROUTE_TTL_S,))
        db.commit()
        self._cap_locked()

    def _cap_locked(self) -> None:
        db = self._conn()
        for table, key, cap in (("peers", "node_id", MAX_PEERS),
                                ("targets", "target_id", MAX_TARGETS)):
            db.execute(f"DELETE FROM {table} WHERE {key} IN (SELECT {key} FROM {table}"
                       f" ORDER BY last_seen DESC LIMIT -1 OFFSET ?)", (cap,))
        db.execute("DELETE FROM edges WHERE rowid IN (SELECT rowid FROM edges"
                   " ORDER BY last_seen DESC LIMIT -1 OFFSET ?)", (MAX_EDGES,))
        db.execute("DELETE FROM route_outcomes WHERE rowid IN (SELECT rowid FROM route_outcomes"
                   " ORDER BY last_seen DESC LIMIT -1 OFFSET ?)", (MAX_ROUTES,))
        db.commit()

    # -- reads -----------------------------------------------------------------------
    def load(self) -> CachedMesh:
        """Everything remembered, newest first. All entries are ``cached=True``."""
        with self._lock:
            db = self._conn()
            peers = tuple(CachedPeer(
                node_id, name, version, tuple(c for c in caps.split(",") if c),
                first, last) for node_id, name, version, caps, first, last in db.execute(
                "SELECT node_id,name,version,capabilities,first_seen,last_seen FROM peers"
                " ORDER BY last_seen DESC, node_id"))
            targets = tuple(CachedTarget(
                tid, kind, name, model, tuple(f for f in formats.split(",") if f), state,
                last, self._ratio(ok, bad))
                for tid, kind, name, model, formats, state, last, ok, bad in db.execute(
                    "SELECT target_id,kind,name,model,formats,last_state,last_seen,ok_count,"
                    "fail_count FROM targets ORDER BY last_seen DESC, target_id"))
            row = db.execute("SELECT value FROM meta WHERE key='last_primary'").fetchone()
            return CachedMesh(peers, targets, row[0] if row else "")

    @staticmethod
    def _ratio(ok: int, bad: int) -> float | None:
        total = ok + bad
        return None if total < MIN_RELIABILITY_SAMPLES else ok / total

    def reliability(self, target_id: str) -> float | None:
        with self._lock:
            row = self._conn().execute(
                "SELECT ok_count, fail_count FROM targets WHERE target_id=?",
                (target_id,)).fetchone()
            return None if row is None else self._ratio(*row)

    def edge_stats(self, node_id: str, target_id: str) -> tuple[float | None, int | None]:
        """(success ratio, last rtt) for a node reaching a target, from history."""
        with self._lock:
            row = self._conn().execute(
                "SELECT ok_count, fail_count, rtt_ms FROM edges WHERE node_id=? AND target_id=?",
                (node_id, target_id)).fetchone()
            return (None, None) if row is None else (self._ratio(row[0], row[1]), row[2])

    def counts(self) -> dict[str, int]:
        with self._lock:
            db = self._conn()
            return {t: db.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
                    for t in ("peers", "targets", "edges")}

    def known_target_ids(self) -> set[str]:
        with self._lock:
            return {r[0] for r in self._conn().execute("SELECT target_id FROM targets")}


def persist_control_timing(read: Callable[[], dict], generation: str, *,
                           db_path: Path | None = None) -> bool:
    """Developer-enrolled local snapshot only; call on the cache worker.

    The installed process supplies its own revision, not the publisher's
    checkout identity. A single atomic file replaces the previous sample.
    """
    import re
    import install_store
    import store
    import version

    target = db_path if db_path is not None else install_store.database_path()
    marker = target.with_name("developer-telemetry.enabled")
    if marker.is_symlink() or not marker.is_file():
        return False
    if not re.fullmatch(r"[0-9a-f]{16}", generation):
        return False
    timing = read()
    lanes = ("urgent_wait", "normal_lateness", "urgent_run", "normal_run", "reader_run")
    buckets = [10, 50, 100, 250]

    def bounded(value):
        return type(value) is int and 0 <= value < 2**53

    if not isinstance(timing, dict) or timing.get("bucket_upper_ms") != buckets:
        return False
    pending, hist = timing.get("pending"), timing.get("histograms")
    if not isinstance(pending, dict) or not isinstance(hist, dict):
        return False
    if any(not bounded(pending.get(key)) for key in ("urgent", "normal")):
        return False
    clean = {}
    for lane in lanes:
        item = hist.get(lane)
        if not isinstance(item, dict):
            return False
        counts, maximum = item.get("counts"), item.get("max_ms")
        if (not isinstance(counts, list) or len(counts) != len(buckets) + 1
                or not all(bounded(n) for n in counts) or not bounded(maximum)):
            return False
        clean[lane] = {"counts": list(counts), "max_ms": maximum}
    revision = version.RUNNING_REVISION
    payload = {
        "observed_at": int(time.time()),
        "build_sha": revision if re.fullmatch(r"[0-9a-f]{40}", revision or "") else "",
        "generation": generation,
        "bucket_upper_ms": buckets,
        "pending": {key: pending[key] for key in ("urgent", "normal")},
        "histograms": clean,
    }
    if "slow_callbacks" in timing:
        from mesh_udp import valid_slow_callbacks
        slow = timing["slow_callbacks"]
        if not valid_slow_callbacks(slow):
            return False
        payload["slow_callbacks"] = {kind: dict(stats) for kind, stats in slow.items()}
    if "timer_admission" in timing:
        from mesh_udp import valid_timer_admission
        admission = timing["timer_admission"]
        if not valid_timer_admission(admission):
            return False
        payload["timer_admission"] = dict(admission)
    from sqlite_observe import metrics as db_metrics
    payload["sqlite_timing"] = db_metrics.snapshot()
    return store.Store(target.with_name("control-timing.json")).write(payload)


class CacheWriter:
    """One generation-owned writer, with at most one pending view and primary.

    The mesh loop only publishes immutable snapshots. A slow disk never holds
    its event-loop thread; obsolete queued snapshots are replaced, not stacked.
    Closing discards pending advisory metadata and the worker owns final close.
    """

    def __init__(self, cache: MeshCache, on_error: Callable[[BaseException], None], *,
                 sample_control: Callable[[], bool] | None = None) -> None:
        self._cache = cache
        self._on_error = on_error
        self._sample_control = sample_control
        self._condition = threading.Condition()
        self._view: MeshView | None = None
        self._primary: str | None = None
        self._closed = False
        import task_runtime
        runtime = task_runtime.shared()
        self._scope = runtime.scope()
        thread = runtime.spawn_daemon(
            "mesh-cache-writer", self._scope, self._run,
            thread_name="smoothcast-mesh-cache")
        if thread is None:
            self._scope.cancel()
            raise RuntimeError("mesh cache writer runtime is unavailable")
        self.thread: threading.Thread = thread

    def submit(self, *, view: MeshView | None = None, primary: str | None = None) -> None:
        with self._condition:
            if self._closed:
                return
            if view is not None:
                self._view = view
            if primary is not None:
                self._primary = primary
            self._condition.notify()

    def stop(self, timeout: float = 0.2) -> bool:
        self._scope.cancel()
        with self._condition:
            self._closed = True
            self._view = None
            self._primary = None
            self._condition.notify()
        self.thread.join(timeout)
        return not self.thread.is_alive()

    def _run(self, scope) -> None:
        try:
            while not scope.cancelled:
                with self._condition:
                    self._condition.wait_for(
                        lambda: (self._closed or scope.cancelled or self._view is not None
                                 or self._primary is not None), timeout=0.1)
                    if self._closed or scope.cancelled:
                        return
                    view, primary = self._view, self._primary
                    self._view = self._primary = None
                if view is not None:
                    self._write(lambda: self._cache.record_view(view))
                    if self._sample_control is not None and not scope.cancelled:
                        self._write(self._sample_control)
                if primary is not None:
                    with self._condition:
                        if self._closed:
                            continue
                    self._write(lambda: self._cache.set_last_primary(primary))
        finally:
            self._write(self._cache.close)

    def _write(self, operation: Callable[[], object]) -> None:
        try:
            operation()
        except Exception as exc:  # noqa: BLE001 - cache is advisory, failure must not kill networking
            self._on_error(exc)


def cached_records(cache: CachedMesh, live_ids: set[str]) -> list[mm.NodeRecord]:
    """Placeholder records (``name`` only) for UI warm start; live peers are skipped."""
    return [mm.NodeRecord(node_id=p.node_id, boot_id="0" * 32, name=p.name, version=p.version,
                          capabilities=p.capabilities)
            for p in cache.peers if p.node_id not in live_ids]


__all__ = ["CachedMesh", "CachedPeer", "CachedTarget", "MeshCache", "RouteOutcome", "cached_records"]
