# SQLite engineering contract (#5758, parent #5757)

Inventory of every runtime `sqlite3.connect` owner in `src/`, with its current
busy budget. This is the baseline for shared connection helpers; it changes
no behaviour. `tests/test_sqlite_inventory.py` fails when a module opens a
connection without being listed here.

Rules for new or changed connections:

- Every connection has an explicit, bounded busy budget (connect `timeout=` or
  `PRAGMA busy_timeout`). No unbounded waits, no blanket PRAGMA rewrite.
- UI/event-loop callers use short budgets and run off-thread; long budgets
  belong to background workers only.
- Read-only inspection uses `mode=ro` URIs and never creates or repairs files.
- Corruption quarantine needs positive corruption evidence, not busy/locked.
- Migrations are additive and atomic; no destructive migration without an
  owner-approved backup (`src/sqlite_backup.py`).
- Contention is measured via `src/sqlite_observe.py` (wait/held/busy buckets).

## Inventory

| Module | Role | Busy budget | Notes |
|---|---|---|---|
| `src/install_store.py` | per-install state | 0 ms probe, 1500 ms ops | WAL, synchronous=NORMAL |
| `src/media_catalogue.py` | media catalogue | 5 s | `sqlite_busy.connect_bounded("background")`, synchronous=FULL |
| `src/media_knowledge.py` | persistent media knowledge | 0.15 s rw, ro reads | `sqlite_busy.connect_bounded("interactive")`, observed |
| `src/external_metadata_cache.py` | external metadata cache | 0.15 s rw, ro reads | `sqlite_busy.connect_bounded("interactive")` |
| `src/mesh_cache.py` | mesh cache | 5 s (`connect_bounded` background) | WAL, synchronous=NORMAL, observed |
| `src/mesh_roles.py` | mesh roles (vote ballot) | 0.15 s | `sqlite_busy.connect_bounded("interactive")`, fail closed, synchronous=EXTRA |
| `src/replica_store.py` | mesh replica | 5 s | `sqlite_busy.connect_bounded("background")`, observed |
| `src/library_index.py` | library index v1 | 5 s (`connect_bounded` background) | busy_timeout=5000 |
| `src/library_index_v2.py` | library index v2 | 5 s | `sqlite_busy.connect_bounded("background")` |
| `src/importers.py` | foreign DB import | default | read-only |
| `src/plex_library_db.py` | copy of a Plex library | 5 s (`connect_bounded` background) | original opened `mode=ro&immutable=1`; pending WAL/journal is merged only on a private temporary copy |
| `src/plex_library_import.py` | local library index, read for matching | 5 s (`connect_bounded` background) | `mode=ro`; writes go through `tv_apps_store`'s connection in one transaction |
| `src/diagnostics.py` | diagnostics probe | default | read-only / :memory: |
| `src/sqlite_busy.py` | shared bounded connect helper | named budget | adopted per owner |
| `src/sqlite_backup.py` | backup/verify/restore | 5 s | read-only source; restore moves the damaged db aside, never deletes |
| `src/sqlite_backup_restore.py` | authoritative backup restore verification | 5 s default | Candidates and staged restores use read-only `mode=ro`; SQLite's default connection timeout is implicit here |
| `src/sqlite_maintenance.py` | passive WAL checkpoint, optimize | 0.15 s (`connect_bounded` interactive) | deferred under playback pressure, lock reported not raised |
| `src/sqlite_housekeeping.py` | sole caller of maintenance/backup; run by `LibraryIndexer._run` after each scan (#5766) | inherits callee budgets | no connection of its own; deferred while `busy()`; backs up only if newest backup is over `BACKUP_INTERVAL` (24 h) old, keeping `BACKUP_KEEP` (3); backups in `<db dir>/backups`. Also covers `install_store` and `replica_store` (`default_targets()`, wired by `portal_library_attach`); `media_catalogue` is per upload root and not yet covered |
| `src/transfer_journal.py` | resumable transfer committed offsets (wired into `transfer_session.Transfers`) | 5 s (`connect_bounded` background) | WAL, synchronous=FULL; only confirmed-durable offsets |
| `src/replica_freshness.py` | read-only replica freshness probe (`mode=ro`, `query_only`) | 0.05 s | any `sqlite3.Error` reports unknown; symlinked or non-regular files are never opened |

Follow-up slices: classify `importers`, `diagnostics` budgets;
shared connect helper adopted by one owner at a time with contention tests.
