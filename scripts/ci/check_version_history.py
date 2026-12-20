#!/usr/bin/env python3
"""Fail-closed version-history guard for direct multi-agent pushes to develop.

Check every commit in a push, including commits earlier than the pushed HEAD:
    python3 scripts/ci/check_version_history.py --before <old> --after <new>

The guard is read-only. It never assigns a version, rewrites history, promotes
main, launches the app, or contacts receivers.  It verifies first-parent
transitions; merge commits may not silently replace the inherited version.
New ticket PATCH assignments must be unique across all reachable history.
"""
from __future__ import annotations

import argparse
import ast
from pathlib import Path
import re
import subprocess
import sys

VERSION_FILE = "src/version.py"
ZERO = "0" * 40
RECOVERY_SUBJECT = "chore(version): recover published PATCH high-water [sc-auto-patch]"
# Incident #4725: two immutable merges already published before the required
# identity check completed. They remain errors until an exact recovery merge
# restores the high-water. No other historical or future regression is waived.
INCIDENT_DEVELOP = "26b5167f090bf885b84dd5866d56788f6f14bfc2"
# These two later branch merges propagated the same already-published
# regression into tickets based on 738. Their parents and version blobs
# were checked in #4742. They are not additional permitted transitions.
INCIDENT_MERGES = frozenset({
    INCIDENT_DEVELOP,
    "a8baf5b0f2a644edff7b5f326bee210f4c47ee7b",
    "8ea23f76e384a6c02f556a6c852fcc5c90ec6850",
    "37048cc5b41a5adc44e373a0484bf9cf5ac366e6",
})
INCIDENT_PEAK = (2, 6, 738)
INCIDENT_LOW = (2, 6, 729)
_SHA = re.compile(r"[a-fA-F0-9]{40,64}\Z")


class VersionHistoryError(ValueError):
    """An invalid or unsafe release-number transition."""


# Parsed version of a version-file blob, by blob object name. A blob name is the
# hash of its content, so the parse result can never change. Without this the
# long-running coordinator re-parsed every historical version file (one distinct
# blob per PATCH, thousands of AST parses) twice per candidate and again on every
# sweep: over 99% of a pass, growing with each merge (#5551). In-process only, so
# every value was parsed here from an object this process read; object existence
# and type are still re-checked against the repository on every call.
_BLOB_VERSION_LIMIT = 50000
_blob_versions: dict[str, tuple[int, int, int]] = {}


def batch_version_sources(revisions: list[str], cwd: Path | None = None) -> list[str | None]:
    """Read immutable version files in bounded Git batches, preserving order."""
    if not revisions:
        return []
    if any(not _SHA.fullmatch(revision) for revision in revisions):
        raise VersionHistoryError("invalid version-history revision")
    sources: list[str | None] = []
    for offset in range(0, len(revisions), 128):
        batch = revisions[offset:offset + 128]
        queries = [f"{revision}:{VERSION_FILE}" for revision in batch]
        try:
            proc = subprocess.run(
                ["git", "cat-file", "--batch"],
                cwd=cwd,
                input=("\n".join(queries) + "\n").encode("ascii"),
                capture_output=True, timeout=45, check=False,
            )
            data = proc.stdout
            if proc.returncode or len(data) > 17 * 1024 * 1024:
                raise VersionHistoryError("version-history batch read failed")
            cursor = 0
            for query in queries:
                newline = data.find(b"\n", cursor)
                if newline < 0:
                    raise VersionHistoryError("incomplete version-history batch header")
                header = data[cursor:newline].decode("ascii")
                cursor = newline + 1
                if header == query + " missing":
                    sources.append(None)
                    continue
                fields = header.split()
                if len(fields) != 3:
                    raise VersionHistoryError("invalid version-history batch header")
                name, kind, size_text = fields
                size = int(size_text)
                stop = cursor + size
                if (len(name) not in (40, 64) or not _SHA.fullmatch(name)
                        or kind != "blob" or not 0 <= size <= 131072
                        or data[stop:stop + 1] != b"\n"):
                    raise VersionHistoryError("invalid version-history batch blob")
                sources.append(data[cursor:stop].decode("utf-8").strip())
                cursor = stop + 1
            if cursor != len(data):
                raise VersionHistoryError("unexpected version-history batch output")
        except (OSError, UnicodeError, ValueError, subprocess.SubprocessError) as exc:
            if isinstance(exc, VersionHistoryError):
                raise
            raise VersionHistoryError("cannot read version-history batch") from exc
    return sources


