"""Trusted-base MINOR admission using an owner-provisioned exact release receipt.

This is a read-only hosted gate, not a release writer. The owner Runner must
authenticate exhaustive evidence and the mailbox grant before provisioning the
repository-level attestation and recheck the live grant at protected merge.
"""
from __future__ import annotations

import json
from pathlib import Path
import re
import subprocess
import time

from release_reconciliation import ReconciliationError, SHA, verify_structure

LEASE_REF = "refs/sc-integration/lease"
MIN_BUDGET = 45
MAX_WINDOW = 120
KEYS = {"schema", "base", "head", "candidate", "tag_object", "lease_sha",
        "request_id", "issued", "deadline", "lease_expires", "qualification_sha256"}


def _object(raw):
    def unique(pairs):
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ReconciliationError("duplicate admission fields")
        return result

    if not isinstance(raw, str) or len(raw) > 4096:
        raise ReconciliationError("missing or oversized release admission")
    try:
        value = json.loads(raw, object_pairs_hook=unique)
    except (ValueError, RecursionError) as exc:
        raise ReconciliationError("invalid release admission JSON") from exc
    if type(value) is not dict:
        raise ReconciliationError("release admission must be an object")
    return value


def verify_admission(repo, base, head, branch, raw, *, parse_version, clock=time.time):
    """Refuse everything except an exact owner-attested and live MINOR release."""
    receipt = _object(raw)
    if (set(receipt) != KEYS or type(receipt["schema"]) is not int or receipt["schema"] != 1
            or any(not isinstance(receipt[k], str) or not SHA.fullmatch(receipt[k])
                   for k in ("base", "head", "candidate", "tag_object", "lease_sha"))
            or receipt["base"] != base or receipt["head"] != head
            or receipt["tag_object"] == receipt["candidate"]
            or not isinstance(receipt["request_id"], str)
            or not re.fullmatch(r"[0-9a-f]{32}", receipt["request_id"])
            or not isinstance(receipt["qualification_sha256"], str)
            or not re.fullmatch(r"[0-9a-f]{64}", receipt["qualification_sha256"])
            or any(type(receipt[k]) is not int for k in ("issued", "deadline", "lease_expires"))
            or not 0 < receipt["deadline"] - receipt["issued"] <= MAX_WINDOW
            or not isinstance(branch, str) or not re.fullmatch(r"release/v[0-9]+\.[0-9]+\.0", branch)):
        raise ReconciliationError("release admission does not bind the exact authorised identities")

    def live():
        now = clock()
        if (receipt["issued"] > now + 5 or receipt["lease_expires"] > now + MAX_WINDOW + 5
                or min(receipt["deadline"], receipt["lease_expires"]) - now < MIN_BUDGET):
            raise ReconciliationError("release admission has insufficient live grant budget")

    def read(*args):
        try:
            result = subprocess.run(["git", "--no-replace-objects", *args], cwd=repo,
                                    check=True, capture_output=True, timeout=15)
            if len(result.stdout) > 1024 * 1024:
                raise ReconciliationError("release admission Git output too large")
            return result.stdout.decode("utf-8").strip()
        except (OSError, UnicodeError, subprocess.SubprocessError) as exc:
            raise ReconciliationError("release admission Git observation incomplete") from exc

    candidate, tag_object, lease_sha = (receipt[k] for k in ("candidate", "tag_object", "lease_sha"))
    tag = "refs/tags/" + branch.removeprefix("release/")
    expected = {"refs/heads/develop": base, "refs/heads/" + branch: head,
                tag: tag_object, tag + "^{}": candidate, LEASE_REF: lease_sha}

    def observe_refs():
        live()
        seen = {}
        for row in read("ls-remote", "--exit-code", "origin", *expected).splitlines():
            fields = row.split()
            if len(fields) != 2 or fields[1] in seen:
                raise ReconciliationError("ambiguous release admission ref readback")
            seen[fields[1]] = fields[0]
        if seen != expected:
            raise ReconciliationError("release admission remote identities differ")
        live()

    observe_refs()
    # Fetch objects only. Never check out candidate files or use candidate scripts.
    read("fetch", "--quiet", "--no-tags", "--no-recurse-submodules", "origin", tag, LEASE_REF)
    if (read("cat-file", "-t", tag_object) != "tag"
            or read("cat-file", "-p", tag_object).splitlines()[:3]
            != [f"object {candidate}", "type commit", "tag " + branch.removeprefix("release/")]):
        raise ReconciliationError("release admission annotated tag differs")
    if (read("cat-file", "-t", lease_sha) != "commit"
            or _object(read("show", "-s", "--format=%B", lease_sha))
            != {"holder": "promotion:" + receipt["request_id"], "expires": receipt["lease_expires"]}):
        raise ReconciliationError("release admission lease record differs")
    # Reject bool/float equality tricks in the immutable lease commit.
    lease = _object(read("show", "-s", "--format=%B", lease_sha))
    if type(lease["expires"]) is not int:
        raise ReconciliationError("release admission lease expiry must be an integer")
    merge = verify_structure(Path(repo), base, candidate, head, branch, parse_version=parse_version)
    observe_refs()
    return merge
