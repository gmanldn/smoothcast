"""Retire old managed release generations under conservative keep rules (#2353).

``releases/<commit>`` trees accumulate forever. This module deletes only
generations that nothing can still need. It is best-effort and fail-closed:
whenever the live set cannot be proven, nothing is removed.

Always kept: the active ``current`` and ``previous`` generations, both ends of an
open activation transaction, any live SmoothCast process's generation, anything
newer than the current generation (staged but not yet activated) and the
``keep`` most recently modified generations. It runs in a background thread
after the launcher's acknowledgement of a confirmed activation.
"""
from __future__ import annotations

import os
from pathlib import Path
import re
import shutil
import stat
import sys
import time
import uuid

import managed_generations as mg

import managed_activation as ma

_COMMIT = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z")
_RETIRED = re.compile(r"\.retired-([0-9a-f]{40}|[0-9a-f]{64})(?:-([0-9a-f]{32}))?\Z")
DEFAULT_KEEP = 5
PIN_DIRECTORY = ".playback-pins"
STAGED_GRACE_S = 6 * 3600.0  # a newer-than-current generation this young may still be about to activate


def _generations(root: Path) -> dict[str, float]:
    """``{commit: mtime}`` for every well-formed generation directory."""
    found: dict[str, float] = {}
    try:
        entries = list((Path(root) / "releases").iterdir())
    except OSError:
        return found
    for entry in entries:
        if _COMMIT.match(entry.name) and entry.is_dir() and not entry.is_symlink():
            try:
                found[entry.name] = entry.stat().st_mtime
            except OSError:
                continue
    return found


def _could_be_smoothcast(cmdline: str) -> bool:
    """True when a command line might belong to a SmoothCast/Python process."""
    lowered = cmdline.lower()
    return "python" in lowered or "smoothcast" in lowered or "releases" in lowered


def live_generations(root: Path, proc: Path = Path("/proc")) -> set[str] | None:
    """Generations any running process references; ``None`` when unknowable.

    Reads every readable ``/proc/<pid>/cmdline`` and ``cwd`` for a path under
    ``releases/<commit>``. Platforms without ``/proc`` return ``None`` so the
    caller retires nothing instead of guessing.
    """
    try:
        entries = list(proc.iterdir())
    except OSError:
        return None
    prefix = str(Path(root) / "releases") + os.sep
    live: set[str] = set()
    for entry in entries:
        if not entry.name.isascii() or not entry.name.isdecimal():
            continue
        texts = []
        try:
            if hasattr(os, "getuid") and entry.stat().st_uid != os.getuid():
                continue
            texts.append((entry / "cmdline").read_bytes().replace(b"\0", b" ").decode("utf-8", "replace"))
        except (FileNotFoundError, ProcessLookupError):
            # Missing command-line evidence does not establish process exit.
            # PID reuse or a still-visible PID means ownership is uncertain.
            try:
                entry.stat()
            except FileNotFoundError:
                continue
            except OSError:
                return None
            return None
        except OSError:
            return None  # a same-user command line is unknowable: do not retire
        try:
            texts.append(os.readlink(entry / "cwd"))
        except FileNotFoundError:
            pass  # exited or kernel thread; retain the command-line evidence
        except PermissionError:
            # Non-dumpable same-user helpers (``systemd --user``, ``(sd-pam)``,
            # ``ssh-agent``) hide their cwd on every Linux user session, which made
            # the live set unknowable and retirement a permanent no-op. Their command
            # line was readable, and a SmoothCast process is a dumpable Python
            # process; only a hidden cwd on something that could be one stays unknown.
            if _could_be_smoothcast(texts[0]):
                return None
        except OSError:
            return None
        for text in texts:
            for match in re.finditer(re.escape(prefix) + r"(?:\.retired-)?([0-9a-f]{40}|[0-9a-f]{64})\b", text):
                live.add(match.group(1))
    return live


