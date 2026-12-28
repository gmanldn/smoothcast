"""Exercise cumulative CI selection against actual temporary Git history."""
from pathlib import Path
import subprocess
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "ci"))
import control_plane_scope as scope


def version(patch, suffix=""):
    return f'MAJOR = 2\nMINOR = 5\nPATCH = {patch}\nBUILD_ALLOCATION = "{str(patch % 10) * 40}"\n{suffix}'


def git(root, *args):
    return subprocess.check_output(["git", *args], cwd=root, text=True).strip()


@pytest.fixture
def history(tmp_path):
    git(tmp_path, "init", "-q")
    git(tmp_path, "config", "user.name", "Test")
    git(tmp_path, "config", "user.email", "test@example.invalid")

    def commit(files):
        for name, content in files.items():
            path = tmp_path / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content)
        git(tmp_path, "add", ".")
        git(tmp_path, "commit", "-qm", "fixture")
        return git(tmp_path, "rev-parse", "HEAD")

    return tmp_path, commit


def test_product_patches_skip_redundant_control_suite(history):
    root, commit = history
    base = commit({"src/version.py": version(1)})
    head = commit({"src/version.py": version(2), "src/playback.py": "x = 1\n"})
    assert not scope.needs_checks(base, head, repo=root)


def test_cumulative_scope_catches_coalesced_coordinator_edit(history):
    root, commit = history
    base = commit({"src/version.py": version(1)})
    middle = commit({"scripts/agent.py": "changed = True\n", "src/version.py": version(2)})
    head = commit({"src/playback.py": "x = 1\n", "src/version.py": version(3)})
    assert scope.needs_checks(base, head, repo=root)
    assert not scope.needs_checks(middle, head, repo=root)


def test_substantive_version_change_and_missing_history_run_checks(history):
    root, commit = history
    base = commit({"src/version.py": version(1)})
    head = commit({"src/version.py": version(2, "def label(): return 'changed'\n")})
    assert scope.needs_checks(base, head, repo=root)
    assert scope.needs_checks("", head, repo=root)
    assert scope.needs_checks(head, base, repo=root)


@pytest.mark.parametrize("path", ["scripts/ci/integration_queue.py",
                                  "tests/test_fleet_flow.py", "tests/conftest.py",
                                  "tests/test_install_integration_service.py",
                                  "tests/test_integration_queue_conflicts.py",
                                  "tests/test_integration_queue_json.py",
                                  "tests/test_batch_certify.py",
                                  ".github/workflows/agent-control-plane.yml"])
def test_control_inputs_run_checks(history, path):
    root, commit = history
    base = commit({"src/version.py": version(1)})
    head = commit({path: "changed\n", "src/version.py": version(2)})
    assert scope.needs_checks(base, head, repo=root)
