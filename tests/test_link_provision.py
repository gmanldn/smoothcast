"""Bundled search launcher must follow the installed generation."""
import json
import os
import subprocess

import link_acquisition
import link_provision
import link_setup
import link_ubuntu_limit
import pytest

from scripts.ci import deb_link_worker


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
    # Hosted CI runs on Ubuntu with its own limit on; only the Ubuntu tests below turn it on.
    monkeypatch.setattr(link_ubuntu_limit, "_USERNS_LIMIT", tmp_path / "userns")
    # The host's own /usr/sbin must never answer for a tool the test left out.
    monkeypatch.setattr(link_provision, "_ADMIN_DIRS", (str(tmp_path / "sbin"),), raising=False)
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


@pytest.fixture
def ubuntu(installation, monkeypatch, tmp_path):
    """Ubuntu's AppArmor setting is on; ``denied`` maps a refused tool to what it prints."""
    wrapper, script, *_ = installation
    script.with_name("link_sandbox_peer.py").write_text("peer policy", encoding="utf-8")
    (tmp_path / "userns").write_text("1\n", encoding="ascii")
    monkeypatch.setattr(link_provision.os, "geteuid", lambda: 1000, raising=False)
    monkeypatch.delenv("SMOOTHCAST_LINK_SANDBOX", raising=False)
    tools, denied, ran = {"bwrap": tmp_path / "bwrap"}, {}, []
    for name in ("unshare", "slirp4netns", "nft", "ip"):
        tools[name] = tmp_path / name
        tools[name].write_bytes(name.encode())
    monkeypatch.setattr(link_provision.shutil, "which", lambda name: str(tools[name]) if name in tools else None)

    def run(command, **kwargs):
        ran.append(command)
        error = denied.get(os.path.basename(command[0]), "")
        return subprocess.CompletedProcess(command, 1 if error else 0, None, error.encode())
    monkeypatch.setattr(link_ubuntu_limit, "_refused", {})
    monkeypatch.setattr(link_ubuntu_limit.subprocess, "run", run)
    return wrapper, tools, denied, ran


UNSHARE = "unshare: write failed /proc/self/uid_map: Operation not permitted"
BWRAP = "bwrap: loopback: Failed RTM_NEWADDR: Operation not permitted"


def test_ubuntu_that_refuses_only_the_peer_launcher_keeps_search_and_says_so(ubuntu):
    wrapper, tools, denied, ran = ubuntu
    denied["unshare"] = UNSHARE
    assert link_provision.install() == (True, str(wrapper))
    before = wrapper.read_bytes()
    ok, reason = link_provision.install(peer=True)
    assert not ok and reason == deb_link_worker.NO_DOWNLOADS + deb_link_worker.SEARCH_WORKS
    assert wrapper.read_bytes() == before and link_provision.default_launcher() == str(wrapper)
    del tools["slirp4netns"]  # installing it could not help, so it is not asked for
    assert link_provision.unsupported_reason(peer=True) == reason
    del tools["bwrap"]
    assert link_provision.unsupported_reason(peer=True) == deb_link_worker.NO_DOWNLOADS
    assert "Ubuntu 24.04 blocks magnet search even then" in link_provision.unsupported_reason()
    assert len(ran) == 2, "each system test runs once per process"


def test_ubuntu_that_refuses_both_launchers_writes_nothing(ubuntu):
    wrapper, _, denied, _ = ubuntu
    denied.update(unshare=UNSHARE, bwrap=BWRAP)
    for peer in (None, True, False):
        assert link_provision.install(peer=peer) == (False, deb_link_worker.NOTHING)
    assert not wrapper.exists() and link_provision.default_launcher() == ""


def test_an_earlier_peer_choice_falls_back_to_search_where_ubuntu_refuses_it(ubuntu):
    wrapper, _, denied, _ = ubuntu
    assert link_provision.install(peer=True)[0] and link_provision.is_peer_launcher(str(wrapper))
    denied["unshare"] = UNSHARE
    link_ubuntu_limit._refused.clear()
    assert not link_provision.is_peer_launcher(str(wrapper)) and link_provision.default_launcher() == ""
    assert link_provision.install() == (True, str(wrapper))
    assert link_provision.default_launcher() == str(wrapper) and not link_provision.is_peer_launcher(str(wrapper))


@pytest.mark.parametrize("change", ["allowed", "other fault", "setting off", "own launcher"])
def test_ubuntus_limit_is_named_only_when_it_is_the_reason(ubuntu, monkeypatch, tmp_path, change):
    _, _, denied, ran = ubuntu
    if change != "allowed":
        denied.update(unshare=UNSHARE, bwrap=BWRAP)
    if change == "other fault":
        denied.update(unshare="unshare: out of memory", bwrap="bwrap: no such file")
    if change == "setting off":
        (tmp_path / "userns").write_text("0\n", encoding="ascii")
    if change == "own launcher":
        monkeypatch.setenv("SMOOTHCAST_LINK_SANDBOX", "/opt/own-launcher")
    assert link_ubuntu_limit.namespace_block() == "" == link_provision.unsupported_reason(peer=True)
    assert bool(ran) is (change in ("allowed", "other fault"))


def test_setup_names_ubuntus_limit_before_any_missing_engine(ubuntu, monkeypatch, capsys):
    denied = ubuntu[2]
    denied["unshare"] = UNSHARE
    monkeypatch.setattr(link_acquisition, "peer_engine_preflight", lambda provider: "Install native packages aria2")
    assert link_acquisition.diagnostics_main(["--setup-peer"]) == 1
    text = deb_link_worker.NO_DOWNLOADS + deb_link_worker.SEARCH_WORKS
    assert json.loads(capsys.readouterr().out) == {"setup": "unsupported_or_failed", "repair": text}
    assert link_setup.setup_and_qualify(peer=True) == (False, text)
