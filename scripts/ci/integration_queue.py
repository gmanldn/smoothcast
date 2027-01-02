#!/usr/bin/env python3
"""Single-writer, opt-in SmoothCast ticket integration. Never executes PR code."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import random
import socket
import subprocess
import sys
import review_handoff
import tempfile
import time
import uuid

import conflict_resolver
import dependabot_adopt
import stuck_prs
import promotion_boundary
import visual_approval
import hold_ledger
from check_pr_identity import InvalidTestSource, RETIREMENT_ENV, TestRemoval, validate
from check_version_history import RECOVERY_SUBJECT, parse_version, recovery_version, validate_recovery, VersionHistoryError
from tmp_clean import disk_hint
from temp_base import configured_temp
from ship_patch import MARKER, VERSION_PATH, PatchAllocationError, shipment_source

REPO = "gmanldn/smoothcast"
LABEL = "sc-integration-ready"
SUBJECT = f"chore(version): advance shipment PATCH {MARKER}"
SHA = re.compile(r"[0-9a-f]{40}")
BRANCH = re.compile(r"sc/issue-[1-9][0-9]*-[a-zA-Z0-9._-]+")
FIELDS = "number,headRefName,headRefOid,baseRefName,isCrossRepository,isDraft,state,labels,autoMergeRequest,body"


LEASE_REF = "refs/sc-integration/lease"
LEASE_TTL = 120          # seconds a silent holder keeps the lease
LEASE_REUSE_MARGIN = 90  # two 45-second remote command budgets; includes clock-skew margin
EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"
MIN_AVAILABLE_MIB = 768  # below this free memory the sweep is skipped, not started
MAX_LOAD_PER_CPU = 3.0  # #5535: 1.5 stood the queue down whenever a few agents ran tests
# The queue only moves git objects and calls gh, so a busy or memory-tight host must not starve
# it forever (a host at load 40 never merged anything). After this many seconds of CPU *or*
# memory stand-down the gate opens and stays open until the queue is empty, so a backlog drains
# instead of merging one ticket per cap. A single calm sample does not re-arm the cap: only calm
# lasting PRESSURE_CLEAR_GRACE does, which is what keeps the cap reachable on a host whose load
# oscillates across the threshold. The temp-disk gate is never bypassed: publishing needs the
# space, and a full disk is a durability problem rather than a transient busy host.
PRESSURE_STARVATION_CAP = 120.0  # #5535: ten minutes held every ticket behind a busy host
# CPU load alone opens much sooner. On the coordinator host the load sat above the gate
# for hours, so the gate protected nothing and every re-arm (each service restart for a
# helper change) stopped the queue for the full cap: #5538 waited 9.5 minutes with its
# required check already green (#5551). Low memory keeps the longer cap above.
CPU_STARVATION_CAP = 60.0
PRESSURE_CLEAR_GRACE = 60.0
_pressure_since: list = [None]  # monotonic time the CPU/memory gate first stood down, or None
_clear_since: list = [None]     # monotonic time the host last looked calm, or None
MIN_FREE_DISK_MIB = 1024
BUSY_POLL, IDLE_POLL_MAX = 5, 25
# The one required check finishes about twenty seconds after publication. Checking
# it once and handing the head to the next sweep made the poll interval a whole
# pass (queue list, lease, PR view, fetch, prepare, audit), not BUSY_POLL: a median
# of 47 s between a passed check and the merge (#5536). The service instead waits
# here, bounded, and merges in the same pass. Every fence still runs after the wait.
IDENTITY_WAIT = 90.0   # longest in-place wait for the exact-head verdict; then pending as before
IDENTITY_POLL = 2.0   # first (fastest) re-check interval
# Poll fast while the verdict may be near, then widen: fewer REST calls per integrated PR
# for a small added latency (never more than the last step). The final step repeats.
IDENTITY_POLL_STEPS = (IDENTITY_POLL, IDENTITY_POLL, 3.0, 4.0, 5.0, 6.0)
IDENTITY_WORKFLOW = ".github/workflows/pr-identity.yml"
# Auth, uploads and room control. Its path filter skips only prose, and every allocated head
# changes src/version.py, so it always starts there. GitHub creates both runs from one push.
ROOM_WORKFLOW = ".github/workflows/portal-security.yml"
ROOM_START_LIMIT = 600.0  # a room run still missing this long after the identity run never started: hold
MERGE_SETTLE_TRIES = 3  # GitHub computes mergeability shortly after the check passes
MERGE_SETTLE_POLL = 2.0
# The PR API often still shows the old head for a few seconds after the push. Handing
# the head to the next sweep at that point skipped the in-place wait on 10 of 16
# allocations (#5551); the service polls the readback briefly instead.
PUBLISH_SETTLE_TRIES = 8
PUBLISH_SETTLE_POLL = 2.0


class Refused(RuntimeError):
    pass


class HandoffRefused(Refused):
    """An inadmissible initial PR observation, not a delivery attempt."""


class VisualApprovalRequired(HandoffRefused):
    """A protected visual delta requires independent operator approval."""


class StaleBase(Refused):
    """A confirmed develop advance: safe to re-fetch and allocate again."""


class LeaseLost(Refused):
    """Stop the entire sweep when coordinator ownership is uncertain."""


class RuntimeReload(Refused):
    """Stop the service before a ticket uses outdated integration helpers."""


class MutationUncertain(Refused):
    """A remote write may have landed; stop the sweep and reobserve."""


class SourceRefused(Refused):
    """The PR's own commits make it unmergeable and only a push can change that (#10172).

    Unlike a transient refusal these must reach the PR: logged only on this host, the
    PR waited for ever with nothing on GitHub saying why.
    """


class Conflict(Refused):
    """develop and the ticket source change the same lines; the owner must rebase."""

    def __init__(self, paths):
        self.paths = sorted(set(paths))
        super().__init__("source conflicts with develop in: " + ", ".join(self.paths)[:200])


class EquivalentSource(Refused):
    """A nonempty exact source delta is already present in the current develop tree."""


class Unchanged(Refused):
    """A remembered conflict whose PR head and develop paths are both unchanged."""


# A real conflict is remembered per (PR head, develop blob of each conflicted path) in the
# coordinator's own state, so it is not retried every sweep (#3544: one PR was retried 190
# times in a day) and the owner is told once. A new head or a develop change to any of
# those paths invalidates it, so the next sweep after the owner pushes tries again.
CONFLICTS_NAME = "sc-integration-conflicts.json"
DUPLICATES_NAME = "sc-integration-duplicates.json"


_state_path: list = [None]  # set once by main(); None (tests, library use) disables the memo


def _conflicts_path():
    """The coordinator's own state file, resolved once at startup; None disables the memo."""
    return _state_path[0]


def resolve_state_path():
    try:
        _state_path[0] = Path(git("rev-parse", "--git-common-dir")).resolve() / CONFLICTS_NAME
    except Refused:
        _state_path[0] = None
    return _state_path[0]


def conflicts_load(path=None):
    path = path or _conflicts_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8")) if path else {}
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def conflicts_store(data, path=None):
    path = path or _conflicts_path()
    if path is None:
        return  # no state: every sweep simply retries, as before
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, indent=1, sort_keys=True), encoding="utf-8")
    os.replace(tmp, path)


def remember_duplicate(number, branch, head, base, *, path=None):
    """Persist advisory proof; only the serial coordinator writes this receipt."""
    if path is None:
        state = _conflicts_path()
        if state is None:
            return
        path = state.with_name(DUPLICATES_NAME)
    identity(head)
    identity(base)
    if type(number) is not int or number < 1 or not BRANCH.fullmatch(branch):
        raise Refused("invalid duplicate receipt identity")
    try:
        memo = conflicts_load(path) if not path.exists() or path.stat().st_size <= 1_000_000 else {}
        # Invalid historic records cannot consume the bounded receipt inventory.
        memo = {k: v for k, v in memo.items()
                if isinstance(v, dict) and type(v.get("observed")) is int}
        memo[str(number)] = {"branch": branch, "head": head, "base": base,
                             "observed": int(time.time())}
        memo = dict(sorted(memo.items(), key=lambda item: (item[1]["observed"], item[0]))[-1000:])
        conflicts_store(memo, path)
    except OSError as exc:
        print(f"PR #{number}: duplicate evidence not persisted ({type(exc).__name__})", flush=True)


def path_blobs(base, paths):
    """develop's blob id of each path at *base*; None where the path does not exist."""
    out = {}
    for path in paths:
        code, blob = git("rev-parse", "--verify", "-q", f"{base}:{path}", codes=(0, 1))
        out[path] = blob if code == 0 else None
    return out


_STAGE = re.compile(r"^(\d{6}) ([0-9a-f]{40}) ([123])\t(.+)$")


def _stages(output):
    """{path: {stage: (mode, blob)}} from the conflicted-file section of ``merge-tree``."""
    found = {}
    for line in output.splitlines():
        match = _STAGE.match(line)
        if match:
            found.setdefault(match[4], {})[int(match[3])] = (match[1], match[2])
    return found


def _blob_text(entry):
    return None if entry is None else git("cat-file", "blob", entry[1])


def _resolved_tree(tree, resolved):
    """Replace selected paths with exact (mode, blob) entries."""
    with tempfile.TemporaryDirectory() as tmp:
        env = {**os.environ, "GIT_INDEX_FILE": os.path.join(tmp, "index")}
        git("read-tree", tree, env=env)
        for path, (mode, blob) in sorted(resolved.items()):
            git("update-index", "--add", "--cacheinfo", f"{mode},{blob},{path}", env=env)
        return git("write-tree", env=env)


