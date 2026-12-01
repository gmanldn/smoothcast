"""Offline policy checks for automatic post-integration PATCH allocation."""
from pathlib import Path
import sys
import shutil
import subprocess

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "ci"))
import auto_patch


def source(version):
    return "\n".join(f"{key} = {value}" for key, value in
                     zip(("MAJOR", "MINOR", "PATCH"), version))


@pytest.mark.parametrize("before,after,wanted", [
    ((2, 3, 571), (2, 3, 571), True),
    ((2, 3, 571), (2, 3, 572), False),
    ((2, 3, 571), (2, 4, 0), False),
    ((2, 3, 571), (3, 0, 0), False),
])
def test_version_changing_tip_needs_no_second_bump(before, after, wanted):
    def git(*args):
        return {("rev-parse", "tip^"): "parent",
                ("show", "parent:src/version.py"): source(before),
                ("show", "tip:src/version.py"): source(after)}[args]
    assert auto_patch.needs_patch("tip", git) is wanted


@pytest.mark.parametrize("after", [(2, 3, 570), (2, 3, 573), (2, 4, 1)])
def test_invalid_integrated_transition_is_not_a_successful_noop(after):
    def git(*args):
        return {("rev-parse", "tip^"): "parent",
                ("show", "parent:src/version.py"): source((2, 3, 571)),
                ("show", "tip:src/version.py"): source(after)}[args]
    with pytest.raises(RuntimeError, match="invalid integrated version transition"):
        auto_patch.needs_patch("tip", git)


def test_dirty_checkout_refuses_before_any_write(monkeypatch):
    calls = []
    def git(*args):
        calls.append(args)
        return {("rev-parse", "HEAD"): "tip",
                ("rev-parse", "origin/develop"): "tip",
                ("status", "--porcelain"): "M  unrelated.py"}[args]
    monkeypatch.setattr(auto_patch, "git", git)
    with pytest.raises(RuntimeError, match="checkout is dirty"):
        auto_patch.prepare()
    assert len(calls) == 3


def test_workflow_is_serialised_and_never_pushes_develop():
    text = (Path(__file__).resolve().parents[1] / ".github/workflows/auto-patch.yml").read_text()
    assert "group: smoothcast-develop-patch-writer" in text
    assert "cancel-in-progress: false" in text
    assert '--base develop --head "$BRANCH"' in text
    assert '--match-head-commit "$EXPECTED_HEAD"' in text
    assert 'git merge-base --is-ancestor "$EXPECTED_HEAD" origin/develop' in text
    assert 'git push origin "$CANDIDATE_HEAD:refs/heads/$BRANCH"' in text


def test_workflow_scopes_admin_token_to_exact_head_merge():
    text = (Path(__file__).resolve().parents[1] / ".github/workflows/auto-patch.yml").read_text()
    publish, merge = text.split("      - name: Merge PATCH with protected-ref token", 1)
    assert "GH_TOKEN: ${{ github.token }}" in publish
    assert "gh pr create" in publish
    assert "GH_TOKEN: ${{ secrets.SC_PATCH_TOKEN || github.token }}" in merge
    assert "gh pr merge" in merge
    assert "gh pr create" not in merge
    assert "python3 scripts/ci/auto_patch.py" in publish.split("      - name: Publish candidate branch and PR", 1)[0]


@pytest.mark.skipif(shutil.which("bash") is None, reason="requires Bash")
@pytest.mark.parametrize("status,expected", [(0, "fetch"), (2, "push"), (128, "")])
def test_release_branch_probe_fails_closed(status, expected):
    workflow = (Path(__file__).resolve().parents[1] / ".github/workflows/auto-patch.yml").read_text()
    block = workflow.split("          probe_status=0", 1)[1].split(
        '          pr="$(gh pr list', 1)[0]
    script = """set -euo pipefail
BRANCH=release
CANDIDATE_HEAD=new
BASE=base
git() {
    case "$1" in
        ls-remote) if [ "$PROBE_STATUS" = 2 ]; then return 2; fi; printf 'existing\\trefs/heads/release\\n'; return "$PROBE_STATUS";;
        fetch) echo fetch;;
        rev-parse) case "$2" in FETCH_HEAD) echo existing;; *^) echo base;; *) echo tree;; esac;;
        push) echo push;;
        *) return 99;;
    esac
}
probe_status=0
""" + block
    import os
    result = subprocess.run(
        ["bash", "-c", script], capture_output=True, text=True,
        env={**os.environ, "PROBE_STATUS": str(status)}, check=False)
    assert result.returncode == (128 if status == 128 else 0)
    assert result.stdout.strip() == expected


