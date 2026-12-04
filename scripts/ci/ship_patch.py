"""Retry-safe, private-worktree PATCH allocation for agent ship.

The version commit is *unpublished* until git push succeeds. If another agent
wins the remote race, discard ONLY the exact generated version-only commit,
rebase the user's own code, and allocate the next patch at the new remote tip.
No force, reset --hard, rewrite of published history or main operations.
"""
from __future__ import annotations

import os
from pathlib import Path
import re
import subprocess

VERSION_PATH = "src/version.py"
MARKER = "[sc-auto-patch]"
PART = re.compile(r"^(MAJOR|MINOR|PATCH)(\s*=\s*)(\d+)(\s*)$", re.MULTILINE)


class PatchAllocationError(RuntimeError):
    pass


def run(root: Path, *args: str) -> str:
    proc = subprocess.run(["git", *args], cwd=root, capture_output=True, text=True)
    if proc.returncode:
        raise PatchAllocationError(
            f"git {args[0]} failed: {(proc.stderr or proc.stdout).strip()[:240]}")
    return proc.stdout.strip()


def parsed(source: str) -> tuple[int, int, int]:
    found = list(PART.finditer(source))
    if len(found) != 3 or set(m.group(1) for m in found) != {"MAJOR", "MINOR", "PATCH"}:
        raise PatchAllocationError("version.py has ambiguous semantic version assignments")
    value = {m.group(1): int(m.group(3)) for m in found}
    return value["MAJOR"], value["MINOR"], value["PATCH"]


def patch_source(source: str) -> str:
    major, minor, patch = parsed(source)
    if patch >= 2_147_483_647:
        raise PatchAllocationError("PATCH overflow; owner must choose next MINOR")
    return PART.sub(
        lambda m: m.group(1) + m.group(2) +
        (str(patch + 1) if m.group(1) == "PATCH" else m.group(3)) + m.group(4),
        source,
    )


_ALLOCATION = re.compile(r'^BUILD_ALLOCATION = "[0-9a-f]{40,64}"$', re.MULTILINE)


def shipment_source(source: str, code_sha: str) -> str:
    """Increment PATCH and bind it to exact source, preventing equal-number merge races."""
    if not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", code_sha):
        raise PatchAllocationError("full source SHA required")
    bumped = patch_source(source)
    marker = f'BUILD_ALLOCATION = "{code_sha}"'
    matches = list(_ALLOCATION.finditer(bumped))
    if len(matches) > 1 or ("BUILD_ALLOCATION =" in bumped and not matches):
        raise PatchAllocationError("invalid build allocation marker")
    if matches:
        return _ALLOCATION.sub(marker, bumped, count=1)
    lines = bumped.splitlines(keepends=True)
    for index, line in enumerate(lines):
        if re.fullmatch(r"PATCH[ \t]*=[ \t]*[0-9]+[ \t]*", line.rstrip("\r\n")):
            ending = "\r\n" if line.endswith("\r\n") else "\n"
            if not line.endswith("\n"):
                lines[index] += ending
                lines.insert(index + 1, marker)
            else:
                lines.insert(index + 1, marker + ending)
            return "".join(lines)
    raise PatchAllocationError("canonical PATCH assignment missing")


def commit_version_only(root: Path, subject: str) -> None:
    """Commit the generated version-only change with a deterministic identity.

    The author and committer dates are bound to the source commit so that
    re-allocating an unchanged slice (for example after a lost push
    acknowledgement is reconciled) reproduces the exact same commit. Git's
    default wall-clock date makes the regenerated commit a different SHA, which
    strands the write-ahead receipt and makes the replay non-idempotent.
    """
    stamp = run(root, "show", "-s", "--format=%cI", "HEAD")
    env = dict(os.environ, **{"GIT_AUTHOR_DATE": stamp, "GIT_COMMITTER_DATE": stamp})
    proc = subprocess.run(["git", "commit", "--only", "-m", subject, "--", VERSION_PATH],
                          cwd=root, capture_output=True, text=True, env=env)
    if proc.returncode:
        raise PatchAllocationError(
            f"git commit failed: {(proc.stderr or proc.stdout).strip()[:240]}")