def merge_tree(base, source, *, version=None):
    """Object-only merge. Conflicts that need no judgement are resolved; the rest name their paths."""
    code, out = git("merge-tree", "--write-tree", "--no-messages", base, source, codes=(0, 1))
    lines = out.split()
    resolved = {VERSION_PATH: ("100644", version)} if version else {}
    if code == 1 and lines and SHA.fullmatch(lines[0]):
        stages = _stages(out)
        for path, entries in stages.items():
            if path in resolved:
                continue
            if 2 not in entries or 3 not in entries or entries[2][0] != entries[3][0]:
                continue  # deleted on one side, or the file mode changed: owner decides
            text = conflict_resolver.resolve(path, _blob_text(entries.get(1)), _blob_text(entries[2]), _blob_text(entries[3]))
            if text is not None:
                resolved[path] = (entries[2][0], git("hash-object", "-w", "--stdin", data=text))
        unresolved = sorted(set(stages) - set(resolved))
        if stages and not unresolved:
            return identity(_resolved_tree(lines[0], resolved))
        raise Conflict(unresolved or ["(unnamed path)"])
    if code or not lines:
        raise Refused(f"git merge-tree failed ({code}): {out[:240]}")
    return identity(_resolved_tree(lines[0], resolved) if resolved else lines[0])


def rebase_comment(number, branch, head, paths):
    files = "\n".join(f"- `{p}`" for p in paths)
    issue = branch.split("-")[1] if branch.startswith("sc/issue-") else "N"
    return (f"Integration conflict for PR #{number} at head `{head[:12]}`: develop changed the "
            f"same lines in\n{files}\n\nThe coordinator will not retry this head. In the ticket "
            "worktree (no rebase, no force-push):\n```\ngit fetch origin\n"
            f"python3 scripts/agent.py recover {issue}\n"
            "git merge origin/develop   # resolve, keep develop's src/version.py, git add, git commit\n"
            "python3 scripts/agent.py ship\n```\nThe next sweep picks up the new head. "
            "(GitHub's own CONFLICTING badge on a queued PR is expected noise; only this comment "
            "asks for a repair.)")


_advisory_deadline: ContextVar[float | None] = ContextVar("advisory_deadline", default=None)


_progress_fd = None
_progress_at = float("-inf")


def mark_progress():
    """Touch the exclusively held lock at most once per 10s from the serial lane."""
    global _progress_at
    if _progress_fd is None or _advisory_deadline.get() is not None:
        return
    now = time.monotonic()
    if now - _progress_at >= 10:
        try:
            os.utime(_progress_fd)
        except OSError:
            return
        _progress_at = now


def run(*args, env=None, data=None, codes=None):
    """stdout of a successful command; with *codes*, ``(returncode, stdout)`` for any of them."""
    mark_progress()
    deadline = _advisory_deadline.get()
    timeout = 45.0 if deadline is None else min(45.0, deadline - time.monotonic())
    if timeout <= 0:
        raise Refused("advisory lookahead budget exhausted")
    result = subprocess.run(args, input=data, text=True, capture_output=True,
                            env=env, timeout=timeout, check=False)
    if codes is not None and result.returncode in codes:
        return result.returncode, result.stdout.strip()
    if result.returncode:
        raise Refused(f"{args[0]} {args[1]} failed ({result.returncode}): "
                      + (result.stderr or result.stdout).strip()[:240])
    return result.stdout.strip()


def git(*args, **kwargs):
    return run("git", "-c", "core.hooksPath=/dev/null", *args, **kwargs)


def ancestor(a, b):
    result = subprocess.run(["git", "merge-base", "--is-ancestor", a, b],
                            capture_output=True, timeout=15, check=False)
    if result.returncode not in (0, 1):
        raise Refused("cannot establish Git ancestry")
    return result.returncode == 0


def identity(sha):
    if not isinstance(sha, str) or not SHA.fullmatch(sha):
        raise Refused("expected full immutable SHA")
    return sha


def commit_tree(tree, parents, message):
    dates = git("show", "-s", "--format=%ct", "--no-walk=unsorted", *parents).splitlines()
    if not parents or len(dates) != len(parents):
        raise Refused("incomplete parent timestamps")
    try:
        stamp = max(int(date) for date in dates)
    except ValueError as exc:
        raise Refused("invalid parent timestamp") from exc
    env = dict(os.environ, GIT_AUTHOR_NAME="SmoothCast integration",
               GIT_AUTHOR_EMAIL="integration@users.noreply.github.com",
               GIT_COMMITTER_NAME="SmoothCast integration",
               GIT_COMMITTER_EMAIL="integration@users.noreply.github.com",
               GIT_AUTHOR_DATE=f"@{stamp} +0000",
               GIT_COMMITTER_DATE=f"@{stamp} +0000")
    args = ["commit-tree", tree]
    for parent in parents:
        args.extend(("-p", parent))
    return identity(git(*args, "-m", message, env=env))


def version_blob(revision):
    """Exact canonical regular-file entry, or no eligible version blob."""
    entry = git("ls-tree", revision, "--", VERSION_PATH)
    match = re.fullmatch(r"100644 blob ([0-9a-f]{40})\tsrc/version\.py", entry)
    return match[1] if match else None


def published_allocation(commit):
    """Return the exact version blob of a valid source-bound PATCH."""
    parents = git("show", "-s", "--format=%P", commit).split()
    if (len(parents) != 1 or git("show", "-s", "--format=%s", commit) != SUBJECT
            or git("diff", "--name-only", parents[0], commit) != VERSION_PATH):
        return None
    old, new = version_blob(parents[0]), version_blob(commit)
    if not old or not new:
        return None
    try:
        original = subprocess.check_output(["git", "cat-file", "blob", old], text=True)
        expected = shipment_source(original, parents[0])
    except PatchAllocationError:
        return None
    return new if git("hash-object", "--stdin", data=expected) == new else None


def source_merge_base(base, source):
    """Resolve ancestry and reject generated metadata in one walk per check."""
    common = identity(git("merge-base", base, source))
    # If either input is an ancestor of the other, it is the unique best
    # merge base. This avoids two additional merge-base --is-ancestor calls.
    if common == source:
        raise SourceRefused("source is already integrated; no duplicate PATCH")
    paths = (VERSION_PATH, "CHANGELOG.md")
    # Full history is essential: a subsequent revert must not hide an edit.
    edits = git("log", "--full-history", "--no-merges", "--format=%H",
                f"{base}..{source}", "--", *paths).split()
    allocations = set()
    for commit in reversed(edits):
        blob = published_allocation(commit)
        if not blob:
            touched = git("show", "--name-only", "--format=", commit, "--", *paths).split()
            raise SourceRefused("source history changes generated metadata: version or changelog."
                                f" First offending commit: {commit[:12]} ({', '.join(touched)})."
                                " Neither a later commit restoring develop's copy nor merging develop clears this."
                                " Rebuild the branch from develop without editing src/version.py or CHANGELOG.md")
        tree = git("rev-parse", commit + "^{tree}")
        parent = git("rev-parse", commit + "^")
        if commit_tree(tree, [parent], SUBJECT) == commit:
            allocations.add(blob)
    # Also catch metadata introduced solely through a merge commit.
    changed = git("diff", "--name-only", common, source, "--", *paths).split()
    if changed == [VERSION_PATH] and allocations:
        stale, canonical = version_blob(source), version_blob(base)
        if (stale in allocations and canonical
                and parse_version(git("cat-file", "blob", stale)) <= parse_version(git("cat-file", "blob", canonical))):
            return common, canonical
    if changed:
        last = git("log", "-1", "--format=%H", source, "--", *changed)
        raise SourceRefused("source tree changes generated metadata: version or changelog."
                            f" {', '.join(changed)} differs from develop, last set by {last[:12]}."
                            " Merge a newer develop and take its copy inside that merge commit; a separate commit"
                            " restoring it is refused for good."
                            " Or rebuild the branch from develop without editing src/version.py or CHANGELOG.md")
    return common, None


_RAW_DELTA = re.compile(r":[0-7]{6} [0-7]{6} [0-9a-f]{40} [0-9a-f]{40} [AMD]")


def raw_delta(text):
    """Parse full-object, no-rename, NUL-separated Git changes; reject ambiguity."""
    if not text:
        return frozenset()
    fields = text.split("\0")
    if fields.pop() != "" or len(fields) % 2:
        return None
    rows, paths = set(), set()
    for index in range(0, len(fields), 2):
        metadata, path = fields[index:index + 2]
        if (not _RAW_DELTA.fullmatch(metadata) or not path or path in paths
                or path in (VERSION_PATH, "CHANGELOG.md")):
            return None
        paths.add(path)
        rows.add((metadata, path))
    return frozenset(rows)


def equivalent_source_delta(common, base, source):
    """Exact object-and-mode inclusion, not patch-id or historical ancestry."""
    if common in (base, source):
        return False
    args = ("diff", "--raw", "--no-abbrev", "--no-renames", "-z", "--no-ext-diff")
    source_rows = raw_delta(git(*args, common, source))
    # Develop legitimately contains coordinator-generated metadata. Exclude it
    # from this comparison; source metadata has already been independently refused.
    base_rows = raw_delta(git(*args, common, base, "--", ".",
                              ":(exclude)src/version.py", ":(exclude)CHANGELOG.md"))
    return bool(source_rows) and base_rows is not None and source_rows <= base_rows


