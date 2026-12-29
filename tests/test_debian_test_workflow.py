"""Static contract for the Debian 13 test .deb workflow (#8397)."""
from pathlib import Path

_WF = (Path(__file__).resolve().parents[1] / ".github/workflows/debian-test-deb.yml").read_text(encoding="utf-8")


def test_debian_workflow_is_manual_exact_sha_native_debian_13():
    assert "workflow_dispatch:" in _WF and "push:" not in _WF
    assert "image: debian:13" in _WF
    admit = _WF.index("python3 scripts/ci/installer_source.py")
    assert admit < _WF.index('git checkout --quiet --detach "$EXPECTED_SHA"') < _WF.index("pip install")
    assert 'test "$(git rev-parse HEAD)" = "$EXPECTED_SHA"' in _WF
    assert "GITHUB_SHA" not in _WF and "github.sha" not in _WF  # everything names the tested commit
    assert "--debian-target debian-13" in _WF
    assert "Source-Sha" in _WF and "Build-Target" in _WF
    assert "ubuntu-24.04" not in _WF and "ubuntu-26.04" not in _WF


def test_debian_workflow_smokes_lifecycle_and_stays_unsigned():
    for step in ("apt-get install -y \"$package\"", "--reinstall", "purge -y smoothcast", "sha256sum -c"):
        assert step in _WF
    assert "contents: read" in _WF
    assert "gpg" not in _WF.lower() and "secrets." not in _WF


def test_debian_depends_default_matches_builder_and_runtime_binaries():
    import re
    from scripts.ci.build_debian_deb import DEBIAN_13_DEPENDS, _DEPENDS_RE

    assert re.search(r'default: "%s"' % re.escape(DEBIAN_13_DEPENDS), _WF)
    assert re.fullmatch(_DEPENDS_RE, DEBIAN_13_DEPENDS)
    names = {part.split("(")[0].strip() for part in DEBIAN_13_DEPENDS.split(",")}
    assert "ffmpeg" in names and "libc6" in names  # ffprobe ships in ffmpeg
    src = Path(__file__).resolve().parents[1] / "src"
    used = "".join(p.read_text(encoding="utf-8", errors="ignore") for p in src.rglob("*.py"))
    assert '"ffprobe"' in used and '"ffmpeg"' in used
