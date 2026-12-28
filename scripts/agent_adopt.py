"""``agent.py adopt N``: take over an idle open develop PR this host has no worktree for (#8968).

For PRs opened elsewhere (a hosted session) that ``start`` and ``recover`` can only DEFER.
Every doubt refuses. Nothing here pushes, rewrites or ships.
"""
from __future__ import annotations

from datetime import timedelta
import json
import os
from pathlib import Path
import re
import shlex
import uuid

IDLE = timedelta(minutes=30)
ABORTED = "adopt aborted:"
# Releases that record a refused attempt, not work by the PR's author.
_BOOKKEEPING = (ABORTED, "recover existing delivery, do not implement again")
_ZERO = "0" * 40


class Refused(Exception):
    pass


def _git(agent, *args: str) -> str:
    remote = args[0] in agent.agent_network.REMOTE_OPERATIONS
    done = (agent.agent_network.remote_command(list(args), cwd=agent.ROOT) if remote
            else agent._git_rc(*args))
    if done.returncode:
        why = ' '.join(args[:2])
        if remote:  # which ref and what kind of failure; never git's own text
            category = agent.agent_network.git_failure(done.returncode, done.stderr or "", missing_ref=False)
            why += f" {' '.join(args[2:])}: exit {done.returncode}, {category}"
        raise Refused(f"cannot establish git state ({why})")
    return done.stdout.strip()


def _recent(agent, stamp) -> bool:
    """Inside the idle window; future times count, unreadable ones refuse."""
    try:
        return agent.utcnow() - agent.parse_time(stamp) < IDLE
    except (TypeError, ValueError, AttributeError):
        raise Refused("unreadable activity timestamp") from None


def _coordinator_commit(agent, sha: str) -> bool:
    """The serial coordinator's develop merge or version-only PATCH commit."""
    parents = _git(agent, "show", "-s", "--format=%P", sha).split()
    subject = _git(agent, "show", "-s", "--format=%s", sha)
    if len(parents) == 2:
        return subject == agent.INTEGRATION_MERGE and any(
            agent._git_rc("merge-base", "--is-ancestor", p, "origin/develop").returncode == 0 for p in parents)
    return (len(parents) == 1 and subject.endswith(agent.ship_patch.MARKER)
            and _git(agent, "diff", "--name-only", parents[0], sha).split() == ["src/version.py"])


def _check_claims(agent, number: int, me: str) -> None:
    comments = [c for c in agent.issue_comments(number) if agent.trusted_author(c)]
    events = [e for e in agent.parse_events(comments) if e["issue"] == number and e["agent"] != me]
    if live := agent.active_claims(events, agent.utcnow()):
        raise Refused(f"live claim on #{number} by {live[0]['agent']}")
    # A bookkeeping release exempts only its own claim/release pair, never
    # the same identity's other work. IDs preserve publication order even
    # when a heartbeat updates an older claim's lease timestamp.
    bookkeeping = {c.get("id") for c in comments
                   if (c.get("body") or "").startswith("Released: ")
                   and any(mark in c["body"] for mark in _BOOKKEEPING)}
    noise, previous = set(), {}
    for event in events:
        who = event["agent"]
        prior = previous.get(who)
        if (event["kind"] == "release" and event["id"] in bookkeeping
                and prior is not None and prior["kind"] == "claim"
                and prior["id"] != event["id"]):
            noise.update((prior["id"], event["id"]))
        previous[who] = event
    for event in events:
        if event["id"] not in noise and agent.utcnow() - event["at"] < IDLE:
            raise Refused(f"claim activity by {event['agent']} in the last 30 minutes")
    for c in comments:
        if (c.get("body") or "").startswith("Progress:") and _recent(agent, c.get("created_at")):
            raise Refused("progress was recorded on the issue in the last 30 minutes")


def _check_commits(agent, sha: str) -> None:
    rows = _git(agent, "log", "--format=%H %ct", f"origin/develop..{sha}").splitlines()
    source = 0
    for row in rows:
        commit, when = row.split()
        if _coordinator_commit(agent, commit):
            continue
        source += 1
        if agent.utcnow().timestamp() - int(when) < IDLE.total_seconds():
            raise Refused(f"commit {commit[:12]} is less than 30 minutes old")
    if not source:
        raise Refused("the PR has no source commit beyond develop")


