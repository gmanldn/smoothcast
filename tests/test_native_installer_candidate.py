"""One dispatch tests all four installers from one exact release commit (#10361)."""
from pathlib import Path
import sys

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts" / "ci"))
import installer_source  # noqa: E402
from tests.test_candidate_untagged import Repo  # noqa: E402

WORKFLOWS = ROOT / ".github" / "workflows"
LANES = {"windows", "debian", "ubuntu-2604", "ubuntu-2404"}


def workflow(name):
    return yaml.load((WORKFLOWS / name).read_text(encoding="utf-8"), Loader=yaml.BaseLoader)


@pytest.fixture
def repo(tmp_path):
    return Repo(tmp_path)


def admit(repo, sha):
    return installer_source.admit(repo.develop, sha, read=repo.git)


def test_develop_commits_and_the_published_candidate_are_admitted(repo):
    assert admit(repo, repo.develop) == "develop"
    assert admit(repo, repo.base) == "develop"  # develop may move on during a release
    assert admit(repo, repo.candidate) == "candidate 2.9.0"


@pytest.mark.parametrize("sha", ["", "abcdef01", "A" * 40, "a" * 41, "develop", "a" * 40 + "\n",
                                 "--upload-pack=x"])
def test_a_short_or_malformed_sha_is_refused_before_git_runs(sha):
    with pytest.raises(ValueError, match="full 40-character"):
        installer_source.admit("d" * 40, sha, read=lambda *a: pytest.fail("ran git"))


def test_an_unreachable_or_mismatched_commit_is_refused(repo):
    repo.git("checkout", "-qb", "stray", repo.candidate)
    stray = repo.commit("9, 0", "never published")
    for sha in (stray, repo.pin, "a" * 40):
        with pytest.raises(ValueError, match="current head"):
            admit(repo, sha)
    repo.publish(stray, "feature/not-a-candidate")
    with pytest.raises(ValueError, match="current head"):
        admit(repo, stray)
    repo.publish(stray, f"candidates/v2.9.0-{repo.candidate[:8]}")  # the branch names another commit
    with pytest.raises(ValueError, match="does not match"):
        admit(repo, stray)


def test_the_command_exits_nonzero_when_it_refuses(repo, monkeypatch, capsys):
    monkeypatch.chdir(repo.path)
    monkeypatch.setenv("GITHUB_SHA", repo.develop)
    for sha, code in ((repo.candidate, 0), (repo.develop, 0), ("a" * 40, 1), ("abc", 1)):
        monkeypatch.setenv("EXPECTED_SHA", sha)
        assert installer_source.main() == code
    monkeypatch.delenv("EXPECTED_SHA")
    assert installer_source.main() == 1
    assert "refused" in capsys.readouterr().err


def test_dispatch_covers_every_target_and_cannot_publish():
    config = workflow("native-installer-candidate.yml")
    assert set(config["on"]) == {"workflow_dispatch"}
    assert config["on"]["workflow_dispatch"]["inputs"]["source_sha"]["required"] == "true"
    assert config["permissions"] == {"contents": "read"}
    jobs = config["jobs"]
    assert set(jobs) == {"source", "qualify"} | LANES
    assert all("permissions" not in job and "if" not in job for job in jobs.values())
    assert "publish_rolling" not in (WORKFLOWS / "native-installer-candidate.yml").read_text(encoding="utf-8")
    assert "installer_source.py" in jobs["source"]["steps"][-1]["run"]
    assert set(jobs["qualify"]["needs"]) == LANES
    qualify = "\n".join(step.get("run", "") for step in jobs["qualify"]["steps"])
    assert "--channel candidate-evidence" in qualify and "latest-qualified" not in qualify
    rolling = workflow("rolling-native-installers.yml")["jobs"]
    for name in LANES:
        assert jobs[name]["needs"] == "source"
        passed = dict(jobs[name]["with"])
        assert passed.pop("source_sha", None) or passed.pop("expected_sha") == "${{ inputs.source_sha }}"
        same = {k: v for k, v in rolling[name]["with"].items() if k != "expected_sha"}
        assert passed == same and jobs[name]["uses"] == rolling[name]["uses"]


@pytest.mark.parametrize("name", ["native-installer-candidate.yml", "debian-test-deb.yml",
                                  "ubuntu-test-deb.yml", "package.yml"])
def test_the_commit_reaches_scripts_only_through_the_environment(name):
    for job in workflow(name)["jobs"].values():
        for step in job.get("steps", []):
            assert "${{ inputs." not in step.get("run", "")


def test_windows_lanes_check_out_and_report_the_named_commit():
    config = workflow("package.yml")
    wanted = "${{ inputs.source_sha || github.sha }}"
    assert config["env"]["SMOOTHCAST_SOURCE_SHA"] == wanted
    for name, job in config["jobs"].items():
        for step in job["steps"]:
            if step.get("uses", "").startswith("actions/checkout@"):
                assert step["with"]["ref"] == wanted, name
            assert "GITHUB_SHA" not in step.get("run", ""), name
