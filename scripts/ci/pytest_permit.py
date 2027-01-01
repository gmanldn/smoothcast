"""Pytest plugin: every pytest run takes a host-wide process permit (#3271, #2566).

About thirty pytest processes from many sessions used to run without a permit, starving
the budgeted ones. The controller process now reserves ``weight`` slots from
``process_budget`` (weight = the xdist worker count, at least 1) for the whole session
and releases them at the end. xdist workers never acquire (they are covered by the
controller's weight).

* ``SMOOTHCAST_PERMIT_HELD`` set (by ``process_budget.run_bounded``/ship/batch_certify):
  a parent already holds the permit, so nothing is acquired (no double counting).
* ``SMOOTHCAST_PYTEST_PERMIT=0``: opt out, honoured only while the host is healthy. If load1 is above
  ``SMOOTHCAST_PYTEST_GATE_LOAD`` (default 16) or MemAvailable is below
  ``SMOOTHCAST_PYTEST_GATE_MIN_MEM_MIB`` (default 1024) the run takes a permit anyway (or exits 3
  UNVERIFIED after the wait); ``SMOOTHCAST_PYTEST_GATE=0`` disables the gate. A parent-held permit
  (``SMOOTHCAST_PERMIT_HELD``, nested runs) is never gated. ``CI``/``GITHUB_ACTIONS`` set: skipped.
* ``SMOOTHCAST_PYTEST_PERMIT_WAIT``: seconds to wait (default 900; six hours for an agent session, one
  with ``CLAUDECODE`` set: it queues fairly, run it in the background; owner decision, #7431). Timing out aborts
  the run with an explicit UNVERIFIED message naming who holds the host; it is never a pass or a
  silent skip.
Weight: runs whose named test files start a real daemon or browser (``daemon_files``) add
``SMOOTHCAST_PYTEST_DAEMON_WEIGHT`` (default 1) slots and never take the micro lane.
Identical runs (same HEAD, same uncommitted diff, same pytest arguments) on one host are serialized
by an advisory lock (``serialize_identical``); the second prints "already running" and waits.
While held, ``SMOOTHCAST_PERMIT_HELD=1`` is exported so nested pytest runs do not wait on us.

Micro lane (#3472): a serial run naming 1-3 test files (``tests/test_x.py[::node]``, nothing
else) takes a ``process_budget`` micro permit instead, so a two-second focused run no longer
queues behind a batch. Its process tree is held to ``process_budget.MICRO_MIB``: above it the
run is killed with exit 3 and an UNVERIFIED message (rerun with ``SMOOTHCAST_PYTEST_LANE=heavy``),
never a pass. A busy micro pool tries one free heavy slot without waiting again.
"""
from __future__ import annotations

import hashlib
import math
import os
import re
import signal
import subprocess
import sys
import threading
import time

import pytest

import process_budget
import temp_base

temp_base.activate()  # test temp on the root disk, not the RAM tmpfs (inherited by every child)


def drop_ddtrace_file() -> None:
    """Remove the empty shared file ddtrace's pytest plugin made in this process (#10551).

    An installed ddtrace autoloads before any conftest and never deletes that file. With no
    file name it runs on without one, as it does when the temp folder is not writable.
    Not ``-p no:ddtrace`` in ``addopts``: the runner's promote.py cannot read it from pyproject.toml.
    """
    config = getattr(sys.modules.get("ddtrace.internal.settings._config"), "config", None)
    queue = getattr(config, "_extra_services_queue", None)
    path = getattr(queue, "filename", None)
    if path:
        queue.filename = None
        try:
            os.unlink(path)
        except OSError:
            pass  # already gone


os.environ.setdefault("DD_REMOTE_CONFIGURATION_ENABLED", "false")  # children never make one
drop_ddtrace_file()

