"""Replace a hung or stale SmoothCast process so a launch is always consistent.

A Python process cannot relaunch its own threads; only a new process resets
them. This module stops a primary that no longer answers (or any primary when
`--fresh` or `--clean` is given) and then reaps every helper and stale stream
file through `startup_cleanup`. It never contacts a receiver and only signals
same-user processes whose birth time and command line are unchanged since
inspection, using the same psutil handle for the signal so PID reuse cannot
redirect it.
"""
from __future__ import annotations

from collections.abc import Callable
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from types import SimpleNamespace

try:  # psutil is a runtime dependency; without it we fail closed.
    import psutil
except ImportError:  # pragma: no cover - exercised through the None branch
    psutil = None  # type: ignore[assignment]

FRESH_ARGS = frozenset({"--fresh", "--clean"})


def take_flag(args: list[str]) -> tuple[bool, list[str]]:
    """Remove `--fresh`/`--clean` from the launch arguments; report either one."""
    rest = [arg for arg in args if arg not in FRESH_ARGS]
    return len(rest) != len(args), rest


def stop_processes(pids: list[int], *, grace: float = 4.0,
                   process_factory: Callable[[int], object] | None = None,
                   clock: Callable[[], float] = time.monotonic,
                   sleep: Callable[[float], None] = time.sleep,
                   primary_check: Callable[[tuple[str, ...]], bool] | None = None) -> list[int]:
    """TERM then KILL verified identities; explicit maintenance also reaps their descendants."""
    factory = process_factory or (psutil.Process if psutil is not None else None)
    if factory is None:
        return []
    own = os.getpid()
    handles = []
    strict = primary_check is not None
    owner = factory(own).username() if strict and pids else None
    captured = set()

    def remember(handle, *, primary: bool) -> None:
        pid = handle.pid
        if pid <= 1 or pid == own or pid in captured:
            return
        created, argv = handle.create_time(), tuple(handle.cmdline())
        if strict:
            if handle.username() != owner:
                if primary:
                    raise RuntimeError("primary process ownership changed")
                return  # never stop a different user's process
            if primary and not primary_check(argv):
                raise RuntimeError("primary process identity changed")
            if not argv:
                raise RuntimeError("process command identity unavailable")
        captured.add(pid)
        handles.append((pid, handle, created, argv))

    for pid in pids:
        if type(pid) is not int or pid <= 1 or pid == own:
            continue
        try:
            handle = factory(pid)
            remember(handle, primary=True)
            if strict:
                for child in handle.children(recursive=True):
                    try:
                        remember(child, primary=False)
                    except psutil.NoSuchProcess:
                        continue
        except Exception as exc:
            if strict and not isinstance(exc, (psutil.NoSuchProcess, ProcessLookupError)):
                raise RuntimeError("cannot verify the owned process tree") from exc

    def unchanged(handle, created, argv) -> bool:
        try:
            return (handle.is_running() and handle.create_time() == created
                    and getattr(handle, "status", lambda: "")() != "zombie"
                    and tuple(handle.cmdline()) == argv)
        except Exception:
            return False

    def may_signal(handle, created, argv) -> bool:
        if not unchanged(handle, created, argv):
            return False
        if strict:
            try:
                if handle.username() != owner:
                    return False
            except Exception:
                return False
        # Recheck test context immediately before signalling. Discovery is
        # not itself permission to kill a process with a changed identity.
        try:
            env = handle.environ()
        except Exception:  # noqa: BLE001 - unreadable context is not positive test evidence
            return True  # preserve legacy behaviour if context is unavailable
        return not (env.get("SMOOTHCAST_TEST_CONTEXT") == "1" or env.get("PYTEST_CURRENT_TEST"))

    for _pid, handle, created, argv in handles:
        if may_signal(handle, created, argv):
            try:
                handle.terminate()
            except Exception:
                pass
    deadline = clock() + max(0.0, grace)
    while clock() < deadline and any(unchanged(h, c, a) for _p, h, c, a in handles):
        sleep(0.05)
    for _pid, handle, created, argv in handles:
        if may_signal(handle, created, argv):
            try:
                handle.kill()
            except Exception:
                pass
    sleep(0.05)
    if strict:
        # Changed argv is not proof of exit. Do not signal a changed identity,
        # but refuse to claim the tree was stopped if its original PID survives.
        def survives(handle, created) -> bool:
            try:
                return (handle.is_running() and handle.create_time() == created
                        and getattr(handle, "status", lambda: "")() != "zombie")
            except psutil.NoSuchProcess:
                return False
            except Exception:
                return True
        deadline = clock() + 1.0
        while clock() < deadline and any(survives(h, c) for _p, h, c, _a in handles):
            sleep(0.05)
        if any(survives(h, c) for _p, h, c, _a in handles):
            raise RuntimeError("owned process tree did not exit")
    return [pid for pid, handle, created, argv in handles
            if not unchanged(handle, created, argv)]


