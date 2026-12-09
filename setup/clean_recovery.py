"""Explicit clean maintenance: stop known user services before acquiring install locks.

No broad process-name kills, no root privileges and no unlinking lock inodes.
The staged cleanup worker handles detached application processes separately.
"""
from __future__ import annotations

import re
from pathlib import Path
import subprocess
import time

import install_location


def writer_scripts(roots: tuple[Path, ...]) -> tuple[Path, ...]:
    """Exact installed or managed-generation writer scripts (even if removed)."""
    relative = ("setup/auto_update.py", "setup/bootstrap.py", "setup/launch.py",
                "setup/boot_service.py", "sc.py")
    result = []
    for root in roots:
        candidates = [root]
        releases = root / "releases"
        if releases.is_dir() and not releases.is_symlink():
            candidates.extend(p for p in releases.iterdir()
                              if re.fullmatch(r"[0-9a-f]{40}", p.name)
                              and p.is_dir() and not p.is_symlink())
        result.extend(candidate / name for candidate in candidates for name in relative)
    return tuple(dict.fromkeys(result))


def _ctl(*args: str):
    return subprocess.run(["systemctl", "--user", *args], capture_output=True,
                          text=True, encoding="utf-8", errors="replace",
                          timeout=10, check=False)


def _stop_unit(name: str, *, ctl=_ctl, clock=time.monotonic, sleep=time.sleep) -> None:
    """Queue the stop first (disarms restart), then force its known cgroup down."""
    result = ctl("stop", "--no-block", name)
    if result.returncode:
        raise RuntimeError(f"Cannot stop {name}: {result.stderr.strip()}")
    if name.endswith(".service"):
        ctl("kill", "--kill-whom=all", "--signal=SIGKILL", name)
    deadline = clock() + 8
    while True:
        state = ctl("show", "--property=ActiveState", "--value", name)
        if state.returncode == 0 and state.stdout.strip() in {"inactive", "failed"}:
            return
        if clock() >= deadline:
            raise RuntimeError(f"Verified SmoothCast unit {name} did not stop.")
        sleep(0.1)


def quiesce_units(target: str, roots: tuple[Path, ...]) -> None:
    """Stop only this account's recognised SmoothCast-generated service units."""
    if target != "linux":
        return
    import auto_update
    import boot_service
    directory = install_location.xdg_config_home() / "systemd" / "user"
    core = directory / boot_service.UNIT
    updater = directory / (auto_update.UNIT + ".service")
    timer = directory / (auto_update.UNIT + ".timer")
    known = tuple(root.resolve() for root in roots)

    def contents(path: Path) -> str | None:
        if path.is_symlink():
            raise RuntimeError(f"Refusing linked maintenance unit {path.name}")
        if not path.exists():
            return None
        return path.read_text(encoding="utf-8")

    update_text = contents(updater)
    timer_text = contents(timer)
    core_text = contents(core)
    if update_text is not None:
        if not any(f"WorkingDirectory={auto_update._unit_path(root)}" in update_text.splitlines()
                   and any(line.startswith("ExecStart=")
                           and auto_update._unit_quote(root / "setup/auto_update.py") in line
                           for line in update_text.splitlines()) for root in known):
            raise RuntimeError("Unrecognised SmoothCast updater service; not stopped.")
    if timer_text is not None and (update_text is None or
            "Description=Check for a newer SmoothCast develop build every 30 seconds" not in timer_text.splitlines()):
        raise RuntimeError("Unrecognised SmoothCast update timer; not stopped.")
    if core_text is not None and not any(
            core_text.splitlines()[:1] == [f"# SmoothCast boot service root: {root}"]
            and any(line.startswith("ExecStart=")
                    and auto_update._unit_quote(root / "setup/boot_service.py") in line
                    for line in core_text.splitlines()) for root in known):
        raise RuntimeError("Unrecognised SmoothCast boot service; not stopped.")
    # Timer first, then its active service, then persistent core. No respawn.
    for path, payload in ((timer, timer_text), (updater, update_text), (core, core_text)):
        if payload is not None:
            _stop_unit(path.name)