def prepare(base, head, branch):
    """Return a validated candidate; preserve source commits, not stale metadata."""
    identity(base)
    identity(head)
    if not BRANCH.fullmatch(branch):
        raise Refused("not a managed ticket branch")
    source = head
    subject = git("show", "-s", "--format=%s", head)
    if subject in (SUBJECT, RECOVERY_SUBJECT):
        parents = git("show", "-s", "--format=%P", head).split()
        if len(parents) != 1:
            raise SourceRefused("allocation is not single-parent")
        source = parents[0]
        if subject == RECOVERY_SUBJECT:
            validate_recovery(head, source)
        elif (git("diff", "--name-only", source, head) != VERSION_PATH
                or git("show", f"{head}:{VERSION_PATH}") !=
                shipment_source(git("show", f"{source}:{VERSION_PATH}"), source).strip()):
            raise SourceRefused("not an exact generated allocation")
    common, version = source_merge_base(base, source)
    if common == base and version is None:
        rebased = source
    else:
        # Object-only merge preserves source ancestry and never checks out
        # candidate files. Git refuses real conflicts, including add/add.
        tree = merge_tree(base, source, version=version) if version else merge_tree(base, source)
        rebased = commit_tree(tree, [base, source], "chore(integration): merge current develop into source")
    # Trusted coordinator, final rebased source tree; never execute PR code.
    delta = visual_approval.protected_delta(git, base, rebased)
    denial = visual_approval.refusal(delta, os.environ.get(visual_approval.APPROVAL_ENV, ""))
    if denial:
        raise VisualApprovalRequired(denial)
    old = git("show", f"{base}:{VERSION_PATH}")
    try:
        recovery = recovery_version(base)
    except VersionHistoryError as exc:
        raise Refused(str(exc)) from exc
    # A recovery allocation must carry the published first-parent history,
    # even when a source branch acquired base through a secondary parent.
    if recovery is not None and source == rebased:
        if head != source and subject == RECOVERY_SUBJECT:
            validate(base, head, branch)
            return head
        rebased = commit_tree(git("rev-parse", source + "^{tree}"), [base, source],
                              "chore(integration): preserve develop high-water ancestry")
    if git("show", f"{rebased}:{VERSION_PATH}") != old:
        raise SourceRefused("source merge changed version metadata."
                            " Rebuild the branch from develop without editing src/version.py or CHANGELOG.md")
    if not git("diff", "--name-only", base, rebased):
        if equivalent_source_delta(common, base, source):
            raise EquivalentSource("exact nonempty source object delta already present; no duplicate PATCH")
        raise SourceRefused("source has no remaining change")
    # Reuse the exact current candidate without changing its check identity.
    if source == rebased and head != source:
        validate(base, head, branch)
        return head
    with tempfile.TemporaryDirectory(prefix="sc-integration-index-") as tmp:
        env = dict(os.environ, GIT_INDEX_FILE=str(Path(tmp) / "index"))
        git("read-tree", rebased, env=env)
        # Preserve the canonical trailing newline, which Git show's wrapper strips.
        original = subprocess.check_output(["git", "show", f"{rebased}:{VERSION_PATH}"], text=True)
        blob = git("hash-object", "-w", "--stdin",
                   data=shipment_source(original, rebased,
                                        patch_floor=recovery[2] - 1 if recovery else None))
        mode = git("ls-tree", rebased, "--", VERSION_PATH).split()[0]
        if mode != "100644":
            raise Refused("canonical version file is not a regular file")
        git("update-index", "--cacheinfo", f"{mode},{blob},{VERSION_PATH}", env=env)
        tree = identity(git("write-tree", env=env))
    candidate = commit_tree(tree, [rebased], RECOVERY_SUBJECT if recovery else SUBJECT)
    validate(base, candidate, branch)
    return candidate


def gh(*args):
    return run("gh", *args, "--repo", REPO)


def _json(text):
    """Parse gh output; malformed or empty output is a refusal, never a crash."""
    try:
        return json.loads(text)
    except (ValueError, TypeError) as exc:
        raise Refused("gh returned invalid JSON") from exc


def queue_numbers(payload):
    """Sorted unique positive PR numbers from a gh list payload; junk rows are skipped."""
    if not isinstance(payload, list):
        raise Refused("gh returned a non-list PR queue")
    numbers = {row["number"] for row in payload if isinstance(row, dict)
               and isinstance(row.get("number"), int)
               and not isinstance(row.get("number"), bool) and row["number"] > 0}
    return sorted(numbers)


def inspect(number):
    row = _json(gh("pr", "view", str(number), "--json", FIELDS))
    if not isinstance(row, dict):
        raise Refused("gh returned a non-object PR payload")
    labels = row.get("labels")
    names = {label["name"] for label in labels if isinstance(label, dict)
             and isinstance(label.get("name"), str)} if isinstance(labels, list) else set()
    branch = row.get("headRefName")
    if type(row.get("number")) is not int or row["number"] != number:
        raise Refused("PR identity does not match queue number")
    if row.get("state") != "OPEN":
        raise Refused("PR is not open")
    if row.get("baseRefName") != "develop":
        raise Refused("PR must target develop")
    if row.get("isCrossRepository") is not False:
        raise Refused("same-repository PR required")
    if row.get("isDraft") is not False:
        raise Refused("PR must be ready for review")
    if "autoMergeRequest" not in row:
        raise Refused("independent auto-merge state is unavailable")
    if row["autoMergeRequest"] is not None:
        raise Refused("disable independent auto-merge before handoff")
    if LABEL not in names:
        raise Refused(f"missing {LABEL} handoff label")
    if not isinstance(branch, str) or not BRANCH.fullmatch(branch):
        raise Refused("invalid ticket branch; expected sc/issue-<number>-<slug>")
    identity(row.get("headRefOid"))
    return row


def refresh():
    git("fetch", "--no-tags", "origin", "+refs/heads/develop:refs/remotes/origin/develop")
    return identity(git("rev-parse", "origin/develop"))


def refresh_ticket(branch, head):
    """Fetch both immutable inputs in one atomic ref transaction.

    Use an isolated ref, not FETCH_HEAD (which contains multiple entries).
    Never accept a ticket that moved since the authoritative PR observation.
    """
    if not BRANCH.fullmatch(branch):
        raise Refused("not a managed ticket branch")
    identity(head)
    ticket_ref = "refs/sc-integration/candidate"
    git("fetch", "--atomic", "--no-tags", "origin",
        "+refs/heads/develop:refs/remotes/origin/develop",
        f"+refs/heads/{branch}:{ticket_ref}")
    refs = git("rev-parse", ticket_ref, "refs/remotes/origin/develop").splitlines()
    if len(refs) != 2:
        raise Refused("incomplete atomic fetch readback")
    fetched_head, fetched_base = map(identity, refs)
    if fetched_head != head:
        raise Refused("ticket head changed during fetch")
    return fetched_base


def remote_base():
    """Read the remote tip without negotiating/downloading Git objects."""
    rows = git("ls-remote", "--exit-code", "--refs", "origin",
               "refs/heads/develop").splitlines()
    fields = rows[0].split() if len(rows) == 1 else []
    if len(fields) != 2 or fields[1] != "refs/heads/develop":
        raise Refused("cannot establish remote develop identity")
    return identity(fields[0])


def require_lease(holder):
    if not holder or not lease_acquire(holder):
        raise LeaseLost("integration lease unavailable; stop this sweep")


def identity_run_state(payload, candidate, workflow=IDENTITY_WORKFLOW):
    """Return pass, fail or pending for the latest exact-head run of *workflow*."""
    if not isinstance(payload, dict):
        return "pending"
    rows = payload.get("workflow_runs")
    total = payload.get("total_count")
    if not isinstance(rows, list) or type(total) is not int or total != len(rows):
        return "pending"  # incomplete or malformed evidence
    matches = []
    for row in rows:
        if not isinstance(row, dict):
            return "pending"
        if (row.get("path") == workflow
                and row.get("event") == "pull_request"
                and row.get("head_sha") == candidate):
            if type(row.get("id")) is not int or row["id"] <= 0:
                return "pending"
            matches.append(row)
    if not matches or len({row["id"] for row in matches}) != len(matches):
        return "pending"
    latest = max(matches, key=lambda row: row["id"])
    if latest.get("status") != "completed":
        return "pending"
    if latest.get("conclusion") == "success":
        return "pass"
    if latest.get("conclusion") in ("failure", "cancelled", "timed_out",
                                    "action_required", "stale", "startup_failure",
                                    "neutral", "skipped"):
        return "fail"
    return "pending"


def room_run_missing(payload, candidate, now):
    """True once the room workflow plainly never started for a head whose identity run exists."""
    rows = [row for row in payload["workflow_runs"]
            if row.get("event") == "pull_request" and row.get("head_sha") == candidate]
    if any(row.get("path") == ROOM_WORKFLOW for row in rows):
        return False
    try:
        created = min(datetime.strptime(row["created_at"], "%Y-%m-%dT%H:%M:%SZ").replace(
            tzinfo=timezone.utc).timestamp() for row in rows if row.get("path") == IDENTITY_WORKFLOW)
    except (KeyError, TypeError, ValueError, OverflowError):
        return False  # unknown age: keep waiting
    return now - created >= ROOM_START_LIMIT


def hosted_run_state(payload, candidate, now):
    """Both workflows that hold a merge, read from one answer: pass only when both passed."""
    states = [identity_run_state(payload, candidate, path) for path in (IDENTITY_WORKFLOW, ROOM_WORKFLOW)]
    if "fail" in states:
        return "fail"
    if states == ["pass", "pending"] and room_run_missing(payload, candidate, now):
        return "fail"  # held with a reason and retried later; never merged, never waited on for ever
    return "pass" if states == ["pass", "pass"] else "pending"


def hosted_identity_state(candidate):
    """The PR ruleset may be misconfigured; independently fence the hosted checks."""
    identity(candidate)
    try:
        payload = _json(run("gh", "api", f"repos/{REPO}/actions/runs?"
                            f"head_sha={candidate}&event=pull_request&per_page=100"))
        return hosted_run_state(payload, candidate, time.time())
    except (Refused, OSError, subprocess.SubprocessError):
        return "pending"


def terminal_check_result(rows):
    """Return terminal failures, [] for confirmed success, None for uncertainty."""
    if not isinstance(rows, list) or not rows:
        return None
    failed = []
    for row in rows:
        if not isinstance(row, dict):
            return None
        name, bucket = row.get("name"), row.get("bucket")
        if (not isinstance(name, str) or not name.strip()
                or bucket not in ("pass", "skipping", "fail", "cancel")):
            return None
        if bucket in ("fail", "cancel"):
            failed.append(" ".join(name.split())[:120])
    return failed


def terminal_check_failures(rows):
    """Compatibility: report only proven terminal failures."""
    return terminal_check_result(rows) or []


def required_check_result(number, candidate):
    """Exact-head terminal observation, not authority to merge."""
    try:
        if inspect(number)["headRefOid"] != candidate:
            return None
        # gh can return 1 for failed checks (or 0 with JSON output).
        result = subprocess.run(
            ["gh", "pr", "checks", str(number), "--required", "--json",
             "name,bucket", "--repo", REPO], capture_output=True, text=True,
            timeout=45, check=False)
        if result.returncode not in (0, 1) or result.stderr.strip():
            return None
        failed = terminal_check_result(_json(result.stdout))
        if failed is not None and (failed or result.returncode == 0) and inspect(number)["headRefOid"] == candidate:
            return failed
    except (Refused, ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError):
        pass
    return None


