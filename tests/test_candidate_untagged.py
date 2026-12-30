"""Verify may test a release candidate before its tag exists, as test evidence only (#10288)."""
from pathlib import Path
import os
import re
import subprocess
import sys

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts" / "ci"))
import candidate_verify
import closure_evidence
import promote_test

FLOW = yaml.safe_load((ROOT / ".github/workflows/verify.yml").read_text(encoding="utf-8"))
SCOPE = next(s for s in FLOW["jobs"]["scope"]["steps"] if s.get("id") == "scope")


class Repo:
    """A develop checkout, its remote, and one published candidate."""

    def __init__(self, root):
        self.path = root / "repo"
        (self.path / "src").mkdir(parents=True)
        remote = root / "remote.git"
        self.git("init", "-q", "-b", "develop")
        self.git("config", "user.name", "Fixture")
        self.git("config", "user.email", "fixture@example.invalid")
        self.commit("8, 41")
        self.base = self.commit("8, 42")
        self.git("checkout", "-qb", "work")
        self.pin = self.commit("9, 0")
        self.candidate = self.commit("9, 0", "a picked fix")
        self.git("checkout", "-q", "develop")
        self.develop = self.commit("8, 43")
        self.git("init", "--bare", "-q", str(remote))
        self.git("remote", "add", "origin", str(remote))
        self.git("push", "-q", "origin", "develop")
        self.publish(self.candidate)

    def git(self, *args):
        return subprocess.run(["git", *args], cwd=self.path, text=True, capture_output=True, check=True).stdout.strip()

    def commit(self, version, note="fixture"):
        minor, patch = version.split(", ")
        (self.path / "src/version.py").write_text(f"MAJOR = 2\nMINOR = {minor}\nPATCH = {patch}\n", encoding="utf-8")
        (self.path / "note").write_text(note, encoding="utf-8")
        self.git("add", "-A")
        self.git("commit", "-q", "--allow-empty", "-m", note)
        return self.git("rev-parse", "HEAD")

    def publish(self, sha, name=None):
        self.git("push", "-qf", "origin", f"{sha}:refs/heads/" + (name or f"candidates/v2.9.0-{sha[:8]}"))

    def check(self, sha=None, develop=None, read=None):
        return candidate_verify.verify_untagged(develop or self.develop, sha or self.candidate, read=read or self.git)


@pytest.fixture
def repo(tmp_path):
    return Repo(tmp_path)


def test_a_published_candidate_is_admitted_without_a_tag_or_any_write(repo):
    before = repo.git("ls-remote", "origin")
    assert repo.check() == "2.9.0"
    assert repo.git("ls-remote", "origin") == before


@pytest.mark.parametrize("sha", ["", "abcdef012345", "A" * 40, "a" * 41, "candidates/v2.9.0-abcdef01", "a" * 40 + "\n"])
def test_a_blank_partial_or_malformed_sha_is_refused_before_any_git_access(sha):
    with pytest.raises(ValueError, match="full 40-character"):
        candidate_verify.verify_untagged("d" * 40, sha, read=lambda *a: pytest.fail("unexpected Git access"))


def test_a_commit_that_is_not_a_branch_head_is_refused(repo):
    with pytest.raises(ValueError, match="current head"):
        repo.check(repo.pin)      # inside the candidate, but not its head
    with pytest.raises(ValueError, match="current head"):
        repo.check(repo.develop)


def test_a_moved_candidate_branch_is_refused(repo):
    repo.publish(repo.pin, f"candidates/v2.9.0-{repo.candidate[:8]}")
    with pytest.raises(ValueError, match="current head"):
        repo.check()


def test_a_branch_that_moves_during_the_check_is_refused(repo):
    seen = []

    def read(*args):
        answer = repo.git(*args)
        if args[0] == "ls-remote" and not seen:
            seen.append(args)
            repo.publish(repo.pin, f"candidates/v2.9.0-{repo.candidate[:8]}")
        return answer.replace(repo.pin, repo.candidate) if args[0] == "rev-parse" else answer

    with pytest.raises(ValueError, match="moved during"):
        repo.check(read=read)


@pytest.mark.parametrize("name", ["v2.10.0-{0}", "v2.9.0-{1}", "v2.9.0", "v2.9.0-{0}-again"])
def test_a_branch_name_that_disagrees_with_the_commit_is_refused(repo, name):
    repo.git("push", "-q", "origin", f":refs/heads/candidates/v2.9.0-{repo.candidate[:8]}")
    repo.publish(repo.candidate, "candidates/" + name.format(repo.candidate[:8], repo.pin[:8]))
    with pytest.raises(ValueError, match="does not match its version file"):
        repo.check()


def test_a_patch_version_is_never_a_candidate(repo):
    repo.git("checkout", "-q", "work")
    patch = repo.commit("9, 1")
    repo.publish(patch, f"candidates/v2.9.1-{patch[:8]}")
    with pytest.raises(ValueError, match="does not match its version file"):
        repo.check(patch)


