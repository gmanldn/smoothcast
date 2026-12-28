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


def _service(root: Path, action: str) -> None:
    """Use the installed service entry, never a stale imported checkout module."""
    env = explicit_launch._env()
    env["PYTHONPATH"] = os.pathsep.join((str(root / "setup"), str(root / "src")))
    result = subprocess.run([sys.executable, str(root / "setup/boot_service.py"), action],
                            cwd=root, env=env, timeout=240, check=False)
    if result.returncode:
        raise RuntimeError(f"Persistent service operation {action} failed.")


def _offer_lan_before_restore(root: Path, *, yes: bool) -> bool:
    """Optional installed helper consent before the new daemon binds its port.

    Do not hold the install lock across an operator prompt. The service is
    already suspended by explicit maintenance consent; a failed optional
    helper must not prevent restoration of the working numeric endpoint.
    Return True only when the offer was attempted, to suppress a duplicate
    prompt during the subsequent installed launcher handoff.
    """
    if yes or not (sys.stdin and sys.stdin.isatty()):
        return False
    try:
        subprocess.run([sys.executable, str(root / "setup/lan80_install.py"), "--offer"],
                       cwd=root, env=explicit_launch._env(), timeout=300, check=False)
    except (OSError, subprocess.SubprocessError):
        print("SmoothCast: LAN helper setup unavailable; restoring the service with safe fallback.",
              file=sys.stderr, flush=True)
    return True


def _consent_bounce(clean: bool) -> bool:
    if clean:
        return True  # explicit clean maintenance may interrupt playback
    if not (sys.stdin and sys.stdin.isatty()):
        return False
    try:
        return input("Restart the registered persistent node for this update? Playback may stop. [y/N] ").strip().lower() in ("y", "yes")
    except EOFError:
        return False


def persist_update_consent(profile: Path | None = None) -> None:
    """Persist explicit opt-in using the canonical, locked config writer.

    Called in the installed runtime while the installer owns the update lock
    and no old primary is running. Do not change the user's selected channel,
    overwrite an unreadable profile or substitute a second config format.
    """
    import config_control
    import config_defaults
    import paths

    profile = paths.config_dir() / "config.json" if profile is None else profile
    if profile.exists() or profile.is_symlink():
        raw = config_control._read_object(profile)
        if raw is None:
            raise ValueError("Existing settings cannot be read; no update consent saved.")
        if raw.get("update_channel", "develop") != "develop":
            raise ValueError("Existing update channel is not develop; change it in Preferences first.")
    cfg = config_control.load_file(profile, config_defaults.DEFAULTS)
    if cfg.get("update_channel") != "develop":
        raise ValueError("Existing update channel is not develop.")
    cfg["auto_update_installed"] = True
    if not config_control.save_file(profile, cfg):
        raise RuntimeError("Could not save update consent: " + config_control.last_save_error())
    saved = config_control._read_object(profile)
    if (saved is None or saved.get("auto_update_installed") is not True
            or saved.get("update_channel", "develop") != "develop"):
        raise RuntimeError("Automatic update consent was not confirmed.")


def _enable_auto_updates(root: Path) -> None:
    """Verify the existing scheduler before enabling its consent preference."""
    import auto_update

    unit = f"{auto_update.UNIT}.timer"
    for check in ("is-enabled", "is-active"):
        result = subprocess.run(["systemctl", "--user", check, "--quiet", unit],
                                timeout=30, check=False, capture_output=True)
        if result.returncode:
            raise RuntimeError(f"Automatic update timer is not confirmed ({check}).")
    env = explicit_launch._env()
    env["PYTHONPATH"] = os.pathsep.join((str(root / "setup"), str(root / "src")))
    result = subprocess.run(
        [str(root / ".venv/bin/python"), "-c",
         "import operator_install; operator_install.persist_update_consent()"],
        cwd=root, env=env, timeout=30, check=False)
    if result.returncode:
        raise RuntimeError("Automatic update consent could not be saved.")