HELD = "SMOOTHCAST_PERMIT_HELD"
OPT_OUT = "SMOOTHCAST_PYTEST_PERMIT"
WAIT = "SMOOTHCAST_PYTEST_PERMIT_WAIT"
LANE = "SMOOTHCAST_PYTEST_LANE"
GATE = "SMOOTHCAST_PYTEST_GATE"
GATE_LOAD = "SMOOTHCAST_PYTEST_GATE_LOAD"
GATE_MEM = "SMOOTHCAST_PYTEST_GATE_MIN_MEM_MIB"
DAEMON_WEIGHT = "SMOOTHCAST_PYTEST_DAEMON_WEIGHT"
DEFAULT_WAIT = 900.0
AGENT_WAIT = 21600.0  # six hours: agents queue fairly (#7431); finite only so a dead holder cannot hang forever
DEFAULT_GATE_LOAD = 16.0
DEFAULT_GATE_MEM_MIB = 1024
DEFAULT_DAEMON_WEIGHT = 1
# Test sources that start a real daemon, browser or e2e fixture cost far more than unit tests.
# A source may also declare itself heavy with a ``# pytest-lane: heavy`` comment line.
_DAEMON_SOURCE = re.compile(r"sc_core_daemon|daemon_isolation|headless_e2e|mark\.(e2e|major_browser)"
                            r"|playwright|^# pytest-lane: heavy$", re.MULTILINE)
_STATE: dict = {}
_TEST_FILE_ARG = re.compile(r"^[^\s:]+\.py(::\S+)?$")


def micro_selection(args, numprocesses, environ=os.environ) -> bool:
    """A serial run whose every positional argument is one of at most three test files."""
    if environ.get(LANE, "").strip() == "heavy" or numprocesses not in (None, 0):
        return False
    if environ.get("SMOOTHCAST_BROWSER_SMOKE", "").strip() not in ("", "0"):  # Chromium: heavy
        return False
    args = list(args or [])
    if not args or not all(_TEST_FILE_ARG.match(str(a)) for a in args):
        return False
    return len({str(a).split("::")[0] for a in args}) <= process_budget.MICRO_TEST_FILES


def _breach(cap_mib: int, exit=os._exit) -> None:
    capman = _STATE.get("capman")
    if capman is not None:  # the message must reach the terminal, not a capture buffer
        try:
            capman.suspend_global_capture(in_=True)
        except Exception:  # noqa: BLE001 - exiting regardless; never mask the stop
            pass
    print(f"\nUNVERIFIED: this test run exceeded the {cap_mib} MiB micro test permit and was stopped; "
          f"rerun with {LANE}=heavy", file=sys.stderr, flush=True)
    me = os.getpid()
    for pid in _descendants(me):
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass
    exit(3)


def _descendants(root: int) -> list[int]:
    parent = {}
    for name in os.listdir("/proc"):
        if name.isdigit():
            try:
                with open(f"/proc/{name}/stat", encoding="ascii", errors="replace") as handle:
                    parent[int(name)] = int(handle.read().rsplit(")", 1)[1].split()[1])
            except (OSError, ValueError, IndexError):
                continue
    found, grew = {root}, True
    while grew:
        before = len(found)
        found |= {pid for pid, ppid in parent.items() if ppid in found}
        grew = len(found) != before
    return sorted(found - {root})


def _watch(cap_mib: int, stop: threading.Event, exit=os._exit) -> None:
    while not stop.is_set():
        if process_budget._tree_rss_mib(os.getpid()) > cap_mib:
            _breach(cap_mib, exit)
            return
        time.sleep(process_budget.MICRO_SAMPLE_SECONDS)


def _acquire(config, slots: int, weight: int, wait: float, heavy: bool = False):
    """(permit, lane). Micro for small serial runs when the host has micro capacity."""
    if weight == 1 and not heavy and micro_selection(getattr(config, "args", None),
                                       getattr(config.option, "numprocesses", None)):
        try:
            permit = process_budget.acquire_micro_session(wait)
        except process_budget.BudgetWaitExceeded:
            return process_budget.acquire(slots, 0, weight=weight), "heavy"
        if permit is not None:
            return permit, "micro"
    return process_budget.acquire(slots, wait, weight=weight), "heavy"