def required_check_failures(number, candidate):
    return required_check_result(number, candidate) or []


_heads = {}  # PR number -> head last inspected this process, so a refusal can be filed under it
_branches = {}  # PR number -> its ticket branch, for the recovery commands


def _holds_path():
    state = _conflicts_path()
    return state.with_name(hold_ledger.HOLDS_NAME) if state else None


def note_hold(number, reason, *, head=None, hosted=None, retirements=None, at_once=False):
    """File an author-only refusal (#8387); tell the PR owner once it keeps repeating.

    ``at_once`` tells at the first refusal: a verdict that only a push can change (#10172).
    """
    head, path = head or _heads.get(number), _holds_path()
    entry = (hold_ledger.record(path, number, head, reason, time.time(), hosted=hosted,
                                retirements=retirements, certain=at_once)
             if head else None)
    first = at_once and bool(entry) and not entry.get("notified")
    if not first and not hold_ledger.needs_owner(entry):
        return
    try:
        gh("pr", "comment", str(number), "--body", hold_ledger.owner_comment(number, entry, _branches.get(number, "")))
        hold_ledger.mark_notified(path, number, head)
    except (Refused, OSError, subprocess.SubprocessError) as exc:
        print(f"PR #{number}: owner notice not posted ({exc})", flush=True)


def hold_lifted(held, head, *, number=None):
    """True once something other than a push can change a held verdict; retry now."""
    if "approvals" in held:  # the owner reconfigured visual approval and restarted us (#9014)
        return held["approvals"] != os.environ.get(visual_approval.APPROVAL_ENV, "")
    if "retirements" in held:  # likewise an approved test retirement (#8387)
        return held["retirements"] != os.environ.get(RETIREMENT_ENV, "")
    # Missing/pending observations do not establish recovery. Non-identity
    # required checks must be re-read separately on the exact held head.
    hosted = held.get("hosted")
    if not isinstance(hosted, dict):
        return False
    if hosted.get("required") is True:
        return number is not None and required_check_result(number, head) == []
    return hosted_identity_state(head) == "pass"


def remembered_conflict(number, head, memo=None):
    """True while PR *number* at *head* still meets the same develop blobs that conflicted."""
    if memo is None and _conflicts_path() is None:
        return False
    memo = conflicts_load() if memo is None else memo
    entry = memo.get(str(number))
    if not isinstance(entry, dict) or entry.get("head") != head or not isinstance(entry.get("blobs"), dict):
        return False
    try:
        base = remote_base()  # cheap ls-remote: develop moving on other paths does not retry
        if git("rev-parse", "--verify", "-q", "origin/develop") != base:
            base = refresh()
    except Refused:
        return False
    return path_blobs(base, list(entry["blobs"])) == entry["blobs"]


def post_conflict_notice(number, branch, head, entry):
    """Retry an undelivered notice without repeating the expensive merge."""
    paths = entry.get("paths")
    if not isinstance(paths, list) or not paths or not all(isinstance(p, str) for p in paths):
        return False
    signature = ",".join(sorted(paths))
    commented = entry.get("commented")
    if not isinstance(commented, list):
        commented = []
    if signature in commented:
        return False
    try:
        gh("pr", "comment", str(number), "--body", rebase_comment(number, branch, head, paths))
    except (Refused, OSError, subprocess.SubprocessError) as exc:
        print(f"PR #{number}: conflict comment not posted ({exc})", flush=True)
        return False
    entry["commented"] = sorted({item for item in commented if isinstance(item, str)} | {signature})
    return True


def visual_approval_notice(number, head, reason, *, path=None):
    """Best-effort durable, exact-head notice; never grants approval. True when newly posted."""
    if path is None:
        state = _conflicts_path()
        if state is None:
            return False
        path = state.with_name("sc-integration-visual-approval-notices.json")
    memo = conflicts_load(path)
    key = str(number)
    notice = {"head": head, "reason": reason}
    if memo.get(key) == notice:
        return False
    body = (
        f"Integration paused for source head `{head}`: {reason}.\n\n"
        "The protected visual acceptance oracle cannot be changed by ordinary "
        "PR approval. Review the exact delta and use the independent coordinator "
        "approval procedure in docs/VISUAL_ACCEPTANCE.md. A comment or label "
        "does not grant approval. The PR remains queued for re-evaluation."
    )
    try:
        gh("pr", "comment", key, "--body", body)
        # Bounded inventory; entries for superseded heads are replaced.
        memo.pop(key, None)
        memo[key] = notice
        conflicts_store(dict(list(memo.items())[-256:]), path)
    except (Refused, OSError, subprocess.SubprocessError) as exc:
        print(f"PR #{number}: visual approval notice not recorded ({exc})", flush=True)
        return False
    return True


def tell_owner_approval_needed(number, head):
    """Raise a new approval wait at once, where the owner looks (#10026); best effort, once per head.

    The PR notice above is written with the owner's own token, so GitHub never notifies them of
    it, and the desktop notice used to wait two hours. Neither message grants approval.
    """
    command = f"python3 scripts/approve_visual.py {number}"
    try:
        stuck_prs.notify(f"SmoothCast PR #{number} needs your visual approval", command)
    except (OSError, subprocess.SubprocessError) as exc:
        print(f"PR #{number}: approval desktop notice not shown ({exc})", flush=True)
    ticket = re.match(r"sc/issue-([1-9][0-9]*)-", _branches.get(number, ""))
    if not ticket:
        return
    try:
        gh("issue", "comment", ticket[1], "--body",
           f"PR #{number} at `{head}` is waiting for the owner's visual approval, not for an agent: "
           f"it changes the protected visual acceptance files. Owner: `{command}`. "
           "Agents: do not adopt or redo this ticket for that reason alone.")
    except (Refused, OSError, subprocess.SubprocessError) as exc:
        print(f"PR #{number}: ticket approval notice not posted ({exc})", flush=True)


def retry_conflict_notice(number, branch, head):
    memo = conflicts_load()
    entry = memo.get(str(number))
    if isinstance(entry, dict) and entry.get("head") == head:
        if post_conflict_notice(number, branch, head, entry):
            conflicts_store(memo)


def remember_conflict(number, branch, head, base, paths, apply, memo_path=None):
    memo_path = memo_path or _conflicts_path()
    if memo_path is None:
        return  # without state a comment could not be deduplicated; keep the old retry behaviour
    memo = conflicts_load(memo_path)
    key = str(number)
    old = memo.get(key) if isinstance(memo.get(key), dict) else {}
    commented = old.get("commented", []) if old.get("head") == head else []
    since = old.get("since") if old.get("head") == head and old.get("since") else int(time.time())
    entry = {"head": head, "blobs": path_blobs(base, paths), "commented": commented,
             "since": since, "paths": sorted(paths)}
    if apply:
        post_conflict_notice(number, branch, head, entry)
    memo[key] = entry
    conflicts_store(memo, memo_path)


def exact_merge_readback(base, candidate, current):
    """A published ticket must be the exact reviewed merge, not just reachable.

    A later develop advance is allowed, provided the first publication after
    base was the expected two-parent merge with the entire certified tree.
    Any other reachable candidate is an integrity incident, not an ACK.
    """
    for sha in (base, candidate, current):
        identity(sha)
    if not ancestor(candidate, current):
        return False
    rows = git("rev-list", "--first-parent", "--reverse", "--parents",
               f"{base}..{current}").splitlines()
    first = rows[0].split() if rows else []
    if len(first) != 3 or first[1:] != [base, candidate] or not SHA.fullmatch(first[0]):
        raise MutationUncertain("published merge differs from certified base, parents or tree; stop integration")
    trees = git("rev-parse", first[0] + "^{tree}", candidate + "^{tree}").splitlines()
    if len(trees) != 2 or any(not SHA.fullmatch(tree) for tree in trees) or trees[0] != trees[1]:
        raise MutationUncertain("published merge differs from certified base, parents or tree; stop integration")
    return True


def await_identity(candidate, wait, while_waiting=None, *, clock=None, sleep=None):
    """Exact-head identity verdict, observed for at most *wait* seconds.

    Read-only: one hosted-run query per poll. *while_waiting* runs once, after a
    first pending verdict, so advisory work uses time the check needs anyway.
    """
    verdict = hosted_identity_state(candidate)
    if verdict != "pending" or wait <= 0:
        return verdict
    clock, sleep = clock or time.monotonic, sleep or time.sleep
    started = clock()
    deadline = started + wait
    if while_waiting is not None:
        try:
            while_waiting()
        except Exception:  # noqa: BLE001 - advisory work never decides an integration
            pass
    step = 0
    # Preserve the original poll schedule, including a fresh read after slow
    # advisory work, but never issue two reads at the same instant.
    first_due = min(deadline, started + IDENTITY_POLL_STEPS[0])
    remaining = first_due - clock()
    if remaining > 0:
        sleep(remaining)
        step = 1
    while True:
        verdict = hosted_identity_state(candidate)
        remaining = deadline - clock()
        if verdict != "pending" or remaining <= 0:
            return verdict
        sleep(min(IDENTITY_POLL_STEPS[min(step, len(IDENTITY_POLL_STEPS) - 1)], remaining))
        step += 1


def _stage_elapsed(number, candidate, stage, started, outcome):
    """Emit a bounded, exact-candidate duration without another remote query."""
    now = time.monotonic()
    print(f"integration-stage pr={number} candidate={candidate} stage={stage} "
          f"elapsed_ms={round((now - started) * 1000)} outcome={outcome}", flush=True)
    return now