def _pin_directory(root: Path) -> Path:
    path = root / PIN_DIRECTORY
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or ma._is_reparse(info):
        raise ma.ActivationError("Playback pin directory is not ordinary")
    return path


def pinned_generations(root: Path) -> set[str]:
    """Durable pre-launch intent; never infer expiry or reclaim an orphan pin."""
    try:
        directory = _pin_directory(root)
    except FileNotFoundError:
        return set()
    pinned = set()
    for marker in directory.iterdir():
        info = marker.lstat()
        if (not _COMMIT.fullmatch(marker.name) or not stat.S_ISREG(info.st_mode)
                or ma._is_reparse(info) or info.st_nlink != 1 or info.st_size != 0):
            raise ma.ActivationError("Invalid playback generation pin")
        pinned.add(marker.name)
    return pinned


def pin_active_generation(root: Path, commit: str) -> None:
    """Persist protection BEFORE manager submission; no implicit unpin.

    The caller must independently verify the generation/runtime and submit
    only that exact release. Even an ambiguous launch or dead worker retains
    the pin. Explicit idle/helper reconciliation will own eventual removal.
    """
    root = Path(root)
    if not isinstance(commit, str) or not _COMMIT.fullmatch(commit):
        raise ma.ActivationError("Exact playback generation required")
    for directory in (root, root / "releases"):
        info = directory.lstat()
        if not stat.S_ISDIR(info.st_mode) or ma._is_reparse(info):
            raise ma.ActivationError("Invalid playback generation root")
    fd = ma._lock_takeover(root)
    if fd is None:
        raise ma.ActivationError("Playback pin requires an activation/retirement lock")
    try:
        if (ma.pending_transaction(root) is not None or ma._lease_live(root, time.time())
                or ma.read_active(root)["current"] != commit):
            raise ma.ActivationError("Playback generation is not settled active")
        release = root / "releases" / commit
        info = release.lstat()
        if not stat.S_ISDIR(info.st_mode) or ma._is_reparse(info):
            raise ma.ActivationError("Playback generation is not an ordinary release")
        (root / PIN_DIRECTORY).mkdir(mode=0o700, exist_ok=True)
        directory = _pin_directory(root)
        existing = pinned_generations(root)
        if commit not in existing:
            marker = directory / commit
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
            pin_fd = os.open(marker, flags, 0o600)
            try:
                os.fsync(pin_fd)
            finally:
                os.close(pin_fd)
        mg._sync_dir(directory)
        mg._sync_dir(root)
    finally:
        os.close(fd)


def retirement_candidates(root: Path, *, live: set[str], keep: int = DEFAULT_KEEP,
                          now: float | None = None) -> list[str]:
    """Generations safe to delete, oldest first. Pure given its inputs."""
    generations = _generations(root)
    active = ma.read_active(Path(root))
    protected = set(live) | pinned_generations(Path(root))
    for name in (active["current"], active["previous"]):
        if name:
            protected.add(name)
    journal = ma.pending_transaction(Path(root))
    if journal is not None:
        protected.update(str(journal.get(k)) for k in ("to", "from") if journal.get(k))
    current_time = generations.get(active["current"] or "")
    if current_time is not None:
        # Staged-but-unactivated builds are kept while fresh. Older ones are not
        # blanket-protected: when activation stalls, every develop tip stages a new
        # generation above ``current`` and they would pile up forever (#5878).
        cutoff = (time.time() if now is None else now) - STAGED_GRACE_S
        protected.update(c for c, t in generations.items() if t > current_time and t >= cutoff)
    newest = sorted(generations, key=lambda c: (generations[c], c), reverse=True)
    protected.update(newest[:max(0, keep)])
    return [c for c in sorted(generations, key=lambda c: (generations[c], c)) if c not in protected]


