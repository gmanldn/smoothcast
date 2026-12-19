"""Issue #256: GitHub Actions must not execute movable third-party tags.

This offline contract scans all workflow YAML on every supported Python,
including workflows added by future PRs. No network or GH token is used.
"""
from __future__ import annotations

from pathlib import Path
import re


ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"

USE_LINE = re.compile(r"^\s*(?:-\s*)?uses:\s*(\S+)(?:\s+#\s*(\S+))?\s*$")
IMMUTABLE_ACTION = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+"
                              r"(?:/[A-Za-z0-9_.-]+)*@[0-9a-f]{40}$")
VERSION_COMMENT = re.compile(r"v[0-9]+(?:\.[0-9]+)*\Z")


def test_workflows_pin_every_remote_action_to_sha_with_version_comment():
    files = sorted((*WORKFLOWS.glob("*.yml"), *WORKFLOWS.glob("*.yaml")))
    assert files, "No GitHub Actions workflows found"
    checked = 0
    for path in files:
        content = path.read_text(encoding="utf-8")
        for number, line in enumerate(content.splitlines(), 1):
            match = USE_LINE.fullmatch(line)
            if not match:
                # Make this test fail when an author adds a comment/whitespace
                # variation that hides a 'uses:' directive from our regex.
                if re.search(r"^\s*(?:-\s*)?uses\s*:", line):
                    raise AssertionError(f"{path}:{number}: unreadable action reference")
                continue
            ref, documented_version = match.groups()
            if ref.startswith("./"):
                continue  # Local action is committed in this checkout.
            assert IMMUTABLE_ACTION.fullmatch(ref), (
                f"{path}:{number}: remote action is not pinned to a 40-char commit SHA: {ref}"
            )
            assert documented_version and VERSION_COMMENT.fullmatch(documented_version), (
                f"{path}:{number}: record original major/tag version as '# vN'"
            )
            checked += 1
    assert checked >= 15, "Expected action references from lint, setup and release workflows"


def test_codeql_init_and_analyze_share_the_same_audited_commit():
    content = (WORKFLOWS / "codeql.yml").read_text(encoding="utf-8")
    commits = re.findall(
        r"github/codeql-action/(?:init|analyze)@([0-9a-f]{40})", content
    )
    assert len(commits) == 2
    assert commits[0] == commits[1]


def test_dependabot_updates_github_actions_against_develop_weekly():
    config = (ROOT / ".github" / "dependabot.yml").read_text(encoding="utf-8")
    match = re.search(
        r"package-ecosystem:\s*['\"]?github-actions['\"]?"
        r"(?:(?!package-ecosystem:).)*?"
        r"target-branch:\s*develop"
        r"(?:(?!package-ecosystem:).)*?"
        r"interval:\s*weekly",
        config, re.DOTALL,
    )
    assert match is not None


def test_contract_detects_new_unpinned_tag_or_missing_version_comment(tmp_path, monkeypatch):
    sample = tmp_path / "new.yml"
    sample.write_text(
        "steps:\n  - uses: actions/checkout@v4\n", encoding="utf-8"
    )
    assert USE_LINE.fullmatch(sample.read_text().splitlines()[1]).group(1) == (
        "actions/checkout@v4"
    )
    assert IMMUTABLE_ACTION.fullmatch("actions/checkout@v4") is None
    assert VERSION_COMMENT.fullmatch("v4")


def test_codeql_pins_do_not_restore_known_vulnerable_revisions():
    # GHSA-r4rr-x8p7-qv2x: prevent rollback to the previously used
    # revision and the superseded Dependabot 4.39.6 revision. This is
    # a targeted regression guard, not a general vulnerability database.
    vulnerable = {
        "915412ff23e8b7659517e607487dbeae018f2934",
        "819595899d1cfe1cc8699600736abce75d59edb3",
    }
    content = (WORKFLOWS / "codeql.yml").read_text(encoding="utf-8")
    commits = re.findall(r"github/codeql-action/(?:init|analyze)@([0-9a-f]{40})", content)
    assert len(commits) == 2
    assert not vulnerable.intersection(commits)


def test_dependabot_groups_codeql_init_and_analyze():
    config = (ROOT / ".github" / "dependabot.yml").read_text(encoding="utf-8")
    actions = config.split("package-ecosystem: github-actions", 1)[1]
    assert re.search(r'(?m)^    groups:\n      codeql:\n        patterns:\n          - "github/codeql-action\*"\s*$', actions)


