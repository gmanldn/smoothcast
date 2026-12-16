"""Prepare an exact replacement MINOR reconciliation locally, never publish it.

The owner must supply the authenticated release receipt's candidate/tag object.
This produces unattached Git commits, not a grant or a protected merge.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import time

from check_release_authority import release_tag_for
from check_version_history import parse_version
from release_reconciliation import ReconciliationError, SHA, VERSION, verify_structure


def reconstruct(repo, base, candidate, tag_object, branch):
    """Return a verified merge/PATCH pair without changing refs or the real index."""
    if not all(isinstance(v, str) and SHA.fullmatch(v) for v in (base, candidate, tag_object)):
        raise ReconciliationError("full immutable identities required")
    try:
        tag_name = release_tag_for(branch, base)
    except ValueError as exc:
        raise ReconciliationError("canonical MINOR release branch required") from exc

    def git(*args, data=None, env=None, codes=(0,)):
        try:
            result = subprocess.run(["git", "--no-replace-objects", *args], cwd=repo,
                                    input=data, env=env, capture_output=True, timeout=15)
        except (OSError, subprocess.SubprocessError) as exc:
            raise ReconciliationError("reconstruction Git observation incomplete") from exc
        if result.returncode not in codes or len(result.stdout) > 1024 * 1024:
            raise ReconciliationError("reconstruction Git operation refused: " + args[0])
        return result

    def read(*args):
        return git(*args).stdout.decode("utf-8").strip()

    def source(rev):
        return git("show", f"{rev}:{VERSION}").stdout.decode("utf-8")

    tag = "refs/tags/" + tag_name
    if (tag_object == candidate or read("rev-parse", "--verify", tag + "^{tag}") != tag_object
            or read("rev-parse", "--verify", tag + "^{commit}") != candidate
            or read("cat-file", "-p", tag_object).splitlines()[:2] != [f"object {candidate}", "type commit"]):
        raise ReconciliationError("annotated tag does not bind the authenticated candidate")
    before, release = parse_version(source(base)), parse_version(source(candidate))
    if release != (before[0], before[1] + 1, 0) or tag_name != f"v{release[0]}.{release[1]}.0":
        raise ReconciliationError("candidate is not the next canonical MINOR")

    merged = git("merge-tree", "--write-tree", "--name-only", "-z", base, candidate, codes=(0, 1))
    fields = merged.stdout.split(b"\0")
    tree = fields[0].decode("ascii")
    if not SHA.fullmatch(tree) or (merged.returncode and fields[1:3] != [VERSION.encode(), b""]):
        raise ReconciliationError("non-version conflict or invalid merge tree; owner review required")
    resolved = candidate if merged.returncode else tree
    version = source(resolved)
    if read("ls-tree", resolved, "--", VERSION).split()[:2] != ["100644", "blob"]:
        raise ReconciliationError("version file is not a regular source blob")
    for name, value in zip(("MAJOR", "MINOR", "PATCH"), release):
        version, count = re.subn(rf"^({name}[ \t]*=[ \t]*)[0-9]+", rf"\g<1>{value}", version, flags=re.M)
        if count != 1:
            raise ReconciliationError("noncanonical version source")
    patch, count = re.subn(r"^(PATCH[ \t]*=[ \t]*)0\b", r"\g<1>1", version, flags=re.M)
    if count != 1:
        raise ReconciliationError("noncanonical PATCH source")

    stamp = max(int(time.time()), *(int(read("show", "-s", "--format=%ct", rev)) for rev in (base, candidate)))
    with tempfile.TemporaryDirectory(prefix="sc-release-index-") as directory:
        env = dict(os.environ, GIT_INDEX_FILE=str(Path(directory) / "index"),
                   GIT_AUTHOR_DATE=f"@{stamp} +0000", GIT_COMMITTER_DATE=f"@{stamp} +0000")

        def version_tree(original, content):
            git("read-tree", original, env=env)
            blob = git("hash-object", "-w", "--stdin", data=content.encode("utf-8"), env=env).stdout.decode().strip()
            git("update-index", "--cacheinfo", f"100644,{blob},{VERSION}", env=env)
            return git("write-tree", env=env).stdout.decode().strip()

        merge_tree = version_tree(tree, version)
        merge = git("commit-tree", merge_tree, "-p", base, "-p", candidate, env=env,
                    data=f"release: reconstruct {branch} against exact develop\n".encode()).stdout.decode().strip()
        patch_tree = version_tree(merge_tree, patch)
        head = git("commit-tree", patch_tree, "-p", merge, env=env,
                   data=f"chore(version): advance reconciled release to {release[0]}.{release[1]}.1\n".encode()).stdout.decode().strip()
    if verify_structure(repo, base, candidate, head, branch, parse_version=parse_version) != merge:
        raise ReconciliationError("reconstructed merge identity differs")
    if read("rev-parse", "--verify", tag + "^{tag}") != tag_object:
        raise ReconciliationError("local release tag moved during reconstruction")
    return {"base": base, "candidate": candidate, "tag_object": tag_object,
            "branch": branch, "merge": merge, "head": head, "published": False}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=Path.cwd())
    for name in ("base", "candidate", "tag-object", "branch"):
        parser.add_argument("--" + name, required=True)
    args = parser.parse_args(argv)
    try:
        result = reconstruct(args.repo, args.base, args.candidate, args.tag_object, args.branch)
    except (ValueError, RuntimeError, OSError) as exc:
        parser.exit(1, f"reconstruction refused: {exc}\n")
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
