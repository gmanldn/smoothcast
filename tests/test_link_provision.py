"""Bundled search launcher must follow the installed generation."""
import link_provision
import pytest


@pytest.fixture
def installation(monkeypatch, tmp_path):
    root = tmp_path / "release"
    script = root / "scripts" / "link_sandbox_bwrap.py"
    egress = root / "src" / "link_egress.py"
    for file in (script, egress):
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text("initial policy", encoding="utf-8")
    bwrap = tmp_path / "bwrap"
    bwrap.write_bytes(b"binary version one")
    wrapper = tmp_path / "config" / "link-sandbox"
    monkeypatch.setattr(link_provision, "_SCRIPT", script)
    monkeypatch.setattr(link_provision, "wrapper_path", lambda: wrapper)
    monkeypatch.setattr(link_provision.sys, "platform", "linux")
    monkeypatch.setattr(link_provision.shutil, "which", lambda name: str(bwrap) if bwrap.is_file() else None)
    return wrapper, script, egress, bwrap


def test_unchanged_install_preserves_qualification_identity(installation):
    wrapper, *_ = installation
    assert link_provision.default_launcher() == ""
    assert link_provision.install() == (True, str(wrapper))
    before = wrapper.stat().st_mtime_ns
    assert link_provision.default_launcher() == str(wrapper)
    assert link_provision.install() == (True, str(wrapper))
    assert wrapper.stat().st_mtime_ns == before


@pytest.mark.parametrize("changed", [1, 2, 3])
def test_changed_policy_or_binary_invalidates_cached_launcher(installation, changed):
    wrapper = installation[0]
    assert link_provision.install()[0]
    original = wrapper.read_bytes()
    installation[changed].write_bytes(b"replacement")
    assert link_provision.default_launcher() == ""
    assert link_provision.install()[0]
    assert wrapper.read_bytes() != original
    assert link_provision.default_launcher() == str(wrapper)


def test_missing_sandbox_cannot_advertise_old_launcher(installation):
    wrapper, _, _, bwrap = installation
    assert link_provision.install()[0]
    bwrap.unlink()
    assert wrapper.is_file()
    assert link_provision.default_launcher() == ""
    assert not link_provision.install()[0]


def test_invalid_wrapper_is_repaired(installation):
    wrapper, *_ = installation
    assert link_provision.install()[0]
    wrapper.write_bytes(b"\xff")
    assert link_provision.default_launcher() == ""
    assert link_provision.install()[0]
    assert link_provision.default_launcher() == str(wrapper)