# CI2 #7834: candidate evidence must never silently use the workflow revision.
def test_candidate_verify_routes_every_checkout_and_keeps_read_only_authority():
    import yaml
    flow = yaml.safe_load((WORKFLOWS / "verify.yml").read_text(encoding="utf-8"))
    assert flow["permissions"] == {"contents": "read"}
    jobs = flow["jobs"]
    scope = jobs["scope"]
    assert scope["outputs"]["revision"] == "${{ steps.scope.outputs.revision }}"
    scope_run = next(s["run"] for s in scope["steps"] if s.get("id") == "scope")
    assert "python3 scripts/ci/candidate_verify.py" in scope_run
    assert "refs/heads/develop" in scope_run and "workflow_dispatch" in scope_run
    for name, job in jobs.items():
        if name == "scope":
            continue
        assert "scope" in job["needs"], name
        checkout = next(s for s in job["steps"] if s.get("uses", "").startswith("actions/checkout@"))
        assert checkout["with"]["ref"] == "${{ needs.scope.outputs.revision }}", name
        assert checkout["with"]["persist-credentials"] is False, name
    assert jobs["candidate-native"]["strategy"]["matrix"]["os"] == ["ubuntu-24.04", "macos-15", "windows-2025"]
    assert jobs["browser-shards"]["strategy"]["matrix"]["shard"] == list(range(1, 9))
    assert jobs["browser-journeys"]["needs"] == ["scope", "browser-shards"]


def test_candidate_verify_refuses_changed_and_lightweight_tag(monkeypatch):
    import importlib.util
    import pytest
    spec = importlib.util.spec_from_file_location("candidate_verify", ROOT / "scripts/ci/candidate_verify.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    candidate, tag_object, tag = "a" * 40, "b" * 40, "v2.8.0"
    ref = "refs/tags/" + tag
    remote = f"{tag_object}\t{ref}\n{candidate}\t{ref}^{{}}"
    answers = {
        ("ls-remote", "--exit-code", "origin", ref, ref + "^{}"): remote,
        ("fetch", "--no-tags", "--no-recurse-submodules", "origin", ref): "",
        ("rev-parse", "FETCH_HEAD"): tag_object,
        ("cat-file", "-t", tag_object): "tag",
        ("cat-file", "-p", tag_object): f"object {candidate}\ntype commit\ntag {tag}",
        ("rev-parse", tag_object + "^{commit}"): candidate,
    }
    module.verify(candidate, tag, tag_object, lambda *args: answers[args])
    answers["cat-file", "-t", tag_object] = "commit"
    with pytest.raises(ValueError, match="not annotated"):
        module.verify(candidate, tag, tag_object, lambda *args: answers[args])
    answers["cat-file", "-t", tag_object] = "tag"
    reads = iter([remote, remote.replace(candidate, "c" * 40)])
    def changed(*args):
        return next(reads) if args[0] == "ls-remote" else answers[args]
    with pytest.raises(ValueError, match="changed or is missing"):
        module.verify(candidate, tag, tag_object, changed)
    with pytest.raises(ValueError, match="invalid"):
        module.verify(candidate, "../bad", tag_object, lambda *args: pytest.fail("unexpected Git access"))


def test_hosted_regression_priority_is_a_job_level_mapping():
    """#7845: order-independent early warning for the owner priority contract."""
    import yaml

    for filename, authorized in (
        ("verify.yml", {"portable-tests": "ubuntu-24.04",
                        "candidate-native": "${{ matrix.os }}"}),
        ("develop-regressions.yml", {"portable": "${{ matrix.os }}"}),
    ):
        flow = yaml.safe_load((WORKFLOWS / filename).read_text(encoding="utf-8"))
        jobs = flow["jobs"]
        actual = {name for name, job in jobs.items()
                  if "SMOOTHCAST_TEST_PRIORITY" in job.get("env", {})}
        assert actual == set(authorized)
        for name, runner in authorized.items():
            job = jobs[name]
            assert job["runs-on"] == runner
            assert job["env"]["SMOOTHCAST_TEST_PRIORITY"] == "normal"
            assert "self-hosted" not in str(job["runs-on"])
            if runner == "${{ matrix.os }}":
                assert set(job["strategy"]["matrix"]["os"]) == {
                    "ubuntu-24.04", "macos-15", "windows-2025"}
        assert "SMOOTHCAST_TEST_PRIORITY" not in flow.get("env", {})
        assert all("SMOOTHCAST_TEST_PRIORITY" not in step.get("env", {})
                   for job in jobs.values() for step in job.get("steps", []))
