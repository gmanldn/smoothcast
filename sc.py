#!/usr/bin/env python3
"""Canonical SmoothCast launcher for Linux, macOS and Windows.

The same Python entry point prepares the project runtime, registers the Linux
desktop entry, starts (or attaches to) the windowless SmoothCast service and opens
the web UI in the browser. There is no native window and no fallback to one (#2007).
`setup/launch.py` is the internal startup helper, not a second user-facing launcher.
`--clean` (alias `--fresh`) verifies official develop, stops this user's
SmoothCast processes, rebuilds the installed runtime and verifies the restarted build.
"""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parent
SETUP = ROOT / "setup"


def _target() -> str | None:
    if os.name == "nt":
        return "windows"
    if sys.platform == "darwin":
        return "macos"
    if sys.platform.startswith("linux"):
        return "linux"
    return None


def _headless(args: list[str]) -> bool:
    """Queries that must work before the runtime exists or while testing."""
    return (os.environ.get("SMOOTHCAST_TEST_CONTEXT") == "1"
            or "--self-test" in args
            or args in (["--version"], ["-V"])
            or args[:1] in (["--diagnostics"], ["--link-check"], ["--core"]))


def _bootstrap(target: str, *, portable: bool = False, in_place: bool = False) -> int:
    print("SmoothCast: preparing the project runtime", file=sys.stderr)
    return subprocess.call(
        [sys.executable, str(SETUP / "bootstrap.py"), "--target", target,
         *(["--in-place"] if portable or in_place else []),
         *(["--no-shortcuts"] if portable else [])],
    )


