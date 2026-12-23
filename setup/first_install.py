"""First-run installed-node choice and attach-only service handoff (#3792).

No installation consent is inferred from unattended starts or an old marker.
The current Linux service is maintenance-only; other native service adapters
remain a separate acceptance gate (#3788).
"""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys

import install_location

CHOICE = ".smoothcast-pnode-choice"


def offer(root: Path, target: str, *, ask=None, interactive=None, enable=None) -> None:
    """Offer once per install; a failed opt-in is not recorded as success."""
    if interactive is None:
        interactive = bool(sys.stdin and sys.stdin.isatty())
    if not interactive or (root / ".git").exists() or install_location.boot_service_registered(root):
        return
    choice = root / CHOICE
    if choice.exists() or choice.is_symlink():
        return
    ask = input if ask is None else ask
    print("SmoothCast: a persistent node starts at boot without a browser, shares your "
          "configured media on the home LAN and uses background CPU, disk and network resources.",
          file=sys.stderr, flush=True)
    if target != "linux":
        print("SmoothCast: persistent service and unattended activation are not yet verified "
              "on this platform. Using the standard WebUI installation.", file=sys.stderr, flush=True)
        return
    print("SmoothCast: Linux boot service is available, but automatic updates require "
          "explicit maintenance until the service updater is ready. Disable with "
          "'python3 setup/boot_service.py --disable' from the installation.", file=sys.stderr, flush=True)
    try:
        answer = ask("Enable the persistent boot service with manual update maintenance? [y/N] ").strip().lower()
    except EOFError:
        return
    if answer not in ("y", "yes"):
        if answer in ("", "n", "no"):
            try:
                with choice.open("x", encoding="utf-8") as handle:
                    handle.write("declined\n")
            except OSError:
                pass  # consent remains off; retrying the question later is safe
        return
    try:
        if enable is None:
            import boot_service
            enable = boot_service.enable
        enable(root)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        print(f"SmoothCast: persistent service not confirmed ({exc}). "
              "The normal launch will continue if no service registration remains.",
              file=sys.stderr, flush=True)


def attach_registered(root: Path, args: list[str], *, call=subprocess.call) -> int:
    """Read-only launch: never start another daemon or acquire the service's locks."""
    import launch
    args = launch.media_arguments_from_caller(args, Path.cwd())
    script = (
        "import sys, daemon_launch, browser_open, start_minimised; "
        "args=sys.argv[1:]; quiet='--boot' in args or start_minimised.requested(args); "
        "rc=daemon_launch.attach(quiet=quiet, opener=browser_open.launch_opener()); "
        "daemon_launch.queue_media(daemon_launch._media(args)) if rc==0 else None; "
        "sys.exit(rc)"
    )
    # Only use the registered installed source and runtime, not checkout imports.
    python = next((p for p in (root / ".venv/bin/python", root / ".venv/bin/python3")
                   if p.is_file()), Path(sys.executable))
    env = {k: v for k, v in os.environ.items()
           if k not in ("PYTHONPATH", "PYTHONHOME", "VIRTUAL_ENV") and not k.startswith("GIT_")}
    env["PYTHONPATH"] = str(root / "src")
    return call([str(python), "-c", script, *args], cwd=root, env=env)
