#!/usr/bin/env python3
"""Generate and register SmoothCast's opt-in boot service for the current user (#3720, #2007).

The service runs ``sc.py --boot`` in foreground mode (``SMOOTHCAST_BOOT_FOREGROUND=1``), so the
OS service manager owns the daemon: it restarts it with backoff, and stops it with SIGTERM
(systemd, launchd) so the daemon's ordered exit saves state and stops a live cast (#3284).

    install_service.py                  print the definition for this OS (writes nothing)
    install_service.py --check          0 only when the registered file matches
    install_service.py --install        write the file and enable it for the next login
    install_service.py --install --start    ... and also start it now
    install_service.py --remove         stop, unregister and delete only a file we generated

Nothing starts or enables implicitly. Linux: run ``loginctl enable-linger $USER`` once to
start at boot instead of at first login. The room PIN is never written to a service log.
Real service-manager behaviour is UNVERIFIED; tests inject the runner.
"""
from __future__ import annotations

import argparse
import os
import plistlib
import subprocess
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from xml.sax.saxutils import escape

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
SYSTEMD_NAME = "smoothcast.service"
LAUNCHD_LABEL = "local.smoothcast.daemon"
TASK_NAME = "SmoothCast"
MARKER = "Managed by scripts/install_service.py"
ALREADY_RUNNING = 3  # daemon_launch.ALREADY_RUNNING: another daemon owns the profile
ENVIRONMENT = {"SMOOTHCAST_BOOT_FOREGROUND": "1", "SMOOTHCAST_LAUNCH": "daemon",
               "SMOOTHCAST_NO_BROWSER": "1"}
Runner = Callable[[Sequence[str]], int]


def default_runner(command: Sequence[str]) -> int:
    try:
        return subprocess.run(list(command), capture_output=True, timeout=60, check=False).returncode
    except (OSError, subprocess.SubprocessError):
        return 127


def detect_platform() -> str:
    if sys.platform == "darwin":
        return "launchd"
    return "schtasks" if os.name == "nt" else "systemd"


def registered_launcher() -> Path:
    """The registered installation's launcher (never an accidental checkout)."""
    sys.path.insert(0, str(HERE))
    try:
        import install_desktop
        root = install_desktop.registration_root()
    finally:
        sys.path.remove(str(HERE))
    return root / "sc.py" if (root / "sc.py").is_file() else root / "smoothcast"


# -- definitions -----------------------------------------------------------------------
def _systemd_quote(value: str) -> str:
    """One ExecStart word: double-quoted; ``%`` and ``$`` are expanded by systemd otherwise."""
    escaped = (value.replace("\\", "\\\\").replace('"', '\\"')
               .replace("%", "%%").replace("$", "$$"))
    return f'"{escaped}"'


def systemd_unit(python: Path, launcher: Path) -> str:
    environment = "".join(f"Environment={k}={v}\n" for k, v in ENVIRONMENT.items())
    return (
        f"# {MARKER}; --remove deletes this file only while this line is present.\n"
        "[Unit]\n"
        "Description=SmoothCast web UI and casting daemon\n"
        "After=network-online.target\n"
        "Wants=network-online.target\n"
        "StartLimitIntervalSec=600\n"
        "StartLimitBurst=8\n"
        "\n[Service]\n"
        "Type=simple\n"
        f"{environment}"
        f"ExecStart={_systemd_quote(str(python))} {_systemd_quote(str(launcher))} --boot\n"
        "Restart=on-failure\n"
        "RestartSec=5\n"
        "RestartSteps=5\n"
        "RestartMaxDelaySec=300\n"
        # Another daemon already owns the profile: do not restart-loop against it.
        f"RestartPreventExitStatus={ALREADY_RUNNING}\n"
        # SIGTERM reaches the supervisor only; it forwards once and waits for the ordered exit.
        "KillMode=mixed\n"
        "TimeoutStopSec=60\n"
        "StandardOutput=journal\n"
        "StandardError=journal\n"
        "SyslogIdentifier=smoothcast\n"
        "NoNewPrivileges=true\n"
        "UMask=0077\n"
        "\n[Install]\n"
        "WantedBy=default.target\n"
    )