def integrate(number, apply, holder=None, *, wait=0.0, while_waiting=None):
    started = time.monotonic()
    if apply:
        require_lease(holder)
    try:
        row = inspect(number)
    except Refused as exc:
        # Only initial admission failures are idle work. Any refusal during
        # later publication/readback retains its existing handling.
        raise HandoffRefused(str(exc)) from exc
    branch, head = row["headRefName"], row["headRefOid"]
    _heads[number], _branches[number] = head, branch
    held = hold_ledger.suppressed(_holds_path(), number, head, time.time())
    if held and not hold_lifted(held, head, number=number):
        raise Unchanged(f"refused {held['count']} times at this head ({held['reason'][:120]}); backing off")
    if remembered_conflict(number, head):
        review_handoff.report_test_impact(number, head, row.get("body"))
        if apply:
            retry_conflict_notice(number, branch, head)
        raise Unchanged("same head, same develop paths as the recorded conflict; waiting for the owner")
    base = refresh_ticket(branch, head)
    # Dry runs and known source conflicts have no identity wait to reuse.
    # For a successful applied candidate, defer this bounded advisory audit
    # until the published exact head is waiting on its required identity check.
    if not apply:
        review_handoff.report_test_impact(number, head, row.get("body"))
    if apply and os.environ.get("SC_INTEGRATION_SERVICE_REFRESH") == "1":
        require_current_runtime(base)
    try:
        candidate = prepare(base, head, branch)
    except EquivalentSource as exc:
        if apply:
            _parked[number] = (base, head, str(exc))
            remember_duplicate(number, branch, head, base)
            print(json.dumps(dict(event="duplicate_proven", pr=number, base=base,
                                  head=head, reason=str(exc), closure="not attempted")),
                  flush=True)
        raise
    except VisualApprovalRequired as exc:
        if apply and visual_approval_notice(number, head, str(exc)):
            tell_owner_approval_needed(number, head)
        if apply:
            # Back off only: that notice is the one comment, so never note_hold.
            hold_ledger.record(_holds_path(), number, head, str(exc), time.time(),
                               approvals=os.environ.get(visual_approval.APPROVAL_ENV, ""))
        raise
    except (InvalidTestSource, TestRemoval) as exc:
        if apply:
            _parked[number] = (base, head, str(exc)[:400])
            print(json.dumps(dict(event="repair_required", pr=number, base=base,
                                  head=head, reason=str(exc)[:400])), flush=True)
        raise
    except Conflict as exc:
        if apply:
            print(json.dumps(dict(event="repair_required", pr=number, base=base,
                                  head=head, reason="conflict", paths=exc.paths[:32])), flush=True)
        review_handoff.report_test_impact(number, head, row.get("body"))
        remember_conflict(number, branch, head, base, exc.paths, apply)
        raise
    if not apply:
        print(f"PR #{number}: candidate {candidate[:12]} (dry run)", flush=True)
        return True
    started = _stage_elapsed(number, candidate, "prepare", started, "prepared")
    if candidate != head:
        if inspect(number)["headRefOid"] != head:
            raise Refused("PR head changed before publication; preserve branch")
        if remote_base() != base:
            raise StaleBase("develop advanced before publication")
        # Object preparation and remote inspection may outlive the lease.
        require_lease(holder)
        try:
            git("push", f"--force-with-lease=refs/heads/{branch}:{head}",
                "origin", f"{candidate}:refs/heads/{branch}")
        except (Refused, OSError, subprocess.SubprocessError) as exc:
            raise MutationUncertain("candidate publication not confirmed; reobserve next sweep") from exc
        hold_ledger.carry(_holds_path(), number, head, candidate)
    visible_head = inspect(number)["headRefOid"]
    settle = PUBLISH_SETTLE_TRIES if wait > 0 and candidate != head else 0
    while visible_head == head and settle > 0:
        settle -= 1
        time.sleep(PUBLISH_SETTLE_POLL)
        visible_head = inspect(number)["headRefOid"]
    if candidate != head and visible_head == head:
        # The push succeeded, but the PR API still shows the old head. Keep
        # this allocation at the front, just as when required checks are pending.
        _stage_elapsed(number, candidate, "publication", started, "pending")
        print(f"PR #{number}: waiting for publication readback; retained {candidate[:12]}", flush=True)
        return _retain(number, candidate)
    if visible_head != candidate:
        raise Refused("PR head changed before merge; preserve branch")
    started = _stage_elapsed(number, candidate, "publication", started, "visible")

    reviews_attempted = False

    def run_advisory_reviews():
        """Run bounded source and candidate audits once, without gates."""
        nonlocal reviews_attempted
        if reviews_attempted:
            return
        reviews_attempted = True
        try:
            review_handoff.report_test_impact(number, head, row.get("body"))
        except Exception as exc:  # noqa: BLE001 - the declaration audit is advisory
            print(f"PR #{number}: test-impact audit {head[:12]} "
                  f"INCOMPLETE ({type(exc).__name__})", flush=True)
        try:
            review_handoff.report(number, base, candidate)
        except Exception as exc:  # noqa: BLE001 - review findings and failures are advisory
            print(f"PR #{number}: Granite review {base[:12]}..{candidate[:12]} "
                  f"INCOMPLETE ({type(exc).__name__})", flush=True)

    # These audits read immutable objects only. Keep lookahead (which fetches
    # into local refs) on the coordinator thread and run one audit worker while
    # waiting for the hosted verdict. Never let it survive the mutation boundary.
    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(max_workers=1) as pool:
        review_future = None

        def waiting_work():
            nonlocal review_future
            review_future = pool.submit(run_advisory_reviews)
            if while_waiting is not None:
                while_waiting()

        verdict = await_identity(candidate, wait, waiting_work)
        if review_future is not None:
            review_future.result()
    # Immediate verdict/one-shot observations skip the wait callback. The
    # executor also joins on exceptional exits; no worker survives this scope.
    run_advisory_reviews()
    started = _stage_elapsed(number, candidate, "identity", started, verdict)
    # A red or pending identity result can be obsolete if develop advanced
    # during hosted verification. Retry this PR in the same coordinator slot,
    # rather than treating stale evidence as a permanent product failure.
    if remote_base() != base:
        raise StaleBase("develop advanced during hosted identity verification")
    if verdict == "fail":
        _retained.pop(number, None)
        detail = ""
        if _holds_path():  # without coordinator state there is nowhere to remember the hold
            why = hold_ledger.hosted_failure(lambda *args: run("gh", *args), REPO, candidate)
            note_hold(number, why["reason"], head=candidate, hosted=why)
            detail = f" ({why['reason'][:300]})"
        raise Refused("terminal hosted identity check failed; repair or rerun" + detail)
    if verdict != "pass":
        print(f"PR #{number}: waiting for exact-head hosted identity; retained {candidate[:12]}", flush=True)
        return _retain(number, candidate)
    # No --auto or --admin: only this lane requests the immediate merge.
    # Pending mandatory checks retain this exact head for the next sweep.
    require_lease(holder)
    settle = MERGE_SETTLE_TRIES if wait > 0 else 0
    while True:
        outcome = _merge_exact(number, base, candidate)
        if outcome is not False or settle <= 0:
            break
        # Refused with no failed required check and develop unchanged: GitHub
        # is usually still computing mergeability. Ask again briefly, under the
        # same lease and exact-head guard, before giving the head a whole sweep.
        settle -= 1
        time.sleep(MERGE_SETTLE_POLL)
        require_lease(holder)
    if outcome is not None:
        _stage_elapsed(number, candidate, "merge", started, "confirmed" if outcome else "pending")
        if outcome is False:
            print(f"PR #{number}: waiting for merge eligibility; retained {candidate[:12]}", flush=True)
            _retain(number, candidate)
        return outcome
    try:
        integrated = exact_merge_readback(base, candidate, refresh())
    except MutationUncertain:
        raise
    except (Refused, OSError, subprocess.SubprocessError) as exc:
        raise MutationUncertain("merge readback unavailable; reobserve next sweep") from exc
    if not integrated:
        raise MutationUncertain("merge outcome not yet confirmed; reobserve next sweep")
    _stage_elapsed(number, candidate, "merge", started, "confirmed")
    print(f"PR #{number}: integrated {candidate[:12]}", flush=True)
    return True


def _merge_exact(number, base, candidate):
    """One exact-head merge request: None when accepted, True when a lost
    acknowledgement is recovered, False when it must be asked again."""
    try:
        gh("pr", "merge", str(number), "--merge", "--match-head-commit", candidate)
    except (Refused, OSError, subprocess.SubprocessError) as exc:
        try:
            current_base = refresh()
            integrated = exact_merge_readback(base, candidate, current_base)
        except MutationUncertain:
            raise
        except (Refused, OSError, subprocess.SubprocessError) as read_error:
            raise MutationUncertain("merge outcome and readback uncertain; reobserve next sweep") from read_error
        if integrated:
            print(f"PR #{number}: merged (acknowledgement recovered)", flush=True)
            return True
        if current_base != base:
            raise StaleBase("develop advanced during merge") from exc
        if not isinstance(exc, Refused):
            raise MutationUncertain("merge transport interrupted; reobserve next sweep") from exc
        failed = required_check_failures(number, candidate)
        if failed:
            # Do not change the failed head or its handoff label. The next
            # ticket must still qualify independently against current develop.
            reason = "terminal required checks failed; repair or rerun: " + ", ".join(failed[:5])
            if _holds_path():
                note_hold(number, reason, head=candidate,
                          hosted={"required": True, "tests": failed, "url": ""})
            raise Refused(reason) from exc
        return False
    return None


CPU_PRESSURE = "CPU load is high"


def _host_pressure(meminfo="/proc/meminfo", load=None) -> str:
    """A transient reason to stand down: low free memory or high load; else ''.

    Both describe a busy host rather than the queue, so both are conditions the
    starvation cap may eventually override. Best effort and portable: a missing
    probe is ignored instead of being reported as pressure.
    """
    try:
        with open(meminfo, encoding="ascii") as handle:
            for line in handle:
                if line.startswith("MemAvailable:"):
                    if int(line.split()[1]) // 1024 < MIN_AVAILABLE_MIB:
                        return f"memory available below {MIN_AVAILABLE_MIB} MiB"
                    break
    except (OSError, ValueError, IndexError):
        pass
    load = load if load is not None else getattr(os, "getloadavg", None)
    try:
        if load is not None and load()[0] / (os.cpu_count() or 1) > MAX_LOAD_PER_CPU:
            return CPU_PRESSURE
    except (OSError, AttributeError):
        pass
    return ""


