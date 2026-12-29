#!/usr/bin/env python3
"""Owner only: merge the release PR that promote.py opened into develop (#9285).

    admit_release.py --tag vX.Y.0           # says what would happen; changes nothing
    admit_release.py --tag vX.Y.0 --apply   # admits and merges the PR

The required check on develop refuses every release PR unless the repository variable
``SC_RELEASE_ADMISSION`` describes this exact merge, and one value lives for two minutes at
most (``release_admission.py``). So no one can set it by hand in time. This takes the
integration lease, sets the variable, runs the check again by closing and reopening the PR,
merges only on a pass, and always removes the variable and gives the lease back.

It needs the Runner's own receipt of the publication, creates no tag or release, never
pushes a branch and never touches main. The server still enforces the required check.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import secrets
import subprocess
import sys
import time
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import integration_queue as queue
from check_release_authority import release_tag_for
from check_version_history import parse_version
from release_admission import MAX_WINDOW
from release_reconciliation import verify_structure

VARIABLE = "SC_RELEASE_ADMISSION"
CHECK = "Fresh develop and release identity"
RECEIPT = Path.home() / ".local/state/smoothcast-runner/promotion_receipt.json"
CHECK_WAIT = 100.0  # the check takes about 30 s, and refuses itself once the grant is too old
SETTLE = 2.0


class Refused(RuntimeError):
    """Nothing was merged. The message says what to do."""


class GitHub:
    def pull_requests(self) -> list[dict]:
        return json.loads(queue.gh("pr", "list", "--state", "open", "--base", "develop", "--limit", "100",
                                   "--json", "number,headRefName,headRefOid,isCrossRepository"))

    def checks(self, head: str) -> list[dict]:
        name = CHECK.replace(" ", "%20")
        path = f"repos/{queue.REPO}/commits/{head}/check-runs?check_name={name}&filter=all&per_page=100"
        return json.loads(queue.run("gh", "api", path))["check_runs"]

    def set_variable(self, value: str) -> None:
        queue.gh("variable", "set", VARIABLE, "--body", value)

    def clear_variable(self) -> None:
        names = json.loads(queue.gh("variable", "list", "--json", "name"))
        if any(row["name"] == VARIABLE for row in names):
            queue.gh("variable", "delete", VARIABLE)

    def close(self, number: int) -> None:
        queue.gh("pr", "close", str(number))

    def reopen(self, number: int) -> None:
        queue.gh("pr", "reopen", str(number))

    def merge(self, number: int, head: str) -> None:
        queue.run("gh", "api", "--method", "PUT", f"repos/{queue.REPO}/pulls/{number}/merge",
                  "-f", f"sha={head}", "-f", "merge_method=merge")


def receipt_digest(path: Path, *, tag: str, tag_object: str, candidate: str, head: str,
                   branch: str) -> str:
    """The SHA-256 of the Runner's receipt, if it published exactly this and every check passed.

    A PR rebuilt on a newer develop has its own branch and head; the tag and commit stay the same.
    """
    try:
        raw = path.read_bytes()
        row = json.loads(raw)
        checks = row["release_checks"]
        wanted = {"tag": tag, "tag_object": tag_object, "head": candidate, "phase": "published"}
        if branch == f"release/{tag}":
            wanted |= {"branch": branch, "merge": head}
        wrong = [key for key, value in wanted.items() if row.get(key) != value]
        if checks.get("ready") is not True or checks.get("commit") != candidate:
            wrong.append("release_checks")
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise Refused(f"cannot use the Runner's receipt {path}: {exc}") from exc
    if wrong:
        raise Refused(f"the Runner's receipt does not match this publication: {', '.join(wrong)}")
    return hashlib.sha256(raw).hexdigest()


def plan(github: Any, tag: str, receipt: Path) -> dict:
    """The exact identities of the one release PR that can merge now, or a refusal. Read-only."""
    base = queue.remote_base()
    branches = [f"release/{tag}-reconcile-{base}", f"release/{tag}"]
    release_tag_for(branches[1], base)
    rows = github.pull_requests()
    found = [row for name in branches for row in rows
             if row["headRefName"] == name and not row["isCrossRepository"]]
    if not found:
        raise Refused(f"there is no open PR from {branches[1]} into develop")
    branch, head = found[0]["headRefName"], queue.identity(found[0]["headRefOid"])
    queue.git("fetch", "--quiet", "--no-tags", "origin", "refs/heads/develop", f"refs/heads/{branch}",
              f"refs/tags/{tag}")
    refs = {name: sha for sha, name in (line.split() for line in queue.git(
        "ls-remote", "origin", f"refs/tags/{tag}", f"refs/tags/{tag}^{{}}").splitlines())}
    tag_object, candidate = refs.get(f"refs/tags/{tag}", ""), refs.get(f"refs/tags/{tag}^{{}}", "")
    if not tag_object or not candidate:
        raise Refused(f"{tag} is not an annotated tag on GitHub")
    if queue.git("rev-parse", f"{head}~1^1") != base:
        raise Refused("develop moved after promote.py --apply, so this PR can no longer merge; see "
                      "'If develop moved' in docs/RELEASE_FLOW.md")
    verify_structure(Path.cwd(), base, candidate, head, branch, parse_version=parse_version)
    digest = receipt_digest(receipt, tag=tag, tag_object=tag_object, candidate=candidate, head=head,
                            branch=branch)
    return {"number": found[0]["number"], "branch": branch, "base": base, "head": head,
            "candidate": candidate, "tag_object": tag_object, "qualification_sha256": digest}


def await_check(github: Any, head: str, seen: set[int], *, clock: Any, sleep: Any) -> None:
    """Wait for a check run that started after ours was requested; an older verdict never counts."""
    deadline = clock() + CHECK_WAIT
    while clock() < deadline:
        rows = [row for row in github.checks(head) if row["id"] not in seen]
        if rows and (latest := max(rows, key=lambda row: row["id"]))["status"] == "completed":
            if latest["conclusion"] == "success":
                return
            raise Refused(f"the required check ended as {latest['conclusion']}: {latest.get('html_url', '')}")
        sleep(SETTLE)
    raise Refused(f"the required check did not finish within {CHECK_WAIT:.0f} s; run this command again")


def admit(github: Any, facts: dict, *, clock: Any = time.time, sleep: Any = time.sleep) -> None:
    """Hold the lease, attest, re-run the check and merge. Undo the lease and variable always."""
    request = secrets.token_hex(16)
    holder = f"promotion:{request}"
    number, head = facts["number"], facts["head"]
    if not queue.lease_acquire(holder):
        raise Refused("the integration coordinator is busy; stop it and run this command again in 2 minutes")
    closed = False
    try:
        lease, record = queue.lease_read()
        if not lease or not record or record["holder"] != holder:
            raise Refused("the integration lease was lost; run this command again")
        issued = int(clock())
        seen = {row["id"] for row in github.checks(head)}
        github.set_variable(json.dumps({
            "schema": 1, **{key: facts[key] for key in ("base", "head", "candidate", "tag_object",
                                                        "qualification_sha256")},
            "lease_sha": lease, "request_id": request, "issued": issued,
            "deadline": min(issued + MAX_WINDOW, record["expires"]), "lease_expires": record["expires"],
        }, sort_keys=True))
        closed = True  # set first: a close that reported an error may still have happened
        github.close(number)
        github.reopen(number)
        closed = False
        await_check(github, head, seen, clock=clock, sleep=sleep)
        if queue.lease_read() != (lease, record) or record["expires"] <= clock():
            raise Refused("the integration lease ended before the merge; run this command again")
        if queue.remote_base() != facts["base"]:
            raise Refused("develop moved before the merge; see 'If develop moved' in docs/RELEASE_FLOW.md")
        github.merge(number, head)
    finally:
        for undo in (*([lambda: github.reopen(number)] if closed else []),
                     github.clear_variable, lambda: queue.lease_release(holder)):
            try:
                undo()
            except (queue.Refused, OSError, ValueError, subprocess.SubprocessError) as exc:
                print(f"CLEAN UP BY HAND: {exc}. Check that PR #{number} is open or merged and that "
                      f"`gh variable list` does not show {VARIABLE}.", file=sys.stderr)


def main(argv: list[str] | None = None, *, github: Any = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--tag", required=True)
    parser.add_argument("--receipt", type=Path, default=RECEIPT)
    parser.add_argument("--apply", action="store_true", help="owner only: admit and merge the PR")
    args = parser.parse_args(argv)
    github = github or GitHub()
    try:
        facts = plan(github, args.tag, args.receipt)
        if not args.apply:
            print(json.dumps({"dry_run": True, **facts}, indent=1))
            return 0
        admit(github, facts)
        queue.git("fetch", "--quiet", "--no-tags", "origin", "refs/heads/develop")
        if not queue.ancestor(facts["head"], "FETCH_HEAD"):
            raise Refused(f"GitHub accepted the merge of PR #{facts['number']}, but develop does not show it yet")
    except (Refused, queue.Refused, ValueError, RuntimeError, OSError, KeyError,
            subprocess.SubprocessError) as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 1
    print(f"PR #{facts['number']} is merged; develop now continues after {args.tag}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
