"""Build an isolated, non-release candidate tree from a reviewed staging plan.

The result is a Git tree object, not a qualified commit or a branch update.
No checkout, cherry-pick, version allocation, ref update or real device I/O.
"""
from __future__ import annotations

import os
import re
from pathlib import Path
import subprocess
import tempfile

from selective_plan import Plan, Ticket, _valid_path, plan


class CandidateError(RuntimeError):
    pass


def _git(repo: Path, *args: str, env=None, data=None) -> bytes:
    try:
        proc = subprocess.run(["git", "--literal-pathspecs", *args], cwd=repo,
                              env=env, input=data, capture_output=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise CandidateError(f"git {args[0]} unavailable") from exc
    if proc.returncode:
        raise CandidateError(f"git {args[0]} failed: {proc.stderr.decode(errors='replace')[:240]}")
    return proc.stdout


def _entries(raw: bytes) -> dict[str, tuple[str, str]]:
    result = {}
    for row in raw.split(b"\0"):
        if not row:
            continue
        header, _, name = row.partition(b"\t")
        mode, kind, blob = header.decode("ascii").split()
        if kind != "blob" or mode not in ("100644", "100755"):
            raise CandidateError("non-regular file in selected delta")
        result[name.decode("utf-8")] = (mode, blob)
    return result


def _tree_entries(repo: Path, tree: str, paths: list[str]):
    if not paths:
        return {}
    result = _entries(_git(repo, "ls-tree", "-r", "-z", tree, "--", *paths))
    if set(result) - set(paths):
        raise CandidateError("file/directory collision in selected delta")
    return result


def _apply_delta(repo: Path, env, previous: str, source: str, paths: set[str], context: str) -> str:
    """Apply only the reviewed preimages/postimages to a private index."""
    names = sorted(paths)
    before = _tree_entries(repo, previous, names)
    after = _tree_entries(repo, source, names)
    current = _git(repo, "write-tree", env=env).decode().strip()
    if _tree_entries(repo, current, names) != before:
        raise CandidateError(f"{context}: selected delta has stale preimages")
    # Delete first so a rename/addition cannot silently overwrite a path.
    deletes = [f"0 {'0' * 40}\t{path}\0" for path in names if path not in after]
    adds = [f"{mode} {blob}\t{path}\0" for path, (mode, blob) in after.items()]
    _git(repo, "update-index", "-z", "--index-info", env=env,
         data="".join(deletes + adds).encode("utf-8"))
    updated = _git(repo, "write-tree", env=env).decode().strip()
    changed = _git(repo, "diff", "--name-only", "--no-renames", "-z", current, updated, "--")
    if {path.decode("utf-8") for path in changed.split(b"\0") if path} != paths:
        raise CandidateError(f"{context}: candidate changed paths outside the delta")
    if _tree_entries(repo, updated, names) != after:
        raise CandidateError(f"{context}: candidate postimages differ")
    return updated


def repair_tree(repo: Path, candidate: str, source: str, reviewed_develop: str, *,
                paths: frozenset[str]) -> str:
    """Prepare one integrated source-only fix on a pinned candidate, without refs.

    Callers must separately establish reviewed dependency closure and acceptance
    provenance. The returned tree is not certification or publication authority.
    Refuse conflicts instead of synthesising a merge or silently dropping paths.
    """
    for sha in (candidate, source, reviewed_develop):
        if not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{40}", sha):
            raise CandidateError("repair requires full immutable commit identities")
        if _git(repo, "cat-file", "-t", sha).strip() != b"commit":
            raise CandidateError("repair identity is not a commit")
    if _git(repo, "merge-base", source, reviewed_develop).decode().strip() != source:
        raise CandidateError("repair source is not integrated in reviewed develop")
    if not isinstance(paths, frozenset) or not paths or not all(
            isinstance(path, str) and _valid_path(path) for path in paths):
        raise CandidateError("repair requires explicit valid changed paths")
    parents = _git(repo, "rev-list", "--parents", "-n", "1", source).decode().split()
    if len(parents) != 2 or parents[0] != source:
        raise CandidateError("repair requires a single-parent source commit")
    previous = parents[1]
    raw = _git(repo, "diff", "--name-only", "--no-renames", "-z", previous, source, "--")
    actual = {path.decode("utf-8") for path in raw.split(b"\0") if path}
    if actual != paths:
        raise CandidateError("repair declared paths differ from Git delta")
    if actual & {"src/version.py", "docs/CHANGELOG.md"}:
        raise CandidateError("repair edits canonical release metadata")
    with tempfile.TemporaryDirectory(prefix="sc-repair-") as scratch:
        env = dict(os.environ, GIT_INDEX_FILE=str(Path(scratch) / "index"))
        _git(repo, "read-tree", candidate, env=env)
        return _apply_delta(repo, env, previous, source, actual, "repair")


def build(repo: Path, proposed: Plan, inventory: list[Ticket], *,
          already_staged: frozenset[int]) -> str:
    """Revalidate initial-base ancestry, complete inventory and exact Git deltas.

    Only regular files are supported. A coordinator PATCH stamp may be omitted
    using the existing strict recogniser; any other version.py change is held
    until an owner-directed release migration. The caller still must verify
    acceptance provenance before invoking this function.
    """
    from impact_select import version_stamp_only

    def ancestor(old, new):
        try:
            return _git(repo, "merge-base", old, new).decode().strip() == old
        except CandidateError:
            return False

    actual = plan(proposed.base, proposed.snapshot, inventory,
                  already_staged=already_staged, is_ancestor=ancestor)
    if actual != proposed:
        raise CandidateError("stale or inconsistent staging plan")
    history = _git(repo, "rev-list", "--first-parent", "--reverse",
                   f"{actual.base}..{actual.snapshot}").decode().splitlines()
    if history != [item.source for item in inventory]:
        raise CandidateError("incomplete first-parent inventory")
    selected = set(actual.selected)
    with tempfile.TemporaryDirectory(prefix="sc-candidate-") as scratch:
        env = dict(os.environ, GIT_INDEX_FILE=str(Path(scratch) / "index"))
        _git(repo, "read-tree", actual.base, env=env)
        previous = actual.base
        for item in inventory:
            raw = _git(repo, "diff", "--name-only", "--no-renames", "-z", previous, item.source, "--")
            paths = {path.decode("utf-8") for path in raw.split(b"\0") if path}
            if "src/version.py" in paths:
                stamp = _git(repo, "diff", "--no-ext-diff", "--no-textconv", "-U0", previous,
                             item.source, "--", "src/version.py").decode("utf-8")
                if version_stamp_only(stamp):
                    paths.remove("src/version.py")
                elif item.issue in selected:
                    raise CandidateError("selected change edits canonical version source")
            if paths != item.paths:
                raise CandidateError(f"#{item.issue}: declared paths differ from Git delta")
            if item.issue in selected:
                _apply_delta(repo, env, previous, item.source, paths, f"#{item.issue}")
            previous = item.source
        return _git(repo, "write-tree", env=env).decode().strip()
