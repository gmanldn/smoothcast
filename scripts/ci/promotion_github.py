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

import json
import re
from typing import Callable, Optional

GATEKEEPER_LABEL = "promotion-gatekeeper"
BLOCKER_LABEL = "ci-blocked"
GATEKEEPER_TITLE = "Promotion gatekeeper status"
BLOCKER_TITLE = "CI_BLOCKED"
_BEGIN, _END = "<!-- promotion-state:begin\n", "\npromotion-state:end -->"
_TEST_ID = re.compile(r"^[\w.\-/:\[\]]{1,300}$")
_OWNER = re.compile(r"^[A-Za-z0-9_.\-]{1,64}$")
_SHA = re.compile(r"^[0-9a-f]{40}$")
_VERSION = re.compile(r"^\d+\.\d+\.\d+$")

Api = Callable[..., object]

if __package__:
    from .promotion_state import StateError, _empty
else:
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
        self.store = _Store(self)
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
        start = body.find(_BEGIN)
        end = body.rfind(_END)
        if (start < 0 or end < start + len(_BEGIN)
                or body.count("promotion-state:begin") != 1
                or body.count("promotion-state:end") != 1
                or body[end + len(_END):].strip()):
            raise StateError("gatekeeper state markers missing, damaged or ambiguous")
        block = body[start + len(_BEGIN):end]
        if not block.strip():
            raise StateError("gatekeeper state block empty")
        return body[:start], block

    def _publish(self, status: dict) -> None:
        header = _render_status(status)
        _, block = self._split(self._body())
        self._patch(header + _BEGIN + block + _END)


class _Store:
    def __init__(self, gate: Gatekeeper):
        self._gate = gate

    def read(self) -> Optional[str]:
        _, block = self._gate._split(self._gate._body())
        return block

    def write(self, text: str) -> None:
        header, _ = self._gate._split(self._gate._body())
        safe = text.rstrip("\n").replace(">", "\\u003e")
        self._gate._patch(header + _BEGIN + safe + _END)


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
