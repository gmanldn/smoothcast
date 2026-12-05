"""Explicit native installer orchestrator (#3841), shared by platform setup and sc.py.

A fresh official archive is mandatory before any disruptive operation. The
normal background updater is deliberately separate and never enters this flow.
"""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import subprocess
import sys

import explicit_launch
import install_location


def choose_clean(*, yes: bool, clean: bool, ask=None) -> bool:
    if clean or yes or not (sys.stdin and sys.stdin.isatty()):
        return clean
    ask = input if ask is None else ask
    try:
        return ask("Clean reinstall (rebuild the application runtime; keep settings and media)? [y/N] ").strip().lower() in ("y", "yes")
    except EOFError:
        return False


def run(target: str, launcher_root: Path, *, destination=None, yes=False,
        clean=False, launch_args=None) -> int:
    """Install the latest verified official develop and launch its registered copy."""
    import auto_update
    import managed_fetch
    import portable_cache

    if os.environ.get("SMOOTHCAST_TEST_CONTEXT") == "1":
        return 2
    launch_args = ["--web-daemon"] if launch_args is None else list(launch_args)
    try:
        import launch
        launch_args = launch.media_arguments_from_caller(launch_args, Path.cwd())
        root = install_location.select_directory(target, explicit=destination, yes=yes)
        registered = install_location.previous_directory(target)
        if (root / ".git").exists():
            raise ValueError("An installer must not overwrite a development checkout.")
        if root.resolve() != launcher_root.resolve():
            install_location.validate_destination(launcher_root, root)
        elif registered is None or registered.resolve() != root.resolve():
            raise ValueError("Refusing to overwrite an unregistered source tree.")
        clean = choose_clean(yes=yes, clean=clean)
        print("SmoothCast: checking the latest official develop before stopping any processes.", flush=True)
        choice = portable_cache.resolve(portable_cache.default_cache_root(target), launcher_root)
        if choice.source != "fresh" or not choice.sha:
            raise RuntimeError("Cannot confirm latest official develop; installation and running node left unchanged.")
        stage, tip = choice.tree.resolve(), choice.sha
        managed_fetch.verify_stage(stage, tip)
        install_location.validate_destination(stage, root)
        if registered is not None and registered.resolve() != root.resolve():
            if install_location.boot_service_registered(registered):
                raise RuntimeError("Disable the old registered boot service before changing installation directory.")
        previous = auto_update.selected_revision(root) if root.exists() else None
        if previous and previous != tip and not managed_fetch.is_forward(previous, tip):
            raise RuntimeError("Latest candidate is not a verified forward update.")
        if install_location.boot_service_registered(root):
            # Do not clear service ownership or race its supervisor. The native
            # service update transaction is tracked separately in #3788.
            raise RuntimeError("Persistent boot service owns this install; disable it for explicit maintenance first.")
        # For an existing installation, stop before replacing any app files.
        # A virgin destination has no runtime yet. Install into that separate
        # directory first, then use its interpreter to clean older cache nodes.
        existing = root.exists() and any(root.iterdir())
        with install_location.update_lock(root):
            if existing and not explicit_launch._stop(root, stage):
                raise RuntimeError("Could not safely stop prior SmoothCast processes; installation unchanged.")
            explicit_launch._install(root, stage, target, tip, clean_runtime=clean)
            if auto_update.selected_revision(root) != tip:
                raise RuntimeError("Installed launcher does not select the requested develop revision.")
            if not existing and not explicit_launch._stop(root, stage):
                raise RuntimeError("Application installed, but prior processes could not be safely cleaned; no launch attempted.")
        # The installed sc.py offers Linux privileged listener and persistent
        # service consent, then uses the bounded native LAN verifier on launch.
        # --yes is noninteractive consent to the directory only, not elevation.
        env = explicit_launch._env()
        for key in ("SMOOTHCAST_PORTABLE_TREE", "SMOOTHCAST_NO_BROWSER",
                    "SMOOTHCAST_BOOT_FOREGROUND", "SMOOTHCAST_LAUNCH",
                    "SMOOTHCAST_INSTALL_NONINTERACTIVE"):
            env.pop(key, None)
        env.update(SMOOTHCAST_HANDOFF="1", SMOOTHCAST_UPDATE_APPLIED="1",
                   SMOOTHCAST_LATEST_DEVELOP_TIP=tip, SMOOTHCAST_OPERATOR_INSTALL="1")
        if yes:
            env["SMOOTHCAST_INSTALL_NONINTERACTIVE"] = "1"
        result = subprocess.run([sys.executable, str(root / "sc.py"), *launch_args],
                                cwd=root, env=env, timeout=240, check=False)
        if result.returncode:
            raise RuntimeError("Application installed, but the WebUI did not start successfully.")
        import install_summary
        print("SmoothCast installer completed; LAN verification and node access are reported above.", flush=True)
        install_summary.report(root)
        return 0
    except (OSError, ValueError, RuntimeError, ImportError, subprocess.SubprocessError) as exc:
        print(f"SmoothCast installer failed: {exc}", file=sys.stderr, flush=True)
        return 1


def main(target: str, launcher_root: Path, argv=None) -> int:
    parser = argparse.ArgumentParser(description="Install latest official SmoothCast develop, then start the WebUI")
    parser.add_argument("--install-dir")
    parser.add_argument("-y", "--yes", action="store_true", help="accept default folder; no administrator consent")
    parser.add_argument("--clean-runtime", action="store_true", help="rebuild only the app-owned Python runtime")
    args = parser.parse_args(argv)
    return run(target, launcher_root, destination=args.install_dir,
               yes=args.yes, clean=args.clean_runtime)