def drop_stale_generated_tail(root: Path, base: str) -> bool:
    """Neutralise this ticket's own stale generated PATCH commits before reallocating.

    After a race or rework the branch can still carry earlier ``[sc-auto-patch]``
    commits, so ``src/version.py`` differs from *base* and allocation refuses.
    When EVERY commit in ``base..HEAD`` that touches the version file is a
    single-parent, version-only, exact one-step generated commit, restore the
    file to *base* in a new version-only commit (no history rewrite) so a fresh
    PATCH can be allocated. Anything else fails closed. Returns True if it acted.
    """
    if is_generated_head(root):
        return False
    if run(root, "status", "--porcelain", "--untracked-files=no"):
        raise PatchAllocationError("tracked changes prevent dropping a stale PATCH tail")
    if (root / VERSION_PATH).read_text(encoding="utf-8").strip() == run(root, "show", base + ":" + VERSION_PATH):
        return False
    touching = run(root, "log", "--format=%H", f"{base}..HEAD", "--", VERSION_PATH).split()
    if not touching:
        raise PatchAllocationError("ticket edited canonical version source")
    for sha in touching:
        if not run(root, "log", "-1", "--format=%s", sha).endswith(MARKER):
            raise PatchAllocationError("version change is not a generated PATCH commit")
        parents = run(root, "rev-list", "--parents", "-n", "1", sha).split()
        if len(parents) != 2 or run(root, "diff-tree", "--no-commit-id", "--name-only", "-r", sha) != VERSION_PATH:
            raise PatchAllocationError("version change is not a generated version-only commit")
        before = run(root, "show", parents[1] + ":" + VERSION_PATH)
        after = run(root, "show", sha + ":" + VERSION_PATH)
        expected = shipment_source(before, parents[1]) if _ALLOCATION.search(after) else patch_source(before)
        if after != expected:
            raise PatchAllocationError("version change is not an exact one-step generated patch")
    (root / VERSION_PATH).write_text(run(root, "show", base + ":" + VERSION_PATH) + "\n", encoding="utf-8")
    run(root, "add", "--", VERSION_PATH)
    commit_version_only(root, "chore(version): drop stale generated PATCH tail")
    return True


def assign_shipment_patch(root: Path, base: str) -> str:
    """Allocate once per shipment, not once per issue."""
    if run(root, "status", "--porcelain", "--untracked-files=no"):
        raise PatchAllocationError("tracked changes prevent PATCH allocation")
    if run(root, "merge-base", base, "HEAD") != base:
        raise PatchAllocationError("ticket is not based on latest develop")
    head = run(root, "rev-parse", "HEAD")
    if head == base or is_generated_head(root):
        raise PatchAllocationError("no fresh source slice for allocation")
    old = (root / VERSION_PATH).read_text(encoding="utf-8")
    if old.strip() != run(root, "show", base + ":" + VERSION_PATH):
        raise PatchAllocationError("ticket edited canonical version source")
    (root / VERSION_PATH).write_text(shipment_source(old, head), encoding="utf-8")
    try:
        run(root, "add", "--", VERSION_PATH)
        commit_version_only(root, f"chore(version): advance shipment PATCH {MARKER}")
    except BaseException:
        run(root, "restore", "--source=HEAD", "--staged", "--worktree", "--", VERSION_PATH)
        raise
    return run(root, "rev-parse", "HEAD")


def is_generated_head(root: Path) -> bool:
    return run(root, "log", "-1", "--format=%s").endswith(MARKER)


def recover_private_patch(root: Path, remote_sha: str) -> bool:
    """Drop our *unpublished* version-only commit after a contested push.

    This is deliberately limited to the exact generated marker and one file.
    A lost push acknowledgement that did land on remote is never undone.
    """
    if not is_generated_head(root):
        return False
    sha = run(root, "rev-parse", "HEAD")
    probe = subprocess.run(["git", "merge-base", "--is-ancestor", sha, remote_sha],
                           cwd=root, capture_output=True)
    if probe.returncode == 0:
        return False
    if probe.returncode != 1:
        raise PatchAllocationError("cannot determine remote ancestry; preserving work")
    if run(root, "status", "--porcelain"):
        raise PatchAllocationError("worktree dirty; refusing to discard a generated commit")
    if run(root, "diff-tree", "--no-commit-id", "--name-only", "-r", "HEAD") != VERSION_PATH:
        raise PatchAllocationError("generated commit changed non-version files")
    before = run(root, "show", "HEAD^:" + VERSION_PATH)
    after = run(root, "show", "HEAD:" + VERSION_PATH)
    parent = run(root, "rev-parse", "HEAD^")
    expected = shipment_source(before, parent) if _ALLOCATION.search(after) else patch_source(before)
    if after != expected:
        raise PatchAllocationError("generated commit is not an exact one-step patch")
    # Only the tool-generated, unpublished VERSION-only commit is removed.
    run(root, "reset", "--soft", "HEAD^")
    run(root, "restore", "--source=HEAD", "--staged", "--worktree", "--", VERSION_PATH)
    return True


