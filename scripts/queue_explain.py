"""Say whose turn a queued PR is, from GitHub alone (#10012).

The coordinator keeps its hold reasons in its own clone, so the queue report run anywhere
else called every held PR "queued; coordinator outcome not established" and warned that the
coordinator "may be stalled" while it was merging normally. The reasons are also on GitHub:
the coordinator's own notices on the PR, and the checks on the PR head. This module reads
those and answers ``(turn, text)`` where ``turn`` is who has to act next:

``owner``        the owner's visual approval is needed
``author``       a refusal or red check only a push can clear
``ci``           checks are still running on the coordinator's allocated head
``coordinator``  nothing is in the way; the coordinator has to allocate or merge

Read-only and bounded: at most four GitHub reads per queued PR, five for one that is not. A notice counts only for the exact
source head it names, so a push always clears it. Evidence, never authority: nothing here
admits, labels or merges.
"""
from __future__ import annotations

from datetime import datetime, timezone
import re

REPO = "gmanldn/smoothcast"
PATCH_SUBJECT = "chore(version): advance shipment PATCH [sc-auto-patch]"
RECOVERY_SUBJECT = "chore(version): recover published PATCH high-water [sc-auto-patch]"
MERGE_SUBJECTS = ("chore(integration): merge current develop into source",
                  "chore(integration): preserve develop high-water ancestry")
# A source-only head is red on these by design until the coordinator allocates its PATCH.
ROOM_CHECK, HANDOFF_CHECK = "Auth, uploads and room control (headless)", "Fresh develop and release identity"
AWAITING_ALLOCATION = frozenset((ROOM_CHECK, HANDOFF_CHECK))
# The first step of ROOM_CHECK. Past it the suite really ran, and a red result is a real one.
PATCH_STEP = "Reject unallocated ticket submissions before expensive checks"
OWNER, AUTHOR, CI, COORDINATOR = "owner", "author", "ci", "coordinator"
_SHA = re.compile(r"[0-9a-f]{40}")
_PAUSED = re.compile(r"^Integration paused for source head `([0-9a-f]{40})`: (.+?)\.?\s*$", re.M)
_REFUSED = re.compile(r"^Integration cannot admit this PR at source head `([0-9a-f]{40})`: (.+?)\.?\s*$", re.M)
_CONFLICT = re.compile(r"^Integration conflict for PR #\d+ at head `([0-9a-f]{12})`")


def _subject(commit: object) -> str:
    message = commit.get("commit", {}).get("message") if isinstance(commit, dict) else None
    return message.split("\n", 1)[0] if isinstance(message, str) else ""


def _parents(commit: object) -> list[str]:
    rows = commit.get("parents") if isinstance(commit, dict) else None
    shas = [row.get("sha") for row in rows or [] if isinstance(row, dict)]
    return [sha for sha in shas if isinstance(sha, str) and _SHA.fullmatch(sha)]


def _when(text: object) -> float | None:
    try:
        return datetime.fromisoformat(str(text).replace("Z", "+00:00")).astimezone(timezone.utc).timestamp()
    except ValueError:
        return None


def source_head(fetch, head: str) -> tuple[str, bool, float | None]:
    """``(author's source head, allocated, head commit time)``: step back over coordinator commits."""
    commit = fetch(f"repos/{REPO}/commits/{head}")
    subject, parents = _subject(commit), _parents(commit)
    made = _when(commit.get("commit", {}).get("committer", {}).get("date")) if isinstance(commit, dict) else None
    if subject not in (PATCH_SUBJECT, RECOVERY_SUBJECT) or len(parents) != 1:
        return head, False, made
    below = fetch(f"repos/{REPO}/commits/{parents[0]}")
    merged = _parents(below)
    if _subject(below) in MERGE_SUBJECTS and len(merged) == 2:
        return merged[1], True, made
    return parents[0], True, made


def last_activity(payload: object, made: float | None) -> float | None:
    """When this head last moved: its commit time or its newest check start, whichever is later.

    A commit can be pushed long after it was made, and a PR's age says nothing about its
    newest head, so neither alone may accuse the coordinator of sitting on it.
    """
    rows = payload.get("check_runs") if isinstance(payload, dict) else None
    times = [made] + [_when(row.get("started_at")) for row in rows or [] if isinstance(row, dict)]
    known = [value for value in times if value is not None]
    return max(known) if known else None


def notice(comments: object, source: str, head: str) -> tuple[str, str] | None:
    """The newest coordinator notice that names this exact source head, if any."""
    for row in reversed(comments if isinstance(comments, list) else []):
        body = row.get("body") if isinstance(row, dict) else None
        if not isinstance(body, str):
            continue
        paused = _PAUSED.search(body)
        if paused:
            if paused[1] != source:
                return None  # the newest verdict is about an older push
            return OWNER, f"waiting on owner: {paused[2][:200]}"
        refused = _REFUSED.search(body)
        if refused:
            if refused[1] != source:
                return None
            return AUTHOR, f"waiting on author: {refused[2][:300]}"
        conflict = _CONFLICT.search(body)
        if conflict:
            if not (source.startswith(conflict[1]) or head.startswith(conflict[1])):
                return None
            return AUTHOR, "waiting on author: conflicts with develop; merge develop and ship again"
    return None


