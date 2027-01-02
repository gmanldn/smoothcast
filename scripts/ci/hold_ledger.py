"""Durable record of deterministic integration refusals (#8387).

A PR the coordinator refuses for a reason only its author can fix (a removed test, an unregistered
browser suite) used to be retried on every sweep, forever, and the queue report said only "outcome
not established". The ledger remembers, per PR head, the real reason and how many times it was
seen. Retries then back off exponentially, the owner is told once the count reaches THRESHOLD, and
``queue_health`` prints the reason. A new head starts a fresh entry, so a push always retries.
Pure functions over a JSON file; only the serial coordinator writes it.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path

HOLDS_NAME = "sc-integration-holds.json"
THRESHOLD = 3          # identical refusals before the owner is notified and backoff begins
BACKOFF_BASE = 300     # seconds; doubles per refusal past THRESHOLD
BACKOFF_CAP = 6 * 3600  # a develop change may fix a hold, so never stop retrying entirely
HOSTED_CAP = 3600      # hosted check holds: a develop fix or a rerun is retried within the hour
HOSTED_SETTLED = 4     # identical red runs of one source before a hosted hold counts as settled
# Each retry of a hosted hold publishes a fresh merge and PATCH on the PR and reruns its checks,
# so an hourly retry put 51 coordinator commits on one held PR in a day (#10026). Once the same
# source has failed the same way HOSTED_SETTLED times, retry at the slow cap used for other
# author-only refusals. A push, or a rerun that is no longer red, is still retried at once.
MAX_ENTRIES = 256
_SHA = re.compile(r"[0-9a-f]{40}")
_NEW_HIT = re.compile(r"NEW ratchet hit, holding the PR: (\S+)")
_WEAK_HIT = re.compile(r"^(tests/[\w./-]+\.py):\d+: \[[\w-]+\] ")
_STAMP = re.compile(r"^.*?\d{4}-\d\d-\d\dT[\d:.]+Z ?")
ROOM_WORKFLOW = ".github/workflows/portal-security.yml"
_RED_TEST = re.compile(r"^(?:FAILED|ERROR) (tests/\S+)")  # pytest's short summary in the room check


_METADATA_TREE_REFUSAL = "source tree changes generated metadata:"


def metadata_policy_id() -> str | None:
    """Pin the trusted coordinator code identity once per process, not per PR."""
    try:
        with Path(__file__).with_name("integration_queue.py").open("rb") as stream:
            source = stream.read(1_000_001)
    except OSError:
        return None
    return hashlib.sha256(source).hexdigest() if 0 < len(source) <= 1_000_000 else None


_METADATA_POLICY_ID = metadata_policy_id()


def is_metadata_tree_hold(entry: dict) -> bool:
    reason = entry.get("reason")
    return (isinstance(reason, str) and reason.startswith(_METADATA_TREE_REFUSAL)
            and not any(key in entry for key in ("approvals", "retirements", "hosted")))


def load(path: Path | None) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8")) if path else {}
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def store(data: dict, path: Path | None) -> None:
    if path is None:
        return
    data = dict(sorted(data.items(), key=lambda kv: kv[1].get("last", 0))[-MAX_ENTRIES:])
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, indent=1, sort_keys=True), encoding="utf-8")
    os.replace(tmp, path)


def record(path: Path | None, number: int, head: str, reason: str, now: float, *,
           hosted: dict | None = None,
           approvals: str | None = None,
           retirements: str | None = None,
           certain: bool = False) -> dict | None:
    """Count one refusal of (*number*, *head*) for *reason*; returns the stored entry.

    ``certain`` marks a verdict only a push can change (#10172): it backs off from the first refusal.
    """
    if path is None or not _SHA.fullmatch(head) or type(number) is not int or number < 1:
        return None
    reason = " ".join(str(reason).split())[:1500]  # every weak-test finding fits
    data = load(path)
    old = data.get(str(number))
    same = isinstance(old, dict) and old.get("head") == head and old.get("reason") == reason
    entry = {"head": head, "reason": reason, "count": (old.get("count", 0) + 1) if same else 1,
             "since": old.get("since", now) if same else now, "last": now,
             # One notice per head, even if the failing list changes between reruns.
             "notified": bool(isinstance(old, dict) and old.get("head") == head
                              and old.get("notified"))}
    if hosted is not None:
        entry["hosted"] = {"tests": list(hosted.get("tests") or [])[:20],
                           "url": str(hosted.get("url") or "")}
        if hosted.get("required") is True:
            entry["hosted"]["required"] = True
    if approvals is not None:  # the owner's approval configuration this verdict saw (#9014)
        entry["approvals"] = approvals
    if retirements is not None:  # likewise the approved test retirements (#8387)
        entry["retirements"] = retirements
    if certain:
        entry["certain"] = True
    if _METADATA_POLICY_ID and is_metadata_tree_hold(entry):
        entry["metadata_policy_id"] = _METADATA_POLICY_ID
    data[str(number)] = entry
    store(data, path)
    return entry


def mark_notified(path: Path | None, number: int, head: str) -> None:
    data = load(path)
    entry = data.get(str(number))
    if isinstance(entry, dict) and entry.get("head") == head:
        entry["notified"] = True
        store(data, path)


def carry(path: Path | None, number: int, old: str, new: str) -> None:
    """Keep a hold on the coordinator's own rewrite of the same author head (not a push)."""
    data = load(path)
    entry = data.get(str(number))
    if isinstance(entry, dict) and entry.get("head") == old and _SHA.fullmatch(new):
        entry["head"] = new
        # Publishing means the owner-approval check passed.
        if any(entry.pop(key, None) is not None for key in ("approvals", "retirements")):
            del data[str(number)]
        store(data, path)


def delay(entry: dict) -> float:
    """Seconds to wait after the last refusal before the next attempt."""
    if "hosted" in entry:  # a red check will not turn green by asking again every minute
        count = int(entry.get("count", 1))
        if count >= HOSTED_SETTLED:
            return float(BACKOFF_CAP)
        return min(BACKOFF_BASE * 2 ** min(max(count - 1, 0), 20), HOSTED_CAP)
    extra = int(entry.get("count", 0)) - (1 if entry.get("certain") else THRESHOLD)
    return 0.0 if extra < 0 else min(BACKOFF_BASE * 2 ** min(extra, 20), BACKOFF_CAP)


def suppressed(path: Path | None, number: int, head: str, now: float) -> dict | None:
    """The entry while PR *number* at *head* is still inside its backoff window, else None."""
    entry = load(path).get(str(number))
    if (not isinstance(entry, dict) or entry.get("head") != head
            or not isinstance(entry.get("last"), (int, float))
            or now - entry["last"] >= delay(entry)):
        return None
    # A verdict from older coordinator code is not evidence under the new
    # policy. Re-run the normal checks; record() pins a renewed refusal.
    if (_METADATA_POLICY_ID and is_metadata_tree_hold(entry)
            and entry.get("metadata_policy_id") != _METADATA_POLICY_ID):
        return None
    return entry


def needs_owner(entry: dict | None) -> bool:
    return bool(entry) and not entry.get("notified") and (
        "hosted" in entry or entry.get("count", 0) >= THRESHOLD)


def recovery(number: int, branch: str, tests: list[str]) -> str:
    """Copyable steps for the author; the ticket branch may carry coordinator commits."""
    ticket = re.match(r"sc/issue-([1-9][0-9]*)-", branch or "")
    start = f"python3 scripts/agent.py start {ticket[1]}" if ticket else "python3 scripts/agent.py start <ticket>"
    files = sorted({name.split("::")[0] for name in tests if re.fullmatch(r"tests/[\w./:\[\]-]+", name)})
    check = "python3 -m pytest -q " + (" ".join(files) if files else "<failing tests>")
    if any(name.startswith("weak:") for name in tests):
        check = ('python3 scripts/ci/weak_test_delta.py --base "$(git merge-base origin/develop HEAD)" '
                 '--head "$(git rev-parse HEAD)"')
    return "\n".join((
        "On the machine that shipped this PR (`start` will not fork a second branch elsewhere; a PR "
        "opened without ship is fixed by pushing to its branch the way it was opened):",
        "```sh",
        f"{start}   # resume this ticket's worktree, then cd into the printed path",
        f"python3 scripts/agent.py recover {ticket[1] if ticket else 'YOUR-TICKET'}   # takes in the coordinator's commits",
        "git fetch origin develop",
        "git merge origin/develop   # if src/version.py conflicts:",
        "#   git checkout origin/develop -- src/version.py && git commit --no-edit",
        "#   only inside that merge: a separate commit touching src/version.py or CHANGELOG.md is refused for good",
        f"{check}   # fix, then commit",
        f'python3 scripts/agent.py ship --message "fix: clear held checks on #{number}"',
        "```",
        "If ship refuses `src/version.py` (unlanded PATCH), follow the steps it prints. Never force-push."))


# Refusals no added commit can clear: the edit stays in the branch's history (#10175).
METADATA_REFUSALS = ("source history changes generated metadata", "source tree changes generated metadata")


def rebuild_steps(branch: str, pushed: str) -> list[str]:
    """Commands that replace a ticket branch's history with one commit free of release metadata.

    The merge base is the develop commit the branch already contains, so nothing newer on develop
    can be undone even if another worktree fetches meanwhile. *pushed* pins the overwrite; it is
    empty when the branch was never pushed.
    """
    steps = ['git reset --soft "$(git merge-base origin/develop HEAD)"   # your changes stay staged',
             "git checkout HEAD -- src/version.py CHANGELOG.md",
             "git diff --cached --stat   # must list only your own changes",
             'git commit -m "fix: <concrete result> (Refs #<ticket>)"']
    if pushed:
        steps.append(f"git push --force-with-lease=refs/heads/{branch}:{pushed} origin HEAD:refs/heads/{branch}")
    return [*steps, "python3 scripts/agent.py ship"]


def metadata_recovery(branch: str, head: str) -> str:
    ticket = re.match(r"sc/issue-([1-9][0-9]*)-", branch or "")
    branch = branch or "YOUR-BRANCH"   # no angle brackets: a shell reads them as redirects
    return "\n".join((
        "Rebuild your own PR branch as one commit, on the machine that shipped it. Commit any open work first; "
        "never do this to another agent's branch:",
        "```sh",
        f"python3 scripts/agent.py start {ticket[1] if ticket else 'YOUR-TICKET'}   # then cd into the printed path",
        "git fetch origin",
        f"git merge --ff-only {head}   # stop here if this fails",
        *rebuild_steps(branch, head),
        "```",
        "The pinned `--force-with-lease` is allowed on your own PR branch only; a plain `--force` is not."))


def owner_comment(number: int, entry: dict, branch: str = "") -> str:
    hosted = entry.get("hosted")
    if hosted is None:
        times = f"the same head {entry['count']} times" if entry["count"] > 1 else "this head"
        why = f"The coordinator has refused {times}. This is a fix only the author can make"
    else:
        why = f"Failed run: {hosted.get('url') or 'see the PR checks'}\n\nThe coordinator holds this head"
    if entry["reason"].startswith(METADATA_REFUSALS):
        steps = metadata_recovery(branch, entry["head"])
    else:
        steps = recovery(number, branch, (hosted or {}).get("tests", []))
    return (f"Integration cannot admit this PR at source head `{entry['head']}`: {entry['reason']}.\n\n"
            f"{why}; retries now back off and a new push is retried at once.\n\n{steps}")


def hosted_failure(gh, repo: str, candidate: str) -> dict:
    """Which hosted jobs and tests are red for *candidate*; best effort, never raises.

    *gh* runs one ``gh`` command and returns its stdout.
    """
    out = {"reason": "hosted identity workflow did not succeed", "tests": [], "url": ""}
    try:
        runs = json.loads(gh("api", f"repos/{repo}/actions/runs?head_sha={candidate}"
                                    "&event=pull_request&per_page=100"))["workflow_runs"]
        latest = [max(found, key=lambda r: r["id"]) for path in (".github/workflows/pr-identity.yml", ROOM_WORKFLOW)
                  if (found := [r for r in runs if r.get("path") == path])]
        bad = [run for run in latest if run.get("conclusion") not in (None, "success")]
        if not bad and latest and latest[-1].get("path") != ROOM_WORKFLOW:
            out["reason"] = ("the room check (auth, uploads and room control) did not start for this head; "
                             "close and reopen the PR, or push to it")
            return out
        out["url"] = bad[0].get("html_url", "") if bad else ""
        parts = []
        for run in bad:
            jobs = json.loads(gh("api", f"repos/{repo}/actions/runs/{run['id']}/jobs"))["jobs"]
            red = [j for j in jobs if j.get("conclusion") == "failure"]
            if not red:
                parts.append(f"hosted check {run.get('conclusion')}; rerun it: "
                             f"gh run rerun {run['id']} --failed --repo {repo}")
            for job in red:
                try:
                    log = gh("run", "view", "--repo", repo, "--job", str(job["id"]), "--log-failed")
                except Exception:  # noqa: BLE001 - the job name alone is still a true reason
                    log = ""
                lines = [_STAMP.sub("", line) for line in log.splitlines()]
                # The ratchet job also prints failures that are develop's, so only its verdict lines count.
                hit = _RED_TEST if run["path"] == ROOM_WORKFLOW else _NEW_HIT
                hits = list(dict.fromkeys(m[1] for line in lines if (m := hit.search(line))))
                out["tests"] += hits
                weak = [(m[1], line.strip()) for line in lines if (m := _WEAK_HIT.search(line))]
                out["tests"] += [f"weak:{path}" for path, _line in weak]
                hits += [line for _path, line in weak]
                if not hits:  # the last thing the job said before GitHub's own error marker
                    said = [s for s in lines if s.strip() and not s.startswith(("##[", " "))]
                    hits = said[-1:]
                parts.append(f"{job['name']} failed" + (": " + ", ".join(hits) if hits else ""))
        if parts:
            out["reason"] = "; ".join(parts)
    except Exception:  # noqa: BLE001 - explaining a hold must never break the sweep
        pass
    return out


def awaits_owner(entry: object) -> bool:
    """A hold only the owner's visual approval can lift (never an author fix)."""
    return isinstance(entry, dict) and "approvals" in entry


def describe(entry: dict, now: float) -> str:
    """One line for the queue report."""
    mins = max(0, int((now - entry.get("since", now)) // 60))
    if awaits_owner(entry):
        return f"waiting on owner for {mins} min: {entry.get('reason', '')}"
    state = "needs owner fix" if entry.get("count", 0) >= THRESHOLD else "held"
    return f"{state} x{entry.get('count', 0)} for {mins} min: {entry.get('reason', '')}"
