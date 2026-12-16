"""Offline structural preflight for a MINOR reconciliation, not release authority.

Use only with trusted Git configuration. This checks objects, not owner identity,
qualification, remote refs or lease ownership. Never use it alone to admit a PR.
"""
from __future__ import annotations

import ast
import re
import subprocess

from check_release_authority import release_tag_for

VERSION = "src/version.py"
SHA = re.compile(r"[0-9a-f]{40}")


class ReconciliationError(ValueError):
    """The proposed release history or tree is not the expected reconciliation."""


def reconciliation_tag(branch, base):
    """Use the same ref grammar as the release authority check."""
    try:
        return release_tag_for(branch, base)
    except ValueError as exc:
        raise ReconciliationError("noncanonical release branch or reconciliation base") from exc


def _identity_neutral_source(source):
    """Mask only literal, top-level shipment identity values, never executable edits."""
    lines = source.splitlines(keepends=True)
    seen = set()
    for node in ast.parse(source).body:
        if not isinstance(node, ast.Assign) or len(node.targets) != 1:
            continue
        target = node.targets[0]
        if not isinstance(target, ast.Name) or target.id not in {"MAJOR", "MINOR", "PATCH", "BUILD_ALLOCATION"}:
            continue
        if target.id in seen:
            raise ReconciliationError("ambiguous version identity assignment")
        seen.add(target.id)
        if node.lineno != node.end_lineno or not isinstance(node.value, ast.Constant):
            continue
        literal = r'"[0-9a-f]{40}"' if target.id == "BUILD_ALLOCATION" else r"[0-9]+"
        pattern = rf"^({target.id}[ \t]*=[ \t]*){literal}([ \t]*)(\n?)$"
        lines[node.lineno - 1] = re.sub(pattern, r"\g<1><identity>\g<2>\g<3>", lines[node.lineno - 1])
    return "".join(lines)


def verify_structure(repo, base, candidate, head, branch, *, parse_version):
    """Verify base + exact candidate merge + version-only PATCH using Git objects.

    The caller must independently authenticate the candidate and live grant.
    No refs, working files or remote state are changed by this preflight;
    merge-tree may create unreachable Git objects.
    """
    if not all(isinstance(v, str) and SHA.fullmatch(v) for v in (base, candidate, head)):
        raise ReconciliationError("full object identities required")

    def read(*args, codes=(0,)):
        try:
            result = subprocess.run(["git", "--no-replace-objects", *args], cwd=repo, capture_output=True, timeout=10)
        except (OSError, subprocess.SubprocessError) as exc:
            raise ReconciliationError("Git observation incomplete") from exc
        if result.returncode not in codes or len(result.stdout) > 1024 * 1024:
            raise ReconciliationError("Git observation refused")
        return result

    def source(rev):
        return read("show", f"{rev}:{VERSION}").stdout.decode("utf-8")

    before, release, after = (parse_version(source(rev)) for rev in (base, candidate, head))
    if (release != (before[0], before[1] + 1, 0)
            or after != (*release[:2], 1)
            or reconciliation_tag(branch, base) != f"v{release[0]}.{release[1]}.0"):
        raise ReconciliationError("unexpected MINOR reconciliation version or branch")
    parents = read("rev-list", "--parents", "-n", "1", head).stdout.decode("ascii").split()
    if len(parents) != 2 or parents[0] != head or not SHA.fullmatch(parents[1]):
        raise ReconciliationError("PATCH must have exactly one parent")
    merge = parents[1]
    if read("rev-list", "--parents", "-n", "1", merge).stdout.decode("ascii").split() != [merge, base, candidate]:
        raise ReconciliationError("merge must bind exact base and candidate in order")
    if parse_version(source(merge)) != release:
        raise ReconciliationError("merge must carry the pinned release version")
    # Compute the expected merge, refusing all conflicts except the canonical version file.
    result = read("merge-tree", "--write-tree", "--name-only", "-z", base, candidate, codes=(0, 1))
    fields = result.stdout.split(b"\0")
    tree = fields[0].decode("ascii")
    if not SHA.fullmatch(tree):
        raise ReconciliationError("invalid expected merge tree")
    if result.returncode == 1 and fields[1:3] != [VERSION.encode(), b""]:
        raise ReconciliationError("non-version merge conflict")
    if read("diff", "--no-ext-diff", "--quiet", tree, merge, "--", ".", f":(exclude){VERSION}", codes=(0, 1)).returncode:
        raise ReconciliationError("merge changes non-version content beyond expected merge")
    # Match the runner's version-file policy without permitting unrelated edits.
    if result.returncode and _identity_neutral_source(source(base)) != _identity_neutral_source(source(candidate)):
        raise ReconciliationError("version conflict includes nonidentity source changes")
    resolved = candidate if result.returncode else tree
    expected = source(resolved)
    modes = [read("ls-tree", rev, "--", VERSION).stdout.split()[:2]
             for rev in (resolved, merge, head)]
    if modes[0] != [b"100644", b"blob"] or any(mode != modes[0] for mode in modes[1:]):
        raise ReconciliationError("version file mode or type changed")
    for name, value in zip(("MAJOR", "MINOR", "PATCH"), release):
        expected, count = re.subn(rf"^({name}[ \t]*=[ \t]*)[0-9]+", rf"\g<1>{value}", expected, flags=re.M)
        if count != 1:
            raise ReconciliationError("noncanonical version source")
    if source(merge) != expected:
        raise ReconciliationError("merge version source differs from expected resolution")
    expected, count = re.subn(r"^(PATCH[ \t]*=[ \t]*)0\b", r"\g<1>1", expected, flags=re.M)
    if count != 1 or source(head) != expected:
        raise ReconciliationError("PATCH changes more than the numeric release increment")
    if read("diff", "--no-ext-diff", "--name-only", "-z", merge, head).stdout != VERSION.encode() + b"\0":
        raise ReconciliationError("PATCH must change only the version file")
    stamps = [int(read("show", "-s", "--format=%ct", rev).stdout) for rev in (base, candidate, merge, head)]
    if stamps[2] < max(stamps[:2]) or stamps[3] < stamps[2]:
        raise ReconciliationError("release reconciliation timestamp regressed")
    return merge