def published_assignment(root: Path, remote_sha: str, issue: int) -> str | None:
    """Return the earliest verified assignment reachable from the fetched tip.

    The exact subject is the durable issue key. Ignore substring/body matches;
    reject forged or malformed assignments instead of guessing. Existing
    historical duplicates are retained, never repaired by rewriting history.
    """
    if type(issue) is not int or issue < 1:
        raise PatchAllocationError("positive GitHub issue number required")
    if not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", remote_sha):
        raise PatchAllocationError("full fetched remote SHA required")
    suffix = f" for issue #{issue} {MARKER}"
    subject = re.compile(r"chore\(version\): PATCH(?: (\d+\.\d+\.\d+))?"
                         + re.escape(suffix))
    # Shallow history cannot establish that an issue was never assigned.
    if run(root, "rev-parse", "--is-shallow-repository") != "false":
        raise PatchAllocationError("complete remote history required; fetch --unshallow")
    matches = run(root, "log", "--reverse", "--topo-order", "--format=%H%x09%s",
                  "--fixed-strings", f"--grep={suffix}", remote_sha, "--")
    for line in matches.splitlines():
        sha, sep, title = line.partition("\t")
        match = subject.fullmatch(title) if sep else None
        if match is None:
            # Unrelated commit bodies are not assignments. A malformed subject
            # claiming this issue must not permit a second version allocation.
            if title.startswith("chore(version): PATCH") and title.endswith(suffix):
                raise PatchAllocationError("malformed published assignment subject")
            continue
        parents = run(root, "rev-list", "--parents", "-n", "1", sha).split()
        if len(parents) != 2:
            raise PatchAllocationError("published assignment is not a single-parent commit")
        if run(root, "diff-tree", "--no-commit-id", "--name-only", "-r", sha) != VERSION_PATH:
            raise PatchAllocationError("published assignment changed non-version files")
        before = run(root, "show", parents[1] + ":" + VERSION_PATH)
        after = run(root, "show", sha + ":" + VERSION_PATH)
        if after != patch_source(before):
            raise PatchAllocationError("published assignment is not an exact one-step patch")
        if match[1] is not None and match[1] != ".".join(map(str, parsed(after))):
            raise PatchAllocationError("published assignment subject/version mismatch")
        return sha
    return None


def assign_private_patch(root: Path, remote_sha: str, issue: int | None = None) -> str | None:
    """Append exactly one version-only commit to this pending shipment.

    Caller fetched remote and rebased all pending code before invoking. If a
    developer already made a valid SemVer bump, do not mint a second number.
    The final non-force push is the atomic CAS/fencing operation on develop.
    """
    if issue is not None and (type(issue) is not int or issue < 1):
        raise PatchAllocationError("positive GitHub issue number required")
    if run(root, "status", "--porcelain"):
        raise PatchAllocationError("dirty worktree; cannot safely allocate a patch")
    remote = parsed(run(root, "show", remote_sha + ":" + VERSION_PATH))
    local_source = (root / VERSION_PATH).read_text(encoding="utf-8")
    local = parsed(local_source)
    existing = published_assignment(root, remote_sha, issue) if issue is not None else None
    if existing:
        if local != remote:
            raise PatchAllocationError(
                f"issue #{issue} already assigned at {existing[:12]}; "
                "preserve code and remove the unpublished extra version change")
        return None
    if is_generated_head(root):
        raise PatchAllocationError("generated patch already present; recover before rebasing")
    if local != remote:
        if (local == (remote[0], remote[1], remote[2] + 1)
                or local == (remote[0], remote[1] + 1, 0)
                or local == (remote[0] + 1, 0, 0)):
            return None  # Existing explicit bump; do not double-assign.
        raise PatchAllocationError(f"version mismatch: remote {remote}, local {local}")
    (root / VERSION_PATH).write_text(patch_source(local_source), encoding="utf-8")
    try:
        run(root, "add", "--", VERSION_PATH)
        subject = (f"chore(version): PATCH for issue #{issue}" if issue is not None
                   else "chore(version): advance shipment PATCH")
        commit_version_only(root, f"{subject} {MARKER}")
    except BaseException:
        # Leave all code commits intact and restore only our generated file.
        run(root, "restore", "--source=HEAD", "--staged", "--worktree", "--", VERSION_PATH)
        raise
    return run(root, "rev-parse", "HEAD")
