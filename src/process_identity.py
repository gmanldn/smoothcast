"""Verified, per-user process identities for orphan recovery across operating systems.

A PID or executable name alone NEVER authorises a signal. psutil is used only
when installed; without it, restored PID termination fails closed.
"""
from __future__ import annotations

from dataclasses import dataclass
import math
import os
import re
import secrets
import sys
import time
from collections.abc import Mapping

import streamer_generation

_UNLOADED = object()
# Loaded on first use, not at daemon import (#5648). Tests may replace this
# module attribute with None or a fake; _psutil() honours any such value.
psutil = _UNLOADED


def _psutil():
    """The psutil module, or None when it is not installed."""
    global psutil
    if psutil is _UNLOADED:
        try:
            import psutil as loaded
        except ImportError:  # Source-only portable tests need not install runtime deps.
            loaded = None
        psutil = loaded
    return psutil


@dataclass(frozen=True)
class Identity:
    pid: int
    created_at: float
    argv: tuple[str, ...]
    username: str


# Correlation only: tags may be inherited or forged by the same account.
# Existing OS identity and role/session fences remain the signalling authority.
TAG_ROLE = "SMOOTHCAST_PROCESS_ROLE"
TAG_INSTANCE = "SMOOTHCAST_PROCESS_INSTANCE"
TAG_COHORT = "SMOOTHCAST_PROCESS_COHORT"
TAG_ROLES = frozenset({"core", "server", "encoder", "caster", "monitor", "local", "probe"})
_TAG_ID = re.compile(r"[0-9a-f]{32}")


@dataclass(frozen=True)
class ProcessTag:
    role: str
    instance: str
    cohort: str


def parse_tag(env: Mapping[str, str]) -> ProcessTag | None:
    role = env.get(TAG_ROLE, "")
    instance = env.get(TAG_INSTANCE, "")
    cohort = env.get(TAG_COHORT, "")
    if role not in TAG_ROLES or not _TAG_ID.fullmatch(instance) or not _TAG_ID.fullmatch(cohort):
        return None
    return ProcessTag(role, instance, cohort)


def tagged_environment(role: str, env: Mapping[str, str] | None = None) -> dict[str, str]:
    """Copy the launch environment; assign a new instance for every spawn.

    A new core owns a new cohort. Other explicitly tagged children inherit
    the valid parent cohort, or create one for a legacy/standalone launch.
    No media identifier, PIN, credential or raw argv is included in a tag.
    """
    if role not in TAG_ROLES:
        raise ValueError("unknown SmoothCast process role")
    result = dict(os.environ if env is None else env)
    parent = parse_tag(result)
    instance = secrets.token_hex(16)
    cohort = parent.cohort if parent is not None and role != "core" else secrets.token_hex(16)
    result.update({TAG_ROLE: role, TAG_INSTANCE: instance, TAG_COHORT: cohort})
    return result


def inspect_tag(identity: Identity, *, expected_role: str) -> ProcessTag | None:
    """Read correlation metadata for an independently recognised process.

    The caller must already have recognised the role from the command or
    registered owner. Reinspect OS identity around environment retrieval;
    a missing, mismatched or unreadable tag remains unknown. Never use this
    function to authorise termination or to infer ownership from env alone.
    """
    ps = _psutil()
    if ps is None or expected_role not in TAG_ROLES or snapshot(identity.pid) != identity:
        return None
    try:
        tag = parse_tag(ps.Process(identity.pid).environ())
    except Exception:  # noqa: BLE001 - inaccessible environment means unknown metadata
        return None
    if tag is None or tag.role != expected_role or snapshot(identity.pid) != identity:
        return None
    return tag


def executable_name(text: str) -> str:
    """Handle both POSIX paths and Windows drive/backslash paths."""
    return text.replace("\\", "/").rsplit("/", 1)[-1].lower()


def role_of(argv: tuple[str, ...], *, server_script: str, progress_file: str) -> str | None:
    """Strict project-specific markers, not generic executable-name matching."""
    if not argv:
        return None
    executable = executable_name(argv[0])
    cache_root = progress_file.replace("\\", "/").rpartition("/")[0]
    if ((len(argv) >= 2
         and (argv[1] == server_script or streamer_generation.is_frozen_worker(
             argv[1], cache_root=cache_root))
         and executable.startswith(("python", "smoothcast")))
            or (executable.startswith("smoothcast")
                and "--_smoothcast-hls-server" in argv)):
        return "server"
    if executable in {"ffmpeg", "ffmpeg.exe"}:
        if "-progress" in argv:
            index = argv.index("-progress")
            if index + 1 < len(argv) and argv[index + 1] == progress_file:
                return "encoder"
        if "-filter_complex" in argv and any(
            "ametadata=mode=print:file=" in part and "cast-mon-" in part
            for part in argv
        ):
            return "monitor"
    if (executable in {"ffplay", "ffplay.exe"}
            and "SmoothCast — local playback" in argv):
        return "local"
    if ("-d" in argv and "cast" in argv
            and (any(executable_name(arg) in {"catt", "catt.exe"}
                     for arg in argv[:2])
                 or (executable.startswith("smoothcast")
                     and "--_smoothcast-catt" in argv))):
        return "caster"
    return None