def pressure(meminfo="/proc/meminfo", load=None, disk=None, clock=time.monotonic) -> str:
    """A reason to skip this sweep because the machine is short of memory, CPU or disk; else ''.

    The worker only moves git objects and calls gh, so it must never be the process that
    pushes a busy laptop over the edge. Its two transient gates are bounded, though: once
    memory or CPU pressure has delayed the queue for PRESSURE_STARVATION_CAP the gate opens
    and says why, so a host that stays loaded - or whose load oscillates across the
    threshold, where a single calm sample would otherwise re-arm the cap forever - cannot
    starve the queue. Only calm lasting PRESSURE_CLEAR_GRACE re-arms it: an empty queue
    does not (#5530), or a host that stays loaded would hold every new burst of tickets
    for the whole cap again. A short temp disk is never overridden.
    """
    reason = _host_pressure(meminfo, load)
    if reason:
        now = clock()
        _clear_since[0] = None
        if _pressure_since[0] is None:
            _pressure_since[0] = now
        cap = CPU_STARVATION_CAP if reason == CPU_PRESSURE else PRESSURE_STARVATION_CAP
        if now - _pressure_since[0] < cap:
            return reason
        print(f"starvation cap reached: proceeding despite {reason}", flush=True)
    else:
        now = clock()
        if _clear_since[0] is None:
            _clear_since[0] = now
        elif now - _clear_since[0] >= PRESSURE_CLEAR_GRACE:
            _pressure_since[0] = None
    try:
        import shutil
        base = configured_temp()  # the same disk-backed base test runs use, not a hard-coded /tmp
        usage = disk or shutil.disk_usage
        free = usage(base).free
        if free // (1024 * 1024) < MIN_FREE_DISK_MIB:
            root = usage(Path(base.anchor or "/")).free // (1024 * 1024)
            return (f"temp disk below {MIN_FREE_DISK_MIB} MiB at {base} "
                    f"({free // (1024 * 1024)} MiB free; root disk has {root} MiB) ({disk_hint(base)})")
    except OSError:
        pass
    return ""


def _lease_commit(holder, expires):
    env = dict(os.environ, GIT_AUTHOR_NAME="SmoothCast integration",
               GIT_AUTHOR_EMAIL="integration@users.noreply.github.com",
               GIT_COMMITTER_NAME="SmoothCast integration",
               GIT_COMMITTER_EMAIL="integration@users.noreply.github.com")
    body = json.dumps({"holder": holder, "expires": int(expires)}, sort_keys=True)
    return identity(git("commit-tree", EMPTY_TREE, "-m", body, env=env))


def _parse_lease_record(message):
    """Only a complete canonical record can establish ownership or expiry."""
    if not isinstance(message, str) or len(message) > 4096:
        return None
    try:
        pairs = json.loads(message, object_pairs_hook=list)
    except (ValueError, RecursionError):
        return None
    if (not isinstance(pairs, list) or len(pairs) != 2
            or any(type(pair) is not tuple or len(pair) != 2 for pair in pairs)):
        return None
    data = dict(pairs)
    if set(data) != {"holder", "expires"}:
        return None
    holder, expires = data["holder"], data["expires"]
    if (not isinstance(holder, str) or not 1 <= len(holder) <= 256
            or any(not 33 <= ord(ch) <= 126 for ch in holder)
            or type(expires) is not int or not 0 <= expires <= 2**63 - 1):
        return None
    return data


def lease_read():
    """Observe the remote lease every time; reuse only its immutable local commit."""
    try:
        rows = git("ls-remote", "--exit-code", "--refs", "origin", LEASE_REF).splitlines()
        fields = rows[0].split() if len(rows) == 1 else []
        if len(fields) != 2 or fields[1] != LEASE_REF:
            return None, None
        sha = identity(fields[0])
        try:
            message = git("show", "-s", "--format=%B", sha)
        except Refused:
            # Another machine may have renewed the ref. Fetch the live ref,
            # then use the fetched SHA (not the earlier observation).
            git("fetch", "--no-tags", "origin", f"+{LEASE_REF}:refs/sc-integration/seen")
            sha = identity(git("rev-parse", "refs/sc-integration/seen"))
            message = git("show", "-s", "--format=%B", sha)
    except Refused:
        # No cached remote observation can grant ownership. An absent or
        # unavailable ref still requires the existing empty-ref CAS to win.
        return None, None
    # Retain the observed ref identity even if its contents are unreadable.
    # An invalid record is not evidence that its owner has expired.
    return sha, _parse_lease_record(message)


def lease_acquire(holder, now=None, ttl=LEASE_TTL):
    """Take or renew the cross-machine lease with a compare-and-swap push; True if we hold it.

    Any machine may run the coordinator: exactly one holds the lease, the others stay on
    standby. A crashed holder is replaced once its lease expires (clock skew << ttl).
    """
    live_clock = now is None
    old, data = lease_read()
    now = time.time() if live_clock else now
    if old and data is None:
        return False  # unknown ownership; preserve the ref for operator reconciliation
    if data and data["holder"] != holder and data["expires"] > now:
        return False
    # Ownership is read from the remote ref on every guard. Avoid a new
    # commit and CAS push while the same process has ample lease remaining.
    # Never reuse a cached read, another process's lease, or an expired lease.
    if (old and data and data["holder"] == holder
            and data["expires"] - now >= LEASE_REUSE_MARGIN):
        return True
    new = _lease_commit(holder, now + ttl)
    expect = old or ""
    try:
        git("push", "--quiet", f"--force-with-lease={LEASE_REF}:{expect}", "origin", f"{new}:{LEASE_REF}")
    except Refused:
        return False  # lost the race to another machine
    # A very slow renewal must not authorise a subsequent 45-second mutation.
    return not live_clock or time.time() + 45 < now + ttl


def lease_release(holder, now=None):
    """Expire our lease immediately so another machine can take over without waiting."""
    now = time.time() if now is None else now
    old, data = lease_read()
    if data and data["holder"] == holder:
        try:
            git("push", "--quiet", f"--force-with-lease={LEASE_REF}:{old}", "origin",
                f"{_lease_commit(holder, 0)}:{LEASE_REF}")
        except Refused:
            pass


def lease_transfer(holder, recipient, expected_base, *, now=None):
    """Voluntarily hand the existing lease to one named recipient via CAS.

    Call only at a confirmed idle mutation boundary, with no outstanding remote
    operation. This is not publication authority: the recipient must separately
    verify its live lease and the exact develop base before every mutation.
    Never revoke, renew or guess ownership after an ambiguous transfer.
    """
    identity(expected_base)
    if (not isinstance(holder, str) or not isinstance(recipient, str)
            or not holder.strip() or not recipient.strip() or holder == recipient
            or len(holder) > 256 or len(recipient) > 256
            or any(ord(ch) < 33 or ord(ch) > 126 for ch in holder + recipient)):
        raise Refused("invalid lease transfer identities")
    live_clock = now is None
    old, data = lease_read()
    stamp = time.time() if live_clock else now
    if (not old or not data or data["holder"] != holder
            or data["expires"] - stamp < LEASE_REUSE_MARGIN):
        raise LeaseLost("transfer requires the current holder and sufficient live lease")
    if remote_base() != expected_base:
        raise StaleBase("develop advanced before lease transfer")
    # Never extend the original holder's authority when handing over. The
    # recipient can request its own ordinary renewal after verified ownership.
    expires = min(data["expires"], int(stamp + LEASE_TTL))
    if expires - (time.time() if live_clock else stamp) < LEASE_REUSE_MARGIN:
        raise LeaseLost("transfer lease budget exhausted")
    new = _lease_commit(recipient, expires)
    if expires - (time.time() if live_clock else stamp) < LEASE_REUSE_MARGIN:
        raise LeaseLost("transfer lease budget exhausted before CAS")
    try:
        git("push", "--quiet", f"--force-with-lease={LEASE_REF}:{old}",
            "origin", f"{new}:{LEASE_REF}")
    except (Refused, OSError, subprocess.SubprocessError) as exc:
        raise MutationUncertain("lease transfer unconfirmed; stop and reobserve") from exc
    try:
        seen, record = lease_read()
        if seen != new or record != {"holder": recipient, "expires": expires}:
            raise MutationUncertain("lease transfer readback differs; stop and reobserve")
        if remote_base() != expected_base:
            raise MutationUncertain("develop moved during transfer; no publication authority")
        if expires - (time.time() if live_clock else stamp) < 45:
            raise MutationUncertain("transferred lease has insufficient mutation budget")
    except MutationUncertain:
        raise
    except (Refused, OSError, subprocess.SubprocessError) as exc:
        raise MutationUncertain("lease transfer readback unavailable; stop and reobserve") from exc
    return new


def holder_name():
    return f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex}"


@contextmanager
def exclusive():
    # One designated coordinator host. GitHub's strict fresh-base check is
    # still required against other hosts, manual merges or legacy clients.
    common = Path(git("rev-parse", "--git-common-dir")).resolve()
    with (common / "sc-integration.lock").open("a+b") as handle:
        if os.name == "nt":
            import msvcrt
            if handle.tell() == 0:
                handle.write(b"0")
                handle.flush()
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        global _progress_fd
        if os.utime in os.supports_fd:
            _progress_fd = handle.fileno()
        try:
            mark_progress()
            yield  # OS releases lock on exit, including process crash.
        finally:
            _progress_fd = None


def integrate_with_retry(number, apply, holder=None, *, wait=0.0, while_waiting=None):
    """Retry only a confirmed base advance; never retry uncertain head or lease."""
    for attempt in range(3):
        try:
            if wait > 0:
                return integrate(number, apply, holder, wait=wait, while_waiting=while_waiting)
            return integrate(number, apply, holder)
        except StaleBase:
            if not apply or attempt == 2 or pressure():
                raise
            print(f"PR #{number}: develop advanced; refreshing source and PATCH "
                  f"(retry {attempt + 1}/2)", flush=True)
    raise AssertionError("unreachable")


# Only deterministic removals are parked. A new process, base or head
# forces full validation. Missing snapshot fields never suppress an attempt.
_parked = {}
# The one published candidate whose checks still run. It goes first in the next sweep: another
# merge before it would move develop, and it would have to be published and checked again.
_retained = {}