def _float_env(environ, name: str, default: float) -> float:
    try:
        value = float(environ.get(name, default))
    except ValueError:
        return default
    return value if math.isfinite(value) and value >= 0 else default


def _load1() -> float | None:
    try:
        return os.getloadavg()[0]
    except (OSError, AttributeError):
        return None


def overload_reason(environ=os.environ, *, load=None, mem_mib=None) -> str | None:
    """Why the host is too busy to honour the opt-out (None when healthy or unmeasurable)."""
    if environ.get(GATE, "").strip() == "0":
        return None
    load = _load1() if load is None else load
    mem_mib = process_budget._mem_available_mib() if mem_mib is None else mem_mib
    limit = _float_env(environ, GATE_LOAD, DEFAULT_GATE_LOAD)
    floor = _float_env(environ, GATE_MEM, DEFAULT_GATE_MEM_MIB)
    if load is not None and load > limit:
        return f"load1 {load:.1f} > {limit:g}"
    if mem_mib is not None and mem_mib < floor:
        return f"MemAvailable {mem_mib} MiB < {floor:g} MiB"
    return None


def skip_reason(environ=os.environ, *, worker: bool = False, load=None, mem_mib=None) -> str | None:
    if worker:
        return "xdist worker (the controller holds the permit)"
    if environ.get("CI") or environ.get("GITHUB_ACTIONS"):
        return "CI runner (single tenant)"
    if environ.get(HELD, "").strip() not in ("", "0"):
        return f"a parent already holds a permit ({HELD})"
    if environ.get(OPT_OUT, "").strip() == "0":
        busy = overload_reason(environ, load=load, mem_mib=mem_mib)
        if busy is None:
            return f"opted out via {OPT_OUT}=0"
        _STATE["gate_note"] = f"host overloaded ({busy}): {OPT_OUT}=0 ignored, taking a permit"
    return None


def daemon_files(args, root=None) -> list[str]:
    """Named test files whose source starts a real daemon/browser (directories are not scanned)."""
    found = []
    for arg in args or []:
        name = str(arg).split("::")[0]
        if not name.endswith(".py"):
            continue
        path = os.path.join(str(root), name) if root and not os.path.isabs(name) else name
        try:
            with open(path, encoding="utf-8", errors="replace") as handle:
                if _DAEMON_SOURCE.search(handle.read(400_000)):
                    found.append(name)
        except OSError:
            continue
    return sorted(set(found))


def daemon_extra(environ=os.environ) -> int:
    try:
        return max(0, min(process_budget.MAX_SLOTS, int(environ.get(DAEMON_WEIGHT, DEFAULT_DAEMON_WEIGHT))))
    except ValueError:
        return DEFAULT_DAEMON_WEIGHT


def run_identity(args, cwd=None) -> str | None:
    """Key of this exact run: HEAD, uncommitted diff, untracked names and the pytest arguments."""
    def git(*cmd):
        out = subprocess.run(["git", *cmd], cwd=cwd, capture_output=True, text=True, timeout=10)
        if out.returncode:
            raise OSError(out.stderr)
        return out.stdout
    try:
        digest = hashlib.sha256()
        for part in (git("rev-parse", "HEAD"), git("diff", "HEAD"),
                     git("ls-files", "--others", "--exclude-standard"), "\0".join(map(str, args))):
            digest.update(part.encode("utf-8", "replace") + b"\0")
        return digest.hexdigest()[:24]
    except (OSError, subprocess.SubprocessError):
        return None  # not a checkout or git unavailable: no dedupe, never a failure


IDENTICAL_STALE_SECONDS = 3600.0