def parse_version(source: str) -> tuple[int, int, int]:
    """Read exactly one literal assignment per component, without executing code."""
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError) as exc:
        raise VersionHistoryError("invalid version.py syntax") from exc
    parts: dict[str, int] = {}
    canonical_names = {"MAJOR", "MINOR", "PATCH"}
    # Record the *specific* permitted target nodes, then inspect the entire
    # AST for any other write. Otherwise PATCH += 1, a nested assignment,
    # or a walrus binding silently changes runtime SemVer without changing
    # the number recorded by this history guard.
    permitted: set[int] = set()
    for node in tree.body:
        if not isinstance(node, ast.Assign) or len(node.targets) != 1:
            continue
        target = node.targets[0]
        if not isinstance(target, ast.Name) or target.id not in canonical_names:
            continue
        if target.id in parts or not isinstance(node.value, ast.Constant):
            raise VersionHistoryError("duplicate or non-literal version component")
        value = node.value.value
        if type(value) is not int or not 0 <= value <= 2_147_483_647:
            raise VersionHistoryError("version components must be non-negative bounded integers")
        parts[target.id] = value
        permitted.add(id(target))
    if set(parts) != canonical_names:
        raise VersionHistoryError("version components missing")
    for node in ast.walk(tree):
        if (isinstance(node, ast.Name) and node.id in canonical_names
                and isinstance(node.ctx, (ast.Store, ast.Del))
                and id(node) not in permitted):
            raise VersionHistoryError(f"unexpected secondary write to {node.id}")
    # Function/class/import definitions can also rebind a canonical module
    # attribute without generating an ast.Name(Store) node.
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            if node.name in canonical_names:
                raise VersionHistoryError(f"unexpected shadow definition of {node.name}")
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            for alias in node.names:
                bound = alias.asname or alias.name.split(".", 1)[0]
                if bound in canonical_names:
                    raise VersionHistoryError(f"unexpected imported binding {bound}")
    return parts["MAJOR"], parts["MINOR"], parts["PATCH"]