def reap_helpers(src_dir: Path, *, keep_streaming: bool, installation_roots: tuple[Path, ...] = ()):
    """Run the shared cleanup in the app source directory without path mutation."""
    code = (
        "import json, startup_cleanup, sys; "
        "startup_cleanup.EXTRA_SERVER_SCRIPTS = tuple(sys.argv[2:]); "
        "r = startup_cleanup.cleanup_before_window(keep_streaming=sys.argv[1] == '1'); "
        "remaining = [] if sys.argv[1] == '1' else [p.pid for p in startup_cleanup.discover()]; "
        "print(json.dumps({'stopped': r.stopped, 'files_removed': r.files_removed, "
        "'unresolved': r.unresolved, 'errors': r.errors, 'remaining': remaining}))"
    )
    try:
        result = subprocess.run(
            [sys.executable, "-c", code, "1" if keep_streaming else "0",
             *(str(root / "src" / "server.py") for root in installation_roots)],
            cwd=src_dir, capture_output=True, text=True, check=True,
            encoding="utf-8", errors="replace", timeout=120,
        )
    except subprocess.CalledProcessError as exc:
        raise RuntimeError((exc.stderr or "").strip() or str(exc)) from exc
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError("helper cleanup timed out") from exc
    try:
        data = json.loads(result.stdout.strip().splitlines()[-1])
        stopped, removed = data["stopped"], data["files_removed"]
        unresolved, errors, remaining = data["unresolved"], data["errors"], data["remaining"]
        if (not all(isinstance(items, list) for items in (stopped, unresolved, errors, remaining))
                or type(removed) is not int):
            raise TypeError("unexpected report shape")
    except (IndexError, ValueError, KeyError, TypeError) as exc:
        raise RuntimeError("helper cleanup returned an unreadable report") from exc
    return SimpleNamespace(stopped=stopped, files_removed=removed,
                           unresolved=unresolved, errors=errors, remaining=remaining)


def reset(pids: list[int], src_dir: Path, *, keep_streaming: bool = False,
          strict_helpers: bool = False,
          primary_check: Callable[[tuple[str, ...]], bool] | None = None,
          installation_roots: tuple[Path, ...] = (),
          say: Callable[[str], None] = lambda text: print(text, file=sys.stderr)) -> bool:
    """Stop primaries, then clean helpers; explicit install requires positive cleanup."""
    if pids and psutil is None:
        say("SmoothCast: cannot verify or stop old processes without psutil; leaving them untouched.")
        return False
    try:
        if strict_helpers and pids and primary_check is None:
            raise RuntimeError("primary identity verifier required")
        gone = set(stop_processes(pids, primary_check=primary_check) if primary_check is not None
                   else stop_processes(pids))
    except RuntimeError as exc:
        say(f"SmoothCast: {exc}; refusing reinstall/restart.")
        return False
    survivors = [pid for pid in pids if pid not in gone and _alive(pid)]
    if survivors:
        say(f"SmoothCast: could not stop process(es) {survivors}; leaving them untouched.")
        return False
    try:
        report = reap_helpers(src_dir, keep_streaming=keep_streaming, installation_roots=installation_roots)
        say(f"SmoothCast fresh start: stopped {len(gone)} primary/descendant process(es), "
            f"{len(report.stopped)} helper(s), removed {report.files_removed} stream file(s).")
        if strict_helpers and (report.unresolved or report.remaining or report.errors):
            say("SmoothCast: helper cleanup incomplete; refusing reinstall/restart.")
            return False
    except Exception as exc:
        say(f"SmoothCast fresh start: helper cleanup failed: {exc}")
        return not strict_helpers
    return True


def _alive(pid: int) -> bool:
    if psutil is None:
        return True  # cannot inspect: assume it survives (fail closed)
    try:
        process = psutil.Process(pid)
        return process.is_running() and process.status() != psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:
        return False
    except Exception:
        return True