def prune_identical(root, keep: str = "", now=None, max_age: float = IDENTICAL_STALE_SECONDS) -> int:
    """Delete unheld ``identical-*.lock`` files older than *max_age*; each unique run left one forever.

    The lock is taken before unlinking, so a live run is never touched. POSIX only: Windows cannot
    unlink an open file. Returns the number removed.
    """
    if os.name != "posix":
        return 0
    now = time.time() if now is None else now
    removed = 0
    for path in root.glob("identical-*.lock"):
        if path.name == f"identical-{keep}.lock":
            continue
        try:
            if now - path.stat().st_mtime < max_age:
                continue
            with open(path, "a+") as handle:
                if process_budget._try_lock(handle):
                    path.unlink()
                    removed += 1
        except OSError:
            continue
    return removed


def serialize_identical(key: str, wait: float, root=None, sleep=time.sleep, say=None):
    """Hold an advisory lock for this exact run; wait while another process has it. None on timeout."""
    root = process_budget.default_root() if root is None else root
    root.mkdir(parents=True, exist_ok=True)
    prune_identical(root, keep=key)
    handle = open(root / f"identical-{key}.lock", "a+")
    deadline = time.monotonic() + wait
    announced = False
    while True:
        try:
            # process_budget owns the portable lock (fcntl on POSIX, msvcrt on Windows, #4018).
            if not process_budget._try_lock(handle):
                raise OSError("identical run lock is held")
            handle.seek(0)
            handle.truncate()
            handle.write(str(os.getpid()))
            handle.flush()
            return handle
        except OSError:
            if not announced and say:
                say(f"identical test run already running on this host (run {key}); waiting for it "
                    f"instead of starting a second process")
                announced = True
            if time.monotonic() >= deadline:
                handle.close()
                return None
            sleep(1.0)


def weight_for(numprocesses, slots: int) -> int:
    """Permit weight: the worker count, 1 for serial/auto-unresolved runs, capped to capacity."""
    count = numprocesses if type(numprocesses) is int else 1
    return max(1, min(count, slots, process_budget.MAX_SLOTS))


def wait_seconds(environ=os.environ) -> float:
    """Explicit setting wins; an agent session queues for hours, everything else keeps the shorter wait."""
    default = AGENT_WAIT if environ.get("CLAUDECODE", "").strip() not in ("", "0") else DEFAULT_WAIT
    try:
        value = float(environ.get(WAIT, default))
    except ValueError:
        return default
    return value if math.isfinite(value) and value >= 0 else default


def _proc_age(pid: int) -> int | None:
    try:
        with open(f"/proc/{pid}/stat") as fh:
            start_ticks = int(fh.read().rsplit(")", 1)[1].split()[19])
        with open("/proc/uptime") as fh:
            up = float(fh.read().split()[0])
        return int(up - start_ticks / os.sysconf("SC_CLK_TCK"))
    except (OSError, ValueError, IndexError):
        return None


_WRAPPERS = frozenset({"bash", "sh", "dash", "zsh", "timeout", "env"})


def busy_report(limit: int = 3, proc="/proc") -> str:
    """Who is running pytest on this host, oldest first: what a timed-out run reports.

    Controller processes only (xdist workers and our own pid are skipped). Linux ``/proc``;
    elsewhere, or on any read error, the report is simply empty.
    """
    rows = []
    try:
        pids = [int(n) for n in os.listdir(proc) if n.isdigit() and int(n) != os.getpid()]
    except OSError:
        return ""
    for pid in pids:
        try:
            with open(f"{proc}/{pid}/cmdline", "rb") as fh:
                argv = fh.read().decode("utf-8", "replace").split("\0")
        except OSError:
            continue
        line = " ".join(argv).strip()
        launcher = os.path.basename(argv[0]) if argv and argv[0] else ""
        if "-m pytest" not in line or "xdist running" in line or launcher in _WRAPPERS:
            continue
        age = _proc_age(pid)
        rows.append((-(age or 0), pid, line))
    rows.sort()
    out = [f"{-neg // 60}m pid {pid}: {line[:110]}" for neg, pid, line in rows[:limit]]
    return "; ".join(out)


def unverified_message(waited: float, exc, report: str) -> str:
    held = f" Held by: {report}." if report else ""
    return (f"UNVERIFIED: no test permit within {waited:g}s ({exc}).{held} "
            f"Do not wait or bypass the permit: ship the change and let batch certification verify it.")


