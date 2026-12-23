"""Explicit operator launch: refresh from official develop before restarting (#3003).

This is distinct from the non-disruptive background updater. An explicit launch
may stop the old primary and repair its installation; an internal handoff never
re-enters this path. Do not install from the invoking checkout, even on failure.
"""
from __future__ import annotations

from contextlib import ExitStack, contextmanager
import os
import shutil
import tempfile
from pathlib import Path
import subprocess
import sys


def _say(message: str) -> None:
    print(f"SmoothCast: {message}", file=sys.stderr, flush=True)


def _env() -> dict:
    excluded = {"PYTHONPATH", "PYTHONHOME", "VIRTUAL_ENV", "SMOOTHCAST_LAUNCH_SOURCE",
                "SMOOTHCAST_HANDOFF", "SMOOTHCAST_UPDATE_APPLIED",
                "SMOOTHCAST_ACTIVATION_READY", "SMOOTHCAST_LATEST_DEVELOP_TIP"}
    return {k: v for k, v in os.environ.items()
            if k not in excluded and not k.startswith("GIT_")}


BACKUP_PREFIX = ".smoothcast-runtime-backup-"
BACKUP_OWNER = ".smoothcast-owned-by"


def prune_runtime_backups(installed: Path) -> list[Path]:
    """Remove only retired runtime backups this installer created for ``installed``.

    A backup is owned when it is a real (non-link) sibling directory with our
    prefix whose owner marker names exactly this install root. Anything else,
    including legacy unmarked backups, is left alone. Idempotent.
    """
    removed = []
    try:
        parent = installed.resolve().parent
        siblings = sorted(parent.glob(BACKUP_PREFIX + "*"))
    except OSError:
        return removed
    for entry in siblings:
        try:
            if entry.is_symlink() or not entry.is_dir() or entry.resolve().parent != parent:
                continue
            if (entry / BACKUP_OWNER).read_text(encoding="utf-8").strip() != str(installed.resolve()):
                continue
            shutil.rmtree(entry)
            removed.append(entry)
        except (OSError, ValueError):
            continue
    return removed


