"""Pure fail-closed gate for publishing the Windows MSI (#538).

Reads one evidence record and returns every reason publication must not happen.
It never publishes, signs or contacts a network. There is no override switch:
the owner GO is an explicit field bound to the same commit, tag and SHA.
"""
from __future__ import annotations

import json
import re
import sys

SHA = re.compile(r"^[0-9a-f]{64}$")
COMMIT = re.compile(r"^[0-9a-f]{40}$")
VERSION = re.compile(r"^\d+\.\d+\.\d+$")
NOTICES = ("THIRD_PARTY_NOTICES", "ffmpeg-licence", "windows-ffmpeg-provenance")


def _same(problems: list[str], label: str, got: object, want: object) -> None:
    if got != want:
        problems.append(f"{label} does not match the candidate ({got!r} != {want!r})")


def check(ev: dict) -> list[str]:
    """Return problems; an empty list means the evidence is complete and consistent."""
    p: list[str] = []
    c = ev.get("candidate") or {}
    version, sha, commit = c.get("version"), c.get("msi_sha256"), c.get("commit")
    if not VERSION.match(str(version)):
        p.append("candidate version missing or malformed")
    if not SHA.match(str(sha)):
        p.append("candidate MSI SHA-256 missing or malformed")
    if not COMMIT.match(str(commit)):
        p.append("candidate commit missing or malformed")
    if p:
        return p
    _same(p, "tag", ev.get("tag"), f"v{version}")
    _same(p, "src/version.py", ev.get("source_version"), version)
    _same(p, "MSI ProductVersion", ev.get("msi_product_version"), version)
    _same(p, "main commit", ev.get("main_commit"), commit)
    if c.get("signed") is not True:
        p.append("candidate MSI is not signed; unsigned builds are experimental only")
    sig = ev.get("signature") or {}
    if sig.get("status") != "valid" or not sig.get("publisher") or sig.get("timestamped") is not True:
        p.append("MSI Authenticode signature, publisher or timestamp not verified")
    if sig.get("publisher") != ev.get("approved_publisher"):
        p.append("signer is not the approved publisher")
    _same(p, "post-signing SHA256SUMS", ev.get("sha256sums_for"), sha)
    for name, key in (("native lifecycle CI", "lifecycle_ci"), ("physical Windows/receiver qualification", "qualification")):
        rec = ev.get(key) or {}
        if rec.get("result") != "PASS":
            p.append(f"{name} did not PASS on this candidate")
        elif rec.get("msi_sha256") != sha:
            p.append(f"{name} was run on a different MSI SHA")
    lic = ev.get("licences") or {}
    for field in ("ffmpeg_approved", "project_licence_approved", "wix_policy_reviewed"):
        if lic.get(field) is not True:
            p.append(f"licence gate not approved: {field}")
    missing = [n for n in NOTICES if n not in (ev.get("notices") or [])]
    if missing:
        p.append("missing notices: " + ", ".join(missing))
    go = ev.get("owner_decision") or {}
    if go.get("decision") != "GO":
        p.append("owner decision is not GO")
    elif (go.get("tag"), go.get("msi_sha256")) != (ev.get("tag"), sha):
        p.append("owner GO is bound to a different tag or MSI SHA")
    if ev.get("critical_regressions"):
        p.append("critical Windows regressions are open")
    return p


def dry_run(ev: dict) -> list[str]:
    """Assets a passing gate would publish; raises nothing and publishes nothing."""
    version = ev["candidate"]["version"]
    return [f"SmoothCast-{version}-x64.msi", f"SmoothCast-{version}-x64.msi.sha256", "THIRD_PARTY_NOTICES"]


if __name__ == "__main__":
    evidence = json.load(open(sys.argv[1], encoding="utf-8"))
    problems = check(evidence)
    print("\n".join(problems) if problems else "\n".join(dry_run(evidence)))
    sys.exit(1 if problems else 0)