def _retain(number, candidate):
    """Remember the pending candidate; returns integrate()'s "not merged yet"."""
    _retained.clear()
    _retained[number] = candidate
    return False


URGENT_OVERTAKE_SECONDS = 600


def queue_order(rows, *, now=None):
    numbers = queue_numbers(rows)
    now = time.time() if now is None else now
    active, urgent, aged, pending = set(), set(), set(), set()
    for row in rows:
        if not isinstance(row, dict) or type(row.get("number")) is not int:
            continue
        number = row["number"]
        parked = _parked.get(number)
        if parked and parked[:2] == (row.get("baseRefOid"), row.get("headRefOid")):
            continue
        active.add(number)
        if row.get("headRefOid") and row["headRefOid"] == _retained.get(number):
            pending.add(number)
        # Creation age is a durable conservative upper bound on ready age.
        # Missing or malformed timestamps cannot grant indefinite overtaking.
        try:
            created = datetime.strptime(row["createdAt"], "%Y-%m-%dT%H:%M:%SZ").replace(
                tzinfo=timezone.utc).timestamp()
            if created > now or now - created >= URGENT_OVERTAKE_SECONDS:
                aged.add(number)
        except (KeyError, TypeError, ValueError, OverflowError):
            aged.add(number)
        labels = row.get("labels")
        if isinstance(labels, list) and any(isinstance(item, dict) and
                item.get("name") == "release-blocker" for item in labels):
            urgent.add(number)
    for number in list(_parked):
        if number not in numbers or number in active:
            del _parked[number]
    return sorted((n for n in numbers if n in active),
                  key=lambda n: (n not in pending, 0 if n in aged else 1 if n in urgent else 2, n))


def queued_numbers():
    # Older gh releases expose headRefOid but no baseRefOid. The one
    # shared base lookup is only needed when a parked PR is still present.
    rows = _json(gh("pr", "list", "--base", "develop", "--state", "open",
                    "--label", LABEL, "--limit", "1000", "--json",
                    "number,headRefOid,labels,createdAt"))
    if _parked and set(queue_numbers(rows)).intersection(_parked):
        try:
            base = remote_base()
        except (Refused, OSError, subprocess.SubprocessError):
            base = None  # never suppress work using uncertain evidence
        for row in rows:
            if isinstance(row, dict):
                row["baseRefOid"] = base
    return queue_order(rows)


# Lookahead is advisory: never allocate or publish younger candidates while an
# exact-head candidate is pending. Fetch serially into the existing private ref;
# merge-tree operates only on immutable objects, so its local work can overlap.
LOOKAHEAD_LIMIT = 3
LOOKAHEAD_CACHE = 128
LOOKAHEAD_SCAN_LIMIT = 12
LOOKAHEAD_COOLDOWN = 30.0
LOOKAHEAD_BUDGET = 6.0
_lookahead_seen = {}
_lookahead_observed = {}
_lookahead_base_retry_at = float("-inf")


def preflight_waiting(numbers):
    """Expose conflicts early, without delaying the mandatory head checks."""
    token = _advisory_deadline.set(time.monotonic() + LOOKAHEAD_BUDGET)
    try:
        _preflight_waiting(numbers)
    finally:
        _advisory_deadline.reset(token)


def _preflight_waiting(numbers):
    global _lookahead_base_retry_at
    if not numbers or pressure():
        return
    now = time.monotonic()
    due = [n for n in numbers[:LOOKAHEAD_SCAN_LIMIT]
           if now - _lookahead_observed.get(n, float("-inf")) >= LOOKAHEAD_COOLDOWN]
    if not due or now < _lookahead_base_retry_at:
        return
    try:
        base = remote_base()
    except (Refused, OSError, subprocess.SubprocessError):
        _lookahead_base_retry_at = time.monotonic() + LOOKAHEAD_COOLDOWN
        return
    _lookahead_base_retry_at = float("-inf")
    jobs = []
    # Bound observations too: a huge queue must not postpone the pending head.
    for number in due:
        if (len(jobs) >= LOOKAHEAD_LIMIT or time.monotonic() >= _advisory_deadline.get()
                or pressure()):
            break
        _lookahead_observed[number] = time.monotonic()
        while len(_lookahead_observed) > LOOKAHEAD_CACHE:
            del _lookahead_observed[next(iter(_lookahead_observed))]
        try:
            row = inspect(number)
            head, branch = row["headRefOid"], row["headRefName"]
            key = (base, head)
            if key in _lookahead_seen:
                continue
            if refresh_ticket(branch, head) != base:
                break  # earlier pairs are immutable; stop gathering at the old base
            jobs.append((number, head))
        except (Refused, OSError, subprocess.SubprocessError):
            continue
    if not jobs:
        return

    deadline = _advisory_deadline.get()

    def check(job):
        number, head = job
        # ContextVars do not automatically propagate to executor threads.
        token = _advisory_deadline.set(deadline)
        try:
            merge_tree(base, head)
            return number, head, "source tree merges at observed base"
        except Conflict as exc:
            return number, head, str(exc)
        except (Refused, OSError, subprocess.SubprocessError):
            return number, head, None
        finally:
            _advisory_deadline.reset(token)

    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=min(len(jobs), LOOKAHEAD_LIMIT, max(1, (os.cpu_count() or 1) - 1))) as pool:
        for number, head, result in pool.map(check, jobs):
            if result is None:
                continue
            _lookahead_seen[(base, head)] = result
            while len(_lookahead_seen) > LOOKAHEAD_CACHE:
                del _lookahead_seen[next(iter(_lookahead_seen))]
            print(f"PR #{number}: lookahead {base[:12]}/{head[:12]}: {result}; advisory only", flush=True)


def preview_chain(numbers):
    """Estimate a source-tree chain behind the pending head; never publish it."""
    try:
        depth = int(os.environ.get("SC_INTEGRATION_SPECULATIVE_DEPTH", "0"))
    except ValueError:
        return
    if depth < 2 or len(numbers) < 2 or pressure():
        return
    depth = min(depth, LOOKAHEAD_LIMIT + 1)
    try:
        row = inspect(numbers[0])
        base = refresh_ticket(row["headRefName"], row["headRefOid"])
        validate(base, row["headRefOid"], row["headRefName"])
        if remote_base() != base:
            return
        chain = row["headRefOid"]
        count = 0
        for number in numbers[1:depth]:
            row = inspect(number)
            head = row["headRefOid"]
            if refresh_ticket(row["headRefName"], head) != base:
                break
            try:
                tree = merge_tree(chain, head)
            except Conflict:
                break
            chain = commit_tree(tree, [chain, head], "chore(integration): local chain preview")
            count += 1
        print(f"PR #{numbers[0]}: would chain {count} younger PR(s); advisory only", flush=True)
    except (Refused, PatchAllocationError, VersionHistoryError, ValueError, OSError,
            subprocess.SubprocessError):
        return  # A preview is never an admission or publication decision.


def promotion_base():
    base = remote_base()
    if os.environ.get("SC_INTEGRATION_SERVICE_REFRESH") == "1":
        if git("rev-parse", "origin/develop") != base:
            if refresh() != base:
                raise StaleBase("develop advanced during promotion admission")
        require_current_runtime(base)
    return base


def promotion_poll(boundary, holder):
    return boundary.poll(holder, acquire=lease_acquire, transfer=lease_transfer,
                         read_lease=lease_read, read_base=promotion_base)


