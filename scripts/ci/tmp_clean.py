"""Safe, owner-run cleanup of repo-owned scratch under the temp dir (``agent.py tmp-clean``).

/tmp is often a small tmpfs shared by many agents; when it fills, the integration
coordinator stands down and every queued PR waits. This lists, and only with
``apply`` removes, directories that match repo-owned name patterns, belong to the
current user, are older than ``min_age_hours`` and are held open by no process.
Anything else (other users, unknown names, symlinks, files) is never touched.

``sc-ratchet-base-*`` holds a git worktree a killed ``pr_ratchets.py`` run left registered.
It is listed only when this repository registered it, and git removes it without ``--force``:
a changed, locked or committed-to worktree is kept.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

try:
    from . import temp_base
except ImportError:  # run as a flat script from scripts/ci
    import temp_base

DEFAULT_MIN_AGE_HOURS = 2.0
COMMAND = "python3 scripts/agent.py tmp-clean"
_FLAT = re.compile(r"^(sc-e2e-|sc-base-)[A-Za-z0-9_]+$")
_RATCHET = re.compile(r"^sc-ratchet-base-[a-z0-9_]{8}$")
RATCHET = "ratchet base"
REPO = Path(__file__).resolve().parents[2]
_PYTEST_RUN = re.compile(r"^pytest-\d+$")


@dataclass(frozen=True)
class Candidate:
    path: Path
    size: int
    age_hours: float
    kind: str


def _allocated_bytes(info: os.stat_result) -> int:
    """Allocated bytes where reported, otherwise logical bytes (e.g. Windows)."""
    blocks = getattr(info, "st_blocks", None)
    return blocks * 512 if blocks is not None else info.st_size


def dir_size(path: Path) -> int:
    """Bytes under ``path`` without following symlinks; unreadable entries count 0."""
    total = 0
    stack = [str(path)]
    while stack:
        try:
            with os.scandir(stack.pop()) as it:
                for e in it:
                    try:
                        if e.is_dir(follow_symlinks=False):
                            stack.append(e.path)
                        else:
                            total += _allocated_bytes(e.stat(follow_symlinks=False))
                    except OSError:
                        continue
        except OSError:
            continue
    return total


def open_paths(proc: str = "/proc") -> set[str] | None:
    """Paths held open (fd, cwd, root) by any process, or None when /proc cannot be scanned.

    Unreadable pids (other users) are skipped: they cannot hold our own-user dirs open.
    """
    try:
        pids = [n for n in os.listdir(proc) if n.isdigit()]
    except OSError:
        return None
    held: set[str] = set()
    for pid in pids:
        base = os.path.join(proc, pid)
        links = [os.path.join(base, "cwd")]
        try:
            links += [os.path.join(base, "fd", n) for n in os.listdir(os.path.join(base, "fd"))]
        except OSError:
            pass
        for link in links:
            try:
                held.add(os.readlink(link))
            except OSError:
                continue
    return held


def in_use(path: Path, held: set[str]) -> bool:
    """Compare native path components, including Windows case and separators."""
    target = os.path.normcase(os.path.abspath(path))
    for handle in held:
        try:
            candidate = os.path.normcase(os.path.abspath(handle))
            if os.path.commonpath((target, candidate)) == target:
                return True
        except ValueError:  # different drives cannot share a directory
            continue
    return False


def _owned_old_dir(path: Path, cutoff: float, uid: int | None) -> os.stat_result | None:
    try:
        info = os.lstat(path)
    except OSError:
        return None
    if not os.path.isdir(path) or os.path.islink(path) or (uid is not None and info.st_uid != uid):
        return None
    return info if info.st_mtime <= cutoff else None


def _newest_mtime(path: Path) -> float:
    """Newest mtime of the dir and its direct children (a live run touches a child)."""
    newest = os.lstat(path).st_mtime
    try:
        with os.scandir(path) as it:
            for e in it:
                try:
                    newest = max(newest, e.stat(follow_symlinks=False).st_mtime)
                except OSError:
                    continue
    except OSError:
        pass
    return newest


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True,
                              errors="replace", timeout=120)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return subprocess.CompletedProcess(args, 1, "", str(exc))


def _registered(repo: Path) -> set[str]:
    """Resolved paths of every worktree *repo* knows about (read-only)."""
    listing = _git(repo, "worktree", "list", "--porcelain").stdout
    return {os.path.realpath(line[9:]) for line in listing.splitlines() if line.startswith("worktree ")}


def _is_ratchet_base(path: Path, registered: set[str]) -> bool:
    """Exactly the folder pr_ratchets makes: one entry, ``tree``, registered with this repository."""
    try:
        return os.listdir(path) == ["tree"] and os.path.realpath(path / "tree") in registered
    except OSError:
        return False


def _remove_ratchet_base(path: Path, repo: Path) -> str:
    """Remove the worktree through git, never forced; returns why it was kept, or ''."""
    tree = path / "tree"
    head = _git(tree, "rev-parse", "HEAD").stdout.strip()
    if not head or _git(repo, "merge-base", "--is-ancestor", head, "origin/develop").returncode:
        return "its commit is not on develop"
    done = _git(repo, "worktree", "remove", str(tree))
    if done.returncode:
        return (done.stderr.strip() or "git refused").splitlines()[0]
    try:
        path.rmdir()
    except OSError as exc:
        return str(exc)
    return ""


def scan(tmp: str | os.PathLike | None = None, *, user: str | None = None,
         min_age_hours: float = DEFAULT_MIN_AGE_HOURS, now: float | None = None,
         held: set[str] | None = None, uid: int | None = None, repo: Path = REPO) -> list[Candidate]:
    """Removable repo-owned scratch dirs, largest first. ``held`` is the open-path seam."""
    root = Path(tmp if tmp is not None else tempfile.gettempdir())
    now = time.time() if now is None else now
    cutoff = now - min_age_hours * 3600
    if uid is None and hasattr(os, "getuid"):
        uid = os.getuid()
    if user is None:
        user = os.environ.get("USER") or os.environ.get("LOGNAME") or ""
        if not user and hasattr(os, "getuid"):
            import pwd
            user = pwd.getpwuid(os.getuid()).pw_name
    if held is None:
        held = open_paths() or set()
    found: list[tuple[Path, str]] = []
    try:
        names = sorted(os.listdir(root))
    except OSError:
        return []
    for name in names:
        if _FLAT.match(name):
            found.append((root / name, "sandbox"))
    ratchets = [root / name for name in names if _RATCHET.match(name)]
    if ratchets:
        registered = _registered(repo)
        found += [(path, RATCHET) for path in ratchets if _is_ratchet_base(path, registered)]
    runs = root / f"pytest-of-{user}"
    if user and _owned_old_dir(runs, now + 1, uid) is not None:
        try:
            for name in sorted(os.listdir(runs)):
                if _PYTEST_RUN.match(name):
                    found.append((runs / name, "pytest run"))
        except OSError:
            pass
    out = []
    for path, kind in found:
        if _owned_old_dir(path, now + 1, uid) is None:
            continue
        try:
            newest = _newest_mtime(path)
        except OSError:
            continue
        if newest > cutoff or in_use(path, held):
            continue
        out.append(Candidate(path, dir_size(path), (now - newest) / 3600, kind))
    return sorted(out, key=lambda c: -c.size)


def clean(candidates: list[Candidate], *, apply: bool, proc: str = "/proc",
          remove=shutil.rmtree, held_now=None, repo: Path = REPO) -> list[Candidate]:
    """Report (and with ``apply`` remove) candidates; returns those removed.

    Refuses to remove anything when /proc cannot be scanned, and re-checks open
    handles immediately before each removal.
    """
    if not apply:
        return []
    removed = []
    for c in candidates:
        held = (held_now or (lambda: open_paths(proc)))()
        if held is None or in_use(c.path, held) or os.path.islink(c.path):
            continue
        if c.kind == RATCHET:
            kept = _remove_ratchet_base(c.path, repo)
            if kept:
                print(f"  kept {c.path}: {kept}")
                continue
        else:
            remove(c.path, ignore_errors=True)
        removed.append(c)
    return removed


def temp_roots() -> list[Path]:
    """The configured disk-backed base and the system /tmp (old runs and sandboxes), deduplicated."""
    roots: list[Path] = []
    for cand in (temp_base.configured_temp(), Path("/tmp"), Path(tempfile.gettempdir())):
        if cand.is_dir() and cand not in roots:
            roots.append(cand)
    return roots


def mib(n: int) -> str:
    return f"{n / 1048576:.0f} MiB"


def top_consumers(tmp: str | os.PathLike | None = None, count: int = 3) -> list[tuple[str, int]]:
    """The ``count`` largest top-level entries of the temp dir (name, bytes), read-only.

    Sizes use allocated blocks where available, logical bytes otherwise.
    """
    root = Path(tmp if tmp is not None else tempfile.gettempdir())
    sizes = []
    try:
        for e in os.scandir(root):
            try:
                sizes.append((e.name, dir_size(Path(e.path)) if e.is_dir(follow_symlinks=False)
                              else _allocated_bytes(e.stat(follow_symlinks=False))))
            except OSError:
                continue
    except OSError:
        return []
    return sorted(sizes, key=lambda s: -s[1])[:count]


def disk_hint(tmp: str | os.PathLike | None = None) -> str:
    """One line for the coordinator stand-down: top consumers and the exact clean-up command."""
    top = ", ".join(f"{name} {mib(size)}" for name, size in top_consumers(tmp)) or "unreadable"
    return f"top consumers: {top}; owner run: {COMMAND} (lists), add --apply to remove"


def main(args) -> int:
    held = open_paths()
    if held is None:
        print("cannot scan /proc for open files; refusing (nothing listed or removed)")
        return 2
    cands = []
    for root in temp_roots():
        cands += scan(root, min_age_hours=args.hours, held=held)
    cands.sort(key=lambda c: -c.size)
    total = sum(c.size for c in cands)
    verb = "removing" if args.apply else "would remove"
    print(f"{verb} {len(cands)} dir(s), {mib(total)}, idle > {args.hours:g} h, no open handles:")
    for c in cands:
        print(f"  {mib(c.size):>9}  {c.age_hours:6.1f} h  {c.kind:10} {c.path}")
    if args.apply:
        done = clean(cands, apply=True)
        print(f"removed {len(done)} dir(s), {mib(sum(c.size for c in done))}")
    else:
        print("dry run: add --apply to remove")
    return 0
