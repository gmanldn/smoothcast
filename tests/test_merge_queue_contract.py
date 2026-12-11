"""Merge-queue workflow contracts (#3889). Static text only; no network."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def workflow(name: str) -> str:
    return (ROOT / ".github/workflows" / name).read_text(encoding="utf-8")


def test_gating_workflows_keep_pull_request_and_add_merge_group():
    for name in ("pr-identity.yml", "portal-security.yml"):
        text = workflow(name)
        assert "  pull_request:\n    branches: [develop]" in text, name
        assert "  merge_group:\n    types: [checks_requested]" in text, name


def test_required_check_names_are_unchanged():
    assert "name: Fresh develop and release identity" in workflow("pr-identity.yml")
    assert "name: Auth, uploads and room control (headless)" in workflow("portal-security.yml")


def test_identity_guard_uses_merge_group_shas_and_trusted_base_guard():
    text = workflow("pr-identity.yml")
    assert "github.event.merge_group.base_sha" in text
    assert "github.event.merge_group.head_sha" in text
    assert 'git show "$BASE:scripts/ci/$file"' in text
    assert '--base "$BASE" --head "$HEAD" --branch "$BRANCH"' in text
    # Queue entry must be a two-parent merge whose first parent is the base.
    assert 'git rev-list --parents -n 1 HEAD | wc -w)" = 3' in text
    assert 'test "$(git rev-parse HEAD^1)" = "$BASE"' in text
    assert 'git merge-base --is-ancestor "$remote_sha" "$BASE"' in text


def test_pull_request_path_keeps_exact_develop_tip_fence():
    text = workflow("pr-identity.yml")
    assert "Develop advanced; refresh this PR and rerun the check" in text
    assert 'test "$(git rev-parse HEAD^2)" = "$HEAD"' in text


def test_queue_never_relaxes_release_branch_rules():
    text = workflow("pr-identity.yml")
    assert 'BRANCH=""' in text
    assert "sc/release-" not in text


def test_portal_unallocated_precheck_stays_pull_request_only():
    assert "github.event_name == 'pull_request' && github.event.pull_request.head.repo.full_name" in workflow("portal-security.yml")


def test_runbook_lists_owner_steps_and_rollback():
    doc = (ROOT / "docs/MERGE_QUEUE.md").read_text(encoding="utf-8")
    for needle in ("Fresh develop and release identity", "Auth, uploads and room control (headless)",
                   "Merge commit", "Build concurrency", "timeout", "## Rollback"):
        assert needle.lower() in doc.lower(), needle


def test_pull_request_gates_do_not_trust_lagging_payload_base_sha():
    # #3953: PR payload base.sha lags develop; gates derive the base from the
    # merge commit's first parent while the exact develop-tip fence stays.
    identity = workflow("pr-identity.yml")
    pr_branch = identity.split("          else\n", 1)[1]
    assert 'BASE="$(git rev-parse HEAD^1)"' in pr_branch
    assert 'test "$remote_base" = ' in pr_branch
    portal = workflow("portal-security.yml")
    assert 'BASE="$(git rev-parse HEAD^1)"' in portal
    assert 'test "$(git rev-parse HEAD^1)" = "$BASE"' not in portal


def test_ready_branch_guard_executes_exact_workflow_python():
    import os
    import re
    import subprocess
    import sys
    import textwrap

    text = workflow("pr-identity.yml")
    step = text.split("- name: Validate coordinator handoff branch", 1)[1].split(
        "- name: Require serial coordinator handoff", 1)[0]
    assert "github.event_name == 'pull_request'" in step
    assert "contains(github.event.pull_request.labels.*.name, 'sc-integration-ready')" in step
    assert "BRANCH: ${{ github.event.pull_request.head.ref }}" in step
    script = textwrap.dedent(step.split("run: |", 1)[1].split("python3 - <<'PY'", 1)[1].rsplit("PY", 1)[0])
    coordinator = (ROOT / "scripts/ci/integration_queue.py").read_text(encoding="utf-8")
    pattern = re.search(r'BRANCH = re.compile\(r"([^"]+)"\)', coordinator).group(1)
    for branch in ("sc/issue-1-fix", "sc/issue-999-good_slug.v2", "agent/1-fix",
                   "sc/issue-01-fix", "sc/issue-1-", "sc/issue-1-a/b", "release/2.8",
                   "sc/issue-1-fix;echo injected", ""):
        result = subprocess.run([sys.executable, "-c", script],
                                env={**os.environ, "BRANCH": branch}, capture_output=True,
                                text=True, timeout=5)
        assert (result.returncode == 0) == bool(re.fullmatch(pattern, branch)), branch
        if result.returncode:
            assert "sc/issue-<number>-<slug>" in result.stderr
