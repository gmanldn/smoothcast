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
    assert set(jobs) == {"windows", "debian"}
    assert all(job["if"] == "github.ref == 'refs/heads/develop'" for job in jobs.values())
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
    for required in ('test "$GITHUB_SHA" = "$EXPECTED_SHA"', 'Source-Sha',
                     'sha256sum -c', 'apt-get install', 'apt-get purge'):
        assert required in commands
    uploads = [s for s in job["steps"] if s.get("uses", "").startswith("actions/upload-artifact@")]
    assert len(uploads) == 1
    assert uploads[0]["with"]["name"] == "smoothcast-debian-13-amd64-test-${{ github.sha }}"
