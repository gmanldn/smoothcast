"""Rolling native packaging scheduling contract; native lifecycle stays separate."""
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1] / ".github" / "workflows"


def workflow(name):
    return yaml.load((ROOT / name).read_text(encoding="utf-8"), Loader=yaml.BaseLoader)


def test_version_change_requests_both_native_packages():
    config = workflow("rolling-native-installers.yml")
    assert config["on"]["push"]["branches"] == ["develop"]
    assert "src/version.py" in config["on"]["push"]["paths"]
    assert "workflow_dispatch" in config["on"]
    assert config["concurrency"]["cancel-in-progress"] == "false"
    assert config["permissions"] == {"contents": "read"}
    jobs = config["jobs"]
    builds = {"windows", "debian", "ubuntu-2604", "ubuntu-2404"}
    assert set(jobs) == builds | {"qualify", "publish"}
    assert all(jobs[name]["if"] == "github.ref == 'refs/heads/develop'" for name in builds | {"qualify"})
    # The manifest needs every build; one missing target means no manifest at all.
    assert set(jobs["qualify"]["needs"]) == builds
    assert set(jobs["publish"]["needs"]) == builds | {"qualify"}
    assert jobs["windows"]["uses"] == "./.github/workflows/package.yml"
    assert jobs["windows"]["with"]["windows_only"] == "true"
    assert jobs["debian"]["uses"] == "./.github/workflows/debian-test-deb.yml"
    assert jobs["debian"]["with"]["expected_sha"] == "${{ github.sha }}"


def test_debian_reusable_preserves_manual_contract_and_native_checks():
    config = workflow("debian-test-deb.yml")
    call = config["on"]["workflow_call"]["inputs"]
    manual = config["on"]["workflow_dispatch"]["inputs"]
    assert call["expected_sha"]["required"] == "true"
    for key in ("dependencies", "maintainer"):
        assert call[key]["default"] == manual[key]["default"]
    assert config["defaults"]["run"]["shell"] == "bash"
    assert config["concurrency"]["cancel-in-progress"] == "false"
    job = config["jobs"]["debian"]
    assert job["container"]["image"] == "debian:13"
    commands = "\n".join(step.get("run", "") for step in job["steps"])
    for required in ('test "$(git rev-parse HEAD)" = "$EXPECTED_SHA"', "scripts/ci/installer_source.py", 'Source-Sha',
                     'sha256sum -c', 'apt-get install', 'apt-get purge'):
        assert required in commands
    uploads = [s for s in job["steps"] if s.get("uses", "").startswith("actions/upload-artifact@")]
    assert len(uploads) == 1
    assert uploads[0]["with"]["name"] == "smoothcast-debian-13-amd64-test-${{ inputs.expected_sha }}"



def test_ubuntu_lts_targets_are_independent_and_sha_pinned():
    jobs = workflow("rolling-native-installers.yml")["jobs"]
    for key, target, libc in (
        ("ubuntu-2604", "ubuntu-26.04", "2.43"),
        ("ubuntu-2404", "ubuntu-24.04", "2.39"),
    ):
        job = jobs[key]
        assert job["uses"] == "./.github/workflows/ubuntu-test-deb.yml"
        assert job["with"]["target"] == target
        assert job["with"]["expected_sha"] == "${{ github.sha }}"
        assert f"libc6 (>= {libc})" in job["with"]["dependencies"]


def test_ubuntu_reusable_preserves_native_and_manual_contract():
    config = workflow("ubuntu-test-deb.yml")
    call = config["on"]["workflow_call"]["inputs"]
    manual = config["on"]["workflow_dispatch"]["inputs"]
    for key in ("target", "expected_sha", "dependencies"):
        assert call[key]["required"] == "true"
        assert manual[key]["required"] == "true"
    assert set(manual["target"]["options"]) == {"ubuntu-26.04", "ubuntu-24.04"}
    assert call["maintainer"]["default"] == manual["maintainer"]["default"]
    assert config["concurrency"]["group"] == "ubuntu-test-deb-${{ inputs.target }}-${{ inputs.expected_sha }}"
    assert config["concurrency"]["cancel-in-progress"] == "false"
    job = config["jobs"]["ubuntu"]
    assert "ubuntu-24.04" in job["runs-on"] and "ubuntu-26.04" in job["runs-on"]
    commands = "\n".join(step.get("run", "") for step in job["steps"])
    for required in ('test "$(git rev-parse HEAD)" = "$EXPECTED_SHA"', "scripts/ci/installer_source.py", 'test "$ID" = ubuntu',
                     'test "$VERSION_ID" = 24.04', 'test "$VERSION_ID" = 26.04',
                     'Source-Sha', 'Build-Target', 'sha256sum -c', 'apt-get install',
                     'apt-get purge', 'test "$(id -u)" != 0', 'Depends'):
        assert required in commands
    uploads = [s for s in job["steps"] if s.get("uses", "").startswith("actions/upload-artifact@")]
    assert len(uploads) == 1
    assert uploads[0]["with"]["name"] == "smoothcast-${{ inputs.target }}-amd64-test-${{ inputs.expected_sha }}"
