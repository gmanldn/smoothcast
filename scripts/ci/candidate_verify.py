"""Authenticate an immutable annotated MINOR candidate for read-only CI evidence."""
from __future__ import annotations

import os
from pathlib import Path
import re
import subprocess
import tempfile

SHA = re.compile(r"[0-9a-f]{40}\Z")
# Fourth word of every identity file from a run without a tag. Release checks compare the
# whole three-word line, so this evidence can never stand in for tagged evidence.
UNTAGGED = "untagged-candidate"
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


def verify_untagged(develop, candidate, *, read=git) -> str:
    """Admit a candidate that has no tag yet, for test evidence only. Returns its version.

    *develop* is the dispatched develop commit. The branch name is derived from the
    commit itself, so a request can only name the commit, never a branch.
    """
    if not SHA.fullmatch(develop) or not SHA.fullmatch(candidate):
        raise ValueError("untagged candidate needs its full 40-character lowercase SHA")
    heads = read("ls-remote", "--exit-code", "origin", "refs/heads/candidates/v*").splitlines()
    refs = [line.split("\t")[1] for line in heads if line.startswith(candidate + "\t")]
    if len(refs) != 1:
        raise ValueError("SHA is not the current head of exactly one candidates/v* branch")
    ref = refs[0]
    read("fetch", "--no-tags", "--no-recurse-submodules", "origin", ref)
    if read("rev-parse", "FETCH_HEAD") != candidate:
        raise ValueError("fetched candidate differs")
    version = _version(read("show", candidate + ":src/version.py"))
    if not TAG.fullmatch("v" + version) or ref != f"refs/heads/candidates/v{version}-{candidate[:8]}":
        raise ValueError("candidate branch name does not match its version file and SHA")
    # The pin commit and any picked fixes sit in one line directly on a develop commit.
    own = [line.split() for line in
           read("rev-list", "--topo-order", "--parents", candidate, "^" + develop).splitlines()]
    if not own:
        raise ValueError("candidate is already on develop; use its annotated tag")
    expected = candidate
    for row in own:
        if len(row) != 2 or row[0] != expected:
            raise ValueError("candidate is not one line of commits on top of develop")
        expected = row[1]
    # rev-list stopped at `expected`, so that base commit is reachable from develop.
    if read("ls-remote", "--exit-code", "origin", ref) != f"{candidate}\t{ref}":
        raise ValueError("candidate branch moved during verification")
    return version


def _version(source: str) -> str:
    from release_qualification import canonical_version
    with tempfile.TemporaryDirectory() as scratch:
        path = Path(scratch) / "version.py"
        path.write_text(source, encoding="utf-8")
        return canonical_version(path)


def main():
    from release_qualification import macos_native_advisory
    candidate = os.environ["CANDIDATE_SHA"]
    tag = os.environ["CANDIDATE_TAG"]
    tag_object = os.environ["CANDIDATE_TAG_OBJECT"]
    head = os.environ.get("CANDIDATE_RECONCILIATION_HEAD", "")
    if os.environ.get("CANDIDATE_UNTAGGED") == "true":
        if tag or tag_object or head:
            raise ValueError("untagged mode takes candidate_sha only; leave the tag inputs blank")
        version = verify_untagged(os.environ["GITHUB_SHA"], candidate)
        print(f"revision={candidate}\ncandidate=true\nlane=full\nevidence_mode={UNTAGGED}")
        print("macos_advisory=" + str(macos_native_advisory(version)).lower())
        return
    if head:
        verify_recovery(os.environ["GITHUB_SHA"], candidate, tag, tag_object, head)
    else:
        verify(candidate, tag, tag_object)
    print(f"revision={head or candidate}\ncandidate=true\nlane=full")
    print("macos_advisory=" + str(macos_native_advisory(tag[1:])).lower())


if __name__ == "__main__":
    main()
