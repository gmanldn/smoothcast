"""Opt-in Linux user boot service, with explicit update maintenance ownership.

Run from the installed tree, never a development checkout. The foreground
supervisor is shared with the normal daemon boot path (#3724).
"""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

import install_location

UNIT = "smoothcast-core.service"
ROOT = Path(__file__).resolve().parents[1]
MARKER = b"smoothcast-core-service-v1\n"
# A planned update restart: systemd starts the service again without calling it a
# failure. Units written before #10731 do not know it and restart as on any failure.
UPDATE_RESTART_STATUS = 76
_ROOT_PREFIX = "# SmoothCast boot service root: "


def unit_text(root: Path, python: str) -> str:
    from auto_update import _unit_path, _unit_quote

    root = root.resolve()
    return (
        f"{_ROOT_PREFIX}{root}\n"
        "[Unit]\nDescription=SmoothCast headless media service\n"
        # Permit routine idle updates while still bounding genuine crash storms.
        "StartLimitIntervalSec=60\nStartLimitBurst=8\n\n"
        "[Service]\nType=exec\n"
        f"WorkingDirectory={_unit_path(root)}\n"
        # Anchor runtime imports to this install through the unit environment (#690).
        "Environment=PYTHONPATH=setup:src\n"
        "Environment=SMOOTHCAST_LAUNCH=daemon\n"
        "Environment=SMOOTHCAST_NO_BROWSER=1\n"
        "Environment=SMOOTHCAST_BOOT_FOREGROUND=1\n"
        f"ExecStart=:{_unit_quote(python)} -u {_unit_quote(root / 'setup/boot_service.py')} --run\n"
        # The existing service bounce claim/rollback fences prevent repeated
        # attempts at the same candidate; no extra 15-second dead time.
        "Restart=on-failure\nRestartSec=2s\nRestartPreventExitStatus=3\n"
        f"SuccessExitStatus={UPDATE_RESTART_STATUS}\nRestartForceExitStatus={UPDATE_RESTART_STATUS}\n"
        "KillMode=mixed\nTimeoutStopSec=150s\nUMask=0077\n"
        "StandardOutput=journal\nStandardError=journal\n\n"
        "[Install]\nWantedBy=default.target\n"
    )


def unit_path(config: Path | None = None) -> Path:
    base = config or install_location.xdg_config_home()
    return base / "systemd" / "user" / UNIT


def validate_root(root: Path) -> None:
    if (root / ".git").exists():
        raise OSError("Boot service requires an installed copy, not a checkout.")
    registered = install_location.previous_directory("linux")
    expected = registered or install_location.default_directory("linux")
    if root != expected.resolve():
        raise OSError("Boot service requires the selected installed application.")
    for relative in ("sc.py", "setup/launch.py", "src/sc_core_daemon.py", "src/daemon_service.py"):
        if not (root / relative).is_file():
            raise OSError("Installed boot support is incomplete; update the installation first.")


def _call(run, *args):
    return run(list(args), check=True, timeout=180, capture_output=True, text=True)


def _assert_unit_owner(path: Path, root: Path) -> None:
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise OSError("Refusing an unrecognised boot unit.")
    if not path.exists():
        return
    first = path.read_text(encoding="utf-8").splitlines()[:1]
    if first == [f"{_ROOT_PREFIX}{root}"]:
        return
    # A unit registered by a removed installation cannot belong to a live one,
    # so a clean reinstall may adopt it and preserve registration (#3857). A
    # unit whose recorded installation still exists is never replaced.
    if len(first) == 1 and first[0].startswith(_ROOT_PREFIX):
        recorded = Path(first[0][len(_ROOT_PREFIX):])
        if recorded.is_absolute() and not recorded.exists():
            return
    raise OSError("Existing boot unit belongs to another installation; not replaced.")


def _write_unit(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                     prefix=".smoothcast-core-", delete=False) as handle:
        name = Path(handle.name)
        try:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
            name.replace(path)
        finally:
            name.unlink(missing_ok=True)


def _retire_legacy_timer(root: Path, config: Path | None, run) -> None:
    """Disable only the recognised updater timer for this installation."""
    from auto_update import _unit_path, _unit_quote

    directory = unit_path(config).parent
    timer = directory / "smoothcast-update.timer"
    service = directory / "smoothcast-update.service"
    if any(path.is_symlink() or not path.is_file() for path in (timer, service)):
        return
    timer_text = timer.read_text(encoding="utf-8").splitlines()
    service_text = service.read_text(encoding="utf-8").splitlines()
    if (not any(line.startswith("Description=Check for a newer SmoothCast develop build")
                for line in timer_text)
            or any(line.startswith("Unit=") and line != "Unit=smoothcast-update.service"
                   for line in timer_text)
            or f"WorkingDirectory={_unit_path(root)}" not in service_text
            or not any(line.startswith("ExecStart=") and
                       line.endswith(f" {_unit_quote(root / 'setup/auto_update.py')} --run")
                       for line in service_text)):
        return
    # Stop scheduling only. Never stop the core or an in-flight updater.
    _call(run, "systemctl", "--user", "disable", "--now", "smoothcast-update.timer")


