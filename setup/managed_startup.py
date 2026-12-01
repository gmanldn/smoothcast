"""Launch-time wiring for the managed updater (#581).

``managed_activation`` switches a single atomic reference and waits for the new
primary to confirm its exact commit; this module is the launch-time half of that
contract. The launcher settles any interrupted transaction, runs the *verified*
activated generation instead of the flat install, and acknowledges the switch
once the primary publishes the commit it actually loaded. Nothing here starts a
window, signals a process or modifies a release tree: a broken activation always
falls back to a launch that keeps working.
"""
from __future__ import annotations

import os
from pathlib import Path
import stat
import time

import managed_activation as ma
import managed_probe

READY_ENV = "SMOOTHCAST_ACTIVATION_READY"
ACK_TIMEOUT = 60.0
_POLL = 0.2


def settle(root: Path) -> str:
    """Replay an interrupted activation at launch; idempotent, no-op when flat."""
    return ma.recover(Path(root))


def activated(root: Path) -> bool:
    """Cheap check: does this installation carry an activation reference at all?"""
    return (Path(root) / ma.ACTIVE).is_file()


def pending(root: Path) -> tuple[str, str] | None:
    """``(txn, commit)`` of a switched generation still awaiting acknowledgement."""
    journal = ma._load_journal(Path(root))
    if journal is not None and journal.get("state") in ("switched", "awaiting_launch"):
        return journal["txn"], journal["to"]
    return None


def adopt_pending(root: Path, txn: str, commit: str) -> bool:
    """Take a fresh lease only for an idle install's next primary launch."""
    journal = ma._load_journal(Path(root))
    if journal is None or journal.get("txn") != txn or journal.get("to") != commit:
        raise ma.ActivationError("No matching generation is awaiting its primary")
    if journal.get("state") != "awaiting_launch":
        return False
    ma.adopt_for_launch(Path(root), txn, commit)
    return True


def rollback_pending(root: Path, txn: str, commit: str) -> bool:
    """Roll back a candidate that cannot pass launch-time verification."""
    journal = ma.pending_transaction(Path(root))
    if journal is None or journal.get("txn") != txn or journal.get("to") != commit:
        return False
    ma.rollback(Path(root), txn)
    return True


_CACHE_DIR = "__pycache__"
_CACHE_SUFFIXES = (".pyc", ".pyo")


def prune_derived_bytecode(release: Path) -> bool:
    """Remove interpreter bytecode a launch wrote back into a generation.

    Running a staged generation compiles its modules, so ``__pycache__`` appears
    beside sources that the signed manifest never listed. A launcher whose
    verification predates that tolerance reads those files as "unexpected" and
    refuses the generation, which pins the installation on the flat checkout it
    first booted: every newer candidate is staged, switched and then rejected,
    so the app keeps opening an old build. Bytecode is derived, regenerable and
    never authoritative content, so deleting it restores the exact staged
    identity that the manifest describes. Only ``.pyc``/``.pyo`` files directly
    inside a real ``__pycache__`` directory are removed. True when anything was.
    """
    removed = False
    try:
        caches = [path for path in Path(release).rglob(_CACHE_DIR)
                  if path.is_dir() and not path.is_symlink()]
    except OSError:
        return False
    for cache in caches:
        try:
            entries = list(cache.iterdir())
        except OSError:
            continue
        for entry in entries:
            try:
                info = entry.lstat()
            except OSError:
                continue
            if not (entry.name.endswith(_CACHE_SUFFIXES)
                    and stat.S_ISREG(info.st_mode) and info.st_nlink == 1):
                continue
            try:
                entry.unlink()
            except OSError:
                continue
            removed = True
        try:
            cache.rmdir()                      # only when nothing else remains
        except OSError:
            pass
    return removed


def _generation_launch(root: Path, commit: str | None,
                       runtime: dict | None) -> tuple[Path, Path] | None:
    """``(python, app)`` for one activated commit, or None when it is unusable."""
    if commit is None:
        return None
    root = Path(root)
    release = root / "releases" / commit
    try:
        ma.verify_release(root, commit)
    except ma.ActivationError:
        # An earlier launch compiled this generation in place. Removing only
        # that derived bytecode and verifying again proves the staged content is
        # still exactly the manifest; a real modification still fails the retry.
        if not prune_derived_bytecode(release):
            return None
        try:
            ma.verify_release(root, commit)
        except ma.ActivationError:
            return None
    app = release / managed_probe.APP_ENTRY
    if not app.is_file():
        return None
    python = next((release / part for part in managed_probe.VENV_PYTHONS
                   if (release / part).is_file()), None)
    if python is None:
        python = (Path(runtime["python"])
                  if runtime is not None and ma.runtime_matches(root, runtime) else None)
    if python is None:
        return None
    if managed_probe.default_probe(release, fallback_python=python) is not True:
        return None
    return (python, app)


def active_launch(root: Path) -> tuple[Path, Path] | None:
    """``(python, app)`` for the newest usable generation, else the flat install.

    The activated reference is preferred, then the generation it replaced: an
    installation whose newest candidate is unusable still boots the newest build
    that is, instead of dropping straight back to the flat checkout it started
    from. A generation is honoured only while it still hash-verifies — after any
    derived bytecode a previous launch wrote into it is pruned — and passes the
    GUI-free health probe. The interpreter is the release's own venv when it
    carries one; otherwise it is the install-owned runtime recorded at
    activation (``managed_activation.runtime_reference``), refused as soon as
    that interpreter is moved or replaced. Every failure falls back to the flat
    install instead of blocking the launcher.
    """
    root = Path(root)
    try:
        active = ma.read_active(root)
    except ma.ActivationError:
        return None
    for commit in (active["current"], active["previous"]):
        target = _generation_launch(root, commit, active["runtime"])
        if target is not None:
            return target
    return None


def notice(root: Path, running_commit: str | None) -> str | None:
    """'Staged not yet running' text when the reference is ahead of the process."""
    return ma.staged_notice(Path(root), running_commit)


def read_ready(path: Path) -> str | None:
    """The exact commit the primary published, or None; never follows a link."""
    try:
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        with os.fdopen(os.open(Path(path), flags), "rb") as handle:
            if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
                return None
            raw = handle.read(128)
    except OSError:
        return None
    commit = raw.decode("ascii", "ignore").strip().lower()
    return commit if ma.mg._COMMIT.fullmatch(commit) else None


def await_acknowledgement(root: Path, txn: str, commit: str, ready: Path, *,
                          timeout: float = ACK_TIMEOUT, clock=time.time,
                          sleep=time.sleep) -> bool:
    """Acknowledge *txn* once the primary publishes its exact *commit*.

    Returns False on timeout or when the switch is no longer awaiting this
    transaction; ``recover`` settles the reference on the next launch.
    """
    root = Path(root)
    deadline = clock() + timeout
    while True:
        if read_ready(ready) == commit:
            try:
                ma.acknowledge(root, txn, commit, clock=clock)
            except ma.ActivationError:
                return False
            return True
        if clock() >= deadline:
            return False
        sleep(_POLL)
