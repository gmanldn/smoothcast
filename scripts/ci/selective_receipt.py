"""Durable ticket acceptance evidence; not a qualification or promotion verdict.

The existing exact-run closure reviewer is the intended producer. Consumers
must revalidate it against current ticket identity and independently fetched
reports before admitting a candidate. A closed issue alone is not evidence.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import json
import re

from . import closure_evidence as evidence

_SHA = re.compile(r"[0-9a-f]{40}")
_DIGEST = re.compile(r"[0-9a-f]{64}")
_MARKER = re.compile(r"(?m)^<!-- sc-acceptance-evidence v2 ([A-Za-z0-9_-]+) -->$")
_FIELDS = {"issue", "source", "snapshot", "acceptance", "run_id", "attempt", "required", "reports"}
_MAX_MARKER = 16384


def _json(value) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")


def _validate(record: dict) -> None:
    if (not isinstance(record, dict) or set(record) != _FIELDS
            or type(record["issue"]) is not int or record["issue"] <= 0
            or type(record["run_id"]) is not int or record["run_id"] <= 0
            or type(record["attempt"]) is not int or record["attempt"] <= 0
            or not all(isinstance(record[key], str) and _SHA.fullmatch(record[key])
                       for key in ("source", "snapshot"))
            or not isinstance(record["acceptance"], str) or not _DIGEST.fullmatch(record["acceptance"])
            or not isinstance(record["required"], str)
            or not isinstance(record["reports"], dict) or not record["reports"]
            or set(record["reports"]) - (set(evidence.PLATFORMS) | {evidence.BROWSER})
            or any(not isinstance(digest, str) or not _DIGEST.fullmatch(digest)
                   for digest in record["reports"].values())):
        raise evidence.EvidenceError("invalid selective acceptance receipt")
    evidence.selectors(record["required"])


def make(*, repository: str, issue: int, source: str, snapshot: str, acceptance: str, run_id: int,
         attempt: int, required: str, reports: dict) -> dict:
    """Bind the passing selectors to the complete relevant parsed JUnit reports.

    Fingerprints include all reported case identities and outcomes, including
    unrelated failures, but not logs, timing, secrets, or XML serialization.
    This is report-content identity, not a GitHub artifact archive signature.
    The caller must have validated the run and ticket provenance first.
    """
    if (type(attempt) is not int or attempt <= 0
            or not isinstance(reports, evidence.SnapshotReports) or reports.attempt != attempt):
        raise evidence.EvidenceError("missing or mismatched snapshot attempt")
    reports.require_identity(repository, snapshot, run_id, attempt)
    evidence.check(reports, required)
    lanes = set()
    for platforms, module, _ in evidence.selectors(required):
        if platforms == ("linux",) and evidence.is_browser_journey(module):
            lanes.add(evidence.BROWSER)
        else:
            lanes.update(platforms)
    fingerprints = {lane: hashlib.sha256(_json(sorted(reports[lane]))).hexdigest()
                    for lane in sorted(lanes)}
    result = dict(issue=issue, source=source, snapshot=snapshot, acceptance=acceptance,
                  run_id=run_id, attempt=attempt, required=required, reports=fingerprints)
    _validate(result)
    return result


def marker(record: dict) -> str:
    _validate(record)
    payload = base64.urlsafe_b64encode(_json(record)).decode("ascii").rstrip("=")
    if len(payload) > _MAX_MARKER:
        raise evidence.EvidenceError("acceptance receipt exceeds size budget")
    return f"<!-- sc-acceptance-evidence v2 {payload} -->"


def read(comment: dict) -> dict:
    """Read one canonical marker from an owner-authored closure comment."""
    if comment.get("author_association") != "OWNER":
        raise evidence.EvidenceError("acceptance receipt author is not the owner")
    body = str(comment.get("body") or "")
    matches = _MARKER.findall(body)
    if len(matches) != 1 or len(matches[0]) > _MAX_MARKER:
        raise evidence.EvidenceError("missing, ambiguous or oversized acceptance receipt")
    payload = matches[0]
    try:
        raw = base64.b64decode(payload + "=" * (-len(payload) % 4), altchars=b"-_", validate=True)
        record = json.loads(raw)
    except (ValueError, UnicodeError, binascii.Error) as exc:
        raise evidence.EvidenceError("malformed acceptance receipt") from exc
    if marker(record) != f"<!-- sc-acceptance-evidence v2 {payload} -->":
        raise evidence.EvidenceError("non-canonical acceptance receipt")
    return record


def revalidate(record: dict, *, repository: str, issue: int, source: str, snapshot: str, acceptance: str,
               run_id: int, attempt: int, required: str, reports: dict) -> None:
    """Require fresh ticket/run identity and passing original report content.

    Callers must separately check owner provenance, source ancestry, current
    acceptance, later comments, and exact hosted run/artifact identity.
    """
    _validate(record)
    actual = make(repository=repository, issue=issue, source=source, snapshot=snapshot, acceptance=acceptance,
                  run_id=run_id, attempt=attempt, required=required, reports=reports)
    if actual != record:
        raise evidence.EvidenceError("stale or mismatched acceptance receipt")
