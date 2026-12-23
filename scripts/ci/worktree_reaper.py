"""Stop test processes still running out of a worktree before it is removed (#3640).

A test daemon that outlives its pytest keeps running out of the ticket worktree,
so removing the worktree left an orphan serving a deleted tree. ``agent.py prune``
(and the post-finish reclaim) and ``ci/prune_worktrees.py`` call ``reap_under``
before removing.

A process is signalled only when BOTH are proven, on a pinned pidfd, immediately
before each signal (so a reused pid can never be hit):

* test-marked: ``SMOOTHCAST_TEST_CONTEXT=1`` exactly, in its environment;
* running from this worktree: its working directory resolves at or under it.

Anything else that looks like it uses the tree (an unmarked process there, an
argv that names a path inside it, a survivor) is never signalled and keeps the
worktree, in which case nothing there is signalled at all: only a tree used by
orphaned test processes alone is cleared. Only linked worktrees are scanned, and
the caller and its ancestors are spared. Without ``/proc`` nothing is scanned (``verified`` is False) and callers
remove the worktree as before.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import os
from pathlib import Path
import signal
import time

MARKER = b"SMOOTHCAST_TEST_CONTEXT=1"
GRACE_SECONDS = 5.0
PROC = Path("/proc")


@dataclass(frozen=True)
class Process:
    pid: int
    argv: str
    started: str             # kernel start time: tells a reused pid apart
    provable: bool           # marked AND cwd inside the worktree


@dataclass
class Report:
    root: str
    verified: bool = True
    stopped: list[Process] = field(default_factory=list)
    blocking: list[Process] = field(default_factory=list)

    def lines(self, *, dry_run: bool = False) -> list[str]:
        out = [f"{'would stop' if dry_run else 'stopped'} test process {p.pid} ({p.argv}) "
               f"running out of {self.root}" for p in self.stopped]
        out += [f"kept {self.root}: process {p.pid} ({p.argv}) uses it and was not stopped "
                "(the worktree is in use, or it survived)" for p in self.blocking]
        return out


def _pidfd(pid: int):
    """(send, close) bound to this exact process; OSError where pidfd is missing."""
    if not hasattr(os, "pidfd_open") or not hasattr(signal, "pidfd_send_signal"):
        raise OSError("pidfd unavailable")
    handle = os.pidfd_open(pid)
    return (lambda sig: signal.pidfd_send_signal(handle, sig)), (lambda: os.close(handle))


def _stat(proc: Path, pid: int) -> list[bytes] | None:
    """Fields of /proc/<pid>/stat after the command name: state, ppid, ..."""
    try:
        data = (proc / str(pid) / "stat").read_bytes()
        return data[data.rindex(b")") + 2:].split()
    except (OSError, ValueError):
        return None


def _ancestors(proc: Path) -> set[int] | None:
    """This process and every ancestor, or None when the chain cannot be read."""
    seen = {os.getpid()}
    pid = os.getppid()
    while pid > 1 and pid not in seen:
        seen.add(pid)
        fields = _stat(proc, pid)
        if not fields or len(fields) < 2:
            return None
        pid = int(fields[1])
    return seen


def _under(value: bytes, root: bytes) -> bool:
    return value == root or value.startswith(root + b"/")


def inspect(proc: Path, pid: int, root: bytes) -> Process | None:
    """The process as it is now, or None when it is gone or does not use *root*."""
    fields = _stat(proc, pid)
    if not fields or len(fields) < 20 or fields[0] in (b"Z", b"X"):
        return None
    entry = proc / str(pid)
    try:
        argv = [a for a in (entry / "cmdline").read_bytes().split(b"\0") if a]
    except OSError:
        argv = []
    try:
        cwd = os.fsencode(os.readlink(entry / "cwd"))
    except OSError:
        cwd = b""
    inside = _under(cwd, root) and not cwd.endswith(b" (deleted)")
    named = any(_under(os.path.normpath(value), root)
                for arg in argv for value in (arg, arg.split(b"=", 1)[-1]))
    if not (_under(cwd, root) or named):
        return None
    try:
        marked = MARKER in (entry / "environ").read_bytes().split(b"\0")
    except OSError:
        marked = False
    text = " ".join(os.fsdecode(a) for a in argv)
    return Process(pid, text if len(text) <= 160 else text[:157] + "...",
                   os.fsdecode(fields[19]), marked and inside)


def candidates(root: bytes, proc: Path, spared: set[int]) -> list[Process]:
    pids = (int(e.name) for e in proc.glob("[0-9]*") if e.name.isdigit())
    return [p for pid in sorted(pids) if pid not in spared
            if (p := inspect(proc, pid, root)) is not None]


def reap_under(root: Path, *, dry_run: bool = False, grace: float = GRACE_SECONDS,
               proc: Path = PROC, handle=_pidfd, sleep=time.sleep) -> Report:
    """Stop the proven test processes running out of *root*; report what blocks removal."""
    report = Report(str(root))
    if not (proc / "self").exists():
        report.verified = False
        return report
    if not (Path(root) / ".git").is_file():     # never the main checkout, a home or "/"
        report.verified = False
        return report
    marker = os.fsencode(os.path.realpath(root))
    spared = _ancestors(proc)
    found = candidates(marker, proc, spared or {os.getpid()})
    if spared is None:                          # unsure who we are: signal nothing
        report.blocking = found
        return report
    if any(not p.provable for p in found):
        # The tree is staying, so nothing in it is a leftover: a test process
        # beside another user of the tree is what a live run looks like.
        report.blocking = found
        return report
    targets = found
    if dry_run:
        report.stopped = targets
        return report
    pinned = []                                 # (target, send, close)
    try:
        for target in targets:
            try:
                send, close = handle(target.pid)
            except OSError:
                report.blocking.append(target)
                continue
            pinned.append((target, send, close))
        for sig in (signal.SIGTERM, signal.SIGKILL):
            for target, send, _ in pinned:
                # Re-prove marker, location and identity right before the signal.
                if inspect(proc, target.pid, marker) == target:
                    try:
                        send(sig)
                    except OSError:
                        pass                    # the survivor check below decides
            deadline = time.monotonic() + grace
            while time.monotonic() < deadline and any(
                    _running(proc, target) for target, _, _ in pinned):
                sleep(0.1)
        for target, _, _ in pinned:
            (report.blocking if _running(proc, target) else report.stopped).append(target)
    finally:
        for _, _, close in pinned:
            close()
    # Anything that appeared meanwhile (a child of a dying daemon) keeps the tree.
    known = {p.pid for p in [*report.blocking, *report.stopped]}
    report.blocking += [p for p in candidates(marker, proc, spared) if p.pid not in known]
    return report


def _running(proc: Path, target: Process) -> bool:
    fields = _stat(proc, target.pid)
    return bool(fields) and fields[0] not in (b"Z", b"X") and len(fields) > 19 \
        and os.fsdecode(fields[19]) == target.started