def cleanup_python(installed: Path, *previous_roots: Path, stage: Path | None = None) -> Path | None:
    """Prefer the installed runtime and prove it can import the staged cleanup code."""
    import fresh_start
    candidates = [root / ".venv" / p for root in (installed, *previous_roots)
                  for p in ("bin/python", "bin/python3", "Scripts/python.exe")]
    if fresh_start.psutil is not None:
        candidates.append(Path(sys.executable))
    for python in candidates:
        if not python.is_file():
            continue
        if stage is None:
            return python
        try:
            env = dict(_env(), PYTHONPATH=os.pathsep.join((str(stage / "setup"), str(stage / "src"))))
            probe = subprocess.run([str(python), "-c",
                                    "import fresh_start, launch, owner_arbitration, startup_cleanup; "
                                    "raise SystemExit(0 if fresh_start.psutil is not None else 1)"],
                                   env=env, cwd=stage, timeout=15, check=False,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            if probe.returncode == 0:
                return python
        except (OSError, subprocess.SubprocessError):
            continue
    return None


@contextmanager
def playback_maintenance(*installation_roots: Path):
    """Hold runtime admission locks for a bounded disruptive maintenance step."""
    import install_location

    roots = sorted({root.resolve() for root in installation_roots})
    with ExitStack() as locks:
        for root in roots:
            locks.enter_context(install_location.playback_runtime_lock(root))
            install_location._refuse_pinned_runtime(root)
        yield


def _stop(installed: Path, stage: Path, *previous_roots: Path, maintenance: bool = False) -> bool:
    """Exclude independent playback admission before any destructive cleanup."""
    try:
        with playback_maintenance(installed, *previous_roots):
            return _stop_unpinned(installed, stage, *previous_roots, maintenance=maintenance)
    except (OSError, ValueError) as exc:
        _say(f"Process cleanup deferred ({exc})")
        return False


def _stop_unpinned(installed: Path, stage: Path, *previous_roots: Path,
                   maintenance: bool = False) -> bool:
    """Stop verified same-user primaries and helpers; caller holds runtime locks."""
    python = cleanup_python(installed, *previous_roots, stage=stage)
    if python is None:
        _say("cannot safely enumerate old processes: runtime unavailable")
        return False
    # The exact former registered script is recognisable even if uninstall
    # deleted its files. Never match an arbitrary process/executable name.
    code = (
        "import sys\n"
        "from pathlib import Path\n"
        "import fresh_start, launch, owner_arbitration\n"
        "roots = tuple(Path(root).resolve() for root in sys.argv[4:])\n"
        "maintenance = sys.argv[3] == '1'\n"
        "targets = tuple(str(root / 'src' / script) for root in roots "
        "for script in launch.APP_SCRIPTS)\n"
        "if maintenance:\n"
        "    import clean_recovery\n"
        "    writers = clean_recovery.writer_scripts(roots)\n"
        "    excluded = {p.pid for p in fresh_start.psutil.Process().parents()}\n"
        "    targets += tuple(str(path) for path in writers)\n"
        "else:\n"
        "    writers, excluded = (), set()\n"
        "def recognise(argv):\n"
        "    return any(launch.is_gui_python_command(argv, candidate) for candidate in targets) or "
        "any(launch.known_gui_script(candidate) and launch.is_gui_python_command(argv, candidate) "
        "for candidate in argv[1:])\n"
        "def scan():\n"
        "    found = set(launch.gui_instances(all_installations=True))\n"
        "    for root in roots:\n"
        "        found.update(launch.gui_instances(target=root / 'src/cast_control.py'))\n"
        "    for writer in writers:\n"
        "        found.update(launch.gui_instances(target=writer, exclude=excluded))\n"
        "    return sorted(found - excluded)\n"
        "ok = (fresh_start.psutil is not None and "
        "fresh_start.reset(scan(), Path(sys.argv[2]), strict_helpers=True, "
        "primary_check=recognise, installation_roots=roots) "
        "and not scan() and not owner_arbitration.core_owns() "
        "and not owner_arbitration.gtk_owns())\n"
        "sys.exit(0 if ok else 1)\n"
    )
    try:
        # The stage's setup and src come first through PYTHONPATH, not sys.path edits (#690).
        env = dict(_env(), PYTHONPATH=os.pathsep.join((str(stage / "setup"), str(stage / "src"))))
        result = subprocess.run([str(python), "-c", code, str(stage / "setup"),
                                 str(stage / "src"), "1" if maintenance else "0", str(installed),
                                 *(str(root) for root in previous_roots)], env=env, cwd=stage,
                                timeout=150, check=False)
        return result.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


@contextmanager
def _clean_runtime(installed: Path, enabled: bool):
    """Move only the managed venv aside, restoring it if setup fails."""
    runtime = installed / ".venv"
    if not enabled or not (runtime.exists() or runtime.is_symlink()):
        yield
        return
    if runtime.is_symlink() or not runtime.is_dir():
        raise ValueError("Refusing to rebuild a linked or non-directory runtime")
    backup = Path(tempfile.mkdtemp(prefix=BACKUP_PREFIX, dir=installed.parent))
    saved = backup / ".venv"
    moved = False
    try:
        # Inside the guard: a failed marker write must not strand the folder.
        (backup / BACKUP_OWNER).write_text(str(installed.resolve()), encoding="utf-8")
        runtime.rename(saved)
        moved = True
        yield
    except BaseException:
        if moved:
            # Keep the old environment if recovery itself fails.
            if runtime.is_symlink():
                runtime.unlink()
            elif runtime.is_dir():
                shutil.rmtree(runtime)
            elif runtime.exists():
                runtime.unlink()
            saved.rename(runtime)
        (backup / BACKUP_OWNER).unlink(missing_ok=True)
        backup.rmdir()
        raise
    else:
        # Keep the previous environment available until native launch is proven.
        _say(f"Previous runtime retained at {saved} for recovery")


def _install(installed: Path, stage: Path, target: str, tip: str, *, clean_runtime=False) -> None:
    """Use the normal transactional source-copy installer, preserving user data."""
    import checkout_refresh
    import install_location
    import managed_fetch

    managed_fetch.verify_stage(stage, tip)
    with install_location.installed_sources(stage, installed), _clean_runtime(installed, clean_runtime):
        # The normal copier deliberately excludes provenance markers; restore
        # only this explicitly selected official archive's marker, transactionally.
        marker = (stage / managed_fetch.MARKER).read_bytes()
        if len(marker) > 128 or marker.splitlines()[:1] != [tip.encode("ascii")]:
            raise ValueError("invalid cached build marker")
        (installed / managed_fetch.MARKER).write_bytes(marker)
        result = subprocess.run(
            [sys.executable, str(installed / "setup" / "bootstrap.py"),
             "--target", target, "--in-place", "--yes"],
            cwd=installed, env=dict(_env(), SMOOTHCAST_INSTALL_PHASE="prepare",
                                    SMOOTHCAST_CLEAN_MAINTENANCE="1" if clean_runtime else "0"),
            timeout=1800, check=False)
        if result.returncode or checkout_refresh.installed_revision(installed) != tip:
            raise RuntimeError("installer failed or installed revision did not match")
        install_location.remember_directory(target, installed)


def refresh(installed: Path, target: str, launcher_root: Path) -> int | None:
    """None: no eligible cache, use existing installed path; 0: reinstalled; 1: failed."""
    import portable_cache

    # Never inherit a previous successful check into a new launch attempt.
    os.environ.pop("SMOOTHCAST_LATEST_DEVELOP_TIP", None)
    if not portable_cache.enabled():
        return None
    try:
        choice = portable_cache.resolve(portable_cache.default_cache_root(target), launcher_root)
        if choice.source == "checkout" or not choice.sha:
            _say(f"official develop cache unavailable ({choice.reason}); keeping installed build")
            return None
        stage, tip = choice.tree.resolve(), choice.sha
        if choice.reason:
            _say(f"using last downloaded develop build ({choice.reason})")
        if stage == installed.resolve() or not (stage / "setup" / "bootstrap.py").is_file():
            _say("cached develop installer unavailable; keeping installed build")
            return None
        # These are pure updater helpers from the new launcher, not the old
        # installed updater. The cache is downloaded before stopping anything.
        import auto_update
        import checkout_refresh
        import install_location
        import managed_fetch

        with install_location.update_lock(installed):
            managed_fetch.verify_stage(stage, tip)
            previous = auto_update.selected_revision(installed)
            if previous != tip:
                if previous and not managed_fetch.is_forward(previous, tip):
                    _say("cached develop is not a proven forward update; keeping installed build")
                    return None
                if not previous:
                    old = checkout_refresh.read_version(installed)
                    new = checkout_refresh.read_version(stage)
                    if old is None or new is None or new <= old:
                        _say("cannot prove cached develop is newer than installed build")
                        return None
                if not auto_update.update_eligible(installed, tip):
                    _say("develop candidate has not passed required release checks; keeping installed build")
                    return None
            _say(f"cached develop {tip[:12]} selected; stopping old SmoothCast processes")
            if not _stop(installed, stage):
                _say("old SmoothCast processes could not be safely stopped; installation unchanged")
                return 1
            _say("running platform installer from verified develop cache")
            _install(installed, stage, target, tip)
            if auto_update.selected_revision(installed) != tip:
                raise RuntimeError("installed launcher still selects a different build")
            if choice.source == "fresh":
                os.environ["SMOOTHCAST_LATEST_DEVELOP_TIP"] = tip
                _say(f"installed develop {tip[:12]}; latest develop confirmed")
            else:
                _say(f"installed cached develop {tip[:12]}; remote freshness unavailable")
            return 0
    except (OSError, ValueError, RuntimeError, ImportError, subprocess.SubprocessError) as exc:
        _say(f"explicit develop installation failed ({type(exc).__name__}: {exc})")
        return 1


def repair_missing(installed: Path, target: str, launcher_root: Path) -> int:
    """Recover an absent registered root, not a new portable installation.

    The old daemon remains untouched until the official replacement is
    verified and installed. A failed repair never authorises a portable launch.
    """
    import portable_cache

    os.environ.pop("SMOOTHCAST_LATEST_DEVELOP_TIP", None)
    try:
        if not portable_cache.enabled():
            raise RuntimeError("official develop cache disabled")
        choice = portable_cache.resolve(portable_cache.default_cache_root(target), launcher_root)
        if choice.source == "checkout" or not choice.sha:
            raise RuntimeError("no verified official develop cache available")
        stage, tip = choice.tree.resolve(), choice.sha
        import auto_update
        import install_location
        import managed_fetch

        with install_location.update_lock(installed):
            if installed.exists() or installed.is_symlink():
                raise RuntimeError("registered directory changed; retry normal launch")
            managed_fetch.verify_stage(stage, tip)
            if not auto_update.update_eligible(installed, tip):
                raise RuntimeError("candidate has not passed required release checks")
            _say("registered installation missing; repairing from verified develop cache")
            _install(installed, stage, target, tip)
            if auto_update.selected_revision(installed) != tip:
                raise RuntimeError("repaired installation selects a different build")
            if not _stop(installed, stage):
                raise RuntimeError("installation restored but old process could not be safely stopped")
            if choice.source == "fresh":
                os.environ["SMOOTHCAST_LATEST_DEVELOP_TIP"] = tip
            _say(f"installation restored at {installed}; starting verified build {tip[:12]}")
            return 0
    except (OSError, ValueError, RuntimeError, ImportError, subprocess.SubprocessError) as exc:
        _say(f"registered installation repair failed ({type(exc).__name__}: {exc}); "
             "not falling back to a portable runtime")
        return 1
