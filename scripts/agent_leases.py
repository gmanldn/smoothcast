"""Short ship-time file leases (#3048).

Work is done in a private worktree holding only an advisory scope. The file
lease is taken for just the files in the real diff, at ship time, for a few
minutes: auto-extended while ship runs, released when the PR (with auto-merge)
exists, on any exit, and swept if the owning process died.

Pure helpers plus a small lifecycle class; GitHub I/O is injected by agent.py.
"""
from __future__ import annotations

import atexit
import json
import os
import signal
import threading
from datetime import timedelta
import time
from pathlib import Path

SHIP_TTL = 8          # minutes; extended every SHIP_BEAT seconds while ship runs
SHIP_TTL_MIN, SHIP_TTL_MAX = 3, 15
SHIP_BEAT = 180
ACQUIRE_TRIES, ACQUIRE_WAIT = 3, 15
LAST_STATS: dict = {}  # lease conflict/wait metrics of the latest ShipLease.begin (read by ship_telemetry)
WORK_TTL = 15         # minutes; work leases are advisory and lapse unless the worker beats (#3269)
WORK_TTL_MIN, WORK_TTL_MAX = 10, 15


def clamp_work_ttl(raw) -> int:
    """Work leases are short and advisory; malformed values get the maximum (conservative)."""
    if raw is None:
        return WORK_TTL
    try:
        return min(max(int(raw), WORK_TTL_MIN), WORK_TTL_MAX)
    except (TypeError, ValueError):
        return WORK_TTL_MAX


class LocalLeaseTable:
    """Host-wide per-issue lease table in the git common dir (#3269).

    Fast path for agents on one machine: flock-serialised, no GitHub round trip. The
    issue comment stays the cross-host record. Any I/O trouble reports "unavailable"
    and the caller falls back to the comment protocol. Only TTL expiry frees a lease
    (agent.py processes are short-lived, so pid liveness proves nothing); an owner may
    only release its own entry.
    """

    def __init__(self, root: Path):
        self.root = Path(root)

    def _path(self, issue: int) -> Path:
        return self.root / f"issue-{int(issue)}.json"

    def _read(self, issue: int) -> dict | None:
        try:
            data = json.loads(self._path(issue).read_text(encoding="utf-8"))
            return data if isinstance(data, dict) and isinstance(data.get("agent"), str) else None
        except (OSError, ValueError):
            return None

    def holder(self, issue: int, now: float | None = None) -> str | None:
        rec = self._read(issue)
        now = time.time() if now is None else now
        if rec and isinstance(rec.get("expires"), (int, float)) and rec["expires"] > now:
            return rec["agent"]
        return None

    def _locked(self):
        import contextlib
        import fcntl

        @contextlib.contextmanager
        def ctx():
            self.root.mkdir(parents=True, exist_ok=True)
            fd = os.open(self.root / ".lock", os.O_CREAT | os.O_RDWR, 0o600)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX)
                yield
            finally:
                os.close(fd)  # closing drops the flock
        return ctx()

    def acquire(self, issue: int, agent: str, ttl_min: int, now: float | None = None) -> tuple[str, str]:
        """("ok", me) | ("held", other) | ("unavailable", "")."""
        now = time.time() if now is None else now
        try:
            with self._locked():
                other = self.holder(issue, now)
                if other and other != agent:
                    return "held", other
                tmp = self._path(issue).with_suffix(f".{os.getpid()}.tmp")
                pid = os.getpid()  # creator, so prune can reap an orphan of a failed start (#3417)
                tmp.write_text(json.dumps({"agent": agent, "expires": now + ttl_min * 60, "pid": pid,
                                           "started": _starttime(pid)}), encoding="utf-8")
                os.replace(tmp, self._path(issue))
                return "ok", agent
        except (OSError, ImportError):
            return "unavailable", ""

    def orphans(self, known_agents: set[str], alive=None, now: float | None = None) -> list[tuple[int, str]]:
        """Live entries whose agent id no worktree records and whose creating process is dead.

        A start that failed after acquire leaves such an entry; nothing else can release it
        before its TTL. Entries without a pid record (older writers) are left to expire.
        """
        alive = pid_alive if alive is None else alive
        now = time.time() if now is None else now
        out = []
        for path in sorted(self.root.glob("issue-*.json")):
            try:
                issue = int(path.stem.split("-", 1)[1])
            except (IndexError, ValueError):
                continue
            rec = self._read(issue)
            if (not rec or rec["agent"] in known_agents or self.holder(issue, now) is None
                    or type(rec.get("pid")) is not int):
                continue
            if not alive(rec["pid"], rec.get("started")):
                out.append((issue, rec["agent"]))
        return out

    def release(self, issue: int, agent: str) -> bool:
        try:
            with self._locked():
                rec = self._read(issue)
                if not rec or rec["agent"] != agent:
                    return False
                self._path(issue).unlink()
                return True
        except (OSError, ImportError):
            return False


def clamp_ship_ttl(raw) -> int:
    """Ship leases are short; malformed values get the maximum (conservative)."""
    if raw is None:
        return SHIP_TTL
    try:
        return min(max(int(raw), SHIP_TTL_MIN), SHIP_TTL_MAX)
    except (TypeError, ValueError):
        return SHIP_TTL_MAX


