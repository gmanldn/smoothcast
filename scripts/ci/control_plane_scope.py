"""Conservative cumulative scope for the advisory agent control-plane CI."""
from __future__ import annotations

import argparse
from fnmatch import fnmatchcase
import re
import subprocess

VERSION = "src/version.py"
INPUTS = (
    "scripts/*", "tests/test_agent*", "tests/test_closure_evidence.py",
    "tests/test_ship_patch.py", "tests/test_ticket_versioning.py",
    "tests/test_version*", "tests/test_stale_runtime_notice.py",
    "tests/test_integration_lease.py", "tests/test_fleet_flow.py",
    "tests/test_install_integration_service.py", "tests/test_integration_queue_conflicts.py",
    "tests/test_integration_queue_json.py", "tests/test_batch_certify.py",
    "tests/test_control_plane_scope.py", "tests/conftest.py",
    "conftest.py", "pytest.ini", "setup.cfg", "setup.py", "pyproject.toml",
    "src/cast_app_lifecycle.py", "src/cli.py", "src/commit_identity.py",
    ".github/workflows/agent-control-plane.yml",
)
PATCH = re.compile(r"^(PATCH[ \t]*=[ \t]*)([0-9]+)([ \t]*)$", re.M)
ALLOCATION = re.compile(r'^BUILD_ALLOCATION = "[0-9a-f]{40,64}"$', re.M)
SHA = re.compile(r"[0-9a-f]{40}")


def metadata_only(before: str, after: str) -> bool:
    """Ignore only the two generated assignments, not executable version changes."""
    old, new = PATCH.findall(before), PATCH.findall(after)
    if len(old) != 1 or len(new) != 1:
        return False
    if len(ALLOCATION.findall(before)) != 1 or len(ALLOCATION.findall(after)) != 1:
        return False
    if int(new[0][1]) <= int(old[0][1]):
        return False
    def normalized(text):
        return ALLOCATION.sub("BUILD_ALLOCATION = GENERATED",
                              PATCH.sub(r"\g<1>GENERATED\g<3>", text))
    return normalized(before) == normalized(after)


def git(*args, repo=None):
    return subprocess.check_output(["git", *args], cwd=repo, text=True, timeout=30)


def needs_checks(base, head, *, repo=None):
    """Fail safe when the successful cumulative baseline cannot be established."""
    if not SHA.fullmatch(base or "") or not SHA.fullmatch(head or "") or base == head:
        return True
    try:
        git("merge-base", "--is-ancestor", base, head, repo=repo)
        changed = git("diff", "--name-only", "-z", "--no-renames", base, head,
                      repo=repo).split("\0")
        if any(fnmatchcase(path, pattern) for path in changed for pattern in INPUTS):
            return True
        if VERSION in changed:
            before = git("show", f"{base}:{VERSION}", repo=repo)
            after = git("show", f"{head}:{VERSION}", repo=repo)
            return not metadata_only(before, after)
        return False
    except (OSError, ValueError, subprocess.SubprocessError):
        return True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", default="")
    parser.add_argument("--head", required=True)
    args = parser.parse_args()
    print("true" if needs_checks(args.base, args.head) else "false")


if __name__ == "__main__":
    main()
