"""Per-user, source-safe SmoothCast installation locations.

This is intentionally stdlib-only: the three native entrypoints acquire Python
before calling it. All writes are confined to the selected application tree;
the source checkout, its worktrees and user data are not an install target.
"""
from __future__ import annotations

from contextlib import ExitStack, contextmanager
from datetime import datetime, timezone
import hashlib
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time

APP_DIRS = ("src", "setup", "scripts", "data")
APP_FILES = ("pyproject.toml", "setup.py", "sc.py", "SmoothCast.bat",
             "README.md", "LICENSE")
BUILD_MARKER = ".smoothcast-build"
SOURCE_MARKER = ".smoothcast-source"
IGNORED = {BUILD_MARKER, SOURCE_MARKER, ".git", ".venv", "__pycache__", ".pytest_cache", ".mypy_cache",
           ".ruff_cache", ".tox", "build", "dist", ".coverage", ".DS_Store"}


def xdg_config_home(*, home: Path | None = None, env: dict[str, str] | None = None) -> Path:
    """The XDG config root for setup code that runs before ``paths`` is importable."""
    home = Path.home() if home is None else home
    env = os.environ if env is None else env
    return Path(env.get("XDG_CONFIG_HOME") or home / ".config")


def config_path(target: str, *, home: Path | None = None,
                env: dict[str, str] | None = None) -> Path:
    home = Path.home() if home is None else home
    env = os.environ if env is None else env
    if target == "windows":
        return Path(env.get("APPDATA") or home / "AppData" / "Roaming") / "SmoothCast" / "install-location"
    return xdg_config_home(home=home, env=env) / "smoothcast" / "install-location"


def default_directory(target: str, *, home: Path | None = None,
                      env: dict[str, str] | None = None) -> Path:
    home = Path.home() if home is None else home
    env = os.environ if env is None else env
    if target == "linux":
        return home / ".local" / "opt" / "smoothcast"
    if target == "macos":
        return home / "Applications" / "smoothcast"
    if target == "windows":
        return Path(env.get("LOCALAPPDATA") or home / "AppData" / "Local") / "Programs" / "smoothcast"
    raise ValueError(f"Unknown platform: {target}")


def saved_directory(target: str, *, home: Path | None = None,
                    env: dict[str, str] | None = None) -> Path | None:
    """Read the registered path even when an uninstall removed its files."""
    pointer = config_path(target, home=home, env=env)
    try:
        candidate = Path(pointer.read_text(encoding="utf-8").strip()).expanduser()
        return candidate if candidate.is_absolute() else None
    except (OSError, ValueError, RuntimeError):
        return None


def previous_directory(target: str, *, home: Path | None = None,
                       env: dict[str, str] | None = None) -> Path | None:
    candidate = saved_directory(target, home=home, env=env)
    try:
        return candidate if candidate is not None and (candidate / "setup" / "bootstrap.py").is_file() else None
    except OSError:
        return None


def select_directory(target: str, *, explicit: str | None = None,
                     yes: bool = False, check: bool = False,
                     home: Path | None = None,
                     env: dict[str, str] | None = None,
                     input_fn=None) -> Path:
    default = (Path(explicit).expanduser() if explicit else
               previous_directory(target, home=home, env=env) or
               default_directory(target, home=home, env=env))
    # --yes works in CI and from a Windows batch file with no open console.
    # --check must not prompt, write a saved path or create directories.
    if not explicit and not yes and not check and sys.stdin.isatty():
        prompt = input if input_fn is None else input_fn
        try:
            answer = prompt(f"Install SmoothCast to [{default}] (Enter for default): ").strip()
        except EOFError:
            answer = ""
        if answer:
            default = Path(answer).expanduser()
    # absolute() preserves the terminal symlink, unlike resolve(); validate first.
    return default.absolute()