def _install_desktop(target: str) -> None:
    if target != "linux" or not (os.environ.get("DISPLAY")
                                 or os.environ.get("WAYLAND_DISPLAY")):
        return
    try:
        subprocess.call(
            [sys.executable, str(ROOT / "scripts" / "install_desktop.py"), "--quiet"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except OSError:
        pass  # Desktop registration is best-effort and never blocks a launch.


def _installed_root(target: str, *, wait_for_install: bool = True) -> Path | None:
    """Use the installer's saved destination, or a recognisable OS default."""
    import install_location

    # A copy transaction can temporarily remove the bootstrap/manifest used
    # for discovery. Check the remembered path before interpreting that gap
    # as a missing installation.
    pointer = install_location.config_path(target)
    saved: Path | None = None
    try:
        saved = Path(pointer.read_text(encoding="utf-8").strip()).expanduser()
    except (OSError, ValueError):
        pass  # Missing, unreadable or non-UTF-8 pointer: treat as "no saved location".
    updater_child = os.environ.get("SMOOTHCAST_UPDATE_APPLIED") == "1"
    if wait_for_install and saved is not None and saved.is_absolute():
        _wait_install_idle(install_location, saved, allow_update=updater_child)
    if wait_for_install:
        _wait_install_idle(install_location,
            install_location.default_directory(target), allow_update=updater_child)
    remembered = install_location.previous_directory(target)
    if remembered is not None:
        return remembered.resolve()
    default = install_location.default_directory(target)
    try:
        if ((default / "setup" / "bootstrap.py").is_file()
                and 'name = "smoothcast"' in (default / "pyproject.toml").read_text(encoding="utf-8")):
            return default.resolve()
    except (OSError, ValueError):
        pass
    return None


def _missing_registered_root(target: str) -> Path | None:
    """An absent saved destination is a repair, never a fresh portable run."""
    import install_location

    try:
        saved = Path(install_location.config_path(target).read_text(encoding="utf-8").strip()).expanduser()
        if saved.is_absolute() and not saved.exists() and not saved.is_symlink():
            # Uninstalling the former capitalised default must not recreate it.
            # A surviving registered custom installation is never renamed.
            default = install_location.default_directory(target)
            if saved.name == "SmoothCast" and saved.parent == default.parent:
                return None
            return saved
    except (OSError, ValueError, RuntimeError):
        pass
    return None


def _wait_install_idle(install_location, destination: Path, *, allow_update: bool = False) -> None:
    """Let an already-running source-copy setup finish before routing a launch.

    The background updater's lock never delays a launch: it serialises update
    discovery and staging, which a running or starting app does not depend on.
    """
    allow_update = True
    def announce_wait() -> None:
        print("SmoothCast: another setup is finishing; waiting up to 2 minutes…",
              file=sys.stderr, flush=True)

    install_location.wait_install_idle(
        destination, allow_update=allow_update, on_wait=announce_wait,
    )


def _installed_version(root: Path) -> str | None:
    """Report the running managed generation's version, not its flat fallback."""
    import sys

    root = Path(root).resolve()
    sys.path.insert(0, str(root / "setup"))
    sys.path.insert(0, str(root / "src"))
    try:
        import launch
        import managed_activation
        import paths
        import version

        cache = paths.cache_dir()
        live_revisions = {
            revision for pid in launch.gui_instances(all_installations=True)
            if (revision := version.live_revision(cache, pid, root)) is not None
        }
        if len(live_revisions) == 1:
            revision = live_revisions.pop()
            # The receipt identifies the loaded build, not the selected build.
            # A flat installation can be live while a managed update is staged.
            for tree in (root / "releases" / revision, root):
                if version.read_checkout_revision(tree) == revision:
                    label = version.read_checkout_version(tree / "src" / "version.py")
                    if label:
                        return label
            # A newer on-disk version is not evidence of the running version.
            return None
        if live_revisions:
            return None

        try:
            active = managed_activation.read_active(root)
            commit = active["current"]
            if managed_activation.generation_shadowed(root):
                commit = None  # a newer manual install runs instead (#3106)
            if commit is not None:
                managed_activation.verify_release(root, commit)
                runtime = active["runtime"]
                if runtime is not None and not managed_activation.runtime_matches(root, runtime):
                    raise managed_activation.ActivationError("active runtime changed")
                label = version.read_checkout_version(
                    root / "releases" / commit / "src" / "version.py")
                if label:
                    return label
        except (managed_activation.ActivationError, OSError, ValueError):
            pass

        # Flat installs, or a managed install with no verifiable active build.
        return version.read_checkout_version(root / "src" / "version.py")
    except Exception:  # noqa: BLE001 - version queries fall back to the normal launcher on uncertainty
        return None


def _supports_boot(root: Path, args: list[str] | None = None) -> bool:
    """Fail closed when handing boot intent to an older installed/cache tree."""
    try:
        text = (root / "setup" / "daemon_default.py").read_text(encoding="utf-8")
        return 'BOOT_FLAG = "--boot"' in text and (
            "--foreground" not in (args or []) or 'FOREGROUND_FLAG = "--foreground"' in text)
    except (OSError, UnicodeError):
        return False


def _supports_web(root: Path) -> bool:
    """Do not let an old launcher silently turn web intent into a GTK window."""
    try:
        route = (root / "setup" / "daemon_default.py").read_text(encoding="utf-8")
        return ((root / "src" / "sc_core_daemon.py").is_file()
                and ('FLAG = "--web-daemon"' in route or 'DEFAULT_MODE = "daemon"' in route))
    except (OSError, UnicodeError):
        return False


def _launch_installed(root: Path, args: list[str], *, updated: bool = False) -> int:
    """Hand off once, preserving caller cwd, args and the installed runtime."""
    if "--boot" in args and not _supports_boot(root, args):
        print("SmoothCast: installed build lacks unattended boot support; update first.", file=sys.stderr)
        return 1
    if "--web-daemon" in args and not _supports_web(root):
        print("SmoothCast: installed build lacks WebUI-only startup support; update first.",
              file=sys.stderr)
        return 1
    script = root / "sc.py"
    if not script.is_file():
        # Older registered installations predate sc.py.
        script = root / "setup" / "launch.py"
    if not script.is_file():
        print(f"SmoothCast installation at {root} is incomplete; rerun setup.", file=sys.stderr)
        return 1
    print(f"SmoothCast: using installed application at {root}", file=sys.stderr, flush=True)
    try:
        # Mark the hand-off so two launchers can never bounce between each other.
        # The child resolves its own installation modules. Never import from
        # an invoking checkout's Python or Git environment. Keep cwd/argv for
        # relative media paths; the updater itself uses the installation cwd.
        excluded = {"PYTHONPATH", "PYTHONHOME", "VIRTUAL_ENV", "SMOOTHCAST_LAUNCH_SOURCE"}
        env = {key: value for key, value in os.environ.items()
               if key not in excluded and not key.startswith("GIT_")}
        env["SMOOTHCAST_HANDOFF"] = "1"
        if updated:
            env["SMOOTHCAST_UPDATE_APPLIED"] = "1"
        return subprocess.call([sys.executable, str(script), *args], env=env)
    except OSError as exc:
        print(f"SmoothCast could not start installed application: {exc}", file=sys.stderr)
        return 1


def _run_portable_cache(target: str, args: list[str]) -> int | None:
    """Not installed: run the latest develop from a private cache (#3020); None runs this tree.

    The tree that started the launcher is never read for code or modified here. A failure of the
    check only changes which tree runs: last good cache, else this tree as it is, with one reason.
    """
    try:
        import portable_cache
        if not portable_cache.enabled() or os.environ.get("SMOOTHCAST_HANDOFF"):
            return None
        choice = portable_cache.resolve(portable_cache.default_cache_root(target), ROOT)
    except Exception as exc:  # noqa: BLE001 - the update check never prevents a launch
        print(f"SmoothCast: latest-version check skipped ({type(exc).__name__}).", file=sys.stderr)
        return None
    if choice.source == "checkout" or choice.tree.resolve() == ROOT:
        print(f"SmoothCast: running this copy as it is ({choice.reason or 'no newer build'}).",
              file=sys.stderr, flush=True)
        return None
    if "--boot" in args and not _supports_boot(choice.tree, args):
        print("SmoothCast: cached build lacks unattended boot support; update first.", file=sys.stderr)
        return 1
    if "--web-daemon" in args and not _supports_web(choice.tree):
        print("SmoothCast: cached build lacks WebUI-only startup support; update first.",
              file=sys.stderr)
        return 1
    if choice.reason:
        print(f"SmoothCast: running the last downloaded build ({choice.reason}).",
              file=sys.stderr, flush=True)
    env = {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH", "PYTHONHOME")}
    env[portable_cache.IN_CACHE_ENV] = str(choice.tree)
    try:
        return subprocess.call([sys.executable, str(choice.tree / "sc.py"), "--portable", *args], env=env)
    except OSError as exc:
        print(f"SmoothCast could not start the downloaded build: {exc}", file=sys.stderr)
        return None


def main(argv: list[str] | None = None) -> int:
    """Run the launcher; expected environment failures end in one civil line, not a traceback."""
    try:
        return _main(argv)
    except KeyboardInterrupt:
        return 130
    except OSError as exc:  # includes InstallBusy: another setup is copying the install
        print(f"SmoothCast could not start: {exc}", file=sys.stderr)
        return 1


def _main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    # First of all: asking how to use it must never install, stop or start anything.
    if args[:1] != ["--install"]:  # that one has its own help
        sys.path.insert(0, str(ROOT / "src"))
        import cli_help
        if cli_help.wanted(args):
            return cli_help.show("python3 sc.py", installs=True)
    version_query = args in (["--version"], ["-V"])
    latest_tip_env = "SMOOTHCAST_LATEST_DEVELOP_TIP"
    confirmed_tip = (os.environ.get(latest_tip_env)
                     if os.environ.get("SMOOTHCAST_UPDATE_APPLIED") else None)
    if not os.environ.get("SMOOTHCAST_UPDATE_APPLIED"):
        os.environ.pop(latest_tip_env, None)
    if sys.version_info < (3, 10):
        print("SmoothCast needs Python 3.10+; run the platform setup script first.",
              file=sys.stderr)
        return 1

    sys.path.insert(0, str(SETUP))
    # setup/ helpers (daemon_default, explicit_launch) import src modules; the entry
    # script owns that wiring so they never edit sys.path themselves (#690).
    sys.path.insert(1, str(ROOT / "src"))
    import fresh_start

    if args[:1] == ["--install"]:
        target = _target()
        if target is None:
            print("SmoothCast: unsupported installation platform.", file=sys.stderr)
            return 2
        import operator_install
        return operator_install.main(target, ROOT, args[1:])

    fresh, args = fresh_start.take_flag(args)  # consumed before every other mode
    if "--boot" in args and (fresh or sorted(set(args) - {"--portable", "--foreground"}) != ["--boot"]
                              or len(set(args)) != len(args)):
        print("SmoothCast: --boot must be used alone (optional --portable, --foreground).",
              file=sys.stderr)
        return 2

    # Demo runs the app against loopback-only fake receivers in a throwaway
    # profile. Handle it before any installed-copy redirect, single-instance
    # handoff or runtime install so it can never touch a real running SmoothCast.
    if any(arg == "--demo" or arg.startswith("--demo=") for arg in args):
        sys.path.insert(0, str(ROOT / "src"))
        sys.path.insert(0, str(SETUP))
        import demo_launch
        if args != ["--demo"]:
            return demo_launch.run(args)
        import launch
        if not launch.runtime_ready():
            print("Demo mode needs the SmoothCast runtime; run SmoothCast once to set it up.",
                  file=sys.stderr)
            return 1
        try:
            return demo_launch.run(args, str(launch.python_path()), launch.runtime_environment())
        except (OSError, RuntimeError) as exc:
            print(f"SmoothCast demo could not start: {exc}", file=sys.stderr)
            return 1

    portable = args[:1] == ["--portable"]
    if portable:
        args = args[1:]
    import launch

    # Tests must remain isolated even when a real installation exists.
    if "--self-test" in args or os.environ.get("SMOOTHCAST_TEST_CONTEXT") == "1":
        return launch.main(args)

    # Ordinary operator startup is web-first. Carry the explicit flag through
    # the cache, installer and update handoffs, even into pre-cutover builds.
    # Do not reinterpret media operands or diagnostic commands as empty launches.
    if args in ([], ["--minimised"], ["--minimized"]):
        args = ["--web-daemon", *args]

    target = _target()
    installed = None
    try:
        import install_location

        # Explicit clean is an installer transaction, not a blind process
        # reset. Verify official sources before stopping any live owner.
        if (fresh and target is not None and not portable and not _headless(args)
                and not os.environ.get("SMOOTHCAST_HANDOFF")
                and not os.environ.get("SMOOTHCAST_UPDATE_APPLIED")):
            import operator_install
            return operator_install.run(target, ROOT, clean=True, launch_args=args)

        # Persistent service owns the lifetime locks. A normal launch may only
        # attach to its existing room, never refresh, stop or start another owner.
        if target == "linux" and not portable and not _headless(args):
            from first_install import attach_registered
            registered = install_location.previous_directory(target) or install_location.default_directory(target)
            if install_location.boot_service_registered(registered):
                if fresh:
                    print("SmoothCast: disable the persistent service before a clean restart.", file=sys.stderr)
                    return 1
                return attach_registered(registered, args)

        # The updater owns its transaction lock until the replacement GUI
        # acknowledges first paint. Its marked child must not wait for that
        # same lock, but must still honour the independent source-copy lock.
        if not version_query:
            _wait_install_idle(install_location, ROOT,
                               allow_update=os.environ.get("SMOOTHCAST_UPDATE_APPLIED") == "1")
        # A deleted registered root is distinct from a first launch. In
        # particular, --clean must not stop the only functioning cached daemon
        # until repair has a verified replacement. Queries and boot children
        # must not mutate an installation or masquerade as a portable success.
        if target is not None and not portable:
            missing = _missing_registered_root(target)
            if missing is not None and (version_query or not _headless(args)):
                if (version_query or "--boot" in args or os.environ.get("SMOOTHCAST_HANDOFF")
                        or os.environ.get("SMOOTHCAST_UPDATE_APPLIED")):
                    print("SmoothCast: registered installation missing; run sc.py interactively to repair.",
                          file=sys.stderr)
                    return 1
                _wait_install_idle(install_location, missing)
                if not missing.exists():
                    import explicit_launch
                    outcome = explicit_launch.repair_missing(missing, target, ROOT)
                    if outcome:
                        return outcome
                    return _launch_installed(missing, args, updated=True)
        if fresh and not _headless(args):
            # Explicit full reset after the installer-idle check, so a busy
            # install never costs the user their window. Stops every window and
            # helper (even a kept cast) before the refresh, which refuses to run
            # under a live GUI. A process that cannot be stopped aborts the launch.
            if not fresh_start.reset(launch.gui_instances(all_installations=True), ROOT / "src"):
                return 1
        if target is not None and not portable:
            installed = _installed_root(target, wait_for_install=not version_query)
            if os.environ.get("SMOOTHCAST_HANDOFF") and installed != ROOT.resolve():
                installed = None
    except (OSError, ValueError) as exc:
        print(f"SmoothCast: installation unavailable: {exc}", file=sys.stderr)
        return 1
    if version_query and installed is not None:
        label = _installed_version(installed)
        if label:
            print(f"SmoothCast v{label}")
            return 0
        print("SmoothCast: installed/running version could not be verified.", file=sys.stderr)
        return 1
    # A new operator launch must not delegate freshness to a stale installed
    # updater or reactivate the old primary before selecting the remote build.
    # Internal activation/handoff children must never repeat this transaction.
    if (installed is not None and not portable and not _headless(args)
            and not os.environ.get("SMOOTHCAST_HANDOFF")
            and not os.environ.get("SMOOTHCAST_UPDATE_APPLIED")):
        import explicit_launch

        outcome = explicit_launch.refresh(installed, target, ROOT)
        if outcome is not None:
            if outcome:
                return outcome
            return _launch_installed(installed, args, updated=True)
    if installed is not None and installed != ROOT.resolve():
        if not _headless(args) and not portable and not os.environ.get("SMOOTHCAST_UPDATE_APPLIED"):
            import checkout_refresh
            import installed_update

            code = installed_update.refresh(
                installed, target, lambda: launch.gui_instances(all_installations=True))
            if code:
                return code
            os.environ.pop("SMOOTHCAST_LAUNCH_SOURCE", None)
            # The child launcher may itself be old; mark the completed check so
            # it starts the copy we just verified without repeating the check.
            return _launch_installed(installed, args, updated=True)
        return _launch_installed(installed, args)
    if _headless(args):
        return launch.main(args)

    if target is not None and installed is None and not version_query:
        if (not portable and "--boot" not in args and not os.environ.get("SMOOTHCAST_HANDOFF")
                and not {"--minimised", "--minimized"}.intersection(args)):
            # A normal first run uses the verified official installer; there is
            # no implicit checkout or temporary-cache fallback.
            import operator_install
            return operator_install.run(target, ROOT, clean=fresh, launch_args=args)
        else:
            code = _run_portable_cache(target, args)
            if code is not None:
                return code

    if target is None:
        print("SmoothCast supports Linux, macOS and Windows 10/11 x64.", file=sys.stderr)
        return 1
    # The daemon has its own singleton/owner arbitration. Never forward a
    # service launch to an existing GTK window or run native activation first.
    daemon_mode = launch.daemon_default.selected(args)
    if not daemon_mode:
        guarded = launch.ensure_single_instance(
            args, reclaim=lambda pids: fresh_start.reset(pids, ROOT / "src", keep_streaming=True))
        if guarded is not None:
            return guarded
    if installed == ROOT.resolve() and not os.environ.pop("SMOOTHCAST_UPDATE_APPLIED", None):
        import checkout_refresh
        import installed_update

        before = checkout_refresh.installed_revision(ROOT)
        code = installed_update.refresh(ROOT, target, lambda: launch.gui_instances(all_installations=True))
        if code:
            return code
        confirmed_tip = os.environ.get(latest_tip_env)
        os.environ.pop("SMOOTHCAST_LAUNCH_SOURCE", None)
        if checkout_refresh.installed_revision(ROOT) != before:
            return _launch_installed(ROOT, args, updated=True)
    if daemon_mode:
        if installed == ROOT.resolve() and not portable and "--boot" not in args and not {"--minimised", "--minimized"}.intersection(args) and os.environ.get("SMOOTHCAST_INSTALL_NONINTERACTIVE") != "1":
            import first_install
            if target == "linux" and os.environ.pop("SMOOTHCAST_LAN_OFFER_DONE", "") != "1":
                import lan80_install
                if os.environ.get("SMOOTHCAST_OPERATOR_INSTALL") == "1":
                    lan80_install.offer(installed, retry_declined=True)
                else:
                    lan80_install.offer(installed)
            import companion_offer
            companion_offer.offer(installed)
            first_install.offer(installed, target)
            if install_location.boot_service_registered(installed):
                return first_install.attach_registered(installed, args)
        # Freshness and installed-copy routing above still apply. The daemon
        # launcher selects its interpreter and owns service readiness; probing
        # GTK here would unnecessarily bootstrap a desktop runtime.
        return launch.main(args, prechecked=True)
    if not launch.runtime_ready():
        if portable:
            code = _bootstrap(target, portable=True)
        elif installed == ROOT.resolve():
            code = _bootstrap(target, in_place=True)
        else:
            code = _bootstrap(target)
        if code:
            return code
        if not portable:
            # Setup normally copies to a per-user install, not this checkout.
            try:
                installed = _installed_root(target)
            except (OSError, ValueError) as exc:
                print(f"SmoothCast: installation unavailable: {exc}", file=sys.stderr)
                return 1
            if installed is not None and installed != ROOT.resolve():
                return _launch_installed(installed, args)
        if not launch.runtime_ready():
            print("SmoothCast setup finished but no usable runtime was found. "
                  "Rerun the platform setup script to repair the installation.", file=sys.stderr)
            return 1
    if not portable:
        _install_desktop(target)
    # Direct installed shortcuts and portable starts also identify the actual
    # selected runtime. Do not describe a checkout as remotely up to date.
    import checkout_refresh

    version = checkout_refresh.read_version(ROOT)
    if version is not None:
        if installed == ROOT.resolve() and not portable:
            confirmed_tip = os.environ.pop(latest_tip_env, None) or confirmed_tip
        revision = checkout_refresh.installed_revision(ROOT)
        checkout_refresh.announce(
            version, revision,
            "Starting latest develop version" if confirmed_tip else "Loading selected runtime version",
            latest_develop=(confirmed_tip is not None and confirmed_tip == revision),
        )
    return launch.main(args, prechecked=True)


if __name__ == "__main__":
    raise SystemExit(main())