def test_a_candidate_whose_base_is_not_on_develop_is_refused(repo):
    repo.git("checkout", "-q", "--orphan", "elsewhere")
    stray = repo.commit("9, 0", "unrelated history")
    repo.publish(stray)
    with pytest.raises(ValueError, match="not one line of commits"):
        repo.check(stray)


def test_a_candidate_that_merges_other_work_is_refused(repo):
    repo.git("checkout", "-qb", "side", repo.base)
    repo.git("commit", "-q", "--allow-empty", "-m", "work that is not on develop")
    repo.git("checkout", "-q", "work")
    repo.git("merge", "-q", "--no-ff", "-m", "merge", "side")
    merged = repo.git("rev-parse", "HEAD")
    repo.publish(merged)
    with pytest.raises(ValueError, match="not one line of commits"):
        repo.check(merged)


def test_a_candidate_already_on_develop_must_use_its_tag(repo):
    with pytest.raises(ValueError, match="use its annotated tag"):
        repo.check(develop=repo.candidate)


def _main(repo, **values):
    env = dict(os.environ, GITHUB_SHA=repo.develop, CANDIDATE_SHA="", CANDIDATE_TAG="", CANDIDATE_TAG_OBJECT="",
               CANDIDATE_RECONCILIATION_HEAD="", CANDIDATE_UNTAGGED="")
    return subprocess.run([sys.executable, str(ROOT / "scripts/ci/candidate_verify.py")], cwd=repo.path, text=True,
                          capture_output=True, env={**env, **values}, timeout=120)


def test_untagged_mode_selects_every_candidate_job_and_names_itself(repo):
    done = _main(repo, CANDIDATE_SHA=repo.candidate, CANDIDATE_UNTAGGED="true")
    assert done.returncode == 0, done.stderr
    assert done.stdout.splitlines() == [f"revision={repo.candidate}", "candidate=true", "lane=full",
                                        "evidence_mode=untagged-candidate", "macos_advisory=true"]


@pytest.mark.parametrize("extra", ["CANDIDATE_TAG", "CANDIDATE_TAG_OBJECT", "CANDIDATE_RECONCILIATION_HEAD"])
def test_untagged_mode_refuses_any_tag_input(repo, extra):
    done = _main(repo, CANDIDATE_SHA=repo.candidate, CANDIDATE_UNTAGGED="true", **{extra: "v2.9.0"})
    assert done.returncode and not done.stdout and "leave the tag inputs blank" in done.stderr


def test_tag_mode_never_falls_back_to_untagged(repo):
    done = _main(repo, CANDIDATE_SHA=repo.candidate)
    assert done.returncode and not done.stdout and "annotated MINOR tag identity" in done.stderr


@pytest.mark.skipif(sys.platform == "win32", reason="runs the Linux job's own bash")
@pytest.mark.parametrize("untagged, sha, outcome, extra", [
    ("true", "", "refused", {}), ("true", "abc", "refused", {}), ("false", "abc", "refused", {}),
    ("true", "a" * 40, "admitted", {}), ("false", "", "diagnostic", {}), ("", "", "diagnostic", {}),
    ("false", "", "develop", {}), ("true", "", "refused", {"DEVELOP_DIAGNOSTIC": "true"}),
    ("false", "a" * 40, "refused", {"DEVELOP_DIAGNOSTIC": "true"}),
    ("false", "", "refused", {"DEVELOP_DIAGNOSTIC": "true", "GITHUB_REF": "refs/heads/other"})])
def test_an_untagged_request_never_becomes_an_ordinary_run(tmp_path, untagged, sha, outcome, extra):
    """The real scope script, with only the validator replaced."""
    fake = tmp_path / "bin"
    fake.mkdir()
    for name in ("python3", "python", "git"):
        tool = fake / name
        tool.write_text('#!/bin/bash\n[ "$1" = scripts/ci/candidate_verify.py ] || { echo fast; exit 0; }\n'
                        '[ ${#CANDIDATE_SHA} = 40 ] || exit 1\nprintf "candidate=true\\nlane=full\\n"\n', encoding="utf-8")
        tool.chmod(0o755)
    out = tmp_path / "out"
    env = {"PATH": f"{fake}:{os.environ['PATH']}", "GITHUB_REPOSITORY": "gmanldn/smoothcast",
           "GITHUB_EVENT_NAME": "workflow_dispatch", "GITHUB_REF": "refs/heads/develop", "GITHUB_RUN_ATTEMPT": "1",
           "GITHUB_SHA": "d" * 40, "GITHUB_OUTPUT": str(out), "GITHUB_STEP_SUMMARY": str(tmp_path / "summary"),
           "CANDIDATE_SHA": sha, "CANDIDATE_TAG": "", "CANDIDATE_TAG_OBJECT": "",
           "CANDIDATE_RECONCILIATION_HEAD": "", "CANDIDATE_UNTAGGED": untagged, "BASE": "", "FORCE_LANE": "",
           "DEVELOP_DIAGNOSTIC": "true" if outcome == "develop" else "false", **extra}
    done = subprocess.run(["bash", "-c", SCOPE["run"]], cwd=tmp_path, env=env, text=True, capture_output=True, timeout=60)
    text = out.read_text(encoding="utf-8") if out.exists() else ""
    if outcome == "refused":
        assert done.returncode and "candidate=" not in text and "lane=" not in text
    else:
        assert done.returncode == 0, done.stderr
        assert ("candidate=true" in text) is (outcome in ("admitted", "develop"))
        if outcome == "develop":       # the dispatched commit, marked so release checks refuse it (#10493)
            assert text.splitlines() == ["revision=" + "d" * 40, "candidate=true", "lane=full",
                                         "evidence_mode=develop-diagnostic", "macos_advisory=true"]


