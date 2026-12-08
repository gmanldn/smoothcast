"""Build an isolated, non-release candidate tree from a reviewed staging plan.

The result is a Git tree object, not a qualified commit or a branch update.
No checkout, cherry-pick, version allocation, ref update or real device I/O.
"""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import tempfile

from selective_plan import Plan, Ticket, plan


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
                names = sorted(paths)
                before = _tree_entries(repo, previous, names)
                after = _tree_entries(repo, item.source, names)
                current = _git(repo, "write-tree", env=env).decode().strip()
                if _tree_entries(repo, current, names) != before:
                    raise CandidateError(f"#{item.issue}: selected delta has stale preimages")
                # Delete first so a rename/addition cannot silently overwrite a path.
                deletes = [f"0 {'0' * 40}\t{path}\0" for path in names if path not in after]
                adds = [f"{mode} {blob}\t{path}\0" for path, (mode, blob) in after.items()]
                _git(repo, "update-index", "-z", "--index-info", env=env,
                     data="".join(deletes + adds).encode("utf-8"))
                updated = _git(repo, "write-tree", env=env).decode().strip()
                changed = _git(repo, "diff", "--name-only", "--no-renames", "-z", current, updated, "--")
                if {path.decode("utf-8") for path in changed.split(b"\0") if path} != paths:
                    raise CandidateError(f"#{item.issue}: candidate changed paths outside the delta")
                if _tree_entries(repo, updated, names) != after:
                    raise CandidateError(f"#{item.issue}: candidate postimages differ")
            previous = item.source
        return _git(repo, "write-tree", env=env).decode().strip()