def launchd_plist(python: Path, launcher: Path, log: Path) -> bytes:
    return plistlib.dumps({
        "Label": LAUNCHD_LABEL,
        "ProgramArguments": [str(python), str(launcher), "--boot"],
        "EnvironmentVariables": dict(ENVIRONMENT),
        "RunAtLoad": True,
        "KeepAlive": {"SuccessfulExit": False},  # restart after a failure, never after a stop
        "ThrottleInterval": 10,
        "ExitTimeOut": 60,  # SIGTERM, then this long for the ordered exit before SIGKILL
        "StandardOutPath": str(log),
        "StandardErrorPath": str(log),
        "ProcessType": "Background",
        "Umask": 0o077,
    })


def task_xml(python: Path, launcher: Path) -> bytes:
    """Scheduled Task for the current user's logon; schtasks /XML wants UTF-16."""
    command = (f'/d /c "set SMOOTHCAST_BOOT_FOREGROUND=1&& set SMOOTHCAST_LAUNCH=daemon&& '
               f'set SMOOTHCAST_NO_BROWSER=1&& "{python}" "{launcher}" --boot"')
    text = f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.4" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <Description>{escape(MARKER)}: SmoothCast web UI and casting daemon</Description>
  </RegistrationInfo>
  <Triggers>
    <LogonTrigger><Enabled>true</Enabled></LogonTrigger>
  </Triggers>
  <Principals>
    <Principal id="Author"><LogonType>InteractiveToken</LogonType><RunLevel>LeastPrivilege</RunLevel></Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <StartWhenAvailable>true</StartWhenAvailable>
    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>
    <Hidden>true</Hidden>
    <RestartOnFailure><Interval>PT1M</Interval><Count>5</Count></RestartOnFailure>
  </Settings>
  <Actions Context="Author">
    <Exec><Command>cmd.exe</Command><Arguments>{escape(command)}</Arguments></Exec>
  </Actions>