def enable(root: Path, *, config: Path | None = None, python: str | None = None,
           run=subprocess.run) -> None:
    root = root.resolve()
    validate_root(root)
    path = unit_path(config)
    _assert_unit_owner(path, root)
    if _call(run, "loginctl", "show-user", str(os.getuid()), "--property=Linger", "--value").stdout.strip() != "yes":
        raise OSError('Enable user-manager boot with: sudo loginctl enable-linger "$USER"')
    marker = root / install_location.BOOT_SERVICE_MARKER
    # Publish the persistent fence only after excluding a direct bootstrap.
    with install_location.boot_service_lock(root), install_location.bootstrap_runtime_lock(root):
        import launch
        if launch.gui_instances(all_installations=True):
            raise OSError("Stop the existing SmoothCast primary before enabling boot.")
        _assert_unit_owner(path, root)
        if marker.is_symlink() or (marker.exists() and
                                   (not marker.is_file() or marker.read_bytes() != MARKER)):
            raise OSError("Invalid boot registration marker; resolve it before enabling.")
        if not marker.exists():
            with os.fdopen(os.open(marker, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as handle:
                handle.write(MARKER)
                handle.flush()
                os.fsync(handle.fileno())
        _write_unit(path, unit_text(root, python or sys.executable))
    # Never start under the registration lock. Keep the maintenance fence on
    # failure, so a half-installed service cannot race an updater.
    _call(run, "systemctl", "--user", "daemon-reload")
    _retire_legacy_timer(root, config, run)
    _call(run, "systemctl", "--user", "enable", "--now", UNIT)
    _call(run, "systemctl", "--user", "is-enabled", "--quiet", UNIT)
    _call(run, "systemctl", "--user", "is-active", "--quiet", UNIT)


def disable(root: Path, *, config: Path | None = None, run=subprocess.run) -> None:
    root = root.resolve()
    validate_root(root)
    path = unit_path(config)
    _assert_unit_owner(path, root)
    if path.exists():
        _call(run, "systemctl", "--user", "disable", "--now", UNIT)
    elif install_location.boot_service_registered(root):
        # Registration might have failed before writing the unit. Only clear
        # its fence when the user manager positively reports no loaded unit.
        state = _call(run, "systemctl", "--user", "show", UNIT,
                      "--property=LoadState", "--property=ActiveState").stdout.splitlines()
        if not {"LoadState=not-found", "ActiveState=inactive"}.issubset(state):
            raise OSError("Cannot verify absent boot unit; keeping maintenance fence.")
    else:
        return
    # The daemon must actually have released both locks before maintenance.
    with install_location.boot_service_lock(root):
        marker = root / install_location.BOOT_SERVICE_MARKER
        if marker.is_symlink() or (marker.exists() and not marker.is_file()):
            raise OSError("Invalid boot registration marker; not removed.")
        marker.unlink(missing_ok=True)


def _settle_dead_start(root: Path) -> None:
    """Undo a start whose supervisor died before it could; never blocks the boot (#10165)."""
    import daemon_launch
    import launch
    import managed_activation

    try:
        if launch.gui_instances(all_installations=True) or daemon_launch.core_running():
            return  # a surviving daemon may still be running the candidate
        outcome = managed_activation.reclaim_service_lease(root)
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"SmoothCast: unfinished activation left as it is ({type(exc).__name__}).",
              file=sys.stderr, flush=True)
        return
    if outcome != "idle":
        print(f"SmoothCast: settled the previous unfinished service start ({outcome}).",
              file=sys.stderr, flush=True)


def _explained(status: int, since: float) -> int:
    """Name a planned update restart; every other exit keeps its status."""
    from auto_update import claimed_restart
    from daemon_service import RESTART_STATUS

    commit = claimed_restart(since) if status == RESTART_STATUS else None
    if commit is None:
        return status
    print(f"SmoothCast: that stop was planned; restarting for update {commit[:12]}.",
          file=sys.stderr, flush=True)
    return UPDATE_RESTART_STATUS


def run_service(root: Path, *, start=None) -> int:
    root = root.resolve()
    validate_root(root)
    with install_location.boot_service_lock(root):
        marker = root / install_location.BOOT_SERVICE_MARKER
        if marker.is_symlink() or not marker.is_file() or marker.read_bytes() != MARKER:
            raise OSError("Boot service not registered; run boot_service.py --enable.")
        if start is None:
            import auto_update
            import launch
            # Both lifetime locks are held and no child has been launched yet.
            _settle_dead_start(root)
            auto_update.activate_service_stage(root)
            start = launch.main
        os.environ["SMOOTHCAST_LAUNCH"] = "daemon"
        os.environ["SMOOTHCAST_NO_BROWSER"] = "1"
        os.environ["SMOOTHCAST_BOOT_FOREGROUND"] = "1"
        # Unlike sc.py this internal service entry must not refresh its own
        # sources. The persistent registration fences update transactions.
        previous = os.environ.get("SMOOTHCAST_PNODE_STAGE_OWNER")
        os.environ["SMOOTHCAST_PNODE_STAGE_OWNER"] = "1"
        try:
            since = time.time()
            return _explained(start(["--boot"]), since)
        finally:
            if previous is None:
                os.environ.pop("SMOOTHCAST_PNODE_STAGE_OWNER", None)
            else:
                os.environ["SMOOTHCAST_PNODE_STAGE_OWNER"] = previous


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group(required=True)
    for mode in ("enable", "disable", "run"):
        modes.add_argument("--" + mode, action="store_true")
    args = parser.parse_args(argv)
    if not sys.platform.startswith("linux") or os.environ.get("SMOOTHCAST_TEST_CONTEXT") == "1":
        print("SmoothCast boot service requires a real Linux user session.", file=sys.stderr)
        return 2
    try:
        if args.run:
            return run_service(ROOT)
        if args.enable:
            enable(ROOT)
            print("SmoothCast boot unit enabled and process active; verify the web endpoint. "
                  "Updates are staged automatically when enabled and applied at the next service start.")
        else:
            disable(ROOT)
            print("SmoothCast boot service disabled; maintenance may proceed.")
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        print(f"SmoothCast boot service: {exc}; check the user service journal.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
