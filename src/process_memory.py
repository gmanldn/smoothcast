"""Memory limits for a short-lived program on Windows and macOS (#10331). Linux has prlimit, in ``media_tools``.

Windows enforces its limit itself: an allocation beyond it fails, as on Linux. macOS refuses every
``setrlimit`` for memory. From version 26 ``taskpolicy`` starts a program that the system ends at its
limit. On every version SmoothCast also looks at the program's memory many times a second and stops it,
so without ``taskpolicy`` it can get past the limit by what it takes between two looks, which is more
while SmoothCast is busy. Measured in ``docs/FFPROBE_BOUNDS_EVIDENCE.md``.
"""
from __future__ import annotations

import ctypes
import functools
import os
import platform
import shutil
import subprocess
import weakref

import task_runtime

# Job limits: each process's memory, no crash window, and everything in the job ends with its last handle.
_PROCESS_MEMORY, _NO_CRASH_WINDOW, _KILL_ON_CLOSE = 0x100, 0x400, 0x2000
_EXTENDED_LIMITS = 9
# macOS: look again before a program this fast could use up what is left, but not in a busy loop.
_BYTES_A_SECOND = 16 * 1024 ** 3
_SHORTEST, _LONGEST = 0.001, 0.02
_GROUP = 2  # PROC_PGRP_ONLY
_TASKPOLICY = "/usr/sbin/taskpolicy"


class _JobLimits(ctypes.Structure):
    """JOBOBJECT_EXTENDED_LIMIT_INFORMATION."""
    _fields_ = [("process_time", ctypes.c_int64), ("job_time", ctypes.c_int64), ("flags", ctypes.c_uint32),
                ("least", ctypes.c_size_t), ("most", ctypes.c_size_t), ("processes", ctypes.c_uint32),
                ("affinity", ctypes.c_size_t), ("priority", ctypes.c_uint32), ("scheduling", ctypes.c_uint32),
                ("io", ctypes.c_uint64 * 6), ("process_memory", ctypes.c_size_t), ("job_memory", ctypes.c_size_t),
                ("peak_process", ctypes.c_size_t), ("peak_job", ctypes.c_size_t)]


def limit_in_job(proc: subprocess.Popen, limit: int) -> bool:
    """Windows: put *proc* in a job of its own. Its programs join it, and all end when *proc* is forgotten.

    A process that is in a job already, such as SmoothCast's own, can have this one as well.
    """
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
    handle = ctypes.c_void_p
    kernel.CreateJobObjectW.argtypes, kernel.CreateJobObjectW.restype = [handle, ctypes.c_wchar_p], handle
    kernel.SetInformationJobObject.argtypes = [handle, ctypes.c_int, handle, ctypes.c_uint32]
    kernel.AssignProcessToJobObject.argtypes = [handle, handle]
    kernel.CloseHandle.argtypes = [handle]
    job = kernel.CreateJobObjectW(None, None)
    if not job:
        return False
    rules = _JobLimits(flags=_PROCESS_MEMORY | _NO_CRASH_WINDOW | _KILL_ON_CLOSE, process_memory=limit)
    if (kernel.SetInformationJobObject(job, _EXTENDED_LIMITS, ctypes.byref(rules), ctypes.sizeof(rules))
            and kernel.AssignProcessToJobObject(job, int(getattr(proc, "_handle")))):
        weakref.finalize(proc, kernel.CloseHandle, job)
        return True
    kernel.CloseHandle(job)  # already finished, or Windows refused
    return False


@functools.lru_cache(maxsize=1)
def _taskpolicy_limits() -> bool:
    """Whether ``taskpolicy -m`` works here. macOS 15 does not know it, and would not start the program."""
    if int(platform.release().split(".")[0]) < 25:  # macOS 26
        return False
    try:
        return subprocess.run([_TASKPOLICY, "-m", "64", "/usr/bin/true"], stdin=subprocess.DEVNULL,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def mac_command(args: list[str], limit: int) -> list[str]:
    """macOS: *args* started so that the system itself ends the program at *limit*, where it can."""
    program = shutil.which(args[0])  # a missing program stays the caller's own error
    return [_TASKPOLICY, "-m", str(limit >> 20), program, *args[1:]] if program and _taskpolicy_limits() else args


def _members(system, pid: int) -> set[int]:
    """*pid* and, when it leads a process group, the others in it."""
    found = (ctypes.c_int * 64)()
    size = system.proc_listpids(_GROUP, pid, found, ctypes.sizeof(found))
    return {pid, *(member for member in found[:max(0, size) // ctypes.sizeof(ctypes.c_int)] if member > 0)}


def _footprint(system, pid: int) -> int:
    """The memory macOS counts against *pid*, compressed memory included; 0 when it has ended."""
    usage = (ctypes.c_uint64 * 12)()  # rusage_info_v0; number 9 is ri_phys_footprint
    return 0 if system.proc_pid_rusage(pid, 0, usage) else usage[9]


def _watch(proc: subprocess.Popen, limit: int, scope: task_runtime.Scope) -> None:
    # PyDLL keeps Python's lock over these two short calls: in a busy app each return of it costs time.
    system = ctypes.PyDLL(None)
    try:
        while proc.returncode is None:
            used = {pid: _footprint(system, pid) for pid in _members(system, proc.pid)}
            room = limit - sum(used.values())
            if room < 0:
                proc.kill()
                for pid in used.keys() - {proc.pid}:
                    try:
                        os.kill(pid, 9)
                    except OSError:
                        pass
                return
            if scope.wait(min(max(room / _BYTES_A_SECOND, _SHORTEST), _LONGEST)):
                return
            if not used[proc.pid]:
                proc.poll()  # it has ended
    finally:
        scope.cancel()


def watch(proc: subprocess.Popen, limit: int) -> bool:
    """macOS: stop *proc* and its process group once they use more than *limit* together."""
    runtime = task_runtime.shared()
    scope = runtime.scope()
    return runtime.spawn_daemon("probe-memory", scope, functools.partial(_watch, proc, limit),
                                thread_name="sc-probe-memory") is not None
