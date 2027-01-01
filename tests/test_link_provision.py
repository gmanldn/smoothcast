"""Bundled search launcher must follow the installed generation."""
import os

import link_diagnostics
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
    # The host's own /usr/sbin must never answer for a tool the test left out.
    monkeypatch.setattr(link_provision, "_ADMIN_DIRS", (str(tmp_path / "sbin"),), raising=False)
    monkeypatch.setattr(link_provision.shutil, "which", lambda name: str(bwrap) if bwrap.is_file() else None)
    # A computer that SmoothCast has no programs of its own for; test_link_tools.py covers the others.
    monkeypatch.setattr(link_provision.link_tools, "_row", lambda _name: {})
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


def test_install_is_atomic_owner_only_executable_and_leaves_no_temp(installation, monkeypatch):
    wrapper = installation[0]
    real_replace = link_provision.store.replace_bytes
    requested = []

    def observe(path, payload, **kwargs):
        requested.append((path, kwargs.get("mode")))
        return real_replace(path, payload, **kwargs)

    monkeypatch.setattr(link_provision.store, "replace_bytes", observe)
    assert link_provision.install() == (True, str(wrapper))
    assert requested == [(wrapper, 0o700)]
    if os.name == "posix":
        assert wrapper.stat().st_mode & 0o777 == 0o700
    assert link_provision.default_launcher() == str(wrapper)
    assert [p.name for p in wrapper.parent.iterdir()] == [wrapper.name]


def test_failed_write_keeps_old_launcher_and_leaves_no_temp(installation, monkeypatch):
    wrapper, script, *_ = installation
    assert link_provision.install()[0]
    old = wrapper.read_bytes()
    script.write_text("new policy", encoding="utf-8")

    def boom(*_a, **_k):
        raise OSError("disk full")
    monkeypatch.setattr(link_provision.store, "replace_bytes", boom)
    ok, message = link_provision.install()
    assert not ok and "could not write launcher" in message
    assert wrapper.read_bytes() == old
    assert [p.name for p in wrapper.parent.iterdir()] == [wrapper.name]


def test_symlinked_or_directory_wrapper_is_never_trusted(installation):
    wrapper = installation[0]
    wrapper.parent.mkdir(parents=True)
    target = wrapper.parent / "elsewhere"
    target.write_text("x", encoding="utf-8")
    wrapper.symlink_to(target)
    assert link_provision.default_launcher() == ""
    assert link_provision.install()[0]
    assert not wrapper.is_symlink() and target.read_text(encoding="utf-8") == "x"
    wrapper.unlink()
    wrapper.mkdir()
    assert link_provision.default_launcher() == ""
    ok, message = link_provision.install()
    assert not ok and "could not write launcher" in message


def test_non_utf8_wrapper_and_missing_interpreter_are_refused(installation, monkeypatch):
    wrapper = installation[0]
    assert link_provision.install()[0]
    wrapper.write_bytes(b"\xff\xfe\x00bad")
    wrapper.chmod(0o700)
    assert link_provision.default_launcher() == ""
    monkeypatch.setattr(link_provision.sys, "executable", "")
    assert link_provision.unsupported_reason()
    assert link_provision.install()[0] is False


def test_peer_selection_persists_and_stale_dependencies_fail_closed(installation, monkeypatch):
    wrapper, script, _, bwrap = installation
    script.with_name("link_sandbox_peer.py").write_text("peer policy", encoding="utf-8")
    monkeypatch.setattr(link_provision.os, "geteuid", lambda: 1000, raising=False)
    deps = {"bwrap": bwrap}
    for name in link_provision._PEER_TOOLS:
        dep = bwrap.with_name(name)
        dep.write_bytes(name.encode())
        deps[name] = dep
    monkeypatch.setattr(link_provision.shutil, "which",
                        lambda name: str(deps[name]) if name in deps and deps[name].exists() else None)
    assert link_provision.install()[0]
    assert not link_provision.is_peer_launcher(str(wrapper))
    assert link_provision.install(peer=True)[0]
    assert link_provision.is_peer_launcher(str(wrapper))
    selected = wrapper.read_bytes()
    assert link_provision.install()[0]
    assert wrapper.read_bytes() == selected
    deps["nft"].write_bytes(b"updated policy engine")
    assert not link_provision.default_launcher()
    assert not link_provision.is_peer_launcher(str(wrapper))
    assert link_provision.install()[0]
    assert link_provision.is_peer_launcher(str(wrapper))
    deps["nft"].unlink()
    assert not link_provision.default_launcher()
    assert not link_provision.install()[0]
    assert link_provision.install(peer=False)[0]
    assert link_provision.default_launcher() == str(wrapper)
    assert not link_provision.is_peer_launcher(str(wrapper))