def test_inputs_reach_the_shell_through_env_and_authority_stays_read_only():
    triggers = FLOW.get("on", FLOW.get(True))
    assert triggers["workflow_dispatch"]["inputs"]["candidate_untagged"]["default"] is False
    assert triggers["workflow_dispatch"]["inputs"]["develop_diagnostic"]["default"] is False
    assert not {"candidate_untagged", "develop_diagnostic"} & set(triggers["workflow_call"]["inputs"])
    assert FLOW["permissions"] == {"contents": "read"}
    for name, job in FLOW["jobs"].items():
        assert "permissions" not in job, name
        for step in job["steps"]:
            assert "inputs.candidate" not in step.get("run", ""), name
            assert "secrets." not in str(step), name


def test_every_identity_file_names_the_mode_and_tag_mode_keeps_its_line(tmp_path):
    writes = [(name, line.strip()) for name, job in FLOW["jobs"].items() for step in job["steps"]
              for line in step.get("run", "").splitlines() if "printf" in line and "identity.txt" in line]
    assert {name for name, _ in writes} >= {"candidate-native", "browser-journeys", "portable-tests", "setup-contract"}
    assert all("${SC_EVIDENCE_MODE:+ $SC_EVIDENCE_MODE}" in line for _, line in writes)
    for name, _ in writes:
        assert FLOW["jobs"][name]["env"]["SC_EVIDENCE_MODE"] == "${{ needs.scope.outputs.evidence_mode }}"
    assert FLOW["jobs"]["scope"]["outputs"]["evidence_mode"] == "${{ steps.scope.outputs.evidence_mode }}"
    if sys.platform == "win32":
        return
    command = re.sub(r" > .*", "", writes[0][1])
    env = {"PATH": os.environ["PATH"], "SC_EVIDENCE_SHA": "a" * 40, "GITHUB_RUN_ID": "7", "GITHUB_RUN_ATTEMPT": "1"}
    lines = [subprocess.run(["bash", "-c", command], env={**env, "SC_EVIDENCE_MODE": mode}, text=True,
                            capture_output=True, check=True).stdout for mode in ("", candidate_verify.UNTAGGED)]
    assert lines == [f"{'a' * 40} 7 1\n", f"{'a' * 40} 7 1 untagged-candidate\n"]


def test_untagged_evidence_is_refused_where_release_proof_is_read(tmp_path):
    sha = "a" * 40
    line = f"{sha} 7 1"
    identity = tmp_path / closure_evidence.BROWSER_IDENTITY
    identity.write_text(line + "\n", encoding="ascii")
    closure_evidence.require_browser_identity(identity, sha, 7, 1)
    identity.write_text(f"{line} {candidate_verify.UNTAGGED}\n", encoding="ascii")
    with pytest.raises(closure_evidence.EvidenceError):
        closure_evidence.require_browser_identity(identity, sha, 7, 1)
    job = "Regressions / Regression suite (ubuntu-24.04)"
    lane = tmp_path / promote_test.qb.artifact_name(job, sha)
    lane.mkdir()
    (lane / "regression-results.xml").write_text(
        '<testsuite tests="1" failures="0" errors="0" skipped="0"><testcase classname="tests.t" name="x"/></testsuite>',
        encoding="utf-8")
    (lane / "regression-exit.txt").write_text("0\n", encoding="ascii")
    read = {}
    for words in (line, f"{line} {candidate_verify.UNTAGGED}", f"{line} develop-diagnostic"):
        (lane / "regression-identity.txt").write_text(words + "\n", encoding="ascii")
        read[words] = promote_test.load_junit({job: "success"}, sha, str(tmp_path), native_identity=(7, 1))
    assert read == {line: {job: frozenset()}, f"{line} {candidate_verify.UNTAGGED}": {job: None},
                    f"{line} develop-diagnostic": {job: None}}
