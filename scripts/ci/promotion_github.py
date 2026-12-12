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
    conclude(machine, sha, lanes, promote, red_recorded, resolve)
                                     latch on the first non-success lane or
                                     promoter outcome, else release
    main(argv, api=gh_api)           workflow CLI: admit | conclude | status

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

import promotion_state as ps

GATEKEEPER_LABEL = "promotion-gatekeeper"
BLOCKER_LABEL = "ci-blocked"
GATEKEEPER_TITLE = "Promotion gatekeeper status"
BLOCKER_TITLE = "CI_BLOCKED"
STATE_BLOCK, DECISIONS_BLOCK = "promotion-state", "promotion-decisions"
_TEST_ID = re.compile(r"^[\w.\-/:\[\]]{1,300}$")
_OWNER = re.compile(r"^[A-Za-z0-9_.\-]{1,64}$")
_SHA = re.compile(r"^[0-9a-f]{40}$")
_VERSION = re.compile(r"^\d+\.\d+\.\d+$")

Api = Callable[..., object]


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
            found = self._api(f"repos/{self._repo}/issues?state=open&labels={GATEKEEPER_LABEL}&per_page=10")
            numbers = sorted(i["number"] for i in found if "pull_request" not in i)
            if numbers:
                self._number = numbers[0]
            else:
                self._number = self._api(
                    f"repos/{self._repo}/issues", "POST",
                    {"title": GATEKEEPER_TITLE, "body": "", "labels": [GATEKEEPER_LABEL]})["number"]
        return self._number

    def _body(self) -> str:
        return self._api(f"repos/{self._repo}/issues/{self._issue()}")["body"] or ""

    def _patch(self, body: str) -> None:
        self._api(f"repos/{self._repo}/issues/{self._issue()}", "PATCH", {"body": body})

    @staticmethod
    def _find(body: str, name: str) -> tuple:
        begin, end = f"<!-- {name}:begin\n", f"\n{name}:end -->"
        start = body.find(begin)
        stop = body.find(end, start + len(begin)) if start >= 0 else -1
        if start < 0 or stop < 0:
            return None
        return start, stop + len(end), body[start + len(begin):stop]

    def blocks(self) -> dict:
        """All stored blocks of the status body, by name."""
        body = self._body()
        out = {}
        for name in (STATE_BLOCK, DECISIONS_BLOCK):
            found = self._find(body, name)
            if found:
                out[name] = found[2]
        return out

    def _header(self, body: str) -> str:
        cut = [i for i in (body.find(f"<!-- {n}:begin") for n in (STATE_BLOCK, DECISIONS_BLOCK)) if i >= 0]
        return body[:min(cut)] if cut else body

    def _compose(self, header: str, blocks: dict) -> str:
        return header + "".join(f"<!-- {n}:begin\n{t}\n{n}:end -->\n" for n, t in blocks.items() if t is not None)

    def _publish(self, status: dict) -> None:
        self._patch(self._compose(_render_status(status), self.blocks()))


class _Store:
    def __init__(self, gate: Gatekeeper, name: str):
        self._gate, self._name = gate, name

    def read(self) -> Optional[str]:
        return self._gate.blocks().get(self._name)

    def write(self, text: str) -> None:
        body = self._gate._body()
        blocks = self._gate.blocks()
        blocks[self._name] = text.rstrip("\n").replace(">", "\\u003e")
        self._gate._patch(self._gate._compose(self._gate._header(body), blocks))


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


def conclude(machine: ps.PromotionState, sha: str, lanes: dict, promote: str,
             red_recorded: bool = False, run_url: Optional[str] = None,
             resolve: Optional[Callable[[int], None]] = None) -> str:
    """Latch on the first lane or promoter outcome that is not a success; release
    the reservation only after a confirmed, unreported-red promotion."""
    problems = [(name, _LANE_KIND.get(result, "missing_evidence"))
                for name, result in sorted(lanes.items()) if result != "success"]
    if promote != "success":
        problems.append(("promotion", _LANE_KIND.get(promote, "missing_evidence")))
    elif red_recorded:
        problems.append(("promotion", "test_failure"))
    for lane, kind in problems:
        machine.record_failure(sha, kind, lane=lane, run_url=run_url)
    if problems:
        return "latched"
    released = machine.release(sha)
    if released.resolved_ticket is not None and resolve:
        resolve(released.resolved_ticket)
    return "released"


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
    done.add_argument("--run-url")
    a = parser.parse_args(argv)
    gate = Gatekeeper(api, a.repo)
    machine = ps.PromotionState(gate.store, publish=gate.publish,
                                ticket=blocker_publisher(api, a.repo))
    try:
        if a.cmd == "admit":
            admitted = machine.request(a.sha, a.version, a.run_url).admitted
            print(f"admitted={'true' if admitted else 'false'}")
        elif a.cmd == "conclude":
            lanes = dict(item.split("=", 1) for item in a.lane)
            print(conclude(machine, a.sha, lanes, a.promote, a.red_recorded == "true", a.run_url,
                           lambda n: resolve_blocker(api, a.repo, n, a.sha)))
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