def validate_destination(source: Path, destination: Path) -> None:
    if destination.is_symlink():
        raise ValueError("Refusing to install through a symbolic link")
    source = source.resolve()
    destination = destination.resolve()
    if (destination == Path(destination.anchor) or
            destination == Path.home().resolve() or
            destination == source or
            source in destination.parents or destination in source.parents):
        raise ValueError("Install directory must be separate from the source checkout and home root")
    if destination.exists():
        if not destination.is_dir():
            raise ValueError("Install destination is not a directory")
        if any(destination.iterdir()):
            manifest = destination / "pyproject.toml"
            try:
                text = manifest.read_text(encoding="utf-8")
            except OSError as exc:
                raise ValueError("Directory contains another application or user files") from exc
            if ('name = "smoothcast"' not in text or
                    not (destination / "setup" / "bootstrap.py").is_file()):
                raise ValueError("Refusing to overwrite non-SmoothCast directory")


def _validate_copy_item(path: Path) -> None:
    mode = path.lstat().st_mode
    if not (stat.S_ISREG(mode) or stat.S_ISDIR(mode)):
        raise ValueError(f"Refusing linked or special installation item: {path}")


def _ignore(directory: str, names: list[str]) -> set[str]:
    ignored = {name for name in names if name in IGNORED or name.endswith(".pyc")}
    for name in names:
        if name not in ignored:
            _validate_copy_item(Path(directory) / name)
    return ignored


def _source_items(source: Path):
    for name in APP_DIRS + APP_FILES:
        path = source / name
        if path.exists() or path.is_symlink():
            yield name, path


def _clean_source_revision(source: Path) -> str | None:
    """Best-effort provenance, not a signature or an activation credential."""
    if not (source / ".git").exists():
        return None

    def git(*args: str) -> str:
        return subprocess.run(
            ["git", "-C", str(source), *args],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=8, check=True,
        ).stdout.strip()

    try:
        revision = git("rev-parse", "--verify", "HEAD")
        if not re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", revision):
            return None
        if git("status", "--porcelain", "--untracked-files=all"):
            return None
        return revision
    except (OSError, subprocess.SubprocessError, UnicodeError):
        return None


def _clean_commit_date(source: Path, revision: str) -> str | None:
    """Record the clean commit's display date and time beside its SHA."""
    try:
        value = subprocess.run(
            ["git", "-C", str(source), "show", "-s", "--format=%cI", revision],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=8, check=True,
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError, UnicodeError):
        return None
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:Z|[+-]\d{2}:\d{2})", value):
        try:
            moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
        return moment.astimezone(timezone.utc).strftime("%Y-%m-%d %H%M%S")
    return None


def _record_source_revision(source: Path, destination: Path, before: str | None) -> None:
    """Write only inside the newly copied src tree (covered by install rollback)."""
    if before and _clean_source_revision(source) == before:
        marker = destination / "src" / BUILD_MARKER
        if marker.parent.is_dir():
            commit_date = _clean_commit_date(source, before)
            marker.write_text(
                before + "\n" + (commit_date + "\n" if commit_date else ""),
                encoding="ascii")


class InstallBusy(OSError):
    """Another process owns the installation transaction."""


def _lock_path(destination: Path) -> Path:
    canonical = destination.resolve()
    key = hashlib.sha256(os.fsencode(os.path.normcase(str(canonical)))).hexdigest()[:32]
    return canonical.parent / (".smoothcast-install-" + key + ".lock")


@contextmanager
def _transaction_lock(destination: Path, *, update: bool = False, runtime: bool = False,
                      provisioning: bool = False):
    """Persistent sibling inode; the OS releases the lock on process exit.

    Do not unlink the lock file: another process might already have opened it.
    This serializes cooperating source-copy installers, not live GUI lifetimes.
    """
    path = _lock_path(destination)
    if sum((update, runtime, provisioning)) > 1:
        raise ValueError("Installation lock scope must be unique")
    if update or runtime or provisioning:
        suffix = ".update" if update else ".runtime" if runtime else ".provisioning"
        path = path.with_name(path.name + suffix)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_symlink():
        raise OSError(f"Refusing linked installation lock: {path}")
    flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
    flags |= getattr(os, "O_BINARY", 0) | getattr(os, "O_NONBLOCK", 0)
    fd = os.open(path, flags, 0o600)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise OSError(f"Invalid installation lock: {path}")
        if hasattr(os, "getuid") and info.st_uid != os.getuid():
            raise OSError(f"Installation lock belongs to another user: {path}")
        try:
            if os.name == "nt":
                import msvcrt

                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise InstallBusy(
                f"Another setup is active for {destination}; retry when it finishes."
            ) from exc
        yield
    finally:
        os.close(fd)


