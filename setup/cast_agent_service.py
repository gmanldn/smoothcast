"""Explicit experimental Linux cast-agent service launch (#8271).

Separate systemd user service, never a core child or a scope tied to the core.
No callers in normal application startup. Real mode is explicit and experimental.
Manager submission is not agent readiness, receiver ownership or permission
to restart the core. Never retry an ambiguous manager response or fall back
to in-process playback. Crash recovery and independent runtime retention are
required before a real receiver is enabled.
"""
from __future__ import annotations

import ipaddress
import os
from pathlib import Path
import re
import subprocess
import sys
import uuid

import install_location
import managed_activation as ma
import managed_retire
import managed_startup

UNIT = "smoothcast-cast-agent.service"


def _safe_path(path: Path) -> str:
    value = str(path)
    if not path.is_absolute() or any(char in value for char in "\0\r\n$%"):
        raise ValueError("unsupported service path")
    return value


def _real_options(target: str, address: str) -> tuple[str, list[str], list[str]]:
    """Pin the real worker to the same profile and stable target endpoint."""
    from cast_owner_auth import is_profile_core_owner
    import ipc_platform
    import paths
    import process_identity

    if not isinstance(target, str) or len(target) not in (32, 36):
        raise ValueError("discovered Cast UUID required")
    ident = uuid.UUID(target)
    if not ident.int:
        raise ValueError("discovered Cast UUID required")
    host, _, port = address.rpartition(":")
    ip = ipaddress.IPv4Address(host)
    if port != "8009" or ip.is_unspecified or ip.is_multicast:
        raise ValueError("explicit IPv4 Cast endpoint required")
    pid = os.getpid()
    if not is_profile_core_owner(pid, process_identity.start_time(pid)):
        raise PermissionError("real worker launch requires current profile core ownership")
    endpoint = ipc_platform.default_endpoint_path().with_name("agent-" + ident.hex + ".sock")
    if len(os.fsencode(endpoint)) > ipc_platform.MAX_SOCKET_PATH:
        raise ValueError("real worker endpoint exceeds Unix socket budget")
    state = paths.state_dir() / "cast-agent" / ident.hex
    # systemd's inherited login environment can differ from this core's.
    # Pin the same config, state and home roots; explicitly clear an absent
    # runtime directory so the worker sees the same canonical core lock.
    environment = {
        "HOME": paths.home(),
        "XDG_CONFIG_HOME": paths.config_dir().parent,
        "XDG_STATE_HOME": paths.state_dir().parent,
        "XDG_CACHE_HOME": paths.cache_dir().parent,
        "XDG_DATA_HOME": paths.data_dir().parent,
    }
    runtime = os.environ.get("XDG_RUNTIME_DIR")
    if runtime:
        environment["XDG_RUNTIME_DIR"] = Path(runtime)
    settings = ["--setenv=" + key + "=" + _safe_path(value)
                for key, value in environment.items()]
    if not runtime:
        settings.append("--property=UnsetEnvironment=XDG_RUNTIME_DIR")
    settings.append("--setenv=SMOOTHCAST_REAL_CAST_WORKER=1")
    args = ["--real-target", ident.hex, "--real-address", str(ip) + ":8009",
            "--socket", _safe_path(endpoint), "--state-dir", _safe_path(state)]
    return "smoothcast-cast-agent-" + ident.hex + ".service", settings, args


def launch_command(root: Path, commit: str, *, target: str | None = None,
                   address: str | None = None) -> list[str]:
    """Verify the exact activated release, never select a different generation."""
    if not isinstance(commit, str) or not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise ValueError("exact managed commit required")
    root = Path(root)
    if not root.is_absolute() or root.is_symlink() or root.resolve() != root:
        raise ValueError("canonical installation path required")
    active = ma.read_active(root)
    if active["current"] != commit or ma.generation_shadowed(root):
        raise ValueError("requested agent generation is not active")
    launch = managed_startup._generation_launch(
        root, commit, active["runtime"], entry=managed_startup.managed_probe.DAEMON_ENTRY)
    if launch is None:
        raise ValueError("agent generation or runtime failed verification")
    python, _daemon = launch
    release = root / "releases" / commit
    agent = release / "src" / "cast_agent.py"
    if not agent.is_file() or agent.is_symlink():
        raise ValueError("agent entry missing")
    # systemd may expand variables/specifiers in arguments. Refuse ambiguous
    # paths rather than accidentally running code from another generation.
    for path in (python, release, agent):
        _safe_path(path)
    if (target is None) != (address is None):
        raise ValueError("real worker requires target and address together")
    unit, settings, args = UNIT, [], []
    if target is not None and address is not None:
        unit, settings, args = _real_options(target, address)
    if ma.read_active(root) != active:
        raise ValueError("active generation changed during verification")
    return [
        "systemd-run", "--user", "--unit=" + unit, "--service-type=exec",
        "--property=Restart=no", "--property=KillMode=mixed",
        "--property=TimeoutStopSec=20s", "--property=UMask=0077",
        "--property=UnsetEnvironment=SMOOTHCAST_MEDIA_WORKER",
        "--working-directory=" + str(release), "--setenv=SMOOTHCAST_CAST_AGENT=1",
        *settings, "--", str(python), "-E", "-s", "-B", "-u", str(agent), *args,
    ]


def start_experimental_agent(root: Path, commit: str, *, target: str | None = None,
                             address: str | None = None, run=subprocess.run) -> None:
    """Pin the generation, then submit once; no retry, unpin, stop or fallback."""
    if (not sys.platform.startswith("linux")
            or (os.environ.get("SMOOTHCAST_TEST_CONTEXT") == "1" and run is subprocess.run)):
        raise OSError("independent service launch requires a Linux user manager")
    # Verify and pin while excluding cooperating runtime/source replacement.
    # After the pin is published, installers refuse even if the manager has
    # not yet executed the worker. Do not hold the lock across manager I/O.
    with install_location.playback_admission_lock(Path(root)):
        command = launch_command(root, commit, target=target, address=address)
        managed_retire.pin_active_generation(Path(root), commit)
    run(command, check=True, timeout=15, capture_output=True, text=True)