def run(target: str, launcher_root: Path, *, destination=None, yes=False,
        clean=False, launch_args=None, auto_updates=False) -> int:
    """Install the latest verified official develop and launch its registered copy."""
    import auto_update
    import managed_fetch
    import portable_cache

    if os.environ.get("SMOOTHCAST_TEST_CONTEXT") == "1":
        return 2
    launch_args = ["--web-daemon"] if launch_args is None else list(launch_args)
    suspended = False
    lan_offer_done = False
    update_consent_ok = True
    root = None
    previous = None
    try:
        import launch
        launch_args = launch.media_arguments_from_caller(launch_args, Path.cwd())
        saved = install_location.saved_directory(target)
        if saved is not None and not clean:
            # Ordinary installation waits; explicit clean owns preemption.
            # Registered boot nodes are stopped below before taking their locks.
            if not install_location.boot_service_registered(saved):
                install_location.wait_install_idle(saved)
        # Explicit --clean already authorises the rebuild; do not prompt for
        # the destination again. Existing registered/custom paths stay intact.
        root = install_location.select_directory(target, explicit=destination, yes=yes or clean)
        registered = install_location.previous_directory(target)
        # The old default may have been deleted along with its registration,
        # while a primary executing its old absolute path is still alive.
        legacy = install_location.default_directory(target).with_name("SmoothCast")
        extra_roots = tuple(dict.fromkeys(path for path in (saved, legacy)
                            if path is not None and path.resolve() != root.resolve()
                            and (path == saved or root.resolve() == legacy.with_name("smoothcast").resolve())))
        if (root / ".git").exists():
            raise ValueError("An installer must not overwrite a development checkout.")
        if root.resolve() != launcher_root.resolve():
            install_location.validate_destination(launcher_root, root)
        elif registered is None or registered.resolve() != root.resolve():
            raise ValueError("Refusing to overwrite an unregistered source tree.")
        clean = choose_clean(yes=yes, clean=clean)
        if auto_updates and (target != "linux" or clean):
            raise ValueError("--auto-updates requires a standard Linux installation.")
        print(f"SmoothCast: installation directory: {root}", flush=True)
        print("SmoothCast: checking the latest official develop before stopping any processes.", flush=True)
        print("SmoothCast: existing node, settings and media remain protected during source acquisition.", flush=True)
        previous = auto_update.selected_revision(root) if root.exists() else None
        cache_root = portable_cache.default_cache_root(target)
        try:
            try:
                choice = portable_cache.resolve_install(cache_root)
                if choice.source != "fresh" or not choice.sha:
                    raise managed_fetch.FetchError("no fresh official candidate")
                if previous and previous != choice.sha and not managed_fetch.is_forward(
                    previous, choice.sha, raise_rate_limit=True
                ):
                    raise managed_fetch.FetchError("Latest candidate is not a verified forward update.")
                stage, tip = choice.tree.resolve(), choice.sha
                transport = "GitHub HTTPS archive"
            except managed_fetch.RateLimitError as limited:
                import installer_git
                print(f"SmoothCast: {limited}.", flush=True)
                print("SmoothCast: trying isolated official HTTPS Git transport; no GitHub account required.", flush=True)
                try:
                    stage, tip = installer_git.acquire(cache_root / portable_cache.TREES, previous,
                                                       report=lambda msg: print(f"SmoothCast: {msg}", flush=True))
                except managed_fetch.FetchError as fallback:
                    raise managed_fetch.FetchError(
                        f"{limited}; Git fallback failed ({fallback}). "
                        "Retry after the quota resets, or install Git if unavailable."
                    ) from fallback
                transport = "official HTTPS Git"
        except managed_fetch.FetchError as exc:
            raise RuntimeError(
                f"Cannot confirm latest official develop ({exc}); "
                "installation and running node left unchanged."
            ) from exc
        managed_fetch.verify_stage(stage, tip)
        print(f"SmoothCast: verified source {tip[:12]} via {transport}.", flush=True)
        install_location.validate_destination(stage, root)
        if registered is not None and registered.resolve() != root.resolve():
            if install_location.boot_service_registered(registered):
                raise RuntimeError("Disable the old registered boot service before changing installation directory.")
        persistent = install_location.boot_service_registered(root)
        if auto_updates and persistent:
            raise ValueError("The registered boot service has separate update maintenance; "
                             "automatic timer consent was not changed.")
        primaries = launch.gui_instances(all_installations=True)
        print("SmoothCast: recognised primary processes: " +
              (", ".join(map(str, primaries)) if primaries else "none detected"), flush=True)
        print(f"SmoothCast: installed revision {previous[:12] if previous else 'not verified'}; "
              f"official develop {tip[:12]}.", flush=True)
        if persistent and (target != "linux" or not _consent_bounce(clean)):
            raise RuntimeError("Persistent node left unchanged; explicit restart consent is required.")
        if clean:
            import clean_recovery
            with install_location.unpinned_playback_runtimes(root, *extra_roots):
                print("SmoothCast: force-stopping registered services and update workers.", flush=True)
                clean_recovery.quiesce_units(target, (root, *extra_roots))
        # A registered service holds both locks for its whole lifetime.
        # Clean maintenance stops competing writers before acquiring either lock.
        existing = root.exists() and any(root.iterdir())
        stop_first = existing or explicit_launch.cleanup_python(root, *extra_roots, stage=stage) is not None
        if clean and stop_first:
            if not explicit_launch._stop(root, stage, *extra_roots, maintenance=True):
                raise RuntimeError("Could not stop verified SmoothCast maintenance processes; no reinstall attempted.")
        if persistent:
            with install_location.unpinned_playback_runtimes(root, *extra_roots):
                print("SmoothCast: stopping registered persistent service for maintenance.", flush=True)
                _service(root, "--disable")
                suspended = True
            if install_location.boot_service_registered(root):
                raise RuntimeError("Service maintenance fence remains; installation not changed.")
        # Stop before replacing any app files whenever a cleanup interpreter
        # exists, even after uninstall. A truly virgin host without psutil
        # needs the verified runtime first; it may never launch before cleanup.
        with install_location.update_lock(root):
            if stop_first and not clean and not explicit_launch._stop(root, stage, *extra_roots):
                raise RuntimeError("Could not safely stop prior SmoothCast processes; installation unchanged.")
            print("SmoothCast: installing verified sources and preparing the application runtime.", flush=True)
            explicit_launch._install(root, stage, target, tip, clean_runtime=clean)
            if auto_update.selected_revision(root) != tip:
                raise RuntimeError("Installed launcher does not select the requested develop revision.")
            if not stop_first and not explicit_launch._stop(root, stage, *extra_roots, maintenance=clean):
                raise RuntimeError("Application installed, but prior processes could not be safely cleaned; no launch attempted.")
            if auto_updates:
                try:
                    _enable_auto_updates(root)
                except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
                    update_consent_ok = False
                    print(f"SmoothCast: automatic updates not confirmed ({exc}). "
                          "Check Preferences > Updates and the user timer.",
                          file=sys.stderr, flush=True)
        if suspended:
            lan_offer_done = _offer_lan_before_restore(root, yes=yes)
            _service(root, "--enable")
            suspended = False
            if not auto_update.await_live_build(root, tip):
                raise RuntimeError("Service restarted, but the selected running build was not verified.")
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
        env.pop("SMOOTHCAST_LAN_OFFER_DONE", None)
        if lan_offer_done:
            env["SMOOTHCAST_LAN_OFFER_DONE"] = "1"
        if yes:
            env["SMOOTHCAST_INSTALL_NONINTERACTIVE"] = "1"
        print("SmoothCast: starting the installed WebUI and checking the exact running revision.", flush=True)
        result = subprocess.run([sys.executable, str(root / "sc.py"), *launch_args],
                                cwd=root, env=env, timeout=240, check=False)
        if result.returncode:
            raise RuntimeError("Application installed, but the WebUI did not start successfully.")
        if not suspended and not persistent and not auto_update.await_live_build(root, tip):
            raise RuntimeError("Application installed, but the restarted running build was not verified.")
        if clean and target == "linux":
            try:
                auto_update.install_timer(root)
            except OSError as exc:
                print(f"SmoothCast: update timer not restarted ({exc}); application is running.", file=sys.stderr)
        for old in explicit_launch.prune_runtime_backups(root):
            print(f"SmoothCast: removed retired runtime backup {old.name}", flush=True)
        import install_summary
        print("\n=== SmoothCast startup report ===", flush=True)
        print(f"  Previous revision : {previous[:12] if previous else 'not verified'}")
        print(f"  Selected develop  : {tip[:12]}")
        print(f"  Runtime           : {'rebuilt' if clean else 'prepared'}")
        print(f"  Primary scan      : {len(primaries)} recognised before maintenance")
        print("  Process cleanup   : recognised primaries and helpers stopped")
        print(f"  Running revision  : {tip[:12]} verified")
        print(f"  Persistent node   : {'restored; live build verified' if persistent else 'not previously registered'}")
        print("  Mesh readiness    : not independently verified")
        print("  LAN entry         : see native verification and fallback above")
        install_summary.report(root)
        if auto_updates:
            print("  Automatic updates : " + ("enabled; timer verified" if update_consent_ok else "not confirmed"),
                  flush=True)
        return 0 if update_consent_ok else 1
    except (OSError, ValueError, RuntimeError, ImportError, subprocess.SubprocessError) as exc:
        if suspended and root is not None:
            try:
                if previous and auto_update.selected_revision(root) == previous:
                    _service(root, "--enable")
                    print("SmoothCast: previous service registration restored; verify its WebUI.",
                          file=sys.stderr, flush=True)
                else:
                    print("SmoothCast: service left stopped; previous revision cannot be verified.",
                          file=sys.stderr, flush=True)
            except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as recovery:
                print(f"SmoothCast: service recovery failed ({recovery}).", file=sys.stderr, flush=True)
        print(f"SmoothCast installer failed: {exc}", file=sys.stderr, flush=True)
        return 1


def main(target: str, launcher_root: Path, argv=None) -> int:
    parser = argparse.ArgumentParser(description="Install latest official SmoothCast develop, then start the WebUI")
    parser.add_argument("--install-dir")
    parser.add_argument("-y", "--yes", action="store_true", help="accept default folder; no administrator consent")
    parser.add_argument("--clean-runtime", action="store_true", help="rebuild only the app-owned Python runtime")
    parser.add_argument("--auto-updates", action="store_true",
                        help="explicitly enable automatic develop updates on a standard Linux install")
    args = parser.parse_args(argv)
    return run(target, launcher_root, destination=args.install_dir,
               yes=args.yes, clean=args.clean_runtime, auto_updates=args.auto_updates)