BOOT_SERVICE_MARKER = ".smoothcast-boot-service"


def boot_service_registered(destination: Path) -> bool:
    """A persistent registration fences updates even between service restarts."""
    marker = Path(destination) / BOOT_SERVICE_MARKER
    return marker.exists() or marker.is_symlink()


def _refuse_service_maintenance(destination: Path) -> None:
    if boot_service_registered(destination):
        raise InstallBusy("SmoothCast boot service owns this installation; "
                          "disable the boot service before maintenance.")


_boot_service_held: set[Path] = set()  # installations whose lifetime locks THIS process holds


@contextmanager
def boot_service_lock(destination: Path):
    """Service/registration authority: acquire both existing locks in update order."""
    held = _lock_path(destination)
    with _transaction_lock(destination, update=True):
        with _transaction_lock(destination):
            _boot_service_held.add(held)
            try:
                yield
            finally:
                _boot_service_held.discard(held)


def holds_boot_service_lock(destination: Path) -> bool:
    """True only inside this process's own ``boot_service_lock`` for this installation."""
    return _lock_path(destination) in _boot_service_held


@contextmanager
def update_lock(destination: Path):
    """Serialize updater discovery, staging, handoff and rollback across processes.

    Separate from the source-copy lock acquired by the installer subprocess.
    """
    with _transaction_lock(destination, update=True):
        _refuse_service_maintenance(destination)
        yield


def check_install_idle(destination: Path, *, allow_update: bool = False) -> None:
    """Probe source and provisioning writers; no lifetime mutual exclusion.

    A direct bootstrap can own provisioning without a source-copy parent.
    The optional update bypass is for staging only, never runtime mutation.
    """
    source_path = _lock_path(destination)
    locks = [
        (source_path, {}),
        (source_path.with_name(source_path.name + ".provisioning"), {"provisioning": True}),
    ]
    if not allow_update:
        locks.append((source_path.with_name(source_path.name + ".update"), {"update": True}))
    for path, scope in locks:
        if path.exists() or path.is_symlink():
            with _transaction_lock(destination, **scope):
                pass


def wait_install_idle(destination: Path, *, allow_update: bool = False,
                      timeout: float = 120.0, poll_interval: float = 0.25,
                      sleep=time.sleep, clock=time.monotonic,
                      on_wait=None) -> None:
    """Wait briefly for a concurrent installer, then fail closed if still busy.

    The lock check remains nonblocking. This launcher-only retry lets a second
    invocation follow a setup already in progress without bypassing its lock or
    reporting a transient collision as a permanent installation failure.
    """
    deadline = clock() + max(float(timeout), 0.0)
    notified = False
    while True:
        try:
            check_install_idle(destination, allow_update=allow_update)
            return
        except InstallBusy:
            if not notified and callable(on_wait):
                on_wait()
                notified = True
            remaining = deadline - clock()
            if remaining <= 0:
                raise
            sleep(min(max(float(poll_interval), 0.01), remaining))


@contextmanager
def playback_runtime_lock(destination: Path):
    """Serialize runtime-mutating installers with playback worker admission.

    Separate from the persistent node's lifetime source/update locks. Never
    hold this lock while waiting for a conflicting source transaction.
    """
    with _transaction_lock(destination, runtime=True):
        yield


@contextmanager
def bootstrap_runtime_lock(destination: Path):
    """Actual bootstrap writer owns this lock, independently of its parent.

    Worker admission takes runtime then provisioning; bootstrap takes only
    provisioning because a source-copy parent can already own runtime.
    Never infer delegated ownership from environment variables.
    """
    with _transaction_lock(destination, provisioning=True):
        yield


@contextmanager
def playback_admission_lock(destination: Path):
    """Exclude source replacement and bootstrap provisioning before worker pinning."""
    with playback_runtime_lock(destination), bootstrap_runtime_lock(destination):
        yield

def _refuse_pinned_runtime(destination: Path) -> None:
    import managed_activation
    import managed_retire

    try:
        pinned = managed_retire.pinned_generations(destination)
    except (OSError, managed_activation.ActivationError) as exc:
        raise InstallBusy("Playback runtime protection is unreadable") from exc
    if pinned:
        raise InstallBusy("Playback generation is pinned; runtime replacement deferred")