def sweep(apply, limit, holder=None, rows=None, *, wait=0.0, boundary=None):
    rows = queued_numbers() if rows is None else rows
    memo = conflicts_load()
    if any(key not in {str(n) for n in rows} for key in memo):
        conflicts_store({k: v for k, v in memo.items() if k in {str(n) for n in rows}})
    attempted = 0
    admitted = 0
    for index, number in enumerate(rows):
        if admitted >= limit:
            break
        if apply and index and boundary is not None and promotion_poll(boundary, holder):
            return True  # the next ticket must not start after a handoff
        reason = pressure()
        if reason:
            print(f"standing down between tickets: {reason}", flush=True)
            return bool(rows)
        try:
            if apply and wait > 0:
                later = rows[index + 1:]
                pending = not integrate_with_retry(
                    number, apply, holder, wait=wait,
                    while_waiting=lambda later=later: preflight_waiting(later))
            else:
                pending = not integrate_with_retry(number, apply, holder)
        except (LeaseLost, RuntimeReload):
            raise  # stop publishing after losing ownership or observing new helper code
        except MutationUncertain as exc:
            if boundary is not None:
                boundary.inhibit()
            print(f"PR #{number}: {exc}; pausing integration sweep", flush=True)
            return True
        except HandoffRefused as exc:
            # Still reobserve next sweep. A bad handoff is not busy work and
            # must not hold an otherwise idle coordinator at the fast cadence.
            print(f"PR #{number}: preserved; {exc}", flush=True)
            continue
        except Unchanged:
            # Memoised conflicts are not delivery attempts. A blocked prefix
            # must not starve younger ready tickets or keep an idle queue hot.
            continue
        except (Refused, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
            print(f"PR #{number}: preserved; {exc}", flush=True)
            if apply and isinstance(exc, SourceRefused):
                note_hold(number, str(exc), at_once=True)
            if apply and isinstance(exc, VersionHistoryError):
                # Unregistered suite: only the author can fix. Test removal: the owner may also approve.
                note_hold(number, str(exc), retirements=os.environ.get(RETIREMENT_ENV, "")
                          if isinstance(exc, TestRemoval) else None)
            attempted += 1
        else:
            attempted += 1
            admitted += 1
            if pending:
                if apply:
                    preflight_waiting(rows[index + 1:])
                    preview_chain(rows[index:])
                break  # keep the allocated head stable until readback and checks complete
    return attempted > 0


REFRESH_INTERVAL = 120.0
RUNTIME_HELPERS = tuple("scripts/ci/" + name for name in (
    "integration_queue.py", "hold_ledger.py", "check_pr_identity.py", "check_version_history.py",
    "ship_patch.py", "tmp_clean.py", "temp_base.py",
    "review_handoff.py", "review_tripwires.py", "test_impact_gate.py",
    "promotion_boundary.py", "promotion_mailbox.py", "promotion_handoff.py", "visual_approval.py",
    "dependabot_adopt.py", "stuck_prs.py", "stuck_comment.py")) + ("scripts/queue_explain.py",)


def require_current_runtime(base):
    """Fence allocations on the exact fetched base, including stale-base retries."""
    loaded = identity(git("rev-parse", "HEAD"))
    if not ancestor(loaded, base):
        raise RuntimeReload("loaded coordinator no longer descends into fetched develop")
    if git("diff", "--name-only", loaded, base, "--", *RUNTIME_HELPERS):
        raise RuntimeReload(f"coordinator helpers changed at {base[:12]}; restart before allocation")


class RuntimeRefresh:
    """Inspect trusted helper changes only between completed sweeps."""

    def __init__(self):
        self.loaded = identity(git("rev-parse", "HEAD"))
        self.seen = self.loaded
        self.next_probe = time.monotonic() + REFRESH_INTERVAL

    def needed(self, *, clock=time.monotonic):
        try:
            now = clock()
            if now >= self.next_probe:
                self.next_probe = now + REFRESH_INTERVAL
                remote = remote_base()
                if remote != git("rev-parse", "origin/develop"):
                    refresh()
            target = identity(git("rev-parse", "origin/develop"))
            if target == self.seen:
                return False
            if not ancestor(self.loaded, target):
                raise Refused("trusted develop no longer descends from loaded coordinator")
            changed = git("diff", "--name-only", self.loaded, target, "--", *RUNTIME_HELPERS)
            self.seen = target
            if changed:
                print(f"Coordinator helper update at {target[:12]}; restarting at sweep boundary", flush=True)
                return True
        except (Refused, OSError, subprocess.SubprocessError) as exc:
            print(f"Coordinator refresh probe deferred: {exc}", flush=True)
        return False


REEXEC_ENV = "SC_INTEGRATION_REEXEC"


def restart_in_place(*, healthy, execv=None):
    """Replace this process with the trusted launcher instead of waiting for systemd.

    Runs only after the lease and lock are released. It performs exactly the
    start systemd would perform (same launcher, same checks, same start-up
    pressure gate, lease re-acquired by the new image) minus the fixed delay.
    Any doubt returns 0, the previous exit path, so systemd's delay applies.
    """
    if os.environ.get("SC_INTEGRATION_SERVICE_REFRESH") != "1":
        return 0
    if not healthy:
        print("Coordinator re-exec suppressed: previous in-place start has not "
              "completed a pass; exiting for the service delay", flush=True)
        return 0
    try:
        root = Path(git("rev-parse", "--show-toplevel")).resolve()
        launcher = root.parent / "launch.py"
        if root.name != "repo" or not launcher.is_file():
            return 0
        os.environ[REEXEC_ENV] = "1"
        print("Coordinator helper update: re-executing in place", flush=True)
        (execv or os.execv)(sys.executable, [sys.executable, "-u", str(launcher), "--run"])
    except (OSError, Refused, subprocess.SubprocessError) as exc:
        print(f"Coordinator re-exec failed ({exc}); exiting for the service delay", flush=True)
    os.environ.pop(REEXEC_ENV, None)
    return 0


DEPENDABOT_INTERVAL = 3600.0
_dependabot_due = float("-inf")


def adopt_dependabot(holder, *, clock=time.monotonic):
    """Hourly adoption; return whether this pass acquired the enrolment lease."""
    global _dependabot_due
    if clock() < _dependabot_due or not lease_acquire(holder):
        return False
    _dependabot_due = clock() + DEPENDABOT_INTERVAL
    try:
        dependabot_adopt.adopt(gh=lambda *args: run("gh", *args), git=git, merge_tree=merge_tree,
                               commit_tree=commit_tree, repo=REPO, label=LABEL)
    except (Refused, ValueError, KeyError, RuntimeError, OSError, subprocess.SubprocessError) as exc:
        print(f"Dependabot adoption deferred: {exc}", flush=True)
    return True


STUCK_INTERVAL = 600.0
STUCK_COMMENT_BUDGET = 10.0  # seconds of the merge loop that comments may use per pass; the rest wait
_stuck_due = float("-inf")


def comment_stuck(state):
    """Say on each stuck PR what it needs (#10763). Never raises and never outlives its budget."""
    path = state.with_name("sc-integration-stuck-comments.json")
    deadline = time.monotonic() + STUCK_COMMENT_BUDGET
    token = _advisory_deadline.set(deadline)
    try:
        import stuck_comment  # here, so that a broken helper cannot stop the coordinator from starting
        stuck_comment.update(
            gh=lambda *args: run("gh", *args), repo=REPO, label=LABEL, conflicts=conflicts_load(),
            approvals=conflicts_load(state.with_name("sc-integration-visual-approval-notices.json")),
            holds=hold_ledger.load(_holds_path()), memo=conflicts_load(path),
            save=lambda memo: conflicts_store(memo, path), now=time.time(),
            spent=lambda: time.monotonic() >= deadline)
    except Exception as exc:  # noqa: BLE001 - a comment never decides or delays an integration
        print(f"stuck PR comments deferred: {type(exc).__name__}", flush=True)
    finally:
        _advisory_deadline.reset(token)


def watch_stuck(holder, *, clock=time.monotonic):
    """Periodic stuck-PR notices; return whether this pass acquired the lease."""
    global _stuck_due
    state = _conflicts_path()
    if state is None or clock() < _stuck_due or not lease_acquire(holder):
        return False
    _stuck_due = clock() + STUCK_INTERVAL
    memo_path = state.with_name("sc-integration-stuck.json")
    try:
        seen = stuck_prs.check(
            gh=lambda *args: run("gh", *args), repo=REPO, label=LABEL,
            conflicts=conflicts_load(), seen=conflicts_load(memo_path), now=time.time(),
            approvals=conflicts_load(state.with_name("sc-integration-visual-approval-notices.json")),
            holds=hold_ledger.load(_holds_path()))
        conflicts_store(seen, memo_path)
        if seen:
            comment_stuck(state)
    except (Refused, ValueError, KeyError, RuntimeError, OSError, subprocess.SubprocessError) as exc:
        print(f"stuck PR check deferred: {exc}", flush=True)
    return True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="publish and merge opted-in PRs")
    parser.add_argument("--watch", action="store_true")
    parser.add_argument("--limit", type=int, default=20, choices=range(1, 101))
    args = parser.parse_args()
    os.environ["GH_PROMPT_DISABLED"] = "1"
    # Never operate on a fork or an arbitrary remote.
    origin = git("remote", "get-url", "origin").removesuffix(".git")
    if origin not in (f"https://github.com/{REPO}", f"git@github.com:{REPO}"):
        raise Refused("origin must be the canonical SmoothCast repository")
    if os.name == "posix":
        try:
            os.nice(10)  # never compete with the interactive session on the same machine
        except OSError:
            pass
    holder = holder_name()
    boundary = None
    if args.apply and args.watch and os.environ.get(promotion_boundary.ENV):
        try:
            boundary = promotion_boundary.configured()
        except (OSError, ValueError, RuntimeError) as exc:
            print(f"promotion mailbox disabled: {type(exc).__name__}", flush=True)
    resolve_state_path()
    idle = BUSY_POLL
    # Advertise enrollment once even on an initially empty repository. After
    # that the persistent lease ref remains discoverable without idle renewals.
    advertised = False
    reexeced = os.environ.pop(REEXEC_ENV, None) is not None
    completed = not reexeced  # a re-exec'd image must finish one pass before it may re-exec again
    restart = False
    with exclusive():
        runtime = (RuntimeRefresh() if args.apply and args.watch and
                   os.environ.get("SC_INTEGRATION_SERVICE_REFRESH") == "1" else None)
        try:
            while True:
                mark_progress()
                if boundary is not None and promotion_poll(boundary, holder):
                    time.sleep(BUSY_POLL)
                    continue
                reason = pressure()
                if reason:
                    print(f"standing down: {reason}", flush=True)
                    idle = min(IDLE_POLL_MAX, max(idle, BUSY_POLL) * 2)
                else:
                    try:
                        if args.apply and args.watch:
                            # A successful maintenance acquisition already
                            # advertises this holder. This is historical
                            # enrolment only, never cached mutation authority.
                            advertised = adopt_dependabot(holder) or advertised
                            advertised = watch_stuck(holder) or advertised
                        rows = queued_numbers()
                        if args.apply and not advertised and not rows:
                            # Preserve automatic discovery on newly enrolled hosts.
                            # If another host holds the lease, wait for the next
                            # observation rather than assuming it is absent.
                            advertised = lease_acquire(holder)
                        if rows and args.apply:
                            # integrate() already fences ownership before work and
                            # before every mutation. No redundant outer renewal.
                            # Only the long-running service waits in place (#5536).
                            worked = sweep(True, args.limit, holder, rows=rows,
                                           wait=IDENTITY_WAIT if args.watch else 0.0,
                                           **({"boundary": boundary} if boundary is not None else {}))
                            advertised = True
                        else:
                            worked = sweep(args.apply, args.limit, holder, rows=rows)
                        idle = BUSY_POLL if worked else min(IDLE_POLL_MAX, idle * 2)
                    except RuntimeReload as exc:
                        print(str(exc), flush=True)
                        restart = True  # leave the lease/lock first, then re-exec or exit 0
                        break
                    except LeaseLost:
                        print("standby: integration lease unavailable", flush=True)
                        idle = IDLE_POLL_MAX // 2
                    except (Refused, subprocess.SubprocessError) as exc:
                        print(f"queue unavailable: {exc}", flush=True)
                        if not args.watch:
                            return 1
                        idle = min(IDLE_POLL_MAX, idle * 2)
                if not args.watch:
                    return 0
                completed = True
                if runtime is not None and runtime.needed():
                    restart = True  # finally releases the lease first
                    break
                time.sleep(idle + random.uniform(0, 2))  # jitter so machines do not poll in step
        finally:
            if args.apply:
                lease_release(holder)
    if restart:
        return restart_in_place(healthy=completed)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