def retire_generations(root: Path, *, keep: int = DEFAULT_KEEP, live: set[str] | None = None,
                       clock=None) -> list[str]:
    """Delete eligible generations; returns the commits removed.

    Refuses (returns ``[]``) during an open activation transaction, a live lease
    or when live processes cannot be determined. Each generation is renamed out
    of ``releases/`` before it is deleted, so a crash never leaves a half-deleted
    directory that looks valid.
    """
    root = Path(root)
    try:
        if ma.pending_transaction(root) is not None or ma._lease_live(root, (clock or time.time)()):
            return []
    except ma.ActivationError:
        return []
    releases = root / "releases"
    if releases.is_symlink() or root.is_symlink():
        return []  # never delete through a redirected releases directory
    try:
        if live is None:
            # Liveness only ever protects more. With nothing retirable even assuming no
            # live process, the per-cycle /proc scan cannot change the outcome (#6964).
            if not retirement_candidates(root, live=set(), keep=keep, now=(clock or time.time)()):
                # A skipped scan is not an empty live set. Activation or the
                # grace cutoff can change before the locked candidate check.
                # Only scan a no-candidate cycle if crash residue needs cleanup.
                if not any(releases.glob(".retired-*")):
                    return []
            live = live_generations(root)
    except OSError:
        return []
    except ma.ActivationError:
        return []
    if live is None:
        return []
    # Serialize the final keep decision and namespace removal with activation
    # lease acquisition and pre-launch pin publication. Do not hold the lock
    # across the slow proc scan or recursive deletion of retired trees.
    try:
        fd = ma._lock_takeover(root)
    except ma.ActivationError:
        return []
    removed: list[str] = []
    cleanup: list[Path] = []
    try:
        if fd is None and (root / PIN_DIRECTORY).exists():
            return []  # no concurrent pin/retirement exclusion on this platform
        if ma.pending_transaction(root) is not None or ma._lease_live(root, (clock or time.time)()):
            return []
        candidates = retirement_candidates(
            root, live=live, keep=keep, now=(clock or time.time)())
        # A previous interrupted retirement may still have a process whose cwd
        # now names the retired directory. Apply the same positive protections
        # before selecting crash residue; never delete an arbitrary prefix match.
        active = ma.read_active(root)
        protected = live | pinned_generations(root) | {active["current"], active["previous"]}
        residue_commits = set()
        for stale in releases.glob(".retired-*"):
            match = _RETIRED.fullmatch(stale.name)
            if match is None:
                continue
            commit, nonce = match.groups()
            residue_commits.add(commit)
            if commit in protected:
                continue
            try:
                info = stale.lstat()
            except OSError:
                continue
            if stat.S_ISDIR(info.st_mode) and not ma._is_reparse(info):
                if nonce is None:
                    # Legacy names can be reused by an older cleanup worker.
                    # Claim a unique path before releasing the activation lock.
                    claimed = releases / f".retired-{commit}-{uuid.uuid4().hex}"
                    try:
                        if claimed.exists() or claimed.is_symlink():
                            continue
                        os.replace(stale, claimed)
                    except OSError:
                        continue
                    stale = claimed
                cleanup.append(stale)
        for commit in candidates:
            if commit in residue_commits:
                continue  # preserve a separate restaged copy until the next pass
            source = releases / commit
            doomed = releases / f".retired-{commit}-{uuid.uuid4().hex}"
            try:
                # Never replace an existing residue (possibly still in use).
                if doomed.exists() or doomed.is_symlink():
                    continue
                os.replace(source, doomed)
            except OSError:
                continue
            cleanup.append(doomed)
            removed.append(commit)
    except (OSError, ma.ActivationError):
        return removed
    finally:
        if fd is not None:
            os.close(fd)
    for stale in cleanup:
        if not stale.is_symlink():
            shutil.rmtree(stale, ignore_errors=True)
    return removed


if __name__ == "__main__":  # pragma: no cover - manual dry look
    target = Path(sys.argv[1])
    found = live_generations(target)
    print("unknown live set" if found is None else retirement_candidates(target, live=found))
