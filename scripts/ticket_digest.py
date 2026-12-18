#!/usr/bin/env python3
"""Bounded, read-only GitHub Issue digest for SmoothCast agents.

GitHub Issues are the sole backlog authority. Compact metadata helps select
one issue without downloading all bodies and comments. Read-only; no committed
backlog cache or issue mutations.

Typical use:
    python3 scripts/ticket_digest.py --next
    python3 scripts/ticket_digest.py --priority P0 --limit 20
    python3 scripts/ticket_digest.py --show 23 --history 6
    python3 scripts/ticket_digest.py --show 23 [--comments]  # diagnostic, unbounded

`--history KEEP` is the sanctioned cold-start read: the newest durable records,
byte-capped, with explicit kept/omitted counts. `--comments` prints every
comment and grows with each receipt, so prefer `--history` for agent context.

`--next` skips tickets with a live claim or open ticket PR (#2433).
Sizes are characters/bytes, not measured model tokens.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import shutil
import subprocess
import sys
from typing import Any, Iterable, Sequence

import gh_tally

DEFAULT_REPOSITORY = "gmanldn/smoothcast"
DEFAULT_LIMIT = 30
DEFAULT_SCAN = 300
MAX_LIMIT = 200
MAX_SCAN = 500
TITLE_LIMIT = 88
LABEL_LIMIT = 24
PRIORITY_RE = re.compile(r"^\[(P[0-2])\]")
LEGACY_RE = re.compile(r"\[(SC-\d{3})\]")
DISPLAY_PREFIX_RE = re.compile(r"^\[P[0-2]\](?:\[SC-\d{3}\])?\s*")
PRIORITY_RANK = {"P0": 0, "P1": 1, "P2": 2, "P3": 3}
SKIP_LABELS = {"epic", "icebox", "needs-human", "in-flight", "needs-split", "verify-close",
               "awaiting-verification"}
LIST_FIELDS = "number,title,state,labels,assignees,updatedAt,url"
VIEW_FIELDS = "number,title,state,labels,assignees,updatedAt,url,body"
# Cold-start history budget (#1749). A fresh session needs the newest durable
# records, not the whole receipt log; the issue page keeps the full history.
HISTORY_MAX_BYTES = 4096
HISTORY_RECORD_BYTES = 512
HISTORY_FIELDS = ("Progress", "Implementation", "Handover", "Remaining",
                  "Commit", "Verification", "Files", "Checklist", "Test", "Blocker")
HISTORY_FIELD_RE = re.compile(r"^(?:%s):\s*\S" % "|".join(HISTORY_FIELDS))


class DigestError(RuntimeError):
    """A bounded, user-actionable failure."""


def clamp_limit(value: int) -> int:
    return max(1, min(int(value), MAX_LIMIT))


def clamp_scan(value: int) -> int:
    return max(1, min(int(value), MAX_SCAN))


def priority_of(title: str) -> str:
    match = PRIORITY_RE.match(title.strip())
    return match.group(1) if match else "P3"


def legacy_id_of(title: str) -> str:
    match = LEGACY_RE.search(title)
    return match.group(1) if match else ""


def display_title(title: str) -> str:
    return DISPLAY_PREFIX_RE.sub("", title, count=1)


def _logins(people: Any) -> list[str]:
    if not isinstance(people, list):
        return []
    names = []
    for person in people:
        if isinstance(person, dict) and person.get("login"):
            names.append(str(person["login"]))
    return names


def normalize(issue: dict[str, Any]) -> dict[str, Any]:
    title = " ".join(str(issue.get("title") or "").split())
    labels = sorted(
        str(label["name"])
        for label in issue.get("labels") or []
        if isinstance(label, dict) and label.get("name")
    )
    return {
        "number": int(issue["number"]),
        "title": title,
        "priority": priority_of(title),
        "legacy": legacy_id_of(title),
        "state": str(issue.get("state") or "OPEN").lower(),
        "labels": labels,
        "claim": _logins(issue.get("assignees")),
        "updated": str(issue.get("updatedAt") or ""),
        "url": str(issue.get("url") or ""),
    }


def sort_for_listing(issues: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(
        issues,
        key=lambda issue: (
            PRIORITY_RANK.get(issue["priority"], 99),
            _descending(issue["updated"]),
            issue["number"],
        ),
    )


_MERGED_SUBJECT = re.compile(r"\(#\d+\)\s*$")


def landed_numbers(subjects: Iterable[str]) -> set[int]:
    """Issue numbers named by merged-PR subjects (``... Refs #N ... (#PR)``)."""
    found: set[int] = set()
    for subject in subjects:
        if _MERGED_SUBJECT.search(subject):
            body = _MERGED_SUBJECT.sub("", subject)
            found.update(int(n) for n in re.findall(r"Refs #(\d+)", body))  # primary ticket only
            # "fix(ui): thing (#ticket) (#pr)": the first of two trailing refs is the ticket.
            pair = re.search(r"\(#(\d+)\)\s*$", body)
            if pair:
                found.add(int(pair.group(1)))
    return found


def recently_landed(days: int = 14) -> set[int]:
    """Best effort: tickets already referenced by merged develop work."""
    try:
        out = subprocess.run(
            ["git", "log", "origin/develop", f"--since={days}.days", "--format=%s"],
            capture_output=True, text=True, timeout=20, check=True).stdout
    except (OSError, subprocess.SubprocessError):
        return set()
    return landed_numbers(out.splitlines())


def deprioritise_landed(issues: list[dict[str, Any]], landed: set[int]) -> list[dict[str, Any]]:
    """Stable: tickets with merged work go last, so fresh work is picked first."""
    return ([i for i in issues if i["number"] not in landed]
            + [i for i in issues if i["number"] in landed])


def sort_for_next(issues: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(
        issues,
        key=lambda issue: (
            PRIORITY_RANK.get(issue["priority"], 99),
            issue["updated"],
            issue["number"],
        ),
    )


def _descending(text: str) -> tuple[int, ...]:
    # ISO-8601 UTC timestamps sort lexicographically. Negating ordinals keeps
    # the same key type without reversing the whole sort.
    return tuple(-ord(char) for char in text)


def matches(
    issue: dict[str, Any],
    priorities: Sequence[str] = (),
    labels: Sequence[str] = (),
    claimed: bool | None = None,
) -> bool:
    if priorities and issue["priority"] not in priorities:
        return False
    if labels:
        available = {label.casefold() for label in issue["labels"]}
        if any(label.casefold() not in available for label in labels):
            return False
    if claimed is True and not issue["claim"]:
        return False
    if claimed is False and issue["claim"]:
        return False
    return True


def truncate(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 1)].rstrip() + "…"


def format_issue(issue: dict[str, Any]) -> str:
    legacy = f" {issue['legacy']}" if issue["legacy"] else ""
    claim = ",".join(issue["claim"]) or "-"
    labels = truncate(",".join(issue["labels"]), LABEL_LIMIT) or "-"
    updated = issue["updated"][:10] or "----------"
    title = truncate(display_title(issue["title"]), TITLE_LIMIT)
    return (
        f"#{issue['number']} {issue['priority']}{legacy} {claim} "
        f"{updated} {labels} {title}"
    )


def priority_counts(issues: Iterable[dict[str, Any]]) -> dict[str, int]:
    counts = {priority: 0 for priority in ("P0", "P1", "P2", "P3")}
    for issue in issues:
        counts[issue["priority"]] = counts.get(issue["priority"], 0) + 1
    return counts


def _run_gh(args: Sequence[str], timeout: int = 30) -> str:
    gh_tally.note(args)
    if shutil.which("gh") is None:
        raise DigestError(
            "GitHub CLI 'gh' is not installed. Install it and run 'gh auth login'."
        )
    try:
        result = subprocess.run(
            ["gh", *args],
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        raise DigestError(f"gh timed out after {timeout}s") from None
    except OSError as exc:
        raise DigestError(f"gh could not start: {type(exc).__name__}") from None
    if result.returncode != 0:
        detail = " ".join((result.stderr or "").split())[:600]
        raise DigestError(f"gh exited {result.returncode}: {detail or 'no detail'}")
    return result.stdout


def _graphql_blocked(error: DigestError) -> bool:
    """`gh issue …` uses GraphQL, which some proxied sessions answer with 403."""
    text = str(error)
    return "HTTP 403" in text or "graphql" in text.lower()


def _rest_issue(issue: dict[str, Any]) -> dict[str, Any]:
    """Map a REST issue to the field names `gh issue --json` returns."""
    return {
        "number": issue.get("number"),
        "title": issue.get("title"),
        "state": str(issue.get("state") or "open").upper(),
        "labels": issue.get("labels"),
        "assignees": issue.get("assignees"),
        "updatedAt": issue.get("updated_at"),
        "url": issue.get("html_url"),
        "body": issue.get("body"),
    }


def _rest_json(path: str, params: dict[str, str] | None = None) -> Any:
    args = ["api", path, "--method", "GET"]
    for key, value in (params or {}).items():
        args.extend(["-f", f"{key}={value}"])
    try:
        return json.loads(_run_gh(args))
    except json.JSONDecodeError:
        raise DigestError("gh returned invalid JSON") from None


def _rest_list(
    repository: str, state: str, scan: int, search: str | None, labels: Sequence[str]
) -> list[dict[str, Any]]:
    limit = clamp_scan(scan)
    if search:
        query = f"repo:{repository} is:issue {search}"
        if state != "all":
            query += f" is:{state}"
        query += "".join(f' label:"{label}"' for label in labels)
        found: list[Any] = []
        page = 1
        while len(found) < limit:
            data = _rest_json(
                "search/issues",
                {"q": query, "per_page": "100", "page": str(page)},
            )
            items = data.get("items") if isinstance(data, dict) else None
            if not isinstance(items, list) or not items:
                break
            found.extend(items)
            page += 1
        return [_rest_issue(i) for i in found[:limit] if isinstance(i, dict)]
    found = []
    page = 1
    while len(found) < limit:
        params = {"state": state, "per_page": "100", "page": str(page)}
        if labels:
            params["labels"] = ",".join(labels)
        data = _rest_json(f"repos/{repository}/issues", params)
        if not isinstance(data, list) or not data:
            break
        # The issues endpoint also returns pull requests.
        found.extend(i for i in data if isinstance(i, dict) and "pull_request" not in i)
        page += 1
    return [_rest_issue(i) for i in found[:limit]]


def fetch_issues(
    repository: str,
    state: str,
    scan: int,
    search: str | None = None,
    labels: Sequence[str] = (),
) -> list[dict[str, Any]]:
    args = [
        "issue",
        "list",
        "--repo",
        repository,
        "--state",
        state,
        "--limit",
        str(clamp_scan(scan)),
        "--json",
        LIST_FIELDS,
    ]
    if search:
        args.extend(["--search", search])
    for label in labels:
        args.extend(["--label", label])
    try:
        payload = json.loads(_run_gh(args))
    except json.JSONDecodeError:
        raise DigestError("gh returned invalid JSON") from None
    except DigestError as error:
        if not _graphql_blocked(error):
            raise
        payload = _rest_list(repository, state, scan, search, labels)
    if not isinstance(payload, list):
        raise DigestError("gh returned an unexpected issue payload")
    return [
        normalize(issue)
        for issue in payload
        if isinstance(issue, dict) and isinstance(issue.get("number"), int)
    ]


def _rest_comments(repository: str, number: int) -> list[dict[str, Any]]:
    data = _rest_json(f"repos/{repository}/issues/{number}/comments", {"per_page": "100"})
    if not isinstance(data, list):
        raise DigestError("gh returned an unexpected issue payload")
    return [
        {
            "author": {"login": (c.get("user") or {}).get("login")},
            "createdAt": c.get("created_at"),
            "body": c.get("body"),
        }
        for c in data
        if isinstance(c, dict)
    ]


def fetch_issue(repository: str, number: int, comments: bool) -> dict[str, Any]:
    fields = VIEW_FIELDS + (",comments" if comments else "")
    try:
        payload = json.loads(
            _run_gh(
                [
                    "issue",
                    "view",
                    str(number),
                    "--repo",
                    repository,
                    "--json",
                    fields,
                ]
            )
        )
    except json.JSONDecodeError:
        raise DigestError("gh returned invalid JSON") from None
    except DigestError as error:
        if not _graphql_blocked(error):
            raise
        payload = _rest_issue(_rest_json(f"repos/{repository}/issues/{number}"))
        if comments:
            payload["comments"] = _rest_comments(repository, number)
    if not isinstance(payload, dict):
        raise DigestError("gh returned an unexpected issue payload")
    issue = normalize(payload)
    issue["body"] = str(payload.get("body") or "")
    if comments:
        issue["comments"] = payload.get("comments") or []
    return issue


def summary_line(
    repository: str, state: str, scanned: int, matched: int, issues: Sequence[dict[str, Any]]
) -> str:
    counts = priority_counts(issues)
    claimed = sum(1 for issue in issues if issue["claim"])
    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    order = " ".join(f"{name}={counts[name]}" for name in ("P0", "P1", "P2", "P3"))
    return (
        f"SmoothCast issues repo={repository} state={state} generated={stamp} "
        f"scanned={scanned} matched={matched} {order} claimed={claimed}"
    )


def _print_issue(issue: dict[str, Any], comments: bool) -> None:
    legacy = f" [{issue['legacy']}]" if issue["legacy"] else ""
    claim = ",".join(issue["claim"]) or "-"
    labels = ",".join(issue["labels"]) or "-"
    print(f"#{issue['number']} [{issue['priority']}]{legacy} {display_title(issue['title'])}")
    print(
        f"state={issue['state']} claim={claim} updated={issue['updated'] or '-'} "
        f"labels={labels}"
    )
    if issue["url"]:
        print(issue["url"])
    print("---")
    print(issue["body"].rstrip())
    if comments:
        print("--- comments ---")
        for comment in issue.get("comments") or []:
            if not isinstance(comment, dict):
                continue
            author = str((comment.get("author") or {}).get("login") or "unknown")
            created = str(comment.get("createdAt") or "")
            body = str(comment.get("body") or "").rstrip()
            print(f"@{author} {created}")
            print(body)
            print("---")


def durable_records(comments: Iterable[Any]) -> list[tuple[str, str]]:
    """Return ``(created, text)`` for comments carrying a durable field.

    Only the durable lines survive; receipt bookkeeping and long narrative stay
    on the issue page so a fresh session never downloads the whole log.
    """
    records: list[tuple[str, str]] = []
    for comment in comments:
        if not isinstance(comment, dict):
            continue
        fields = [line.strip() for line in str(comment.get("body") or "").splitlines()
                  if HISTORY_FIELD_RE.match(line.strip())]
        if fields:
            records.append((str(comment.get("createdAt") or ""), "\n".join(fields)))
    return records


def render_history(issue: dict[str, Any], keep: int, *,
                   max_bytes: int = HISTORY_MAX_BYTES) -> dict[str, Any]:
    """Newest-first durable history, byte-capped, with explicit omission counts.

    The result never contains a raw comment body and reports how many records
    and bytes were left on the issue page, so a bounded read is never mistaken
    for the complete history.
    """
    records = durable_records(issue.get("comments") or [])
    wanted = records[-keep:] if keep and keep > 0 else []
    omitted = len(records) - len(wanted)
    chunks: list[str] = []
    used = 0
    capped_bytes = 0
    for created, text in reversed(wanted):          # newest first survives a cap
        if len(text) > HISTORY_RECORD_BYTES:
            capped_bytes += len(text) - HISTORY_RECORD_BYTES
            text = text[:HISTORY_RECORD_BYTES] + "\n[record abbreviated]"
        piece = f"@{created or 'unknown'}\n{text}"
        if used + len(piece) > max_bytes - 200:
            omitted += 1
            capped_bytes += len(piece)
            continue
        chunks.append(piece)
        used += len(piece)
    footer = (f"history: kept {len(chunks)} of {len(records)} durable records; "
              f"omitted {omitted} record(s), {capped_bytes} bytes capped "
              f"(cap {max_bytes}); full history: {issue.get('url') or 'the issue page'}")
    return {"text": "\n---\n".join(chunks), "kept": len(chunks),
            "records": len(records), "omitted": omitted, "footer": footer}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Print a bounded, read-only SmoothCast GitHub issue digest.",
    )
    parser.add_argument("--repo", default=DEFAULT_REPOSITORY, help="owner/name")
    parser.add_argument(
        "--state", choices=("open", "closed", "all"), default="open"
    )
    parser.add_argument(
        "--scan",
        type=int,
        default=DEFAULT_SCAN,
        help=f"metadata rows inspected before filtering (default {DEFAULT_SCAN})",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=DEFAULT_LIMIT,
        help=f"maximum rows printed (default {DEFAULT_LIMIT}, max {MAX_LIMIT})",
    )
    parser.add_argument("--search", help="optional GitHub search query")
    parser.add_argument(
        "--label",
        action="append",
        default=[],
        help="require a label; repeat for AND matching",
    )
    parser.add_argument(
        "--priority",
        action="append",
        default=[],
        type=str.upper,
        choices=("P0", "P1", "P2", "P3"),
        help="priority prefix, repeatable",
    )
    claim_group = parser.add_mutually_exclusive_group()
    claim_group.add_argument(
        "--claimed", action="store_true", help="only issues with an assignee"
    )
    claim_group.add_argument(
        "--unclaimed", action="store_true", help="only issues without an assignee"
    )
    parser.add_argument(
        "--next",
        action="store_true",
        help="print one highest-priority unclaimed issue and stop",
    )
    parser.add_argument(
        "--include-skipped",
        action="store_true",
        help="with --next, include normally excluded triage/verification issues",
    )
    parser.add_argument(
        "--show", type=int, metavar="NUMBER", help="read one issue body"
    )
    history_group = parser.add_mutually_exclusive_group()
    history_group.add_argument(
        "--comments",
        action="store_true",
        help="with --show, include every comment (diagnostic; unbounded)",
    )
    history_group.add_argument(
        "--history",
        type=int,
        metavar="KEEP",
        help="with --show, print only the newest KEEP durable records (bounded, #1749)",
    )
    parser.add_argument("--json", action="store_true", help="machine-readable output")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if (args.comments or args.history is not None) and args.show is None:
        parser.error("--comments and --history require --show")
    if args.history is not None and args.history < 1:
        parser.error("--history must be a positive count")
    if args.next and args.claimed:
        parser.error("--next finds unclaimed work; drop --claimed")
    if args.show is not None and args.show < 1:
        parser.error("--show must be a positive issue number")

    try:
        if args.show is not None:
            issue = fetch_issue(args.repo, args.show,
                                args.comments or args.history is not None)
            if args.history is not None:
                result = render_history(issue, args.history)
                if args.json:
                    print(json.dumps({"number": issue["number"], **result},
                                     ensure_ascii=False, separators=(",", ":")))
                else:
                    if result["text"]:
                        print("--- durable history (newest first) ---")
                        print(result["text"])
                    print(result["footer"])
                return 0
            if args.json:
                print(json.dumps(issue, ensure_ascii=False, separators=(",", ":")))
            else:
                _print_issue(issue, args.comments)
                if args.comments:
                    raw = sum(len(str(c.get("body") or "").encode("utf-8"))
                              for c in issue.get("comments") or [] if isinstance(c, dict))
                    if raw > HISTORY_MAX_BYTES:
                        print(f"note: --comments printed {raw} bytes > {HISTORY_MAX_BYTES}; "
                              f"prefer --history 6 for a bounded cold-start read",
                              file=sys.stderr)
            return 0

        scanned = fetch_issues(
            args.repo, args.state, args.scan, args.search, args.label
        )
        claimed = True if args.claimed else False if args.unclaimed else None
        matched = [
            issue
            for issue in scanned
            if matches(issue, args.priority, args.label, claimed)
        ]

        if args.next:
            candidates = [issue for issue in matched if not issue["claim"]]
            try:  # live claims and open ticket PRs too (#2433)
                sys.path.insert(0, str(__import__("pathlib").Path(__file__).parent))
                candidates = __import__("agent_pick").drop_owned(candidates)
            except Exception as exc:  # noqa: BLE001 - refuse, never guess
                print(f"Cannot check claims/PRs: {exc}; use agent.py next", file=sys.stderr)
                return 2
            if not args.include_skipped:
                eligible = [
                    issue for issue in candidates
                    if SKIP_LABELS.isdisjoint(label.casefold() for label in issue["labels"])
                ]
                skipped = len(candidates) - len(eligible)
                if skipped:
                    print(
                        f"Skipped {skipped} issue(s) with excluded labels. "
                        "Use --include-skipped to include them.",
                        file=sys.stderr,
                    )
                candidates = eligible
            ordered = sort_for_next(candidates)
            landed = recently_landed()
            fresh = [i for i in ordered if i["number"] not in landed]
            if len(fresh) != len(ordered):
                print(f"{len(ordered) - len(fresh)} ticket(s) already referenced by merged develop "
                      "work were ranked last; verify before coding.", file=sys.stderr)
            selected = deprioritise_landed(ordered, landed)[:1]
            if args.json:
                print(
                    json.dumps(
                        {
                            "repository": args.repo,
                            "state": args.state,
                            "generated_at": dt.datetime.now(
                                dt.timezone.utc
                            ).strftime("%Y-%m-%dT%H:%M:%SZ"),
                            "scanned": len(scanned),
                            "matched": len(matched),
                            "issues": selected,
                        },
                        ensure_ascii=False,
                        separators=(",", ":"),
                    )
                )
            elif selected:
                print(format_issue(selected[0]))
                print(
                    f"Read it with: python3 scripts/ticket_digest.py --show "
                    f"{selected[0]['number']}"
                )
            else:
                print("next=none unclaimed=0")
            return 0

        shown = sort_for_listing(matched)[: clamp_limit(args.limit)]
        if args.json:
            print(
                json.dumps(
                    {
                        "repository": args.repo,
                        "state": args.state,
                        "generated_at": dt.datetime.now(dt.timezone.utc).strftime(
                            "%Y-%m-%dT%H:%M:%SZ"
                        ),
                        "scanned": len(scanned),
                        "matched": len(matched),
                        "counts": priority_counts(matched),
                        "issues": shown,
                    },
                    ensure_ascii=False,
                    separators=(",", ":"),
                )
            )
            return 0

        print(
            summary_line(
                args.repo, args.state, len(scanned), len(matched), matched
            )
        )
        for issue in shown:
            print(format_issue(issue))
        if len(shown) < len(matched):
            print(
                f"… {len(matched) - len(shown)} more; use --limit or --priority"
            )
        return 0
    except DigestError as exc:
        print(f"ticket_digest: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