def test_failed_peer_install_preserves_working_http_selection(installation, monkeypatch):
    wrapper, script, _, bwrap = installation
    script.with_name("link_sandbox_peer.py").write_text("peer policy", encoding="utf-8")
    monkeypatch.setattr(link_provision.os, "geteuid", lambda: 1000, raising=False)
    monkeypatch.setattr(link_provision.shutil, "which",
                        lambda name: str(bwrap) if name == "bwrap" else None)
    assert link_provision.install()[0]
    before = wrapper.read_bytes()
    ok, detail = link_provision.install(peer=True)
    assert not ok and "slirp4netns" in detail
    assert wrapper.read_bytes() == before
    assert link_provision.default_launcher() == str(wrapper)


def test_peer_setup_finds_admin_tools_outside_an_ordinary_path(installation, monkeypatch, tmp_path):
    """Debian keeps nft in /usr/sbin, which a desktop user's and the service's PATH leave out."""
    wrapper, script, _, bwrap = installation
    script.with_name("link_sandbox_peer.py").write_text("peer policy", encoding="utf-8")
    monkeypatch.setattr(link_provision.os, "geteuid", lambda: 1000, raising=False)
    on_path = {"bwrap": bwrap}
    for name in ("unshare", "slirp4netns", "ip"):
        on_path[name] = bwrap.with_name(name)
        on_path[name].write_bytes(name.encode())
    monkeypatch.setattr(link_provision.shutil, "which", lambda name: str(on_path[name]) if name in on_path else None)
    nft = tmp_path / "sbin" / "nft"
    nft.parent.mkdir()
    nft.write_bytes(b"nft")
    nft.chmod(0o644)
    if os.name == "posix":  # Windows has no executable permission to leave out
        assert "nftables" in link_provision.unsupported_reason(peer=True), "a non-executable file is not the tool"
    nft.chmod(0o755)
    assert link_provision.unsupported_reason(peer=True) == ""
    assert link_provision.install(peer=True) == (True, str(wrapper))
    assert link_provision.is_peer_launcher(str(wrapper))
    nft.write_bytes(b"replaced")
    assert not link_provision.is_peer_launcher(str(wrapper)), "still bound to the exact binary"


def test_missing_peer_tools_name_every_package_and_the_next_step(installation, monkeypatch):
    _, script, _, bwrap = installation
    script.with_name("link_sandbox_peer.py").write_text("peer policy", encoding="utf-8")
    monkeypatch.setattr(link_provision.os, "geteuid", lambda: 1000, raising=False)
    monkeypatch.setattr(link_provision.shutil, "which",
                        lambda name: str(bwrap) if name in ("bwrap", "unshare", "ip") else None)
    reason = link_provision.unsupported_reason(peer=True)
    assert "sudo apt install slirp4netns nftables aria2" in reason
    assert "again" in reason


def _tools(monkeypatch, present):
    monkeypatch.delenv("SMOOTHCAST_LINK_SANDBOX", raising=False)
    monkeypatch.setattr(link_provision.link_ubuntu_limit, "namespace_block", lambda: "")
    monkeypatch.setattr(link_provision.shutil, "which", lambda name: "/usr/bin/" + name if name in present else None)
    for call in ("run", "Popen"):  # an update must never gain a silent package install
        monkeypatch.setattr("subprocess." + call, lambda *a, **k: pytest.fail("started a program"))


def test_updated_install_without_aria2_gets_the_exact_command_until_it_is_there(installation, monkeypatch):
    wrapper = installation[0]
    tools = {"bwrap", "unshare", "slirp4netns", "nft", "ip"}
    _tools(monkeypatch, tools)
    notice = link_diagnostics.download_tools_notice()
    assert "sudo apt install aria2)" in notice and "Casting is not affected" in notice
    assert "by itself" in notice and "Set up" not in notice
    assert link_diagnostics.download_tools_notice() == notice
    tools -= {"slirp4netns"}
    assert "sudo apt install aria2 slirp4netns)" in link_diagnostics.download_tools_notice()
    tools |= {"aria2c", "slirp4netns"}
    assert link_diagnostics.download_tools_notice() == ""
    assert not wrapper.exists()  # reporting never selects a worker


def test_download_notice_is_silent_where_no_package_can_help(installation, monkeypatch):
    _tools(monkeypatch, set())
    monkeypatch.setattr(link_provision.link_ubuntu_limit, "namespace_block", lambda: "downloads")
    assert link_diagnostics.download_tools_notice() == ""
    monkeypatch.setattr(link_provision.link_ubuntu_limit, "namespace_block", lambda: "")
    monkeypatch.setenv("SMOOTHCAST_LINK_SANDBOX", "/opt/own-launcher")
    assert "sudo apt install aria2)" in link_diagnostics.download_tools_notice()
    monkeypatch.setattr(link_provision.sys, "platform", "darwin")
    assert link_diagnostics.download_tools_notice() == ""
