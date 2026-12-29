"""Static contract for the Ubuntu LTS test .deb workflow (#8400)."""
from pathlib import Path

_WF = (Path(__file__).resolve().parents[1] / ".github/workflows/ubuntu-test-deb.yml").read_text(encoding="utf-8")


def test_ubuntu_workflow_is_manual_exact_sha_develop_only():
    assert "workflow_dispatch:" in _WF and "push:" not in _WF and "schedule:" not in _WF
    assert 'test "$GITHUB_REF" = refs/heads/develop' in _WF
    admit = _WF.index("python3 scripts/ci/installer_source.py")
    assert admit < _WF.index('git checkout --quiet --detach "$EXPECTED_SHA"') < _WF.index("pip install")
    assert 'test "$(git rev-parse HEAD)" = "$EXPECTED_SHA"' in _WF
    assert "GITHUB_SHA" not in _WF and "github.sha" not in _WF  # everything names the tested commit
    assert "persist-credentials: false" in _WF
    assert "debian:13" not in _WF


def test_ubuntu_workflow_targets_and_identity_checks():
    assert "ubuntu-26.04" in _WF and "ubuntu-24.04" in _WF
    for field in ("Source-Sha", "Build-Target", "Architecture)\" = amd64", "sha256sum -c"):
        assert field in _WF
    assert '--debian-target "$TARGET"' in _WF


def test_ubuntu_workflow_smokes_lifecycle_non_root_unsigned_and_uploads_last():
    for step in ('test "$(id -u)" != 0', "--reinstall", "purge -y smoothcast", "--_smoothcast-package-check"):
        assert step in _WF
    assert "contents: read" in _WF and "contents: write" not in _WF
    assert "gpg" not in _WF.lower() and "secrets." not in _WF and "tags:" not in _WF
    assert _WF.index("Disposable Ubuntu APT lifecycle smoke") < _WF.index("actions/upload-artifact")
    assert "if: always()" not in _WF
