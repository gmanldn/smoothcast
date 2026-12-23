"""Service-runner boot telemetry for the windowless daemon (#3765, #3330). GTK-free.

Per start: monotonic milliseconds from process start to portal bound and to the receiver
decision; per exit: a fixed exit class and shutdown duration; plus counts of other SmoothCast
processes and, when the updater defers for them, the blocking pid and an opaque profile label.
Only numbers and fixed labels are stored: no PIN, media name, path or receiver address.
Everything is best-effort and never affects startup, playback or the updater.
"""
from __future__ import annotations

import hashlib
import time
from collections.abc import Callable
from pathlib import Path

import install_store
import paths

_ORIGIN = time.monotonic()  # imported at process start by the daemon entry point
EVENTS = ("daemon_boot", "daemon_exit", "update_deferred")
EXIT_CLASSES = {0: "requested_stop", 75: "left_unasked", 3: "other_owner"}


class BootTimer:
    """Named marks in whole ms since *origin*; the first mark of a name wins."""

    def __init__(self, clock: Callable[[], float] = time.monotonic, origin: float | None = None):
        self._clock = clock
        self._origin = _ORIGIN if origin is None else origin
        self.marks: dict[str, int] = {}

    def mark(self, name: str) -> int:
        return self.marks.setdefault(name, max(0, int((self._clock() - self._origin) * 1000)))


def exit_class(code: int, *, requested: bool = False) -> str:
    """0 asked to stop, 75 left unasked (restart wanted), 3 another owner, else a failure."""
    if code == 0 and not requested:
        return "left_unasked"
    return EXIT_CLASSES.get(code, "failed")


def competing_counts(find: Callable[..., list[int]] | None = None) -> dict[str, int]:
    """Other SmoothCast daemons and windows on this host (own pid excluded); never signals."""
    try:
        if find is None:
            import launch
            find = launch.gui_instances
        every = len(find(all_installations=True))
        daemons = len(find(all_installations=True, daemon_only=True))
    except Exception:  # noqa: BLE001 - unknown stays unknown, never zero
        return {}
    return {"daemons": daemons, "windows": max(0, every - daemons)}


def profile_label(pid: int, proc_root: Path = Path("/proc")) -> str:
    """Opaque label of the profile a process uses: 'default' or a short hash of its config home."""
    try:
        env = (proc_root / str(pid) / "environ").read_bytes().split(b"\0")
    except OSError:
        return "unknown"
    prefix = paths.CONFIG_HOME_ENV.encode() + b"="
    for item in env:
        if item.startswith(prefix) and item[len(prefix):]:
            return "p-" + hashlib.sha256(item[len(prefix):]).hexdigest()[:8]
    return "default"


def blocker(pids: list[int], proc_root: Path = Path("/proc")) -> dict[str, object]:
    """The pid the updater names for 'more than one SmoothCast': the lowest, with its profile."""
    if not pids:
        return {}
    pid = min(pids)
    return {"blocker_pid": pid, "blocker_profile": profile_label(pid, proc_root)}


def blocker_suffix(details: dict[str, object]) -> str:
    return (f" (pid {details['blocker_pid']}, profile {details['blocker_profile']})"
            if details.get("blocker_pid") else "")


def host_uptime_s(proc_root: Path = Path("/proc")) -> float | None:
    try:
        return float((proc_root / "uptime").read_text(encoding="ascii").split()[0])
    except (OSError, ValueError, IndexError):
        return None


def restarts_since_boot(rows: list[dict], now: float, uptime: float | None) -> int | None:
    """Earlier daemon starts since the host booted; None when boot time is unknown."""
    if uptime is None:
        return None
    since = now - uptime
    return sum(1 for r in rows if r["event_type"] == "daemon_boot" and r["occurred_at"] >= since)


def _rows(path: Path | None, limit: int = 200) -> list[dict]:
    target = Path(path) if path is not None else install_store.database_path()
    if not target.exists():
        return []
    return install_store.recent_activity(path=target, limit=limit)


def record(event: str, details: dict, *, path: Path | None = None) -> bool:
    """Write straight to an existing store (the updater and runner have no recorder)."""
    try:
        target = Path(path) if path is not None else install_store.database_path()
        if event not in EVENTS or not target.exists():
            return False
        install_store.append_activity(event, install_store._sanitize_details(details), path=target)
        return True
    except Exception:  # noqa: BLE001 - diagnostics must never affect the service
        return False


def boot_details(timer: BootTimer, receiver: str, competing: dict, restarts: int | None) -> dict:
    details: dict[str, object] = {"ready_ms": timer.mark("ready"), "receiver": receiver, **competing}
    for key in ("portal", "receiver"):
        if key in timer.marks:
            details[f"{key}_ms"] = timer.marks[key]
    if restarts is not None:
        details["restarts"] = restarts
    return details


def note_boot(timer: BootTimer, receiver: str, *, find=None, now: Callable[[], float] = time.time,
              proc_root: Path = Path("/proc")) -> bool:
    """Queue the boot record from the daemon (its recorder is running); never raises."""
    try:
        restarts = restarts_since_boot(_rows(None), now(), host_uptime_s(proc_root))
        return bool(install_store.record_event(
            "daemon_boot", boot_details(timer, receiver, competing_counts(find), restarts)))
    except Exception:  # noqa: BLE001 - diagnostics must never stop the daemon
        return False


def note_exit(code: int, *, requested: bool, shutdown_ms: int | None, path: Path | None = None) -> bool:
    details: dict[str, object] = {"exit_class": exit_class(code, requested=requested)}
    if shutdown_ms is not None:
        details["shutdown_ms"] = max(0, int(shutdown_ms))
    return record("daemon_exit", details, path=path)


def report(*, path: Path | None = None, now: Callable[[], float] = time.time, find=None,
           proc_root: Path = Path("/proc")) -> dict:
    """Read-only, offline summary for the service runner: latest of each record plus live counts."""
    try:
        rows = _rows(path)
    except Exception:  # noqa: BLE001 - an unreadable store reports as absent, not as zeros
        rows = []

    def latest(event: str) -> dict | None:
        for r in rows:
            if r["event_type"] == event:
                return {"age_s": max(0, int(now() - r["occurred_at"])), **r["details"]}
        return None
    return {"store": bool(rows), "boot": latest("daemon_boot"), "exit": latest("daemon_exit"),
            "update_deferred": latest("update_deferred"),
            "restarts_since_boot": restarts_since_boot(rows, now(), host_uptime_s(proc_root)),
            "competing_now": competing_counts(find)}