def verify_published_handoff(repo, base, candidate, head, branch, tag_object, request, *,
                             mailbox, read_lease, read_base, read_refs, parse_version):
    """Read-only preflight before a protected merge; never authorise it by itself.

    Base, candidate, head and annotated tag object must come from the trusted
    owner publication receipt. The mailbox authenticates the acknowledgement.
    Qualification and owner authority must already be verified independently.
    read_refs returns an exact mapping of the requested remote ref identities.
    The mutation must still enforce the expected base/head and live lease.
    """
    if (type(request) is not dict or request.get("base") != base
            or request.get("candidate") != candidate):
        raise ReconciliationError("handoff does not bind publication base and candidate")
    if not isinstance(tag_object, str) or not SHA.fullmatch(tag_object) or tag_object == candidate:
        raise ReconciliationError("annotated tag object identity required")
    merge = verify_structure(repo, base, candidate, head, branch, parse_version=parse_version)
    tag = "refs/tags/" + reconciliation_tag(branch, base)
    expected = {"refs/heads/" + branch: head, tag: tag_object, tag + "^{}": candidate}
    # Fail closed on missing, partial or moved publication; verify the live grant
    # after the potentially slow remote observation, not just before it.
    ack = mailbox.read_ack(request, read_lease=read_lease, read_base=read_base)
    if read_refs(tuple(expected)) != expected:
        raise ReconciliationError("exact published branch or tag readback differs")
    if mailbox.read_ack(request, read_lease=read_lease, read_base=read_base) != ack:
        raise ReconciliationError("publication grant changed during verification")
    return merge


def verify_integrated_structure(repo, base, tip, *, parse_version):
    """Check an already-integrated MINOR reconciliation against its annotated tag.

    This is post-merge history evidence only, never PR admission, qualification,
    owner authentication or permission to move a ref.
    """
    if not all(isinstance(v, str) and SHA.fullmatch(v) for v in (base, tip)):
        raise ReconciliationError("full integrated identities required")

    def read(*args):
        try:
            result = subprocess.run(["git", "--no-replace-objects", *args], cwd=repo,
                                    capture_output=True, check=True, timeout=10)
            if len(result.stdout) > 1024 * 1024:
                raise ReconciliationError("integrated Git observation too large")
            return result.stdout.decode("utf-8").strip()
        except (OSError, UnicodeError, subprocess.SubprocessError) as exc:
            raise ReconciliationError("integrated Git observation incomplete") from exc

    parents = read("rev-list", "--parents", "-n", "1", tip).split()
    if len(parents) != 3 or parents[:2] != [tip, base] or not SHA.fullmatch(parents[2]):
        raise ReconciliationError("integrated merge must bind exact base and PR head")
    head = parents[2]
    release = parse_version(read("show", f"{head}:{VERSION}"))
    branch = f"release/v{release[0]}.{release[1]}.0"
    tag = "refs/tags/" + branch.removeprefix("release/")
    tag_object = read("rev-parse", "--verify", tag + "^{tag}")
    candidate = read("rev-parse", "--verify", tag + "^{commit}")
    if not SHA.fullmatch(tag_object) or not SHA.fullmatch(candidate):
        raise ReconciliationError("invalid annotated release tag identity")
    if read("cat-file", "-p", tag_object).splitlines()[:2] != [f"object {candidate}", "type commit"]:
        raise ReconciliationError("release tag must directly annotate the candidate")
    merge = verify_structure(repo, base, candidate, head, branch, parse_version=parse_version)
    if read("rev-parse", tip + "^{tree}") != read("rev-parse", head + "^{tree}"):
        raise ReconciliationError("integrated tree differs from the validated PR head")
    stamps = [int(read("show", "-s", "--format=%ct", rev)) for rev in (base, candidate, merge, head, tip)]
    if stamps[2] < max(stamps[:2]) or stamps[3] < stamps[2] or stamps[4] < stamps[3]:
        raise ReconciliationError("release reconciliation timestamp regressed")
    return head