def pytest_sessionstart(session) -> None:
    config = session.config
    if skip_reason(worker=hasattr(config, "workerinput")) is not None:
        return
    slots = process_budget.default_slots()
    requested = getattr(config.option, "numprocesses", None)
    note = _STATE.pop("gate_note", None)
    if note:
        print(note, file=sys.stderr, flush=True)
    args = getattr(config, "args", None) or []
    weight = weight_for(requested, slots)
    heavy = daemon_files(args, getattr(config, "rootpath", None))
    if heavy:
        weight = min(weight + daemon_extra(), slots, process_budget.MAX_SLOTS)
    print(f"waiting for test permit (weight {weight} of {slots} host slots"
          f"{'; real-daemon files: ' + ', '.join(heavy[:3]) if heavy else ''}; "
          f"opt out: {OPT_OUT}=0 when the host is healthy)", file=sys.stderr, flush=True)
    key = run_identity(getattr(getattr(config, "invocation_params", None), "args", args),
                       getattr(config, "rootpath", None)) if args else None
    if key:
        lock = serialize_identical(key, wait_seconds(), say=lambda m: print(m, file=sys.stderr, flush=True))
        if lock is None:
            pytest.exit(f"UNVERIFIED: identical run still in progress after {wait_seconds():g}s", returncode=3)
        _STATE["identical"] = lock
    try:
        permit, lane = _acquire(config, slots, weight, wait_seconds(), bool(heavy))
    except process_budget.BudgetWaitExceeded as exc:
        _release_identical()
        pytest.exit(unverified_message(wait_seconds(), exc, busy_report()), returncode=3)
    _STATE["permit"] = permit
    if lane == "micro":
        manager = getattr(config, "pluginmanager", None)
        _STATE["capman"] = manager.getplugin("capturemanager") if manager is not None else None
        _STATE["stop"] = stop = threading.Event()
        threading.Thread(target=_watch, args=(process_budget.MICRO_MIB, stop), daemon=True).start()
    _STATE["previous"] = os.environ.get(HELD)
    os.environ[HELD] = "1"  # nested pytest, pytester and xdist workers must not re-queue
    if type(requested) is int and requested > weight:
        config.option.numprocesses = weight  # never run more workers than the permit covers
        print(f"test permit: xdist workers reduced {requested} -> {weight} (host capacity)",
              file=sys.stderr, flush=True)


def _release_identical() -> None:
    lock = _STATE.pop("identical", None)
    if lock is not None:
        process_budget._unlock(lock)  # releases the lock and closes the handle


def pytest_sessionfinish(session) -> None:
    _release_identical()
    _STATE.pop("capman", None)
    stop = _STATE.pop("stop", None)
    if stop is not None:
        stop.set()
    permit = _STATE.pop("permit", None)
    if permit is not None:
        previous = _STATE.pop("previous", None)
        if previous is None:
            os.environ.pop(HELD, None)
        else:
            os.environ[HELD] = previous
        permit.release()


def status_report(proc="/proc", load=None, mem_mib=None) -> str:
    """Read-only host view for ``pytest_permit.py status``: who runs pytest, load, free memory, gate."""
    holders = busy_report(limit=20, proc=proc)
    load = _load1() if load is None else load
    mem = process_budget._mem_available_mib() if mem_mib is None else mem_mib
    reason = overload_reason(load=load, mem_mib=mem)
    lines = [f"pytest runs: {holders.replace('; ', chr(10) + '  ') if holders else 'none'}",
             f"load1: {'unknown' if load is None else f'{load:.1f}'}  "
             f"free memory: {'unknown' if mem is None else f'{mem} MiB'}  "
             f"host slots: {process_budget.default_slots()}",
             f"gate: {reason or 'open'}"]
    return "\n".join(lines)


if __name__ == "__main__":
    if sys.argv[1:] == ["status"]:
        print(status_report())
    else:
        print("usage: pytest_permit.py status", file=sys.stderr)
        sys.exit(2)
