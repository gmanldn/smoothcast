"""Secret-free signing-order contract for the Windows MSI candidate (#536).

Pure planning and verification only: it never signs, never reads a certificate
and never publishes. A protected Windows release job runs the real signer; this
module fixes the order and fails closed so a stale manifest, a missing approval
or an untrusted context cannot produce a "signed" candidate.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import windows_payload  # noqa: E402

ORDER = (
    "build-payload",       # frozen onedir + approved media + notices
    "sign-owned-pe",       # SmoothCast.exe, SmoothCastCLI.exe (policy files only)
    "write-manifest",      # hashes of the SIGNED PE bytes
    "verify-payload",
    "build-msi",           # WiX from the signed payload
    "sign-msi",
    "write-sha256",        # only after the MSI signature
    "native-lifecycle",    # #535 suite against this exact SHA
    "retain-candidate",    # restricted artefact; never a public release
)
REQUIRED_APPROVALS = ("publisher", "certificate_provider", "timestamp_provider",
                      "media_redistribution_review", "wix_licence_review")
TRUSTED_REFS = ("refs/heads/main", "refs/tags/")


class SigningRefused(RuntimeError):
    """A precondition failed; nothing may be signed or retained."""


def plan(*, signed: bool = False, approvals: dict[str, str] | None = None,
         git_ref: str = "", fork_or_pr: bool = True) -> list[str]:
    """Return the ordered steps. Unsigned test builds skip every signing step."""
    if not signed:
        return [s for s in ORDER if not s.startswith("sign-")
                and s not in ("native-lifecycle", "retain-candidate")]
    if fork_or_pr:
        raise SigningRefused("signing is never available to fork or PR builds")
    if not git_ref.startswith(TRUSTED_REFS):
        raise SigningRefused(f"untrusted ref for signing: {git_ref!r}")
    have = approvals or {}
    missing = [k for k in REQUIRED_APPROVALS if not str(have.get(k, "")).strip()]
    if missing:
        raise SigningRefused("missing owner approvals: " + ", ".join(missing))
    return list(ORDER)


def check_order(steps: list[str]) -> None:
    """Reject any sequence that signs, hashes or tests in the wrong order."""
    pos = {s: i for i, s in enumerate(steps)}
    rules = (("sign-owned-pe", "write-manifest"), ("write-manifest", "build-msi"),
             ("build-msi", "sign-msi"), ("sign-msi", "write-sha256"),
             ("write-sha256", "native-lifecycle"))
    for before, after in rules:
        if before in pos and after in pos and pos[before] > pos[after]:
            raise SigningRefused(f"{before} must precede {after}")
    if "sign-owned-pe" in pos and "write-manifest" not in pos:
        raise SigningRefused("signed PE files require a fresh manifest")


def stale_manifest(dist: Path, version: str) -> list[str]:
    """Paths whose bytes no longer match the manifest (e.g. PE signed afterwards)."""
    import json
    recorded = json.loads((dist / windows_payload.MANIFEST).read_text(encoding="utf-8"))
    now = {f["path"]: f["sha256"] for f in windows_payload.build_manifest(dist, version)["files"]}
    old = {f["path"]: f["sha256"] for f in recorded["files"]}
    return sorted(p for p in set(now) | set(old) if now.get(p) != old.get(p))


if __name__ == "__main__":
    print("\n".join(plan()))