@pytest.mark.skipif(shutil.which("bash") is None, reason="requires Bash")
def test_release_branch_probe_with_status_two_and_ref_row_fails_closed():
    workflow = (Path(__file__).resolve().parents[1] / ".github/workflows/auto-patch.yml").read_text()
    block = workflow.split("          probe_status=0", 1)[1].split(
        '          pr="$(gh pr list', 1)[0]
    script = """set -euo pipefail
BRANCH=release
CANDIDATE_HEAD=new
BASE=base
git() {
    case "$1" in
        ls-remote) printf 'existing\\trefs/heads/release\\n'; return 2;;
        fetch|push) echo "$1"; return 0;;
        *) return 99;;
    esac
}
probe_status=0
""" + block
    result = subprocess.run(["bash", "-c", script], capture_output=True, text=True, check=False)
    assert result.returncode == 2
    assert result.stdout.strip() == ""


@pytest.mark.skipif(shutil.which("bash") is None, reason="requires Bash")
@pytest.mark.parametrize("current,expected", [("old", 0), ("new", 1)])
def test_superseded_release_is_rejected_before_branch_publication(current, expected):
    import os
    workflow = (Path(__file__).resolve().parents[1] / ".github/workflows/auto-patch.yml").read_text()
    block = workflow.split("          # Do not publish candidates", 1)[1]
    block = block.split("\n", 1)[1].split("          # Unique deterministic branch", 1)[0]
    script = """set -euo pipefail
BASE=base
git() {
    case "$1" in
        fetch) return 0;;
        show) case "$2" in base:*) echo old;; *) echo "$CURRENT";; esac;;
        *) return 99;;
    esac
}
""" + block + "\necho ready\n"
    result = subprocess.run(
        ["bash", "-c", script], capture_output=True, text=True,
        env={**os.environ, "CURRENT": current}, check=False)
    assert result.returncode == expected
    assert result.stdout.strip() == ("ready" if expected == 0 else "")


def test_automatic_patch_batches_without_delaying_manual_dispatch():
    workflow = (Path(__file__).resolve().parents[1] / ".github/workflows/auto-patch.yml").read_text()
    trigger = workflow.split("permissions:", 1)[0]
    assert "paths-ignore:\n      - src/version.py" in trigger
    assert "workflow_dispatch:" in trigger
    batch, prepare = workflow.split("      - name: Collect source integrations for one PATCH", 1)[1].split(
        "      - name: Prepare version-only candidate", 1)
    assert "if: github.event_name == 'push'" in batch
    assert "if git diff --quiet HEAD^ HEAD -- src/version.py; then" in batch
    assert batch.index("sleep 900") < batch.index("git fetch --no-tags origin")
    assert "git checkout --detach origin/develop" in prepare
    assert "timeout-minutes: 25" in workflow


@pytest.mark.skipif(shutil.which("bash") is None, reason="requires Bash")
@pytest.mark.parametrize("version_changed", [False, True])
def test_batch_window_refreshes_only_outstanding_source_changes(version_changed):
    import os
    workflow = (Path(__file__).resolve().parents[1] / ".github/workflows/auto-patch.yml").read_text()
    step = workflow.split("      - name: Collect source integrations for one PATCH", 1)[1].split(
        "      - name: Prepare version-only candidate", 1)[0]
    block = step.split("        run: |\n", 1)[1]
    script = """git() {
    case "$1" in
        diff) return "$CHANGED";;
        fetch) echo fetch;;
        *) return 99;;
    esac
}
sleep() { echo "sleep $1"; }
""" + block
    result = subprocess.run(
        ["bash", "-c", script], capture_output=True, text=True,
        env={**os.environ, "CHANGED": "1" if version_changed else "0"}, check=False)
    assert result.returncode == 0
    assert result.stdout.splitlines() == ([] if version_changed else ["sleep 900", "fetch"])
