"""Ubuntu's AppArmor limit is named, never offered as something to set up (#9905)."""
import json
import os
import subprocess
from types import SimpleNamespace

import link_acquisition
import link_provision
import link_setup
import link_ubuntu_limit
import pytest

from scripts.ci import deb_link_worker


@pytest.fixture
def ubuntu(monkeypatch, tmp_path):
    """Ubuntu's AppArmor setting is on; ``denied`` maps a refused tool to what it prints."""
    wrapper, script = tmp_path / "config" / "link-sandbox", tmp_path / "release" / "scripts" / "link_sandbox_bwrap.py"
    for file in (script, script.with_name("link_sandbox_peer.py"), script.parent.parent / "src" / "link_egress.py"):
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text("policy", encoding="utf-8")
    monkeypatch.setattr(link_provision, "_SCRIPT", script)
    monkeypatch.setattr(link_provision, "wrapper_path", lambda: wrapper)
    monkeypatch.setattr(link_provision, "_ADMIN_DIRS", ())
    monkeypatch.setattr(link_provision.sys, "platform", "linux")
    monkeypatch.setattr(link_ubuntu_limit, "_USERNS_LIMIT", tmp_path / "userns")
    (tmp_path / "userns").write_text("1\n", encoding="ascii")
    monkeypatch.setattr(link_provision.os, "geteuid", lambda: 1000, raising=False)
    monkeypatch.delenv("SMOOTHCAST_LINK_SANDBOX", raising=False)
    tools, denied, ran = {}, {}, []
    for name in ("bwrap", "unshare", "slirp4netns", "nft", "ip"):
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


def test_a_launcher_from_before_the_limit_is_not_used_by_the_room(ubuntu):
    wrapper, _, denied, _ = ubuntu
    assert link_provision.install()[0]
    denied["bwrap"] = BWRAP
    link_ubuntu_limit._refused.clear()
    provider = SimpleNamespace(kinds=("magnet",), launcher=str(wrapper))
    assert link_setup.prepare_room(provider) == (False, deb_link_worker.NOTHING)
    assert provider.launcher == ""


@pytest.mark.parametrize("limited", [True, False], ids=["ubuntu", "other"])
@pytest.mark.parametrize("launcher", ["none", "http", "peer"])
def test_tools_only_runs_the_tools_and_no_isolation_test_on_any_computer(
        ubuntu, monkeypatch, tmp_path, capsys, limited, launcher):
    """Exactly these programs may run, whatever this computer's AppArmor setting is."""
    wrapper, tools, _, ran = ubuntu
    for name in ("yt-dlp", "aria2c", "ffprobe", "curl"):
        tools[name] = tmp_path / name
        tools[name].write_bytes(name.encode())
    if launcher != "none":
        assert link_provision.install(peer=launcher == "peer")[0]
    if not limited:
        (tmp_path / "userns").unlink()
    link_ubuntu_limit._refused.clear()
    ran.clear()
    assert link_acquisition.diagnostics_main(["--tools-only"]) == 0
    assert json.loads(capsys.readouterr().out)["isolation_verified"] is False
    direct = [[str(tools["yt-dlp"]), "--version"], [str(tools["aria2c"]), "--version"],
              [str(tools["ffprobe"]), "-version"], [str(tools["curl"]), "--version"]]
    through = [] if launcher == "none" else [[str(wrapper), *command] for command in direct]
    assert ran == direct + through