def _check_pushes(agent, branch: str) -> None:
    """Commit dates are client clocks, so also judge GitHub's own push times."""
    rows = agent.gh(f"repos/{agent.REPO}/activity?ref=refs/heads/{branch}&per_page=100")
    if not isinstance(rows, list) or not rows or not all(isinstance(r, dict) for r in rows):
        raise Refused("cannot read the branch's push history")
    recent = [r for r in rows if _recent(agent, r.get("timestamp"))]
    if len(recent) == 100:
        raise Refused("too many recent pushes to judge")
    for row in recent:
        before, after = row.get("before"), row.get("after")
        if row.get("activity_type") not in ("push", "branch_creation") or not before or not after:
            raise Refused(f"recent {row.get('activity_type')} on the branch")
        exclude = ["^origin/develop"] + ([] if before == _ZERO else [f"^{before}"])
        pushed = _git(agent, "rev-list", after, *exclude).split()
        if not pushed or not all(_coordinator_commit(agent, c) for c in pushed):
            raise Refused("the branch was pushed to in the last 30 minutes")


def _check_host(agent, number: int, branch: str, sha: str) -> None:
    prefix = f"branch refs/heads/sc/issue-{number}-"
    for block in _git(agent, "worktree", "list", "--porcelain").split("\n\n"):
        if any(line.startswith(prefix) for line in block.splitlines()):
            raise Refused(f"this host already has a worktree for #{number} "
                          f"({block.splitlines()[0]}); use `agent.py start {number}`")
    local = agent._git_rc("rev-parse", "--verify", "-q", f"refs/heads/{branch}")
    if local.returncode not in (0, 1) or (local.returncode == 0 and local.stdout.strip() != sha):
        raise Refused(f"local branch {branch} differs from the PR head; inspect it first")


def inspect(agent, number: int, me: str = "", *, expected=None) -> tuple[int, str, str]:
    """(PR number, branch, head SHA) when every safeguard holds; otherwise Refused."""
    prs = agent.open_ticket_prs().get(number, [])
    if len(prs) != 1:
        raise Refused(f"need exactly one open same-repository sc/issue-{number}-* develop PR, found {len(prs)}")
    pr, branch = prs[0]
    if not re.fullmatch(rf"sc/issue-{number}-[A-Za-z0-9._-]+", branch):
        raise Refused("unexpected branch name")
    row = agent.gh(f"repos/{agent.REPO}/pulls/{pr}")
    try:
        head, sha = row["head"], row["head"]["sha"]
        same = (row["state"] == "open" and row["base"]["ref"] == "develop" and head["ref"] == branch
                and head["repo"]["full_name"].casefold() == agent.REPO.casefold())
    except (KeyError, TypeError, AttributeError):
        raise Refused(f"cannot read PR #{pr}") from None
    if not same or not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{40}", sha):
        raise Refused(f"PR #{pr} is not an open same-repository develop PR")
    if expected is not None:
        labels = row.get("labels")
        if ((pr, branch, sha) != expected or row.get("draft") is not False
                or "auto_merge" not in row or row["auto_merge"] is not None
                or not isinstance(labels, list) or not any(isinstance(label, dict)
                    and label.get("name") == "sc-integration-ready" for label in labels)):
            raise Refused("held PR authority or exact head changed")
    _check_claims(agent, number, me)
    _git(agent, "fetch", "-q", "origin", "develop")
    _git(agent, "fetch", "-q", "origin", branch)
    if agent.remote_branch_tip(branch) != ("ok", sha):
        raise Refused("remote branch does not match the PR head")
    _check_host(agent, number, branch, sha)
    _check_commits(agent, sha)
    _check_pushes(agent, branch)
    return pr, branch, sha


