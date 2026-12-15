"""Bind named portal JUnit evidence to the exact tested checkout and run."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import re
import subprocess

from closure_evidence import EvidenceError, load_report

XML = "portal-results.xml"
IDENTITY = "portal-identity.txt"
CHECKSUM = "portal-results.sha256"


def bind_receipt(root: Path, sha: str, run_id: str, attempt: str) -> None:
    # A refused bind must never leave an earlier identity available for upload.
    for name in (IDENTITY, CHECKSUM):
        (root / name).unlink(missing_ok=True)
    if not re.fullmatch(r"[0-9a-f]{40}", sha) or not all(
        re.fullmatch(r"[1-9][0-9]*", value) for value in (run_id, attempt)
    ):
        raise EvidenceError("invalid portal receipt identity")
    actual = subprocess.check_output(["git", "-C", str(root), "rev-parse", "HEAD"], text=True).strip()
    if actual != sha:
        raise EvidenceError("portal checkout identity mismatch")
    path = root / XML
    load_report(path)  # Existing bounded parser rejects unsafe, malformed and empty JUnit.
    checksum = hashlib.sha256(path.read_bytes()).hexdigest()
    (root / CHECKSUM).write_text(f"{checksum}  {XML}\n", encoding="ascii")
    (root / IDENTITY).write_text(f"{sha} {run_id} {attempt}\n", encoding="ascii")


if __name__ == "__main__":
    bind_receipt(Path.cwd(), os.environ["GITHUB_SHA"], os.environ["GITHUB_RUN_ID"], os.environ["GITHUB_RUN_ATTEMPT"])