def _current_and_peak(base: str) -> tuple[tuple[int, int, int], tuple[int, int, int]]:
    """Current and highest published SemVer, including versions lost by an invalid merge.

    Inspect the first-parent version-changing revisions, not private branches.
    Batch object reads so thousands of allocations cost one process per chunk.
    """
    if not _SHA.fullmatch(base) or git("rev-parse", "--is-shallow-repository") != "false":
        raise VersionHistoryError("complete immutable history required for PATCH high-water")
    rows = (git("log", "--first-parent", "--full-history", "--format=%H",
                base, "--", VERSION_FILE) or "").splitlines()
    if not rows or len(rows) > 50000 or any(not _SHA.fullmatch(row) for row in rows):
        raise VersionHistoryError("invalid first-parent version history")
    blobs = set()
    # Metadata-only responses are bounded even for SHA-256 repositories:
    # a missing-path row is at most 88 bytes, so 2048 rows fit in 256 KiB.
    # Only metadata is returned; keep the larger batch explicitly bounded.
    for offset in range(0, len(rows), 2048):
        batch = rows[offset:offset + 2048]
        # Path-limited history includes deletion commits. Resolve each
        # immutable tree entry independently without losing the whole batch
        # when an older commit genuinely has no canonical version file.
        queries = [f"{rev}:{VERSION_FILE}" for rev in batch]
        try:
            proc = subprocess.run(
                ["git", "cat-file", "--batch-check=%(objectname) %(objecttype)"],
                input=("\n".join(queries) + "\n").encode("ascii"),
                capture_output=True, timeout=45, check=False)
            if proc.returncode or len(proc.stdout) > 262144:
                raise VersionHistoryError("published version object lookup failed")
            found = proc.stdout.decode("ascii").splitlines()
        except (OSError, ValueError, UnicodeError, subprocess.SubprocessError) as exc:
            raise VersionHistoryError("cannot resolve published version history") from exc
        if len(found) != len(batch):
            raise VersionHistoryError("incomplete published version history")
        for rev, query, row in zip(batch, queries, found):
            if row == query + " missing":
                # A missing blob object is not the same as a missing path.
                # ls-tree must confirm absence; any referenced object fails.
                if git("ls-tree", rev, "--", VERSION_FILE) != "":
                    raise VersionHistoryError("published version object is missing")
                continue
            blob, sep, kind = row.partition(" ")
            if not sep or kind != "blob" or not _SHA.fullmatch(blob):
                raise VersionHistoryError("invalid published version object")
            blobs.add(blob)
    if not blobs:
        raise VersionHistoryError("no published version history")
    current = peak = revision_version(base)
    known = [_blob_versions[blob] for blob in blobs if blob in _blob_versions]
    if known:
        peak = max(peak, max(known))
    ordered = sorted(blob for blob in blobs if blob not in _blob_versions)
    parsed: dict[str, tuple[int, int, int]] = {}
    for offset in range(0, len(ordered), 128):
        batch = ordered[offset:offset + 128]
        try:
            proc = subprocess.run(["git", "cat-file", "--batch"],
                                  input=("\n".join(batch) + "\n").encode("ascii"),
                                  capture_output=True, timeout=45, check=False)
            if proc.returncode or len(proc.stdout) > 16 * 1024 * 1024:
                raise VersionHistoryError("published version blob read failed")
            cursor = 0
            for blob in batch:
                end = proc.stdout.index(b"\n", cursor)
                name, kind, size_text = proc.stdout[cursor:end].decode("ascii").split()
                size = int(size_text)
                start, stop = end + 1, end + 1 + size
                if (name != blob or kind != "blob" or not 0 < size <= 131072
                        or proc.stdout[stop:stop + 1] != b"\n"):
                    raise VersionHistoryError("invalid published version blob")
                parsed[blob] = parse_version(proc.stdout[start:stop].decode("utf-8"))
                peak = max(peak, parsed[blob])
                cursor = stop + 1
            if cursor != len(proc.stdout):
                raise VersionHistoryError("unexpected version blob output")
        except (OSError, ValueError, UnicodeError, subprocess.SubprocessError) as exc:
            raise VersionHistoryError("cannot establish published version high-water") from exc
    # Remember only after the whole history validated; a refused scan teaches nothing.
    if len(_blob_versions) + len(parsed) > _BLOB_VERSION_LIMIT:
        _blob_versions.clear()
    _blob_versions.update(parsed)
    return current, peak


def first_parent_peak(base: str) -> tuple[int, int, int]:
    """Highest published SemVer after a fresh complete history observation."""
    return _current_and_peak(base)[1]


def recovery_version(base: str) -> tuple[int, int, int] | None:
    """A recovery may skip reused PATCH numbers, never a MAJOR or MINOR."""
    current, peak = _current_and_peak(base)
    if peak == current:
        return None
    if peak[:2] != current[:2] or peak[2] >= 2_147_483_647:
        raise VersionHistoryError("owner release decision required for cross-line/overflow recovery")
    return peak[0], peak[1], peak[2] + 1


def validate_recovery(commit: str, parent: str) -> tuple[int, int, int]:
    from ship_patch import shipment_source
    expected = recovery_version(parent)
    before = git("show", f"{parent}:{VERSION_FILE}")
    actual = git("show", f"{commit}:{VERSION_FILE}")
    if (expected is None or before is None or actual is None
            or git("rev-list", "--parents", "-n", "1", commit) != f"{commit} {parent}"
            or git("diff", "--name-only", parent, commit) != VERSION_FILE
            or git("show", "-s", "--format=%s", commit) != RECOVERY_SUBJECT
            or actual != shipment_source(before, parent, patch_floor=expected[2] - 1).strip()):
        raise VersionHistoryError("not an exact high-water recovery allocation")
    return expected