def ship_conflicts(changed, claims: list[dict], me: str, issue: int, lease_paths, now=None) -> list[str]:
    """Other agents' live exclusive/ship leases that overlap the files really changed.

    Advisory work-phase scopes never block; only held leases on actual diff files do.
    """
    files = lease_paths(set(changed))
    out = []
    for c in claims:
        if c["agent"] == me or c.get("phase") == "work":
            continue
        hit = files & lease_paths(c["files"])
        if hit:
            eta = ""
            if now is not None and c.get("at") is not None and c.get("ttl"):
                mins = max(0, int((c["at"] + timedelta(minutes=c["ttl"]) - now).total_seconds() // 60) + 1)
                eta = f"; frees in at most ~{mins} min"
            out.append(f"#{c['issue']} ({c['agent']}) holds {', '.join(sorted(hit)[:3])}{eta}")
    return out


def pid_alive(pid: int, started: str | None = None) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    if started:  # guard against pid reuse where /proc is available
        try:
            now = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[19]
        except (OSError, IndexError):
            return True
        return now == started
    return True


def _starttime(pid: int) -> str | None:
    try:
        return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[19]
    except (OSError, IndexError):
        return None


def write_pid(pid_dir: Path, agent: str, issue: int) -> None:
    pid_dir.mkdir(parents=True, exist_ok=True)
    (pid_dir / f"{agent}.json").write_text(json.dumps(
        {"pid": os.getpid(), "started": _starttime(os.getpid()), "issue": issue}), encoding="utf-8")


def clear_pid(pid_dir: Path, agent: str) -> None:
    (pid_dir / f"{agent}.json").unlink(missing_ok=True)


def dead_ship_leases(claims: list[dict], pid_dir: Path, alive=pid_alive) -> list[dict]:
    """Live ship leases whose recorded local owner process is gone.

    Only claims with a local pid record are judged; foreign leases are never touched.
    """
    dead = []
    for c in claims:
        if c.get("phase") != "ship":
            continue
        try:
            rec = json.loads((pid_dir / f"{c['agent']}.json").read_text(encoding="utf-8"))
            pid = int(rec["pid"])
        except (OSError, ValueError, KeyError, TypeError):
            continue
        if not alive(pid, rec.get("started")):
            dead.append(c)
    return dead


class ShipLease:
    """Acquire for the diff, heartbeat while running, release once on any exit."""

    def __init__(self, acquire, release, *, pid_dir: Path | None = None, agent: str = "",
                 issue: int = 0, sleep=time.sleep, beat: float = SHIP_BEAT):
        self.acquire_fn, self.release_fn = acquire, release
        self.pid_dir, self.agent, self.issue = pid_dir, agent, issue
        self.sleep, self.beat = sleep, beat
        self.held = False
        self.stats = {"attempts": 0, "conflicts": 0, "waited": 0.0, "acquired": False}
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._hooked = False

    def begin(self, files) -> bool:
        files = sorted(files)
        if not files:
            return True  # nothing lease-worthy in the diff
        if self.held:
            return True
        LAST_STATS.clear()
        LAST_STATS.update(self.stats)
        for attempt in range(ACQUIRE_TRIES):
            self.stats["attempts"] += 1
            if self.acquire_fn(files, False):
                break
            self.stats["conflicts"] += 1
            if attempt + 1 < ACQUIRE_TRIES:
                self.stats["waited"] = round(self.stats["waited"] + ACQUIRE_WAIT, 3)
                self.sleep(ACQUIRE_WAIT)
            LAST_STATS.update(self.stats)
        else:
            return False
        self.stats["acquired"] = True
        LAST_STATS.update(self.stats)
        self.held = True
        self._stop.clear()
        if self.pid_dir:
            try:
                write_pid(self.pid_dir, self.agent, self.issue)
            except OSError:
                pass
        self._files = files
        if self.beat:
            threading.Thread(target=self._loop, daemon=True).start()
        if not self._hooked:
            self._hooked = True
            atexit.register(self.end)
            if threading.current_thread() is threading.main_thread():
                prev = signal.getsignal(signal.SIGTERM)

                def on_term(signum, frame):
                    self.end()
                    if callable(prev):
                        prev(signum, frame)
                    raise SystemExit(128 + signum)
                signal.signal(signal.SIGTERM, on_term)
        return True

    def _loop(self) -> None:
        while not self._stop.wait(self.beat):
            with self._lock:
                if not self.held:
                    return
                try:
                    self.acquire_fn(self._files, True)
                except Exception:  # noqa: BLE001 - a missed beat only shortens the lease
                    pass

    def end(self) -> None:
        with self._lock:
            if not self.held:
                return
            self.held = False
            self._stop.set()
            try:
                self.release_fn()
            except Exception as exc:  # noqa: BLE001 - lease then expires by TTL
                print(f"note: ship lease not released ({exc}); it expires in minutes")
            if self.pid_dir:
                try:
                    clear_pid(self.pid_dir, self.agent)
                except OSError:
                    pass
