# Per-install state database

SmoothCast creates `install-state.sqlite3` under the existing per-user state
directory: `$XDG_STATE_HOME/cast-control` on Linux, `~/Library/Application
Support/cast-control` on macOS (unless an absolute `XDG_STATE_HOME` is set), or
`%APPDATA%/cast-control` on Windows. If `XDG_STATE_HOME` is unset on Linux,
the default is `~/.local/state/cast-control`. This location is independent
of the versioned app folder, so upgrades and uninstalling app files leave this
database in place. Back it up or remove it using the same policy as other
SmoothCast user state.

The frozen PyInstaller application explicitly includes Python's `sqlite3` and
`_sqlite3` modules. PyInstaller's native dependency collection places the
SQLite library required by `_sqlite3` in the platform payload; the app does not
invoke an external `sqlite3` command or require a separately installed Python.
The application therefore uses the SQLite build supplied with its packaged
runtime instead of attempting to link a second native SQLite implementation.

`install_store.initialize()` creates the schema transactionally on first
launch, records the current schema version (2), preserves a generated install UUID and
first-seen time, and refreshes app version, source revision, OS name/release,
architecture, Python version, SQLite version, install kind, and last-seen time.
Future schema changes must use a new transactional migration and increase
`PRAGMA user_version`; a newer database schema makes an older app fail closed.

Activity is local and bounded to the newest 2,000 rows, none older than 30 days. The initial event is
`application_start`, with only the app version and build revision. Additional
callers may use `append_activity()` with an event type up to 64 characters and
compact JSON details up to 2,048 characters. Store only operational facts that
follow an explicit allowlist. Never put media paths, user filenames, account
tokens, credentials, or arbitrary environment values in metadata or event
details. `recent_activity()` reads a bounded newest-first tail. WAL mode, a
1.5-second busy timeout, and short transactions support multiple app processes.
Initialization runs in a background daemon thread; a write or migration error
is reported to stderr and cannot stop playback or block the GTK thread.

On filesystems where SQLite cannot enable WAL, database initialization reports
the error and the app continues without this optional store. No database data
is uploaded. The database can be copied while SmoothCast is stopped; while it
is running, copy the database together with its `-wal` and `-shm` sidecars, or
use SQLite's online backup API.
