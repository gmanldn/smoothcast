"""Replay delivery notices from a verified, merged strict-promotion PR.

This is advisory bookkeeping, not ticket acceptance or a branch writer.
Run serially outside qualification; checkpoints live on the promotion PR.
"""
from __future__ import annotations

import argparse
import re
import time

import promote_test as pt

PAGE_LIMIT = 20
REQUEST_LIMIT = 300
BATCH_LIMIT = 200
TIME_LIMIT = 480


class Budget:
    def __init__(self, call, clock=time.monotonic, pause=time.sleep):
        self.call, self.clock, self.pause = call, clock, pause
        self.remaining = REQUEST_LIMIT
        self.deadline = clock() + TIME_LIMIT

    def __call__(self, path, method="GET", payload=None, ok_missing=False):
        if self.remaining <= 0 or self.clock() >= self.deadline:
            raise pt.PromoteError("notification replay budget exhausted")
        self.remaining -= 1
        if method == "POST":
            self.pause(1.1)  # serial writes; no burst of secondary-limit requests
        return self.call(path, method, payload, ok_missing=ok_missing)


def promotion_record(repo, number, call):
    """Fail closed on stale, fabricated, baseline-red or non-promotion records."""
    pr = call(f"repos/{repo}/pulls/{number}")
    body = pr.get("body") or ""
    sha = pt._check_sha(pr["head"]["sha"])
    previous = pt._check_sha(pr["base"]["sha"])
    run_match = re.findall(rf"(?m)^- Evidence: https://github\.com/{re.escape(repo)}/actions/runs/([1-9][0-9]*)$", body)
    if (pr.get("number") != number or pr.get("merged") is not True
            or pr.get("author_association") != "OWNER"
            or pr["head"]["ref"] != pt.promote_branch(sha) or pr["base"]["ref"] != pt.TEST
            or pr["head"]["repo"]["full_name"] != repo or pr["base"]["repo"]["full_name"] != repo
            or previous == sha or not pt.is_ancestor(previous, sha)
            or not pt.is_ancestor(sha, pt.remote_tip(pt.TEST) or "")
            or not pt.is_ancestor(sha, pt.remote_tip(pt.DEVELOP) or "")
            or not re.search(rf"(?m)^- Tested commit: `{sha}` \(v[0-9.]+\)$", body)
            or not re.search(rf"(?m)^- Previous test: `{previous}` \(v[0-9.]+\)$", body)
            or len(run_match) != 1
            or any(f"- {lane}: **success**" not in body
                   for lane in ("browser", "regressions", "strict-release", "verify"))):
        raise pt.PromoteError("not a verified strict promotion record")
    run_id = int(run_match[0])
    endpoint = f"repos/{repo}/actions/runs/{run_id}"
    run = call(endpoint)
    attempt = run.get("run_attempt")
    if (run.get("id") != run_id or run.get("head_sha") != sha
            or run.get("head_branch") != pt.DEVELOP
            or run.get("path") != ".github/workflows/qualify-test.yml"
            or run.get("status") != "completed" or run.get("conclusion") != "success"
            or type(attempt) is not int or attempt <= 0):
        raise pt.PromoteError("qualification run is not a completed exact-SHA success")
    jobs = call(endpoint + f"/attempts/{attempt}/jobs?per_page=100")
    rows = jobs.get("jobs")
    if (not isinstance(rows, list) or jobs.get("total_count") != len(rows) or len(rows) >= 100
            or any(sum(j.get("name") == name and j.get("conclusion") == "success"
                       for j in rows) != 1 for name in (
                           "Strict release qualification verdict", "Promote test or record red"))):
        raise pt.PromoteError("missing exact-attempt strict promotion jobs")
    return sha, previous, run_id, attempt


def comments(repo, number, call):
    for page in range(1, PAGE_LIMIT + 1):
        rows = call(f"repos/{repo}/issues/{number}/comments?per_page=100&page={page}")
        if not isinstance(rows, list):
            raise pt.PromoteError("invalid comment page")
        yield from rows
        if len(rows) < 100:
            return
    raise pt.PromoteError("comment pagination budget exhausted; no unsafe dedupe")


def cursor_marker(sha, run_id, attempt, last):
    return f"<!-- sc-delivery-replay v1 sha={sha} run={run_id} attempt={attempt} last={last} -->"


def replay(repo, number, *, call=pt.api, dry_run=False):
    budget = Budget(call)
    sha, previous, run_id, attempt = promotion_record(repo, number, budget)
    version = pt.version_label(pt.git("show", f"{sha}:src/version.py"))
    tickets = pt.covered_tickets(pt.git("log", "--no-merges", "--format=%B", f"{previous}..{sha}"))
    valid = set(tickets)
    pattern = re.compile(rf"(?m)^<!-- sc-delivery-replay v1 sha={sha} run={run_id} attempt={attempt} last=([0-9]+) -->$")
    last = 0
    for row in comments(repo, number, budget):
        if row.get("author_association") == "OWNER":
            match = pattern.search(row.get("body") or "")
            if match and int(match[1]) in valid:
                last = max(last, int(match[1]))
    start = last
    remaining = [n for n in tickets if n > last]
    marked = skipped = 0
    error = None
    try:
        for ticket in remaining[:BATCH_LIMIT]:
            issue = budget(f"repos/{repo}/issues/{ticket}", ok_missing=True)
            if not issue or "pull_request" in issue or issue.get("state") != "open":
                skipped += 1
            elif any(pt.tested_marker(ticket, sha) in (c.get("body") or "")
                     and c.get("author_association") == "OWNER"
                     for c in comments(repo, ticket, budget)):
                skipped += 1
            else:
                if not dry_run:
                    budget(f"repos/{repo}/issues/{ticket}/comments", "POST", {"body": pt.tested_comment(
                        issue=ticket, sha=sha, previous=previous, version=version,
                        run_url=f"https://github.com/{repo}/actions/runs/{run_id}")})
                marked += 1
            last = ticket  # only advance after completed processing
    except pt.PromoteError as exc:
        error = str(exc)
    if last > start and not dry_run:
        # One reserved checkpoint write even after the batch's request budget.
        # If it fails, replay deduplicates all successfully posted notices.
        time.sleep(1.1)
        call(f"repos/{repo}/issues/{number}/comments", "POST", {"body":
             f"Delivery notice replay: through #{last}; no acceptance asserted.\n"
             + cursor_marker(sha, run_id, attempt, last)})
    outstanding = sum(n > last for n in tickets)
    print(f"{'would mark' if dry_run else 'marked'} {marked}; skipped {skipped}; "
          f"unprocessed references {outstanding}; promotion #{number}")
    if error:
        print(f"::warning::replay stopped safely: {error}")
        return 1
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--promotion-pr", type=int, required=True)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    try:
        if args.promotion_pr <= 0:
            raise pt.PromoteError("positive promotion PR number required")
        return replay(pt.REPOSITORY, args.promotion_pr, dry_run=args.dry_run)
    except (pt.PromoteError, KeyError, TypeError, ValueError) as exc:
        print(f"::error::delivery replay refused: {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