def recovered_incident_span(tip: str) -> frozenset[str]:
    """Return the invalid published identities only after exact recovery.

    Preserve the immutable incident and refuse any additional regression.
    A newer version alone is not evidence of a valid recovery transaction.
    """
    if git("merge-base", "--is-ancestor", INCIDENT_DEVELOP, tip, missing_ok=True) is None:
        return frozenset()
    rows = (git("log", "--first-parent", "--reverse", "--format=%H%x09%P",
                f"{INCIDENT_DEVELOP}..{tip}") or "").splitlines()
    parsed_rows = []
    previous = INCIDENT_DEVELOP
    for row in rows:
        commit, sep, parent_text = row.partition("\t")
        parents = parent_text.split()
        if not sep or not _SHA.fullmatch(commit) or not parents or parents[0] != previous:
            raise VersionHistoryError("incident recovery is not on first-parent history")
        parsed_rows.append((commit, parents))
        previous = commit

    revisions = [INCIDENT_DEVELOP, *(commit for commit, _parents in parsed_rows)]
    sources = batch_version_sources(revisions)
    if any(source is None for source in sources):
        raise VersionHistoryError("incident recovery version source is missing")
    versions = {revision: parse_version(source) for revision, source in zip(revisions, sources)
                if source is not None}
    if versions[INCIDENT_DEVELOP] != INCIDENT_LOW:
        raise VersionHistoryError("recorded incident identity mismatch")

    second_parents = sorted({parents[1] for _commit, parents in parsed_rows if len(parents) == 2})
    second_parent_subjects: dict[str, str] = {}
    for offset in range(0, len(second_parents), 128):
        batch = second_parents[offset:offset + 128]
        subject_rows = git("log", "--no-walk", "--format=%H%x09%s", *batch) or ""
        for subject_row in subject_rows.splitlines():
            revision, sep, subject = subject_row.partition("\t")
            if not sep or not _SHA.fullmatch(revision) or revision in second_parent_subjects:
                raise VersionHistoryError("invalid incident recovery parent metadata")
            second_parent_subjects[revision] = subject
    if set(second_parent_subjects) != set(second_parents):
        raise VersionHistoryError("incomplete incident recovery parent metadata")

    affected = {INCIDENT_DEVELOP}
    previous_version = versions[INCIDENT_DEVELOP]
    for commit, parents in parsed_rows:
        current = versions[commit]
        if (len(parents) == 2
                and second_parent_subjects[parents[1]] == RECOVERY_SUBJECT):
            check_integrated_tip(commit)
            if current <= INCIDENT_PEAK or versions[tip] < current:
                raise VersionHistoryError("incident high-water not restored")
            return frozenset(affected)
        if not previous_version <= current <= INCIDENT_PEAK:
            raise VersionHistoryError("unreviewed version transition during recovery")
        affected.add(commit)
        previous_version = current
    return frozenset()


def valid_transition(before: tuple[int, int, int], after: tuple[int, int, int]) -> bool:
    major, minor, patch = before
    return after in ((major, minor, patch), (major, minor, patch + 1),
                     (major, minor + 1, 0), (major + 1, 0, 0))


def git(*args: str, missing_ok: bool = False) -> str | None:
    proc = subprocess.run(["git", *args], capture_output=True, text=True, check=False)
    if proc.returncode:
        if missing_ok:
            return None
        raise VersionHistoryError(f"git {' '.join(args)} failed: {proc.stderr.strip()[:240]}")
    return proc.stdout.strip()


def revision_version(rev: str) -> tuple[int, int, int]:
    source = git("show", f"{rev}:{VERSION_FILE}")
    assert source is not None
    return parse_version(source)


_PATCH_SUBJECT = re.compile(
    r"chore\(version\): PATCH(?: ([0-9]+\.[0-9]+\.[0-9]+))?"
    r" for issue #([1-9][0-9]*)(?: \[sc-auto-patch\])?"
)
_PATCH_LINE = re.compile(r"^(PATCH[ \t]*=[ \t]*)[0-9]+([ \t]*)$", re.MULTILINE)


def patch_attribution(subject: str, *, strict: bool = True) -> tuple[str, str | None] | None:
    """Recognise native, connector and numbered historical assignment subjects."""
    match = _PATCH_SUBJECT.fullmatch(subject)
    if match:
        return match[2], match[1]
    if strict and subject.startswith("chore(version): PATCH") and " for issue #" in subject:
        raise VersionHistoryError("malformed ticket PATCH attribution")
    return None


def prior_assignments(roots: list[str]) -> dict[str, str]:
    """Reserve existing ticket IDs, including immutable historical duplicates."""
    if git("rev-parse", "--is-shallow-repository") != "false":
        raise VersionHistoryError("complete history required for ticket PATCH attribution")
    if not roots:
        return {}
    rows = git("log", "--format=%H%x09%s", "--fixed-strings",
               "--grep=chore(version): PATCH", *roots, "--") or ""
    seen: dict[str, str] = {}
    for row in rows.splitlines():
        sha, sep, subject = row.partition("\t")
        if not sep or not _SHA.fullmatch(sha):
            raise VersionHistoryError("incomplete ticket PATCH history")
        assignment = patch_attribution(subject, strict=False)
        if assignment:
            seen.setdefault(assignment[0], sha)
    return seen


