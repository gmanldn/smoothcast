"""Safely recover orphaned SmoothCast processes before the primary GTK window.

Python threads die with their interpreter, but FFmpeg/ffplay/HLS subprocesses
can survive a crash. Never signal by executable name alone: require the same
user, a SmoothCast-specific command signature and matching process birth time.
Keep-streaming sessions are left for normal Chromecast session adoption.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import os
import platform
import re
import shutil
import signal
import tempfile
import time

import cache_policy
import paths
import streamer
import process_identity


@dataclass(frozen=True)
class Process:
    pid: int
    kind: str
    start_ticks: int
    argv: tuple[str, ...]
    scope: str | None = None  # launch-time media worker namespace (#8265)
    scope_known: bool = True  # None is legacy only after a successful environment read


@dataclass
class CleanupReport:
    stopped: list[int] = field(default_factory=list)
    unresolved: list[int] = field(default_factory=list)
    preserved: list[int] = field(default_factory=list)
    files_removed: int = 0
    temp_dirs_removed: int = 0
    errors: list[str] = field(default_factory=list)
    retained_stream: bool = False
    scope_unverified: bool = False


# Only the isolated explicit-maintenance child supplies additional exact
# registered application paths. No executable-name-only matching is allowed.
EXTRA_SERVER_SCRIPTS: tuple[str, ...] = ()


def _server_script(argv: tuple[str, ...]) -> str:
    return argv[1] if len(argv) > 1 and argv[1] in EXTRA_SERVER_SCRIPTS else str(streamer.SERVER_SCRIPT)


def process_kind(argv: tuple[str, ...]) -> str | None:
    """Only helper roles with project-specific markers, not generic catt."""
    kind = process_identity.role_of(
        argv, server_script=_server_script(argv),
        progress_file=str(streamer.PROGRESS_FILE),
    )
    return kind if kind in {"server", "encoder", "monitor", "local"} else None

def _scope_from_environ(raw: bytes) -> str | None:
    """Distinguish verified absence from malformed or ambiguous scope."""
    prefix = (paths.MEDIA_WORKER_ENV + "=").encode()
    values = [item[len(prefix):] for item in raw.split(b"\0") if item.startswith(prefix)]
    if not values:
        return None
    if len(values) != 1 or not re.fullmatch(rb"[0-9a-f]{32}", values[0]):
        raise ValueError("invalid helper namespace")
    return values[0].decode("ascii")


def _start_ticks(stat_text: str) -> int:
    # /proc/<pid>/stat field 2 (comm) can contain whitespace/parentheses.
    # Fields following the final ')' start at field 3. Starttime is field 22.
    return int(stat_text.rsplit(")", 1)[1].split()[19])


def inspect_process(pid: int, proc_root: Path = Path("/proc")) -> Process | None:
    if pid <= 1 or pid == os.getpid():
        return None
    location = proc_root / str(pid)
    try:
        if location.stat().st_uid != os.getuid():
            return None
        argv = tuple(
            part.decode("utf-8", "replace")
            for part in (location / "cmdline").read_bytes().split(b"\0") if part
        )
        kind = process_kind(argv)
        if kind is None:
            return None
        start_ticks = _start_ticks((location / "stat").read_text())
        try:
            scope = _scope_from_environ((location / "environ").read_bytes())
        except (OSError, ValueError):
            return Process(pid, kind, start_ticks, argv, scope_known=False)
        return Process(pid, kind, start_ticks, argv, scope)
    except (OSError, ValueError, IndexError):
        return None


def inspect_portable(pid: int) -> Process | None:
    """Cross-platform same-user process snapshot, with OS birth time."""
    identity = process_identity.snapshot(pid)
    if identity is None:
        return None
    kind = process_kind(identity.argv)
    if kind is None:
        return None
    ps = process_identity.psutil
    try:
        scope = ps.Process(pid).environ().get(paths.MEDIA_WORKER_ENV)
        if scope is not None and (not isinstance(scope, str) or not re.fullmatch(r"[0-9a-f]{32}", scope)):
            raise ValueError("invalid helper namespace")
    except (OSError, ValueError, AttributeError, getattr(ps, "Error", OSError)):
        return Process(identity.pid, kind, round(identity.created_at * 1_000_000),
                       identity.argv, scope_known=False)
    return Process(identity.pid, kind, round(identity.created_at * 1_000_000),
                   identity.argv, scope)


def discover_portable() -> list[Process]:
    """Enumerate only same-user helpers on macOS/Windows, never by name alone."""
    if process_identity.psutil is None:
        return []
    try:
        result = []
        for candidate in process_identity.psutil.process_iter():
            if (info := inspect_portable(candidate.pid)) is not None:
                result.append(info)
        return result
    except Exception:  # noqa: BLE001 - an unreadable or permission-denied process must not authorise termination
        return []


def discover(proc_root: Path = Path("/proc")) -> list[Process]:
    if platform.system() != "Linux":
        return discover_portable()
    try:
        ids = [int(entry.name) for entry in proc_root.iterdir()
               if entry.name.isdecimal()]
    except OSError:
        return []
    return [process for pid in ids
            if (process := inspect_process(pid, proc_root)) is not None]


def _current_process(process: Process, proc_root: Path) -> Process | None:
    return (inspect_process(process.pid, proc_root)
            if platform.system() == "Linux" else inspect_portable(process.pid))


def _same_process(process: Process, proc_root: Path) -> bool:
    current = _current_process(process, proc_root)
    return bool(current and current.kind == process.kind
                and current.start_ticks == process.start_ticks
                and current.argv == process.argv
                and process.scope_known and current.scope_known
                and current.scope == process.scope)


def _still_present(process: Process, proc_root: Path) -> bool:
    # A failed exact-identity check followed by evidence of the same birth
    # is not proof of exit, even if the second environment read recovers.
    current = _current_process(process, proc_root)
    return bool(current and current.start_ticks == process.start_ticks)


def _stop_orphans(processes: list[Process], proc_root: Path,
                  report: CleanupReport, grace: float) -> None:
    """Check start time and exact argv immediately before each signal."""
    def send(process: Process, force: bool) -> bool:
        if platform.system() != "Linux":
            # os.kill(pid, SIGTERM) on Windows is unsafe (TerminateProcess).
            return process_identity.signal_verified(
                process.pid, process.kind,
                expected_start=process.start_ticks / 1_000_000,
                expected_argv=process.argv,
                expected_environment={paths.MEDIA_WORKER_ENV: process.scope},
                server_script=_server_script(process.argv),
                progress_file=str(streamer.PROGRESS_FILE),
                force=force,
            )
        try:
            os.kill(process.pid, signal.SIGKILL if force else signal.SIGTERM)
            return True
        except OSError as exc:
            report.errors.append(f"signal {process.pid}: {exc}")
            return False

    def unresolved_scope(process: Process) -> bool:
        if not _still_present(process, proc_root):
            return False
        report.scope_unverified = True
        if process.pid not in report.unresolved:
            report.unresolved.append(process.pid)
            report.errors.append(f"helper {process.pid} namespace unverified; preserving media")
        return True

    def wait_for_exit(pending: list[Process], timeout: float) -> list[Process]:
        deadline = time.monotonic() + max(0.0, timeout)
        while True:
            remaining = []
            for process in pending:
                if _same_process(process, proc_root):
                    remaining.append(process)
                elif not unresolved_scope(process):
                    report.stopped.append(process.pid)
            delay = deadline - time.monotonic()
            if not remaining or delay <= 0:
                return remaining
            pending = remaining
            time.sleep(min(0.05, delay))

    pending = []
    for process in processes:
        if _same_process(process, proc_root):
            send(process, False)
            pending.append(process)
        else:
            unresolved_scope(process)
    pending = wait_for_exit(pending, grace)
    for process in pending:
        if _same_process(process, proc_root):
            send(process, True)
    for process in wait_for_exit(pending, min(grace, 0.25)):
        report.unresolved.append(process.pid)
        report.errors.append(f"{process.kind} helper {process.pid} still running after cleanup")


def cleanup_before_window(
    *, keep_streaming: bool, proc_root: Path = Path("/proc"),
    temp_root: Path | None = None, grace: float = 1.0,
) -> CleanupReport:
    """Run exactly once in the primary GApplication startup, before the UI.

    Never send a stop command to a Chromecast or touch other users' processes.
    Preserve a session explicitly kept streaming so it can be re-adopted.
    """
    report = CleanupReport()
    # Windows/macOS require psutil. Without it, fail closed; never probe or
    # signal arbitrary saved PIDs with Windows os.kill semantics.
    if platform.system() != "Linux" and process_identity.psutil is None:
        return report
    try:
        own_scope = paths.media_worker_id()
    except ValueError:
        return report  # malformed namespace: never guess which helpers are ours
    discovered = discover(proc_root)
    unknown = [p.pid for p in discovered if not p.scope_known]
    if unknown:
        # An unknown helper could own the live playlist or scratch data. Do
        # not treat unreadable ownership as an ordinary legacy session.
        report.preserved = sorted(p.pid for p in discovered)
        report.unresolved = sorted(unknown)
        report.scope_unverified = True
        report.errors.append("helper namespace unverified; preserving media")
        return report
    # Helpers launched under another media worker namespace belong to that
    # worker: never stop them, and keep their scratch (monitor) directories.
    foreign = [p for p in discovered if p.scope != own_scope]
    processes = [p for p in discovered if p.scope == own_scope]
    report.preserved = sorted(p.pid for p in foreign)
    state = streamer.load_session()
    by_pid = {p.pid: p for p in processes}
    saved_server = by_pid.get(state.server_pid) if state else None
    has_server = bool(saved_server and saved_server.kind == "server")
    # An already-running HLS server may have been reused, without recording
    # its PID on the subsequent Session instance.
    if state and state.mode == "transcode" and not has_server:
        has_server = any(p.kind == "server" for p in processes)
    report.retained_stream = bool(keep_streaming and state and (
        state.mode == "direct" or
        (state.mode == "transcode" and
         (has_server or platform.system() != "Linux"))
    ))
    # On macOS/Windows a missed/inaccessible process inventory cannot prove
    # that the receiver has stopped consuming this HLS playlist. Fail safe:
    # preserve kept-stream media rather than deleting it on uncertain recovery.
    protected: set[int] = set()
    if report.retained_stream and state and state.mode == "transcode":
        protected.update(p.pid for p in processes if p.kind == "server")
        if (saved_encoder := by_pid.get(state.ffmpeg_pid)) and saved_encoder.kind == "encoder":
            protected.add(saved_encoder.pid)
    report.preserved = sorted(protected | set(report.preserved))
    _stop_orphans([p for p in processes if p.pid not in protected],
                  proc_root, report, grace)

    if report.scope_unverified:
        return report  # changed ownership during signal revalidation
    hls_busy = any(by_pid[pid].kind in {"server", "encoder"} for pid in report.unresolved)
    if not hls_busy and (not report.retained_stream or (state and state.mode == "direct")):
        # A retained direct cast needs session.json, but none of the obsolete
        # HLS artefacts. Leave diagnostic logs and all user media untouched.
        root = streamer.ROOT
        files = [streamer.PROGRESS_FILE, root / streamer.HLS_NAME,
                 *root.glob(streamer.SEGMENT_GLOB), *root.glob("movie-*.m3u8")]
        files.extend(path for path in root.glob("segment-*.m4s")
                     if re.fullmatch(r"segment-[0-9a-f]{32}-[0-9]+\.m4s", path.name))
        files.extend(path for path in root.glob("init-*.mp4")
                     if re.fullmatch(r"init-[0-9a-f]{32}\.mp4", path.name))
        if not report.retained_stream:
            files.insert(0, streamer.SESSION_FILE)
            # Never remove the captions from a deliberately retained cast;
            # otherwise remove only SmoothCast's own staged names, not user SRTs.
            files.extend([root / "receiver_subs.srt",
                          *(root / f"burned_subs{ext}" for ext in streamer.SUBTITLE_EXTS)])
        for file in files:
            try:
                if file.is_file():
                    file.unlink()
                    report.files_removed += 1
            except OSError as exc:
                report.errors.append(f"cleanup {file.name}: {exc}")
        # A crash before stop() leaves the per-cast subtitle font directories.
        # Only SmoothCast's own fonts-<token> names; never follow a symlink.
        for fonts in root.glob("fonts-*"):
            try:
                if (re.fullmatch(r"fonts-[0-9a-f]{32}", fonts.name)
                        and fonts.is_dir() and not fonts.is_symlink()):
                    for child in fonts.iterdir():
                        if child.is_file() and not child.is_symlink():
                            child.unlink()
                    fonts.rmdir()
                    report.files_removed += 1
            except OSError as exc:
                report.errors.append(f"cleanup {fonts.name}: {exc}")

    # A crash seconds before startup must not leave temporary meter debris.
    # Only remove our own directories, never those referenced by a still-live
    # monitor; never follow symlinks.
    scratch_root = temp_root if temp_root is not None else Path(tempfile.gettempdir())
    safe_windows_temp = (
        platform.system() != "Windows"
        or cache_policy.current_user_temp_root(scratch_root)
    )
    surviving = [p for p in processes if p.kind == "monitor"
                 and p.pid not in report.stopped]
    surviving += [p for p in foreign if p.kind == "monitor"]
    try:
        # DLNA conversions leave a multi-GB scratch MP4 if the app is killed;
        # sweep those too, but only once old enough not to be in preparation.
        candidates = [(f, 0.0) for f in list(scratch_root.glob("cast-mon-*"))[:256]]
        candidates += [(f, cache_policy.MIN_STALE_AGE_SECONDS) for f in
                       list(scratch_root.glob(cache_policy.SCRATCH_PREFIX + "*"))[:256]]
    except OSError:
        candidates = []
    for folder, min_age in candidates:
        try:
            stat = folder.lstat()
            if not folder.is_dir() or folder.is_symlink():
                continue
            if platform.system() == "Windows":
                if not safe_windows_temp:
                    continue
            elif stat.st_uid != os.getuid():
                continue
            if min_age and time.time() - stat.st_mtime < min_age:
                continue
            if any(str(folder) in " ".join(p.argv) for p in surviving):
                continue
            # Age is insufficient proof: a live conversion does not update its
            # parent directory's mtime while FFmpeg writes movie.mp4.
            # Claim a kernel lease and hold it across rmtree. Legacy scratch
            # without a verifiable lease stays untouched (fail closed).
            lease = cache_policy.claim_abandoned_scratch(folder) if min_age else None
            if min_age and lease is None:
                continue
            try:
                if lease is not None and cache_policy.msvcrt is not None:
                    # The Windows CRT handle disallows delete sharing. Release
                    # it only after claiming the age-qualified unique directory,
                    # then atomically rename before recursive removal.
                    lease.close()
                    tombstone = folder.with_name(folder.name + ".smoothcast-reap")
                    folder.rename(tombstone)
                    shutil.rmtree(tombstone)
                else:
                    shutil.rmtree(folder)
                report.temp_dirs_removed += 1
            finally:
                if lease is not None:
                    lease.close()
        except OSError as exc:
            report.errors.append(f"cleanup {folder.name}: {exc}")
    return report