</Task>
"""
    return text.encode("utf-16")  # BOM + UTF-16LE, as Task Scheduler expects


# -- targets ---------------------------------------------------------------------------
class Target:
    """Where a definition lives and how the OS service manager is told about it."""

    def __init__(self, kind: str, *, python: Path, launcher: Path, home: Path,
                 runner: Runner, data_dir: Path | None = None, uid: int | None = None) -> None:
        self.kind, self.runner, self.log_dir = kind, runner, None
        self.uid = os.getuid() if uid is None and hasattr(os, "getuid") else uid
        if kind == "systemd":
            base = Path(os.environ.get("XDG_CONFIG_HOME") or home / ".config")
            self.path = base / "systemd" / "user" / SYSTEMD_NAME
            self.body = systemd_unit(python, launcher).encode("utf-8")
        elif kind == "launchd":
            self.path = home / "Library" / "LaunchAgents" / f"{LAUNCHD_LABEL}.plist"
            log = home / "Library" / "Logs" / "SmoothCast" / "service.log"
            self.body = launchd_plist(python, launcher, log)
            self.log_dir = log.parent  # launchd will not create the log directory
        else:
            self.path = (data_dir or Path(os.environ.get("LOCALAPPDATA") or home / "AppData" / "Local")
                         ) / "SmoothCast" / "service" / "SmoothCast-task.xml"
            self.body = task_xml(python, launcher)

    def ours(self) -> bool:
        """True only for a file this installer generated (marker present)."""
        try:
            data = self.path.read_bytes()
        except OSError:
            return False
        if self.kind == "systemd":
            return MARKER.encode() in data
        if self.kind == "launchd":
            try:
                plist = plistlib.loads(data)
            except Exception:  # noqa: BLE001 - any parse failure means "not ours"
                return False
            return plist.get("Label") == LAUNCHD_LABEL and "--boot" in plist.get("ProgramArguments", [])
        return MARKER.encode("utf-16-le") in data[2:]

    def _manager(self, verb: str) -> list[list[str]]:
        label = f"gui/{self.uid}"
        if self.kind == "systemd":
            return {"register": [["systemctl", "--user", "daemon-reload"],
                                 ["systemctl", "--user", "enable", SYSTEMD_NAME]],
                    "start": [["systemctl", "--user", "start", SYSTEMD_NAME]],
                    "unregister": [["systemctl", "--user", "disable", "--now", SYSTEMD_NAME]],
                    "reload": [["systemctl", "--user", "daemon-reload"]]}[verb]
        if self.kind == "launchd":
            return {"register": [], "start": [["launchctl", "bootstrap", label, str(self.path)]],
                    "unregister": [["launchctl", "bootout", f"{label}/{LAUNCHD_LABEL}"]],
                    "reload": []}[verb]
        return {"register": [["schtasks", "/Create", "/TN", TASK_NAME, "/XML", str(self.path), "/F"]],
                "start": [["schtasks", "/Run", "/TN", TASK_NAME]],
                "unregister": [["schtasks", "/End", "/TN", TASK_NAME],
                               ["schtasks", "/Delete", "/TN", TASK_NAME, "/F"]],
                "reload": []}[verb]

    def _run(self, verb: str) -> int:
        worst = 0
        for command in self._manager(verb):
            worst = self.runner(command) or worst
        return worst

    def check(self) -> bool:
        try:
            return self.path.read_bytes() == self.body
        except OSError:
            return False

    def install(self, *, start: bool) -> int:
        if self.path.exists() and not self.ours():
            raise RuntimeError(f"{self.path} exists and was not generated by this installer")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if self.log_dir is not None:
            self.log_dir.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_name(f".{self.path.name}.{os.getpid()}.tmp")
        try:
            temporary.write_bytes(self.body)
            temporary.replace(self.path)
        finally:
            temporary.unlink(missing_ok=True)
        status = self._run("register")
        if start and not status:
            status = self._run("start")
        return status

    def remove(self) -> int:
        if not self.path.exists():
            return 0
        if not self.ours():
            raise RuntimeError(f"{self.path} was not generated by this installer; left in place")
        self._run("unregister")  # a service that was never enabled or loaded is not an error
        self.path.unlink()
        self._run("reload")
        return 0


def build_target(kind: str | None = None, *, python: Path | None = None, launcher: Path | None = None,
                 home: Path | None = None, runner: Runner = default_runner, **options) -> Target:
    return Target(kind or detect_platform(), python=python or Path(sys.executable),
                  launcher=launcher or registered_launcher(), home=home or Path.home(),
                  runner=runner, **options)


def main(argv: list[str] | None = None, *, runner: Runner = default_runner,
         out=None) -> int:
    out = out or sys.stdout
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--check", action="store_true", help="exit 0 only when the registered file matches")
    action.add_argument("--install", action="store_true", help="write the definition and enable it for next login")
    action.add_argument("--remove", action="store_true", help="stop and delete a definition this tool generated")
    parser.add_argument("--start", action="store_true", help="with --install: also start it now")
    parser.add_argument("--platform", choices=("systemd", "launchd", "schtasks"))
    parser.add_argument("--python", type=Path, help="interpreter for ExecStart (default: this one)")
    parser.add_argument("--launcher", type=Path, help="sc.py to run (default: the registered installation)")
    args = parser.parse_args(argv)
    if args.start and not args.install:
        parser.error("--start needs --install")
    try:
        target = build_target(args.platform, python=args.python, launcher=args.launcher, runner=runner)
        if args.check:
            ok = target.check()
            print(f"SmoothCast service ({target.kind}): {'OK' if ok else 'needs install or repair'}", file=out)
            return 0 if ok else 1
        if args.install:
            status = target.install(start=args.start)
            print(f"SmoothCast service ({target.kind}): installed at {target.path}"
                  + (" and started" if args.start and not status else "")
                  + ("; run `loginctl enable-linger $USER` to start it at boot"
                     if target.kind == "systemd" else ""), file=out)
            return 1 if status else 0
        if args.remove:
            status = target.remove()
            print(f"SmoothCast service ({target.kind}): removed", file=out)
            return 1 if status else 0
    except (OSError, RuntimeError) as exc:
        print(f"SmoothCast service: {exc}", file=sys.stderr)
        return 1
    text = target.body.decode("utf-16" if target.kind == "schtasks" else "utf-8")
    print(f"# {target.kind}: {target.path} (nothing written; use --install)\n{text}", file=out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
