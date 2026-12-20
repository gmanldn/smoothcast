"""Static contract for the Debian 13 test .deb workflow (#8397)."""
from pathlib import Path

_WF = (Path(__file__).resolve().parents[1] / ".github/workflows/debian-test-deb.yml").read_text(encoding="utf-8")


def test_debian_workflow_is_manual_exact_sha_native_debian_13():
    assert "workflow_dispatch:" in _WF and "push:" not in _WF
    assert "image: debian:13" in _WF
    assert 'test "$GITHUB_SHA" = "$EXPECTED_SHA"' in _WF
    assert "--debian-target debian-13" in _WF
    assert "Source-Sha" in _WF and "Build-Target" in _WF
    assert "ubuntu-24.04" not in _WF and "ubuntu-26.04" not in _WF


def test_debian_workflow_smokes_lifecycle_and_stays_unsigned():
    for step in ("apt-get install -y \"$package\"", "--reinstall", "purge -y smoothcast", "sha256sum -c"):
        assert step in _WF
    assert "contents: read" in _WF
    assert "gpg" not in _WF.lower() and "secrets." not in _WF
