"""Short ship-time file leases (#3048).

Work is done in a private worktree holding only an advisory scope. The file
lease is taken for just the files in the real diff, at ship time, for a few
minutes: auto-extended while ship runs, released when the PR (with auto-merge)
exists, on any exit, and swept if the owning process died.

Pure helpers plus a small lifecycle class; GitHub I/O is injected by agent.py.
"""
from __future__ import annotations

import atexit
import contextlib
import errno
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


# A single platform-aware kernel lock for both local coordination tables.
# Never delete the lock file: all participants must lock the same file identity.
LOCAL_LOCK_WAIT = 5.0


@contextlib.contextmanager
def _table_lock(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_BINARY", 0)
    fd = os.open(path, flags, 0o600)
    try:
        if _IS_WINDOWS:
            import msvcrt
            deadline = time.monotonic() + LOCAL_LOCK_WAIT
            while True:
                os.lseek(fd, 0, os.SEEK_SET)
                try:
                    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                    break
                except OSError as exc:
                    if exc.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                        raise
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise TimeoutError("local lease table lock is busy") from exc
                    time.sleep(min(0.025, remaining))
        else:
            import fcntl
            fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        # The OS releases the byte-range lock/flock on close, even on failure.
        os.close(fd)


class LocalLeaseTable:
    """Host-wide per-issue lease table in the git common dir (#3269).

    Fast path for agents on one machine: kernel-lock serialised, no GitHub round trip. The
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
        return _table_lock(self.root / ".lock")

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


_IS_WINDOWS = os.name == "nt"


def _pid_alive_windows(pid: int) -> bool:  # pragma: no cover - only a real Windows host reaches this
    """Query-only probe mirroring ``src/ipc_platform.pid_alive``; never signals."""
    try:
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.restype = wintypes.HANDLE
        k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k32.GetExitCodeProcess.restype = wintypes.BOOL
        k32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = k32.OpenProcess(0x1000, False, int(pid))  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return ctypes.get_last_error() == 5  # access denied = exists; invalid parameter = gone
        try:
            code = wintypes.DWORD()
            if not k32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return True
            return code.value == 259  # STILL_ACTIVE
        finally:
            k32.CloseHandle(handle)
    except (OSError, AttributeError, ValueError):
        return True  # cannot tell: never invent a dead owner


def pid_alive(pid: int, started: str | None = None) -> bool:
    if not pid or pid <= 0:
        return False
    if _IS_WINDOWS:
        # os.kill(pid, 0) on Windows is GenerateConsoleCtrlEvent(CTRL_C_EVENT):
        # it Ctrl+C's the whole console group (killed the Windows suite, #4139).
        return pid <= 0xFFFFFFFF and _pid_alive_windows(pid)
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


# --- Fair, bounded wait for overlapping ship leases (#3513) -----------------
# A foreign ship lease on a file in this diff used to end ship with exit 3 at
# once (49 of 426 ships on one host, 4 Dec 2026). Ship leases live for minutes,
# so waiting is cheaper than a rerun. Waiters on this host queue in FIFO order
# per overlapping file; nothing here edits, extends or releases another agent's
# lease, and the issue-comment lease stays the only cross-host record.

SHIP_WAIT_DEFAULT = 600.0   # seconds; SC_SHIP_LEASE_WAIT overrides, 0 restores the immediate exit
SHIP_WAIT_MAX = 3600.0
SHIP_WAIT_POLL = 20.0
SHIP_WAIT_POLL_MAX = 60.0  # unchanged blockers back off to this; each poll is a claim-feed read (#6931)
QUEUE_STALE = 2 * 3600      # an entry older than this is dropped even if its pid looks alive


def ship_wait_budget(env=None) -> float:
    raw = (os.environ if env is None else env).get("SC_SHIP_LEASE_WAIT", "")
    try:
        value = float(raw) if str(raw).strip() else SHIP_WAIT_DEFAULT
    except ValueError:
        return SHIP_WAIT_DEFAULT
    return min(max(value, 0.0), SHIP_WAIT_MAX) if value == value else SHIP_WAIT_DEFAULT


class ShipQueue:
    """Host-wide FIFO of ships waiting for overlapping leases (locked JSON, git common dir).

    Entries are keyed by agent id and ordered by a monotonic ticket. A waiter
    may proceed only when no live earlier entry overlaps its files. Dead or
    stale entries are pruned under the lock. I/O trouble degrades to no queue
    (plain bounded wait), never to a stolen turn.
    """

    def __init__(self, path: Path, alive=None, clock=time.time):
        self.path = Path(path)
        self.alive = pid_alive if alive is None else alive
        self.clock = clock

    def _locked(self):
        return _table_lock(self.path.with_name(self.path.name + ".lock"))

    def _load(self) -> dict:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {"next": 1, "waiting": {}}
        if not isinstance(data, dict) or not isinstance(data.get("waiting"), dict):
            return {"next": 1, "waiting": {}}
        return data

    def _save(self, data: dict) -> None:
        tmp = self.path.with_name(f".{self.path.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(data, sort_keys=True), encoding="utf-8")
        os.replace(tmp, self.path)

    def _live(self, data: dict) -> dict:
        now = self.clock()
        keep = {}
        for agent, entry in data["waiting"].items():
            try:
                fresh = now - float(entry["ts"]) < QUEUE_STALE
                running = self.alive(int(entry["pid"]), entry.get("started"))
            except (KeyError, TypeError, ValueError):
                continue
            if fresh and running:
                keep[agent] = entry
        data["waiting"] = keep
        return data

    def join(self, agent: str, issue: int, files) -> int | None:
        try:
            with self._locked():
                data = self._live(self._load())
                entry = data["waiting"].get(agent)
                if entry is None:
                    seq = int(data.get("next", 1))
                    data["next"] = seq + 1
                    pid = os.getpid()
                    entry = {"seq": seq, "issue": int(issue), "files": sorted(files), "pid": pid,
                             "started": _starttime(pid), "ts": self.clock()}
                    data["waiting"][agent] = entry
                self._save(data)
                return int(entry["seq"])
        except (OSError, ImportError, ValueError):
            return None

    def ahead(self, agent: str, files) -> list[dict]:
        """Live earlier waiters (other agents) whose files overlap *files*."""
        files = set(files)
        try:
            with self._locked():
                data = self._live(self._load())
                self._save(data)
        except (OSError, ImportError, ValueError):
            return []
        mine = data["waiting"].get(agent)
        limit = int(mine["seq"]) if mine else float("inf")
        return sorted((dict(e, agent=a) for a, e in data["waiting"].items()
                       if a != agent and int(e["seq"]) < limit and files & set(e["files"])),
                      key=lambda e: e["seq"])

    def leave(self, agent: str) -> None:
        try:
            with self._locked():
                data = self._load()
                if data["waiting"].pop(agent, None) is not None:
                    self._save(data)
        except (OSError, ImportError, ValueError):
            pass


def wait_for_leases(blockers, *, budget: float, files, agent: str = "", issue: int = 0,
                    queue: ShipQueue | None = None, poll: float = SHIP_WAIT_POLL,
                    max_poll: float | None = None, sleep=time.sleep, clock=time.monotonic, say=print,
                    slot=None) -> bool:
    """Bounded FIFO wait until ``blockers()`` is empty and no earlier local waiter overlaps.

    ``blockers()`` returns one line per foreign lease still held on these files
    (holder and remaining TTL; see ``ship_conflicts``). True means go; this
    agent stays queued (so later waiters keep their place behind it) until the
    caller has its own lease and calls ``queue.leave``. False means the budget
    ran out; the reason names every holder and waiter still in the way.

    A *slot* (``ship_slots.Slot``) is released before the first sleep and taken back
    once the way is clear, then everything is checked again. Time spent queueing for
    the slot is not charged to *budget*. On False the slot stays released.
    """
    files = set(files)
    start = clock()
    joined = False
    last: tuple = ()
    delay = poll
    parked = False
    while True:
        held = list(blockers())
        ahead = queue.ahead(agent, files) if queue is not None else []
        if (held or ahead) and queue is not None and not joined:
            joined = queue.join(agent, issue, files) is not None
            ahead = queue.ahead(agent, files)
        if not held and not ahead:
            if not parked:
                return True
            queued_at = clock()
            slot.take()
            start += clock() - queued_at
            parked, last = False, ()
            continue  # a lease may have appeared while queueing for the slot
        waiting_on = held + [f"queued ship #{e['issue']} ({e['agent']}) waits ahead for "
                             f"{', '.join(sorted(files & set(e['files']))[:3])}" for e in ahead]
        remaining = budget - (clock() - start)
        if remaining <= 0:
            say(f"ship lease wait gave up after {budget:.0f}s (SC_SHIP_LEASE_WAIT); still in the way:")
            for line in waiting_on:
                say(f"  {line}")
            return False
        if tuple(waiting_on) != last:
            say(f"waiting up to {remaining:.0f}s for overlapping ship leases (never taking them over):")
            for line in waiting_on:
                say(f"  {line}")
            last = tuple(waiting_on)
            delay = poll
        if slot is not None and not parked:
            say("ship slot released while waiting; it rejoins the slot queue at its original place")
            slot.release()
            parked = True
        sleep(min(delay, remaining))
        if max_poll is not None:
            delay = min(delay * 1.5, max_poll)