def _latest(payload: object) -> dict[str, dict]:
    """The newest check run of each name."""
    rows = payload.get("check_runs") if isinstance(payload, dict) else None
    latest: dict[str, dict] = {}
    for row in rows or []:
        if isinstance(row, dict) and isinstance(row.get("name"), str) and type(row.get("id")) is int:
            if row["name"] not in latest or row["id"] > latest[row["name"]]["id"]:
                latest[row["name"]] = row
    return latest


def red_by_design(fetch, payload: object, allocated: bool) -> frozenset[str]:
    """The checks that say nothing about a PR nobody has queued (#10763).

    The handoff check is red until the PR is queued. The room check is red only while it
    stops at its own PATCH test, so its failed step is read instead of guessed.
    """
    room = _latest(payload).get(ROOM_CHECK)
    if allocated or room is None or room.get("conclusion") != "failure":
        return frozenset((HANDOFF_CHECK,))
    job = fetch(f"repos/{REPO}/actions/jobs/{room['id']}")
    steps = job.get("steps") if isinstance(job, dict) else None
    failed = {step.get("name") for step in steps or [] if isinstance(step, dict) and step.get("conclusion") == "failure"}
    return AWAITING_ALLOCATION if not failed or PATCH_STEP in failed else frozenset((HANDOFF_CHECK,))


def checks(payload: object, allocated: bool, by_design: frozenset[str] | None = None) -> tuple[str, str]:
    """Whose turn the head's check runs say it is. The newest run of each name counts."""
    latest = _latest(payload)
    if by_design is None:
        by_design = frozenset() if allocated else AWAITING_ALLOCATION
    if not latest:
        return COORDINATOR, ("queued; no checks reported on this head yet" if allocated
                             else "queued; waiting for coordinator PATCH allocation")
    failed = sorted(name for name, row in latest.items()
                    if row.get("conclusion") in ("failure", "timed_out", "action_required")
                    and name not in by_design)
    if failed:
        return AUTHOR, "waiting on author: failing check " + ", ".join(failed)[:200]
    if not allocated:
        return COORDINATOR, "queued; waiting for coordinator PATCH allocation"
    if any(row.get("status") != "completed" for row in latest.values()):
        return CI, "queued; checks running on the allocated head"
    if any(row.get("conclusion") == "cancelled" for row in latest.values()):
        return COORDINATOR, "queued; a check was cancelled on the allocated head; coordinator will reallocate"
    return COORDINATOR, "queued; checks green; waiting for coordinator merge"


def explain(fetch, number: int, head: str, *, queued: bool = True) -> tuple[str, str, float | None] | None:
    """Whose turn PR *number* at *head* is and since when; ``None`` when GitHub could not be read.

    For a PR that is not *queued*, the coordinator's turn means only that nothing else is in the way.
    """
    try:
        source, allocated, made = source_head(fetch, head)
        found = notice(fetch(f"repos/{REPO}/issues/{number}/comments?per_page=100"), source, head)
        if found:
            return (*found, made)
        runs = fetch(f"repos/{REPO}/commits/{head}/check-runs?per_page=100")
        by_design = None if queued else red_by_design(fetch, runs, allocated)
        return (*checks(runs, allocated, by_design), last_activity(runs, made))
    except Exception:  # noqa: BLE001 - an unexplained PR keeps its old line; the report never breaks
        return None


class Explainer:
    """Explain at most *limit* PRs per report, so a long queue cannot spend the shared token."""

    LIMIT = 25

    def __init__(self, fetch, now: float) -> None:
        self._fetch, self._now, self._left = fetch, now, self.LIMIT
        self.turns: dict[int, str] = {}
        self.waits: dict[int, int] = {}  # minutes the current head has been still
        self.skipped = 0

    def __call__(self, number: int, head: str) -> str | None:
        if self._left <= 0:
            self.skipped += 1
            return None
        self._left -= 1
        found = explain(self._fetch, number, head)
        if found is None:
            return None
        turn, text, since = found
        self.turns[number] = turn
        if since is None:
            return text
        self.waits[number] = max(0, int((self._now - since) // 60))
        # A PR's age is not its head's: say how long this head has stood still.
        return text if turn in (OWNER, AUTHOR) else f"{text} (this head for {self.waits[number]} min)"


def summary(turns: dict[int, str], waits: dict[int, int], stall_minutes: int) -> list[str]:
    """Who has to act, and whether the coordinator itself is behind."""
    out = []
    for turn, label in ((OWNER, "needs the owner"), (AUTHOR, "needs its author (or `agent.py adopt`)")):
        numbers = sorted(n for n, who in turns.items() if who == turn)
        if numbers:
            out.append(f"  {label}: " + " ".join(f"#{n}" for n in numbers))
    waiting = {n: waits[n] for n, who in turns.items() if who == COORDINATOR and n in waits}
    late = sorted(n for n, mins in waiting.items() if mins > stall_minutes)
    if late:
        out.append(f"WARNING: {' '.join(f'#{n}' for n in late)} had nothing in the way for "
                   f"{max(waiting[n] for n in late)} min; the coordinator may be stalled (CPU load or crashed)")
    elif turns:
        out.append("  coordinator: no unblocked PR has waited over "
                   f"{stall_minutes} min; held PRs are listed with who must act")
    return out