@contextmanager
def unpinned_playback_runtimes(*roots: Path):
    """Fence destructive maintenance across all known installation roots."""
    with ExitStack() as locks:
        for root in sorted({path.resolve() for path in roots}):
            locks.enter_context(playback_admission_lock(root))
            _refuse_pinned_runtime(root)
        yield


@contextmanager
def installed_sources(source: Path, destination: Path):
    """Serialize the complete source transaction, including child bootstrap."""
    if destination.is_symlink():
        raise ValueError("Refusing to install through a symbolic link")
    with _transaction_lock(destination), playback_runtime_lock(destination):
        _refuse_service_maintenance(destination)
        _refuse_pinned_runtime(destination)
        with _installed_sources(source, destination):
            yield


@contextmanager
def _installed_sources(source: Path, destination: Path):
    """Replace only app-managed sources; restore previous sources on failure.

    Existing .venv, saved state and all non-managed files are never removed.
    New installations are deleted on failure only when this routine created
    the entire target. A separate randomly named backup is kept until commit.
    """
    validate_destination(source, destination)
    revision = _clean_source_revision(source)
    first = not destination.exists()
    destination.parent.mkdir(parents=True, exist_ok=True)
    if first:
        # Do not adopt a directory created by another installer after our check.
        destination.mkdir(mode=0o700)  # Managed staging requires a private root.
    backup = Path(tempfile.mkdtemp(prefix=".smoothcast-install-backup-",
                                   dir=destination.parent))
    saved: list[str] = []
    created: list[str] = []
    discard_backup = False
    try:
        for name, source_path in _source_items(source):
            target_path = destination / name
            _validate_copy_item(source_path)
            if target_path.is_symlink():
                raise ValueError(f"Refusing symbolic-link installation destination: {name}")
            if target_path.exists():
                # Atomic rename on one filesystem: preserves the old source
                # even when a later copy or package bootstrap fails.
                target_path.rename(backup / name)
                saved.append(name)
            created.append(name)
            if source_path.is_dir():
                shutil.copytree(source_path, target_path, symlinks=False, ignore=_ignore)
            else:
                shutil.copy2(source_path, target_path)
        # Retire only the known legacy wrapper; leave unrelated files and
        # symlinks untouched. The transaction restores it if setup fails.
        legacy = destination / "smoothcast"
        if not legacy.is_symlink() and legacy.is_file() and legacy.stat().st_size <= 4096:
            if "Compatibility entry point" in legacy.read_text(encoding="utf-8", errors="replace") and "from sc import main" in legacy.read_text(encoding="utf-8", errors="replace"):
                legacy.rename(backup / "smoothcast")
                saved.append("smoothcast")
        _record_source_revision(source, destination, revision)
        yield
        discard_backup = True
    except BaseException:
        try:
            for name in reversed(created):
                path = destination / name
                if path.is_symlink():
                    path.unlink()
                elif path.is_dir():
                    shutil.rmtree(path)
                elif path.exists():
                    path.unlink()
            for name in saved:
                (backup / name).rename(destination / name)
            if first and not any(destination.iterdir()):
                # Never recursively erase unrelated files created during setup.
                destination.rmdir()
        except OSError as exc:
            raise OSError(
                f"Installation rollback incomplete; recovery files retained at {backup}: {exc}"
            ) from exc
        discard_backup = True
        raise
    finally:
        # A failed rollback must never destroy the last copy of the old sources.
        if discard_backup:
            shutil.rmtree(backup, ignore_errors=True)


def remember_directory(target: str, destination: Path, *,
                       home: Path | None = None,
                       env: dict[str, str] | None = None) -> None:
    pointer = config_path(target, home=home, env=env)
    pointer.parent.mkdir(parents=True, exist_ok=True)
    temporary = pointer.with_name(pointer.name + f".{os.getpid()}.tmp")
    try:
        # Create owner-only from the start; never expose a world-readable window.
        flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0)
        flags |= getattr(os, "O_BINARY", 0)
        fd = os.open(temporary, flags, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(str(destination.resolve()) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        temporary.replace(pointer)
    finally:
        temporary.unlink(missing_ok=True)