def check_assignment(commit: str, parents: list[str], issue: str,
                     declared: str | None, seen: dict[str, str]) -> None:
    if issue in seen:
        raise VersionHistoryError(
            f"{commit[:12]} duplicate PATCH attribution for issue #{issue}; "
            f"already assigned at {seen[issue][:12]}")
    if len(parents) != 1:
        raise VersionHistoryError("ticket PATCH must have exactly one parent")
    parent = parents[0]
    changed = git("diff-tree", "--no-commit-id", "--name-only", "-r", commit)
    if changed != VERSION_FILE:
        raise VersionHistoryError("ticket PATCH must change only version.py")
    old = git("show", f"{parent}:{VERSION_FILE}")
    new = git("show", f"{commit}:{VERSION_FILE}")
    assert old is not None and new is not None
    major, minor, patch = parse_version(old)
    actual = parse_version(new)
    expected = _PATCH_LINE.sub(
        lambda m: m[1] + str(patch + 1) + m[2], old, count=1)
    if actual != (major, minor, patch + 1) or new != expected:
        raise VersionHistoryError("ticket PATCH must be an exact one-step version edit")
    if declared is not None and declared != ".".join(map(str, actual)):
        raise VersionHistoryError("ticket PATCH subject/version mismatch")
    seen[issue] = commit


def check_range(before: str, after: str) -> int:
    if not _SHA.fullmatch(after) or not _SHA.fullmatch(before):
        raise VersionHistoryError("refs must be full Git SHAs")
    if before == ZERO:
        # Initial branch creation: inspect only the tip and its parents.
        raw = git("log", "-1", "--format=%H%x09%P%x09%s%x09END", after)
    else:
        git("merge-base", "--is-ancestor", before, after)
        raw = git("log", "--reverse", "--topo-order",
                  "--format=%H%x09%P%x09%s%x09END", f"{before}..{after}")
    checked = 0
    incident_seen = False
    seen: dict[str, str] | None = None
    records: list[tuple[str, list[str], str]] = []
    revisions: dict[str, str] = {}
    for row in (raw or "").splitlines():
        fields = row.removesuffix("\tEND").split("\t", 2)
        if not row.endswith("\tEND") or len(fields) != 3:
            raise VersionHistoryError("incomplete commit metadata")
        commit, parent_text, subject = fields
        parents = parent_text.split()
        if not _SHA.fullmatch(commit) or any(not _SHA.fullmatch(p) for p in parents):
            raise VersionHistoryError("invalid commit metadata")
        records.append((commit, parents, subject))
        for rev in (commit, *parents):
            revisions.setdefault(rev, "")

    # Resolve in bounded batches to avoid OS command-line limits. A missing
    # path or malformed response is never treated as an unchanged version.
    keys = list(revisions)
    for offset in range(0, len(keys), 100):
        batch = keys[offset:offset + 100]
        raw_blobs = git("rev-parse", *(f"{rev}:{VERSION_FILE}" for rev in batch))
        blobs = (raw_blobs or "").splitlines()
        if len(blobs) != len(batch) or any(not _SHA.fullmatch(b) for b in blobs):
            raise VersionHistoryError("incomplete version blob resolution")
        revisions.update(zip(batch, blobs))

    versions: dict[str, tuple[int, int, int]] = {}

    def version(rev: str) -> tuple[int, int, int]:
        blob = revisions[rev]
        if blob not in versions:
            source = git("cat-file", "blob", blob)
            if source is None:
                raise VersionHistoryError("missing version blob")
            versions[blob] = parse_version(source)
        return versions[blob]

    for commit, parents, subject in records:
        assignment = patch_attribution(subject)
        if assignment:
            if seen is None:
                seen = prior_assignments(parents if before == ZERO else [before])
            check_assignment(commit, parents, *assignment, seen)
        if not parents:
            version(commit)
            checked += 1
            continue
        previous, current = version(parents[0]), version(commit)
        if len(parents) == 1:
            if subject == RECOVERY_SUBJECT:
                if validate_recovery(commit, parents[0]) != current:
                    raise VersionHistoryError("incorrect recovery release version")
            elif not valid_transition(previous, current):
                raise VersionHistoryError(
                    f"{commit[:12]} changes {previous} -> {current}; "
                    "only unchanged, +1 PATCH, +1 MINOR (reset PATCH), "
                    "or +1 MAJOR (reset MINOR/PATCH) are permitted"
                )
        else:
            # A merge reconciles two lines, so it carries forward the highest
            # version already present in any parent. The first-parent +1 rule
            # does not apply, because a legitimate "merge develop" adopts
            # develop's newer version; but a merge must still not invent a
            # number or discard the newest one.
            highest = max(version(parent) for parent in parents)
            if current != highest:
                if (commit in INCIDENT_MERGES and current == INCIDENT_LOW
                        and highest == INCIDENT_PEAK):
                    incident_seen = True
                else:
                    raise VersionHistoryError(
                        f"{commit[:12]} merge resolves to {current} but the highest "
                        f"merged version is {highest}"
                    )
        checked += 1
    if incident_seen:
        if not recovered_incident_span(after):
            raise VersionHistoryError("known PATCH regression #4725 remains unrecovered")
        print("Recorded immutable PATCH regression #4725; exact high-water recovery verified",
              file=sys.stderr)
    return checked


