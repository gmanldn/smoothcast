"""Authenticate an immutable annotated MINOR candidate for read-only CI evidence."""
from __future__ import annotations

import os
import re
import subprocess

SHA = re.compile(r"[0-9a-f]{40}\Z")
TAG = re.compile(r"v(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.0\Z")


def git(*args: str) -> str:
    return subprocess.check_output(
        ["git", "--no-replace-objects", *args], text=True, timeout=90,
    ).strip()


def verify(candidate: str, tag: str, tag_object: str, read=git) -> None:
    """Verify direct tag-to-commit identity before and after fetching objects."""
    if not SHA.fullmatch(candidate) or not SHA.fullmatch(tag_object) or not TAG.fullmatch(tag):
        raise ValueError("invalid candidate or annotated MINOR tag identity")
    ref = "refs/tags/" + tag
    expected = sorted([f"{tag_object}\t{ref}", f"{candidate}\t{ref}^{{}}"])

    def observe():
        if sorted(read("ls-remote", "--exit-code", "origin", ref, ref + "^{}").splitlines()) != expected:
            raise ValueError("remote annotated tag identity changed or is missing")

    observe()
    read("fetch", "--no-tags", "--no-recurse-submodules", "origin", ref)
    if read("rev-parse", "FETCH_HEAD") != tag_object:
        raise ValueError("fetched tag identity differs")
    if read("cat-file", "-t", tag_object) != "tag":
        raise ValueError("candidate tag is not annotated")
    if read("cat-file", "-p", tag_object).splitlines()[:3] != [
        f"object {candidate}", "type commit", f"tag {tag}",
    ] or read("rev-parse", tag_object + "^{commit}") != candidate:
        raise ValueError("tag does not directly name candidate commit")
    observe()



def verify_recovery(base, candidate, tag, tag_object, head, *, read=git, structural=None):
    """Qualify a new reconciliation tree, never substitute it for the historical tag.

    The owner publishes a create-only evidence ref, not a release branch. The
    trusted dispatch checkout supplies the base and structural oracle.
    """
    if not SHA.fullmatch(base) or not SHA.fullmatch(head) or head in (base, candidate):
        raise ValueError("invalid reconciliation identity")
    verify(candidate, tag, tag_object, read)
    ref = "refs/heads/candidates/recovery-" + head
    tag_ref = "refs/tags/" + tag
    expected = sorted([f"{base}\trefs/heads/develop", f"{head}\t{ref}",
                       f"{tag_object}\t{tag_ref}", f"{candidate}\t{tag_ref}^{{}}"])

    def observe():
        if sorted(read("ls-remote", "--exit-code", "origin", "refs/heads/develop",
                       ref, tag_ref, tag_ref + "^{}").splitlines()) != expected:
            raise ValueError("reconciliation evidence ref, base or original tag changed")

    observe()
    read("fetch", "--no-tags", "--no-recurse-submodules", "origin", ref)
    if read("rev-parse", "FETCH_HEAD") != head:
        raise ValueError("fetched reconciliation differs")
    if structural is None:
        from check_version_history import parse_version
        from release_reconciliation import verify_structure

        def structural(b, c, h, r):
            return verify_structure(".", b, c, h, r, parse_version=parse_version)
    structural(base, candidate, head, "release/" + tag + "-reconcile-" + base)
    observe()


def main():
    candidate = os.environ["CANDIDATE_SHA"]
    tag = os.environ["CANDIDATE_TAG"]
    tag_object = os.environ["CANDIDATE_TAG_OBJECT"]
    head = os.environ.get("CANDIDATE_RECONCILIATION_HEAD", "")
    if head:
        verify_recovery(os.environ["GITHUB_SHA"], candidate, tag, tag_object, head)
    else:
        verify(candidate, tag, tag_object)
    from release_qualification import macos_native_advisory
    print(f"revision={head or candidate}\ncandidate=true\nlane=full")
    print("macos_advisory=" + str(macos_native_advisory(tag[1:])).lower())


if __name__ == "__main__":
    main()
