#!/usr/bin/env python3
"""GitHub IO for the promotion state machine (injected ``api``).

``api(path, method="GET", payload=None, ok_missing=False)`` has the shape of
``promote_test.api``; tests inject a fake.  Nothing here runs a lane.

    Gatekeeper(api, repo).store      durable Store (read/write) kept in the
                                     body of one labelled status issue, so the
                                     state survives ephemeral runners
    Gatekeeper(api, repo).publish    publish(status) -> rewrites the human
                                     readable header of the same issue
    blocker_publisher(api, repo)     ticket(spec, existing) -> number; creates
                                     or updates the single CI_BLOCKED P0
    resolve_blocker(api, repo, n, sha)  close the ticket once, idempotently

Public text is sanitised: only allow-listed fields, https evidence links and
well-formed test ids are ever written.
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Callable, Optional

GATEKEEPER_LABEL = "promotion-gatekeeper"
BLOCKER_LABEL = "ci-blocked"
GATEKEEPER_TITLE = "Promotion gatekeeper status"
BLOCKER_TITLE = "CI_BLOCKED"
STATE_BLOCK, DECISIONS_BLOCK = "promotion-state", "promotion-decisions"
_BEGIN, _END = "<!-- promotion-state:begin\n", "\npromotion-state:end -->"
_TEST_ID = re.compile(r"^[\w.\-/:\[\]]{1,300}$")
_OWNER = re.compile(r"^[A-Za-z0-9_.\-]{1,64}$")
_SHA = re.compile(r"^[0-9a-f]{40}$")
_VERSION = re.compile(r"^\d+\.\d+\.\d+$")

Api = Callable[..., object]

if __package__:
    from . import promotion_state as ps
    from .promotion_state import StateError, _empty
else:
    import promotion_state as ps
    from promotion_state import StateError, _empty


def _url(value) -> Optional[str]:
    return value if isinstance(value, str) and re.fullmatch(r"https://[^\s<>\"']{1,500}", value) else None


def _word(value, extra: str = "") -> str:
    return re.sub(r"[^\w.\-/ " + extra + "]", "", str(value))[:80]


def _clean_ids(values) -> list:
    return [v for v in (values or []) if isinstance(v, str) and _TEST_ID.match(v)]


def _clean_links(values) -> list:
    return [u for u in map(_url, values or []) if u]


class Gatekeeper:
    def __init__(self, api: Api, repo: str):
        self._api, self._repo, self._number = api, repo, None
        self.store = _Store(self, STATE_BLOCK)
        self.decisions = _Store(self, DECISIONS_BLOCK)
        self.publish = self._publish

    def _issue(self) -> int:
        if self._number is None:
            # Closed or duplicate records are not evidence of a fresh system.
            found = self._api(f"repos/{self._repo}/issues?state=all&labels={GATEKEEPER_LABEL}&per_page=10")
            if not isinstance(found, list) or len(found) >= 10:
                raise StateError("gatekeeper issue discovery incomplete")
            issues = [i for i in found if "pull_request" not in i]
            if len(issues) > 1:
                raise StateError("multiple promotion gatekeeper issues; refusing to choose")
            if issues:
                issue = issues[0]
                if issue.get("state") != "open" or issue.get("title") != GATEKEEPER_TITLE:
                    raise StateError("gatekeeper issue closed or identity invalid")
                self._number = issue["number"]
            else:
                # An empty body must never mean IDLE, even on the first read.
                body = _render_status({"state": "IDLE"}) + _BEGIN + json.dumps(_empty()) + _END
                self._number = self._api(
                    f"repos/{self._repo}/issues", "POST",
                    {"title": GATEKEEPER_TITLE, "body": body, "labels": [GATEKEEPER_LABEL]})["number"]
        return self._number

    def _body(self) -> str:
        issue = self._api(f"repos/{self._repo}/issues/{self._issue()}")
        if (issue.get("state") != "open" or issue.get("title") != GATEKEEPER_TITLE
                or not isinstance(issue.get("body"), str)):
            raise StateError("gatekeeper issue closed or identity invalid")
        return issue["body"]

    def _patch(self, body: str) -> None:
        self._api(f"repos/{self._repo}/issues/{self._issue()}", "PATCH", {"body": body})

    @staticmethod
    def _split(body: str) -> tuple:
        """Read exactly one state block and at most one subsequent decisions block."""
        start = body.find(_BEGIN)
        stop = body.find(_END, start + len(_BEGIN)) if start >= 0 else -1
        if (start < 0 or stop < start + len(_BEGIN)
                or body.count("promotion-state:begin") != 1
                or body.count("promotion-state:end") != 1):
            raise StateError("gatekeeper state markers missing, damaged or ambiguous")
        state = body[start + len(_BEGIN):stop]
        if not state.strip():
            raise StateError("gatekeeper state block empty")
        header, tail = body[:start], body[stop + len(_END):].strip()
        blocks = {STATE_BLOCK: state}
        begin, end = "<!-- promotion-decisions:begin\n", "\npromotion-decisions:end -->"
        if tail:
            if (not tail.startswith(begin) or not tail.endswith(end)
                    or body.count("promotion-decisions:begin") != 1
                    or body.count("promotion-decisions:end") != 1):
                raise StateError("gatekeeper decisions markers missing, damaged or ambiguous")
            decisions = tail[len(begin):-len(end)]
            if not decisions.strip():
                raise StateError("gatekeeper decisions block empty")
            blocks[DECISIONS_BLOCK] = decisions
        elif "promotion-decisions:begin" in body or "promotion-decisions:end" in body:
            raise StateError("gatekeeper decisions markers damaged or ambiguous")
        return header, blocks

    @staticmethod
    def _compose(header: str, blocks: dict) -> str:
        return header + "".join(f"<!-- {n}:begin\n{t}\n{n}:end -->\n" for n, t in blocks.items())

    def _publish(self, status: dict) -> None:
        _, blocks = self._split(self._body())
        self._patch(self._compose(_render_status(status), blocks))


class _Store:
    def __init__(self, gate: Gatekeeper, name: str):
        self._gate, self._name = gate, name

    def read(self) -> Optional[str]:
        _, blocks = self._gate._split(self._gate._body())
        return blocks.get(self._name)

    def write(self, text: str) -> None:
        header, blocks = self._gate._split(self._gate._body())
        blocks[self._name] = text.rstrip("\n").replace(">", "\\u003e")
        self._gate._patch(self._gate._compose(header, blocks))


def _render_status(status: dict) -> str:
    lines = [f"State: {status['state']}"]
    if status.get("message"):
        lines.append(status["message"])
    if status.get("sha") and _SHA.match(status["sha"]):
        lines.append(f"SHA: {status['sha']}")
    if status.get("version") and _VERSION.match(status["version"]):
        lines.append(f"Version: {status['version']}")
    if _url(status.get("run_url")):
        lines.append(f"Run: {status['run_url']}")
    blocker = status.get("blocker") or {}
    if blocker.get("ticket"):
        lines.append(f"Blocker: #{int(blocker['ticket'])}")
    return "\n\n".join(lines) + "\n\n"


def _render_blocker(spec: dict) -> str:
    lines = ["Promotion is held by a required CI failure. No timed retry; only an "
             "authorised recovery attempt reopens admission.", ""]
    if _SHA.match(str(spec.get("sha"))):
        lines.append(f"- SHA: {spec['sha']}")
    if _VERSION.match(str(spec.get("version"))):
        lines.append(f"- Version: {spec['version']}")
    if _url(spec.get("run_url")):
        lines.append(f"- Run: {spec['run_url']}")
    lines.append("- Failing lane: " + _word(spec.get("lane")))
    lines.append("- Failure: " + _word(spec.get("kind")))
    lines.append(f"- Attempts: {int(spec.get('attempts') or 1)}")
    ids = _clean_ids(spec.get("test_ids"))
    if ids:
        lines.append("- Test ids: " + ", ".join(f"`{i}`" for i in ids))
    links = _clean_links(spec.get("evidence"))
    if links:
        lines.append("- Evidence: " + ", ".join(links))
    for d in spec.get("diagnostics") or []:
        lines.append("- Also: " + _word(d.get("kind")) + " in " + _word(d.get("lane")))
    owner = spec.get("owner")
    lines.append(f"- Recovery owner: {owner if isinstance(owner, str) and _OWNER.match(owner) else 'unassigned'}")
    return "\n".join(lines) + "\n"


def blocker_publisher(api: Api, repo: str) -> Callable[[dict, Optional[int]], int]:
    def publish(spec: dict, existing: Optional[int]) -> int:
        body = _render_blocker(spec)
        number = existing
        if number is None:
            found = api(f"repos/{repo}/issues?state=open&labels={BLOCKER_LABEL}&per_page=10")
            open_ = sorted(i["number"] for i in found if "pull_request" not in i)
            number = open_[0] if open_ else None
        if number is None:
            return int(api(f"repos/{repo}/issues", "POST",
                           {"title": BLOCKER_TITLE, "body": body,
                            "labels": ["P0", BLOCKER_LABEL]})["number"])
        api(f"repos/{repo}/issues/{number}", "PATCH",
            {"title": BLOCKER_TITLE, "body": body, "state": "open"})
        return int(number)
    return publish


def resolve_blocker(api: Api, repo: str, number: int, sha: str) -> None:
    issue = api(f"repos/{repo}/issues/{number}")
    if issue.get("state") == "closed":
        return
    note = f"Resolved by recovery qualification and promotion of {sha}." if _SHA.match(sha) else "Resolved."
    api(f"repos/{repo}/issues/{number}", "PATCH",
        {"state": "closed", "body": (issue.get("body") or "") + "\n" + note + "\n"})


_LANE_KIND = {"failure": "test_failure", "cancelled": "cancelled", "skipped": "missing_evidence"}


_LANE_PREFIX = (("regressions-", "regressions"), ("verify-", "verify"),
                ("browser-journeys-", "browser"), ("browser-piece-", "browser"))
_MAX_IDS = 200
# Steps whose failure proves the runner could not fetch its toolchain, not that a
# test failed. Anything else failing in a job keeps the lane a test failure.
_INFRA_STEPS = frozenset({"Restore the Chromium browser download",
                          "Install headless Chromium and its system packages"})
_JOB_LANES = (("Browser shard", "browser"),)


def infra_lanes(jobs: list) -> set:
    """Lanes whose every failed job failed only at a toolchain-install step (#6861).

    Missing step detail, a failed job outside the map, or any other failed step
    keeps the lane a test failure; only wholly infrastructure lanes qualify.
    """
    verdict: dict = {}
    for job in jobs:
        if job.get("conclusion") != "failure":
            continue
        lane = next((lane for prefix, lane in _JOB_LANES if str(job.get("name", "")).startswith(prefix)), None)
        if lane is None:
            continue
        failed = {s.get("name") for s in job.get("steps") or () if s.get("conclusion") == "failure"}
        verdict[lane] = verdict.get(lane, True) and bool(failed) and failed <= _INFRA_STEPS
    return {lane for lane, infra in verdict.items() if infra}


def junit_cases(junit_dir: str, *, include_skipped=False, invalid_lanes=None):
    """Yield bounded JUnit cases; mark unreadable lane evidence as incomplete.

    Skipped cases are never failed test IDs, but receipt callers must observe
    them as non-passing occurrences. Reuse the existing bounded XML reader.
    """
    if __package__:
        from .closure_evidence import EvidenceError, load_report
    else:
        from closure_evidence import EvidenceError, load_report

    root = Path(junit_dir)
    if not root.is_dir():
        return
    for directory in sorted(root.iterdir()):
        lane = next((lane for prefix, lane in _LANE_PREFIX if directory.name.startswith(prefix)), None)
        if lane is None:
            continue
        if directory.is_symlink() or not directory.is_dir():
            if invalid_lanes is not None:
                invalid_lanes.add(lane)
            continue
        reports = sorted(directory.glob("*.xml"))
        if not reports and invalid_lanes is not None:
            invalid_lanes.add(lane)
        for report in reports:
            try:
                if report.is_symlink():
                    raise EvidenceError("symlinked JUnit report")
                cases = load_report(report)
            except (OSError, EvidenceError):
                if invalid_lanes is not None:
                    invalid_lanes.add(lane)
                continue
            for cls, name, outcome in cases:
                if outcome == "skipped" and not include_skipped:
                    continue
                yield lane, f"{cls}::{name}", outcome == "passed"


def failing_ids(junit_dir: str) -> dict:
    """Bounded failure inventory; incomplete lanes cannot authorise recovery."""
    found: dict = {}
    incomplete: set = set()
    for lane, ident, ok in junit_cases(junit_dir, invalid_lanes=incomplete):
        if ok:
            continue
        ids = found.setdefault(lane, [])
        if lane in incomplete:
            continue
        if ident not in ids:
            if len(ids) >= _MAX_IDS:
                incomplete.add(lane)
            else:
                ids.append(ident)
    # Never represent a truncated or malformed lane as a complete subset.
    return {lane: [] if lane in incomplete else ids for lane, ids in found.items()}


def conclude(machine: ps.PromotionState, sha: str, lanes: dict, promote: str,
             red_recorded: bool = False, run_url: Optional[str] = None,
             resolve: Optional[Callable[[int], None]] = None,
             test_ids: Optional[dict] = None, infra: Optional[set] = None) -> str:
    """Latch on the first lane or promoter outcome that is not a success; release
    the reservation only after a confirmed, unreported-red promotion."""
    problems = [(name, _LANE_KIND.get(result, "missing_evidence"))
                for name, result in sorted(lanes.items()) if result != "success"]
    if promote != "success":
        problems.append(("promotion", _LANE_KIND.get(promote, "missing_evidence")))
    elif red_recorded:
        problems.append(("promotion", "test_failure"))
    for lane, kind in problems:
        if kind == "test_failure" and lane in (infra or ()):
            kind = "missing_evidence"  # the runner never ran the tests; eligible for one infra retry
        ids = (test_ids or {}).get(lane, ()) if kind == "test_failure" else ()
        machine.record_failure(sha, kind, lane=lane, test_ids=ids, run_url=run_url)
    if problems:
        return "latched"
    released = machine.release(sha)
    if released.resolved_ticket is not None and resolve:
        resolve(released.resolved_ticket)
    return "released"


def _read_jobs(path: str) -> list:
    """Jobs from `gh api --paginate` output; unreadable evidence means no infra claim."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    pages = data if isinstance(data, list) else [data]
    return [job for page in pages if isinstance(page, dict) for job in page.get("jobs") or ()]


def gh_api(path: str, method: str = "GET", payload: Optional[dict] = None, ok_missing: bool = False):
    command = ["gh", "api", "-X", method, path]
    if payload is not None:
        command += ["--input", "-"]
    result = subprocess.run(command, input=json.dumps(payload) if payload is not None else None,
                            capture_output=True, text=True, timeout=120)
    if result.returncode:
        if ok_missing and "HTTP 404" in result.stderr:
            return None
        raise RuntimeError(f"gh api {method} {path} failed: {result.stderr.strip()[:300]}")
    return json.loads(result.stdout) if result.stdout.strip() else {}


STATE_FILE, DECISIONS_FILE = "promotion-state.json", "decisions.json"


def _sync_files(gate: Gatekeeper, directory: Path, direction: str) -> None:
    """Bridge the durable issue blocks and the plain files other tools use."""
    pairs = ((gate.store, STATE_FILE), (gate.decisions, DECISIONS_FILE))
    directory.mkdir(parents=True, exist_ok=True)
    for store, name in pairs:
        path = directory / name
        if direction == "pull":
            text = store.read()
            if text is not None:
                path.write_text(text + "\n", encoding="utf-8")
        elif path.exists():
            json.loads(path.read_text(encoding="utf-8"))  # never store garbage
            store.write(path.read_text(encoding="utf-8"))


def main(argv: Optional[list] = None, api: Api = gh_api) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repo", required=True)
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status")
    admit = sub.add_parser("admit")
    admit.add_argument("--sha", required=True)
    admit.add_argument("--version", required=True)
    admit.add_argument("--run-url")
    pull = sub.add_parser("pull", help="write durable state/decisions files into DIR")
    pull.add_argument("--dir", required=True)
    push = sub.add_parser("push", help="store the state/decision files of DIR durably")
    push.add_argument("--dir", required=True)
    done = sub.add_parser("conclude")
    done.add_argument("--sha", required=True)
    done.add_argument("--lane", action="append", default=[], metavar="NAME=RESULT")
    done.add_argument("--promote", required=True)
    done.add_argument("--red-recorded", default="")
    done.add_argument("--no-blocker-ticket", action="store_true",
                      help="keep publishing latch status without creating/updating CI_BLOCKED")
    done.add_argument("--run-url")
    done.add_argument("--jobs-json", help="GitHub run jobs payload; install-only failures become infrastructure evidence")
    done.add_argument("--junit-dir", help="downloaded exact-SHA JUnit artifacts; failing IDs are recorded per lane")
    a = parser.parse_args(argv)
    gate = Gatekeeper(api, a.repo)
    suppress_blocker_ticket = (a.cmd == "conclude" and a.no_blocker_ticket)
    machine = ps.PromotionState(gate.store, publish=gate.publish,
                                ticket=None if suppress_blocker_ticket
                                else blocker_publisher(api, a.repo))
    try:
        if a.cmd == "admit":
            admitted = machine.request(a.sha, a.version, a.run_url).admitted
            print(f"admitted={'true' if admitted else 'false'}")
        elif a.cmd == "conclude":
            lanes = dict(item.split("=", 1) for item in a.lane)
            ids = failing_ids(a.junit_dir) if a.junit_dir else None
            jobs = _read_jobs(a.jobs_json) if a.jobs_json else []
            print(conclude(machine, a.sha, lanes, a.promote, a.red_recorded == "true", a.run_url,
                           lambda n: resolve_blocker(api, a.repo, n, a.sha), ids,
                           infra_lanes(jobs)))
        elif a.cmd in ("pull", "push"):
            _sync_files(gate, Path(a.dir), a.cmd)
        else:
            print(json.dumps(machine.status(), indent=2, sort_keys=True))
    except ps.StateError as exc:
        print(f"promotion: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