def snapshot(pid: int | None) -> Identity | None:
    """Inspect command line, birth time and current-user ownership atomically enough
    to reject stale PIDs; a failed read never grants ownership.
    """
    ps = _psutil()
    if (ps is None or type(pid) is not int or pid <= 1
            or pid == os.getpid()):
        return None
    try:
        process = ps.Process(pid)
        with process.oneshot():
            argv = tuple(process.cmdline())
            started = float(process.create_time())
            owner = process.username()
        user = ps.Process(os.getpid()).username()
        if (not argv or not isinstance(owner, str) or owner != user
                or not math.isfinite(started) or started <= 0):
            return None
        return Identity(pid, started, argv, owner)
    except Exception:  # AccessDenied, NoSuchProcess, zombie, platform API error.  # noqa: BLE001 - AccessDenied, NoSuchProcess or a platform error means unknown identity
        return None


def start_time(pid: int | None) -> float:
    """Read birth identity, including our own PID, without granting signal authority.

    The orphan inventory deliberately excludes self. IPC ownership proofs also
    need the current controller's birth time, so read that one identity directly
    without changing snapshot(), role checks or any signalling path.
    """
    if type(pid) is int and pid == os.getpid() and pid > 1:
        ps = _psutil()
        if ps is None:
            return 0.0
        try:
            started = float(ps.Process(pid).create_time())
        except Exception:  # noqa: BLE001 - unavailable process evidence fails closed
            return 0.0
        return started if math.isfinite(started) and started > 0 else 0.0
    identity = snapshot(pid)
    return identity.created_at if identity else 0.0


def matches(
    identity: Identity | None, role: str, *, expected_start: float | None = None,
    server_script: str, progress_file: str,
    expected_argv: tuple[str, ...] | None = None,
) -> bool:
    if identity is None:
        return False
    if role_of(identity.argv, server_script=server_script,
               progress_file=progress_file) != role:
        return False
    if expected_argv is not None and identity.argv != expected_argv:
        return False
    if expected_start is not None:
        try:
            expected = float(expected_start)
        except (TypeError, ValueError, OverflowError):
            return False
        if (not math.isfinite(expected) or expected <= 0
                or abs(identity.created_at - expected) > 0.01):
            return False
    return True


def signal_verified(
    pid: int, role: str, *, expected_start: float,
    expected_argv: tuple[str, ...] | None = None,
    expected_environment: Mapping[str, str | None] | None = None,
    server_script: str, progress_file: str, force: bool = False,
) -> bool:
    """Recheck birth, owner, argv and requested environment before signalling.

    The same psutil Process object whose create_time was read handles the
    signal, so psutil's own PID-reuse guard also applies. A lifecycle caller
    can fence mutable environment evidence (such as a media worker namespace)
    at this final signal boundary too.
    """
    ps = _psutil()
    if ps is None or type(pid) is not int or pid <= 1:
        return False
    try:
        process = ps.Process(pid)
        with process.oneshot():
            current = Identity(
                pid, float(process.create_time()), tuple(process.cmdline()),
                process.username(),
            )
            environment = process.environ() if expected_environment is not None else None
        if current.username != ps.Process(os.getpid()).username():
            return False
        if not matches(current, role, expected_start=expected_start,
                       expected_argv=expected_argv,
                       server_script=server_script, progress_file=progress_file):
            return False
        if expected_environment is not None and (
                not isinstance(environment, Mapping)
                or any(environment.get(key) != value
                       for key, value in expected_environment.items())):
            return False
        if force:
            process.kill()
        else:
            process.terminate()
        return True
    except Exception:  # noqa: BLE001 - a failed terminate reports False
        return False


def _windows_children(identity: Identity) -> list:
    """Processes *identity* started, read before it is ended; Windows only (#9020).

    Ending a launcher there, such as Chocolatey's ffmpeg shim, leaves the real
    program running, and once the launcher is gone nothing links the two.
    """
    ps = _psutil()
    if sys.platform != "win32" or ps is None:
        return []
    try:
        leader = ps.Process(identity.pid)
        if float(leader.create_time()) != identity.created_at:
            return []
        children = leader.children(recursive=True)
    except Exception:  # noqa: BLE001 - an unreadable tree names no child to end
        return []
    own = []
    for child in children:
        try:
            if child.username() == identity.username:
                own.append(child)
        except Exception:  # noqa: BLE001, S112 - an unreadable child is never signalled
            continue
    return own


def _end_children(children: list, deadline: float) -> None:
    """End each child; psutil refuses if its PID now names another process."""
    for act in (lambda child: child.kill(),
                lambda child: child.wait(timeout=max(0.0, deadline - time.monotonic()))):
        for child in children:
            try:
                act(child)
            except Exception:  # noqa: BLE001, S112 - gone, refused or slow: go on to the next
                continue


def stop_verified(
    pid: int | None, role: str, *, expected_start: float | None,
    server_script: str, progress_file: str, grace: float = 3.0,
) -> None:
    """Bounded TERM/KILL of a verified current-user process; no signal on guess.

    On Windows the processes it started end with it, as they do for a child of
    this run (``streamer._kill_windows_tree``).
    """
    identity = snapshot(pid)
    if not matches(identity, role, expected_start=expected_start,
                   server_script=server_script, progress_file=progress_file):
        return
    assert identity is not None
    kwargs = dict(expected_start=identity.created_at, expected_argv=identity.argv,
                  server_script=server_script, progress_file=progress_file)
    children = _windows_children(identity)
    if not signal_verified(identity.pid, role, **kwargs):
        return
    deadline = time.monotonic() + max(0.0, grace)
    _end_children(children, deadline)
    while time.monotonic() < deadline:
        now = snapshot(identity.pid)
        if not matches(now, role, **kwargs):
            return
        time.sleep(min(0.15, max(0.0, deadline - time.monotonic())))
    signal_verified(identity.pid, role, force=True, **kwargs)
