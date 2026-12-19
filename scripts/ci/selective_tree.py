"""Build an isolated, non-release candidate tree from a reviewed staging plan.

The result is a Git tree object, not a qualified commit or a branch update.
No checkout, cherry-pick, version allocation, ref update or real device I/O.
"""
from __future__ import annotations

from dataclasses import dataclass
import os
import re
from pathlib import Path
import subprocess
import tempfile

from selective_plan import Plan, Ticket, _valid_path, plan

_SUPERSEDES = re.compile(
    r"^Snapshot-supersedes:\s*([0-9a-f]{40})\s+--\s*(\S[^\r\n]{0,159})\s*$", re.M)


class CandidateError(RuntimeError):
    pass


@dataclass(frozen=True)
class RepairSeriesResult:
    """A private candidate tree plus the exact integrated repairs that formed it."""

    tree: str
    applied: tuple[str, ...]
    dispositions: tuple[tuple[str, str, str], ...]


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


def _validate_repair_source(repo: Path, source: str, reviewed_develop: str, paths: frozenset[str],
                            blocker: int) -> tuple[str, set[str]]:
    """Validate an immutable, blocker-linked repair source and its exact path scope."""
    for sha in (source, reviewed_develop):
        if not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{40}", sha):
            raise CandidateError("repair series requires full immutable commit identities")
        if _git(repo, "cat-file", "-t", sha).strip() != b"commit":
            raise CandidateError("repair series identity is not a commit")
    if _git(repo, "merge-base", source, reviewed_develop).decode().strip() != source:
        raise CandidateError("repair series source is not integrated in reviewed develop")
    if type(blocker) is not int or blocker <= 0:
        raise CandidateError("repair series requires a valid blocker issue")
    message = _git(repo, "show", "-s", "--format=%B", source).decode("utf-8", "replace")
    if not re.search(rf"(?im)^.*\b(?:refs|closes|fixes|resolves)\b[^\r\n]*#{blocker}\b", message):
        raise CandidateError("repair series source does not reference the blocker")
    parents = _git(repo, "rev-list", "--parents", "-n", "1", source).decode().split()
    if len(parents) != 2 or parents[0] != source:
        raise CandidateError("repair series requires single-parent source commits")
    previous = parents[1]
    raw = _git(repo, "diff", "--name-only", "--no-renames", "-z", previous, source, "--")
    actual = {path.decode("utf-8") for path in raw.split(b"\0") if path}
    if "src/version.py" in actual:
        from impact_select import version_stamp_only

        stamp = _git(repo, "diff", "--no-ext-diff", "--no-textconv", "-U0", previous, source,
                     "--", "src/version.py").decode("utf-8", "replace")
        if not version_stamp_only(stamp):
            raise CandidateError("repair series contains a non-stamp version change")
        actual.remove("src/version.py")
    if not isinstance(paths, frozenset) or not paths or not all(
            isinstance(path, str) and _valid_path(path) for path in paths):
        raise CandidateError("repair series requires explicit valid changed paths")
    if actual != paths:
        raise CandidateError("repair series declared paths differ from Git delta")
    if actual & {"src/version.py", "docs/CHANGELOG.md"}:
        raise CandidateError("repair series edits canonical release metadata")
    return previous, actual


def repair_tree_series(repo: Path, candidate: str, repairs: tuple[tuple[str, frozenset[str]], ...],
                       reviewed_develop: str, *, blocker: int) -> RepairSeriesResult:
    """Apply a blocker-linked source series to a pinned candidate tree.

    Every repair is independently bound to an integrated source commit, exact
    Git delta and blocker reference. A source may be omitted only when applying
    it has a stale preimage and an explicit disposition names a later repair in
    this same series. The returned receipt identifies every applied source and
    every actual conflict disposition. No checkout or ref is changed.
    """
    if not isinstance(candidate, str) or not re.fullmatch(r"[0-9a-f]{40}", candidate):
        raise CandidateError("repair series requires a full immutable candidate commit")
    if _git(repo, "cat-file", "-t", candidate).strip() != b"commit":
        raise CandidateError("repair series candidate is not a commit")
    if not isinstance(repairs, tuple) or not repairs:
        raise CandidateError("repair series must be a nonempty ordered tuple")
    sources = [item[0] for item in repairs if isinstance(item, tuple) and len(item) == 2]
    if (len(sources) != len(repairs) or any(not isinstance(source, str) for source in sources)
            or len(set(sources)) != len(sources)):
        raise CandidateError("repair series sources must be unique source/path pairs")
    validated = []
    prior = None
    for source, paths in repairs:
        parent, actual = _validate_repair_source(repo, source, reviewed_develop, paths, blocker)
        if prior is not None and _git(repo, "merge-base", prior, source).decode().strip() != prior:
            raise CandidateError("repair series is not in integrated source order")
        prior = source
        validated.append((source, parent, actual))
    positions = {source: index for index, (source, _, _) in enumerate(validated)}
    supersedes = {}
    for source, _, _ in validated:
        message = _git(repo, "show", "-s", "--format=%B", source).decode("utf-8", "replace")
        for skipped, reason in _SUPERSEDES.findall(message):
            if skipped in supersedes and supersedes[skipped] != (source, reason.strip()):
                raise CandidateError("repair series contains conflicting supersession trailers")
            supersedes[skipped] = (source, reason.strip())
    pending_supersedes = {}
    for skipped, (replacement, reason) in supersedes.items():
        if skipped not in positions:
            if (_git(repo, "cat-file", "-t", skipped).strip() == b"commit"
                    and _git(repo, "merge-base", skipped, reviewed_develop).decode().strip() == skipped
                    and _git(repo, "merge-base", skipped, candidate).decode().strip() == skipped):
                # This pinned base already contains the older repair, so it is
                # not a pending delta to apply or disposition on this cycle.
                continue
            raise CandidateError("superseded source is neither in the repair series nor the pinned base")
        if (replacement not in positions or positions[replacement] <= positions[skipped]
                or not reason or len(reason) > 160):
            raise CandidateError("repair disposition must name an earlier source and a later repair")
        pending_supersedes[skipped] = (replacement, reason)
    with tempfile.TemporaryDirectory(prefix="sc-repair-series-") as scratch:
        env = dict(os.environ, GIT_INDEX_FILE=str(Path(scratch) / "index"))
        _git(repo, "read-tree", candidate, env=env)
        applied, dispositions = [], []
        for source, parent, paths in validated:
            try:
                tree = _apply_delta(repo, env, parent, source, paths, f"repair {source[:12]}")
            except CandidateError as exc:
                directive = pending_supersedes.get(source)
                if directive is None or "selected delta has stale preimages" not in str(exc):
                    raise
                dispositions.append((source, directive[0], directive[1].strip()))
                continue
            _git(repo, "read-tree", tree, env=env)
            applied.append(source)
        if not applied:
            raise CandidateError("repair series applied no compatible sources")
        if any(replacement not in applied for _, replacement, _ in dispositions):
            raise CandidateError("a superseding repair was not applied")
        if set(pending_supersedes) - {skipped for skipped, _, _ in dispositions}:
            raise CandidateError("declared supersession did not correspond to an actual conflict")
        return RepairSeriesResult(_git(repo, "write-tree", env=env).decode().strip(),
                                  tuple(applied), tuple(dispositions))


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