def _prepare(agent, number: int, issue: dict, identity: str, found: tuple[int, str, str],
             why: str, ttl: int) -> Path:
    """Create the worktree and records; undo the local half on any failure."""
    pr, branch, sha = found
    target = agent.worktree_pool() / f"smoothcast-issue-{number}-{uuid.uuid4().hex[:8]}"
    existed = agent._git_rc("rev-parse", "--verify", "-q", f"refs/heads/{branch}").returncode == 0
    add = ([str(target), branch] if existed else ["--no-track", "-b", branch, str(target), sha])
    try:
        _git(agent, "worktree", "add", *add)
        folder = Path(_git(agent, "-C", str(target), "rev-parse", "--absolute-git-dir"))
        base = _git(agent, "rev-parse", "origin/develop")
        files = _git(agent, "diff", "--name-only", f"origin/develop...{sha}").split()
        journal = {"issue": number, "title": issue.get("title") or "", "files": sorted(files),
                   "source_head": base, "branch": branch, "started_at": agent.utcnow().isoformat(),
                   "lease_phase": "work", "lease_ttl": ttl, "adopted_pr": pr}
        (folder / "sc-agent-task.json").write_text(json.dumps(journal, indent=2) + "\n", encoding="utf-8")
        (folder / "sc-agent-id").write_text(identity + "\n", encoding="utf-8")
        packet = agent.issue_context_packet(number, issue, agent.issue_comments(number), base)
        (folder / "sc-agent-brief.md").write_text(packet, encoding="utf-8")
        body = (f"Adopted by `{identity}` with `agent.py adopt {number}`, from head `{sha}`.\n"
                f"Why: {why}\n"
                "Checked first: no live claim, and no author commit, push or claim activity on the "
                "ticket in the last 30 minutes. History is not rewritten.")
        posted = agent.gh("-X", "POST", f"repos/{agent.REPO}/issues/{pr}/comments", "-f", f"body={body}")
        if not isinstance(posted, dict) or type(posted.get("id")) is not int:
            raise Refused("GitHub did not confirm the adoption record on the PR")
    except BaseException:
        agent._git_rc("worktree", "remove", "--force", str(target))  # only the tree made above
        if not existed:
            agent._git_rc("branch", "-D", branch)  # still the remote's commit: nothing is lost
        raise
    return target


def run(agent, a) -> int:
    number, why = a.number, " ".join(a.why.split())
    if not why or "<!--" in why:
        print("--why must say why this PR is being adopted (plain text)")
        return 2
    try:
        issue = agent.load_issue(number)
        if issue.get("state") != "open":
            raise Refused(f"issue #{number} is not open")
        expected = getattr(a, "expected_repair", None)
        found = inspect(agent, number, expected=expected)
    except Refused as exc:
        print(f"ADOPT REFUSED #{number}: {exc}")
        return 3
    previous = os.environ.get("SC_AGENT")
    identity = f"{previous or 'agent'}-{uuid.uuid4().hex[:8]}"
    os.environ["SC_AGENT"] = identity
    try:
        files = _git(agent, "diff", "--name-only", f"origin/develop...{found[2]}").split()
        claim = agent.argparse.Namespace(number=number, files=",".join(files), ttl=None, fresh_issue=issue,
                                         phase="work", advisory_ship_leases=True, exact_files=True)
        if code := agent.cmd_claim(claim):
            return code
        try:
            if inspect(agent, number, identity, expected=expected) != found:  # again, now that rivals are fenced
                raise Refused("the PR changed while it was being claimed")
            target = _prepare(agent, number, issue, identity, found, why, claim.effective_ttl)
        except BaseException as exc:
            agent.release(number, f"{ABORTED} {type(exc).__name__}")
            if not isinstance(exc, Exception):
                raise
            print(f"ADOPT REFUSED #{number}: {exc}")
            return 3 if isinstance(exc, Refused) else 4
    except Refused as exc:
        print(f"ADOPT REFUSED #{number}: {exc}")
        return 3
    finally:
        if previous is None:
            os.environ.pop("SC_AGENT", None)
        else:
            os.environ["SC_AGENT"] = previous
    print(f"ADOPTED PR #{found[0]} for issue #{number} at {found[2][:12]} on {found[1]}")
    print(f"  cd {shlex.quote(str(target))}")
    print("  review the PR, then ship with: python3 scripts/agent.py ship --message 'fix: concrete outcome'")
    return 0
