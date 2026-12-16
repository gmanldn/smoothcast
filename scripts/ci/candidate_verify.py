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


def main():
    candidate = os.environ["CANDIDATE_SHA"]
    tag = os.environ["CANDIDATE_TAG"]
    verify(candidate, tag, os.environ["CANDIDATE_TAG_OBJECT"])
    from release_qualification import macos_native_advisory
    print(f"revision={candidate}\ncandidate=true\nlane=full")
    print("macos_advisory=" + str(macos_native_advisory(tag[1:])).lower())


if __name__ == "__main__":
    main()
