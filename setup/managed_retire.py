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
import sys

import managed_activation as ma

_COMMIT = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z")
DEFAULT_KEEP = 5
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
    if not proc.is_dir():
        return None
    prefix = str(Path(root) / "releases") + os.sep
    live: set[str] = set()
    for entry in proc.iterdir():
        if not entry.name.isdigit():
            continue
        texts = []
        try:
            if hasattr(os, "getuid") and entry.stat().st_uid != os.getuid():
                continue
            texts.append((entry / "cmdline").read_bytes().replace(b"\0", b" ").decode("utf-8", "replace"))
        except FileNotFoundError:
            continue  # exited during enumeration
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
            for match in re.finditer(re.escape(prefix) + r"([0-9a-f]{40}|[0-9a-f]{64})\b", text):
                live.add(match.group(1))
    return live


def retirement_candidates(root: Path, *, live: set[str], keep: int = DEFAULT_KEEP,
                          now: float | None = None) -> list[str]:
    """Generations safe to delete, oldest first. Pure given its inputs."""
    generations = _generations(root)
    active = ma.read_active(Path(root))
    protected = set(live)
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
        import time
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
    import time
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
                live = set()
            else:
                live = live_generations(root)
    except OSError:
        return []
    except ma.ActivationError:
        return []
    if live is None:
        return []
    try:
        candidates = retirement_candidates(
            root, live=live, keep=keep, now=(clock or time.time)())
    except ma.ActivationError:
        return []  # a corrupt active reference means the keep set is unprovable
    for stale in releases.glob(".retired-*"):  # a crash between rename and delete
        if not stale.is_symlink():
            shutil.rmtree(stale, ignore_errors=True)
    removed: list[str] = []
    for commit in candidates:
        source = root / "releases" / commit
        doomed = root / "releases" / f".retired-{commit}"
        try:
            os.replace(source, doomed)
        except OSError:
            continue
        shutil.rmtree(doomed, ignore_errors=True)
        removed.append(commit)
    return removed


if __name__ == "__main__":  # pragma: no cover - manual dry look
    target = Path(sys.argv[1])
    found = live_generations(target)
    print("unknown live set" if found is None else retirement_candidates(target, live=found))