def check_integrated_tip(tip: str) -> None:
    """A deployable develop tip must advance its first-parent version.

    Do not apply this to private source commits or historical pre-policy
    integrations. The existing range guard still checks their transitions.
    """
    if not _SHA.fullmatch(tip):
        raise VersionHistoryError("integrated tip must be a full Git SHA")
    raw = git("rev-list", "--parents", "-n", "1", tip)
    parents = (raw or "").split()
    if not parents or parents[0] != tip or len(parents) not in (2, 3):
        raise VersionHistoryError("expected an integrated commit with one or two parents")
    if any(not _SHA.fullmatch(sha) for sha in parents):
        raise VersionHistoryError("invalid integrated commit metadata")
    base = parents[1]
    old, new = revision_version(base), revision_version(tip)
    if len(parents) == 3 and new == (old[0], old[1] + 1, 1):
        # Post-merge diagnostics only; no PR admission or authority is granted.
        from release_reconciliation import ReconciliationError, verify_integrated_structure
        try:
            verify_integrated_structure(Path.cwd(), base, tip, parse_version=parse_version)
        except (ReconciliationError, ValueError) as exc:
            raise VersionHistoryError("integrated MINOR reconciliation refused: " + str(exc)) from exc
    elif new <= old or not valid_transition(old, new):
        # The existing exception is a separately verified, source-bound recovery
        # allocation that jumps over already-published/reused PATCH numbers.
        if (len(parents) != 3
                or git("show", "-s", "--format=%s", parents[2]) != RECOVERY_SUBJECT
                or recovery_version(base) != new
                or git("rev-parse", parents[2] + "^^1") != base
                or git("show", f"{parents[2]}^:{VERSION_FILE}") != git("show", f"{base}:{VERSION_FILE}")
                or validate_recovery(parents[2], git("rev-parse", parents[2] + "^")) != new):
            raise VersionHistoryError(f"integrated tip must advance exactly one release: {old} -> {new}")
    # A merge from the source-bound PR must not discard or edit its version.
    if len(parents) == 3:
        if git("rev-parse", f"{tip}:{VERSION_FILE}") != git(
                "rev-parse", f"{parents[2]}:{VERSION_FILE}"):
            raise VersionHistoryError("integrated version differs from the PR version")
    try:
        stamps = [int(git("show", "-s", "--format=%ct", sha) or "") for sha in parents]
    except ValueError as exc:
        raise VersionHistoryError("invalid integrated committer timestamp") from exc
    if stamps[0] < max(stamps[1:]):
        raise VersionHistoryError("integrated committer timestamp regressed")


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--before", required=True)
    p.add_argument("--after", required=True)
    p.add_argument("--integrated-tip", action="store_true", help="require a fresh release at the integrated develop tip")
    args = p.parse_args(argv)
    try:
        checked = check_range(args.before, args.after)
        if args.integrated_tip:
            check_integrated_tip(args.after)
    except VersionHistoryError as exc:
        print(f"VERSION HISTORY INVALID: {exc}", file=sys.stderr)
        return 1
    print(f"version history OK: {checked} commit(s) inspected")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
