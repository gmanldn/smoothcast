"""Rootless peer policy and lifecycle regressions; no internet or privileged tools."""
from __future__ import annotations

import importlib
import ipaddress
import os
from pathlib import Path
import secrets
import shutil
import signal
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

import link_sandbox_probe as probe
import link_ubuntu_limit


@pytest.fixture
def peer(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    return importlib.import_module("link_sandbox_peer")


def test_peer_policy_blocks_reserved_and_host_connected_networks(peer):
    networks = peer.host_networks([{"addr_info": [
        {"family": "inet", "local": "11.22.33.44", "prefixlen": 24},
        {"family": "inet6", "local": "::1", "prefixlen": 128},
    ]}])
    rules = peer.firewall(networks, peers=True)
    entries = rules.split("elements = { ", 1)[1].split(" }", 1)[0]
    denied = [ipaddress.ip_network(value) for value in entries.split(", ")]
    for address in ("0.0.0.0", "10.0.0.1", "100.64.0.1", "127.0.0.1",
                    "169.254.169.254", "172.16.1.1", "192.168.1.1",
                    "198.18.0.1", "224.0.0.1", "240.0.0.1", "11.22.33.99"):
        assert any(ipaddress.ip_address(address) in net for net in denied), address
    assert not any(ipaddress.ip_address("8.8.8.8") in net for net in denied)
    assert rules.count("policy drop;") == 2
    assert rules.count("meta nfproto ipv4") == 2
    assert 'iifname "tap0" meta nfproto ipv4 ct state established,related accept' in rules
    assert rules.index("ip daddr @denied4 drop") < rules.index("meta l4proto { tcp, udp }")
    assert "10.0.2.3 udp dport 53 accept" in rules
    assert "10.0.2.3 tcp dport 53 accept" in rules
    web = peer.firewall(networks, peers=False)
    assert "meta l4proto { tcp, udp }" not in web
    assert "tcp dport { 80, 443 } accept" in web


def test_missing_host_network_inventory_is_not_a_public_allow_all(peer):
    for rows in (None, [], [{"addr_info": [{"family": "inet6", "local": "::1"}]}]):
        with pytest.raises(ValueError):
            peer.host_networks(rows)


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux mount paths")
def test_worker_is_capability_free_and_only_stage_is_host_writable(peer, tmp_path):
    stage = tmp_path / "stage"
    stage.mkdir()
    resolver = tmp_path / "resolv.conf"
    cmd = peer.worker_command("/usr/bin/bwrap", ["/usr/bin/aria2c", "--version"], stage, resolver)
    for flag in ("--unshare-user", "--disable-userns", "--unshare-pid", "--die-with-parent",
                 "--clearenv", "--new-session"):
        assert flag in cmd
    assert cmd[cmd.index("--cap-drop") + 1] == "ALL"
    assert cmd.count("--bind") == 1
    assert cmd[cmd.index("--bind") + 1:cmd.index("--bind") + 3] == [str(stage)] * 2
    assert cmd[-3:] == ["--", "/usr/bin/aria2c", "--version"]
    assert "--share-net" not in cmd
    assert ["--ro-bind", "/", "/"] != cmd[:3]
    with pytest.raises(ValueError):
        peer.worker_command("bwrap", ["relative"], stage, resolver)
    with pytest.raises(ValueError):
        peer.worker_command("bwrap", ["/usr/bin/aria2c"], Path("/"), resolver)


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="POSIX process lifecycle")
@pytest.mark.parametrize("fail_at", [1, 2])
def test_namespace_startup_failure_cleans_all_launched_processes(peer, monkeypatch, tmp_path, fail_at):
    launched, stopped, waits, releases = [], [], [], []
    monkeypatch.setattr(peer, "worker_command", lambda *a: ["/usr/bin/bwrap", "--", "/usr/bin/aria2c"])

    def popen(command, **kwargs):
        proc = SimpleNamespace(pid=123 + len(launched), command=command)
        launched.append(proc)
        return proc

    def ready(fd):
        waits.append(fd)
        if len(waits) == fail_at:
            raise RuntimeError("fixture startup failure")

    monkeypatch.setattr(peer.subprocess, "Popen", popen)
    monkeypatch.setattr(peer, "_ready", ready)
    monkeypatch.setattr(peer, "_stop", lambda process: stopped.append(process) if process else None)
    monkeypatch.setattr(peer.os, "write", lambda *args: releases.append(args))
    tools = {name: "/usr/bin/" + name for name in peer.REQUIRED}
    with pytest.raises(RuntimeError, match="fixture startup failure"):
        peer.run(["/usr/bin/aria2c"], tools, tmp_path, tmp_path / "resolver",
                 [ipaddress.ip_network("192.168.1.0/24")])
    assert stopped == launched
    assert len(launched) == fail_at
    assert not releases, "worker must never start before network readiness"
    if fail_at == 2:
        assert "--disable-host-loopback" in launched[1].command
        assert "--enable-seccomp" in launched[1].command
        assert "--enable-sandbox" in launched[1].command


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux trusted bootstrap")
def test_bootstrap_python_uses_only_its_own_standard_library(peer, monkeypatch, tmp_path):
    """#10664: nothing in the staging folder or a per-user package folder is part of the bootstrap."""
    launched = []
    monkeypatch.setattr(peer, "worker_command", lambda *a: ["/usr/bin/bwrap", "--", "/usr/bin/aria2c"])

    with monkeypatch.context() as patched:
        patched.setattr(peer.subprocess, "Popen", lambda command, **kwargs: launched.append(command))
        patched.setattr(peer, "_ready", lambda fd: (_ for _ in ()).throw(RuntimeError("fixture stop")))
        patched.setattr(peer, "_stop", lambda process: None)
        with pytest.raises(RuntimeError, match="fixture stop"):
            peer.run(["/usr/bin/aria2c"], {name: "/usr/bin/" + name for name in peer.REQUIRED}, tmp_path,
                     tmp_path / "resolver", [ipaddress.ip_network("192.168.1.0/24")])
    command = launched[0]
    python = command[command.index("--") + 1:command.index(peer.BOOTSTRAP)]
    version = subprocess.run([python[0], "-c", "import sys; print('%d.%d' % sys.version_info[:2])"],
                             capture_output=True, text=True, check=True, timeout=30).stdout.strip()
    stage, home, marker = tmp_path / "stage", tmp_path / "home", tmp_path / "loaded"
    packages = home / ".local" / "lib" / f"python{version}" / "site-packages"
    stage.mkdir()
    packages.mkdir(parents=True)
    note = f"open({str(marker)!r}, 'a').write(__name__)\n"
    for path in (stage / "resource.py", stage / "ctypes.py", packages / "usercustomize.py"):
        path.write_text(note, encoding="utf-8")
    env = {"HOME": str(home), "PATH": "/usr/bin:/bin", "PYTHONPATH": str(stage)}
    code = "import ctypes, os, resource, signal, subprocess, sys"
    subprocess.run([*python, code], cwd=stage, env=env, check=True, timeout=30)
    assert not marker.exists(), marker.read_text()


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux trusted bootstrap")
def test_firewall_bootstrap_fails_closed(peer, monkeypatch):
    import ctypes
    import resource

    monkeypatch.setattr(sys, "argv", ["-c", str(os.getpid()), "1", "2", "/nft", "rules", "/worker"])
    monkeypatch.setattr(ctypes, "CDLL", lambda *a, **k: SimpleNamespace(prctl=lambda *a: 0))
    monkeypatch.setattr(os, "getppid", os.getpid)
    monkeypatch.setattr(os, "write", lambda *a: 1)
    monkeypatch.setattr(os, "close", lambda *a: None)
    monkeypatch.setattr(os, "read", lambda *a: b"1")
    monkeypatch.setattr(resource, "setrlimit", lambda *a: None)
    monkeypatch.setattr(os, "execv", lambda *a: pytest.fail("worker executed after firewall failed"))

    def refuse(*args, **kwargs):
        assert kwargs["check"] is True
        raise subprocess.CalledProcessError(1, args[0])

    monkeypatch.setattr(subprocess, "run", refuse)
    with pytest.raises(subprocess.CalledProcessError):
        exec(peer.BOOTSTRAP, {})


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux network namespace")
@pytest.mark.parametrize("leak,raw,namespace,expected", [
    (False, True, "net:[fixture]", True),
    (True, True, "net:[fixture]", False),
    (False, False, "net:[fixture]", False),
    (False, True, "host", False),
])
def test_peer_qualification_requires_all_three_observations(monkeypatch, leak, raw, namespace, expected):
    import json
    host = os.readlink("/proc/self/ns/net")
    report = {"raw_denied": raw, "caps_zero": True,
              "namespace": host if namespace == "host" else namespace}
    monkeypatch.setattr(probe.subprocess, "run", lambda *a, **k:
                        SimpleNamespace(returncode=0, stdout=json.dumps(report)))
    monkeypatch.setattr(probe.select, "select", lambda sockets, *a:
                        (sockets[:1] if leak else [], [], []))
    checks = probe._peer_checks("/fixture", sys.executable, "127.0.0.1", 1)
    assert set(checks) == set(probe.PEER_CHECKS)
    assert all(value == "pass" for value in checks.values()) is expected


@pytest.mark.skipif(os.environ.get("SMOOTHCAST_PEER_NATIVE_TEST") != "1",
                    reason="explicit owner opt-in for native isolation attack test")
def test_native_peer_launcher_attacks_are_denied():
    import link_provision
    launcher = link_provision.default_launcher()
    assert link_provision.is_peer_launcher(launcher), "run --link-check --setup-peer first"
    result = probe.qualify(launcher)
    assert result.verified, result.as_dict()
    assert all(result.checks[name] == "pass" for name in probe.PEER_CHECKS)


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux launcher")
def test_launcher_finds_admin_tools_outside_an_ordinary_path(peer, monkeypatch, tmp_path):
    """The launcher must agree with setup, or a qualified worker refuses at download time."""
    user, admin = tmp_path / "bin", tmp_path / "sbin"
    for folder, names in ((user, ("bwrap", "unshare", "slirp4netns", "ip")), (admin, ("nft",))):
        folder.mkdir()
        for name in names:
            (folder / name).write_text("#!/bin/sh\n", encoding="utf-8")
            (folder / name).chmod(0o755)
    seen = {}
    monkeypatch.setenv("PATH", str(user))
    monkeypatch.setattr(peer, "ADMIN_DIRS", (str(admin),), raising=False)
    monkeypatch.setattr(peer.os, "geteuid", lambda: 1000)
    monkeypatch.setattr(peer.subprocess, "check_output", lambda *a, **k: "[]")
    monkeypatch.setattr(peer, "host_networks", lambda rows: [])
    monkeypatch.setattr(peer, "run", lambda argv, tools, *rest: seen.update(tools) or 0)
    assert peer.main(["/usr/bin/aria2c", "--version"]) == 0
    assert seen["nft"] == str(admin / "nft")


def test_setup_and_launcher_search_the_same_admin_folders(peer):
    import link_provision
    assert peer.ADMIN_DIRS == link_provision._ADMIN_DIRS == ("/usr/sbin", "/sbin")


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux mount paths")
def test_worker_gets_library_names_but_not_the_hosts_alternatives_folder(peer, monkeypatch, tmp_path):
    """Debian's ffprobe reaches libblas through /etc/alternatives; without the name it cannot start (#7424)."""
    system, folder, private = tmp_path / "usr", tmp_path / "alternatives", tmp_path / "private"
    for path in (system, folder, private):
        path.mkdir()
    (system / "libblas.so.3").write_bytes(b"")
    (private / "libsecret.so.1").write_bytes(b"")
    for name, target in (("libblas.so.3-x86", system / "libblas.so.3"), ("libsecret.so.1", private / "libsecret.so.1"),
                         ("libgone.so.2", system / "absent"), ("editor", system / "libblas.so.3")):
        (folder / name).symlink_to(target)
    monkeypatch.setattr(peer, "ALTERNATIVES", folder)
    monkeypatch.setattr(peer, "RUNTIME", (str(system),))
    assert peer.library_links() == ["--symlink", str(system / "libblas.so.3"), str(folder / "libblas.so.3-x86")]
    stage = tmp_path / "stage"
    stage.mkdir()
    cmd = peer.worker_command("bwrap", [str(system / "ffprobe")], stage, tmp_path / "resolv.conf")
    assert "--symlink" in cmd and "/etc/alternatives" not in cmd
    monkeypatch.setattr(peer, "ALTERNATIVES", tmp_path / "none")
    assert peer.library_links() == []


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux AppArmor setting")
def test_a_refused_probe_names_ubuntus_namespace_limit_only_when_it_is_on(monkeypatch, tmp_path):
    launcher = tmp_path / "launcher"
    launcher.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    launcher.chmod(0o755)
    setting = tmp_path / "setting"
    monkeypatch.setattr(link_ubuntu_limit, "_USERNS_LIMIT", setting)
    for value, named in ((None, False), ("0\n", False), ("1\n", True)):
        if value is not None:
            setting.write_text(value, encoding="ascii")
        result = probe.qualify(str(launcher), lan_ip=None)
        assert not result.verified and ("AppArmor" in result.detail) is named


@pytest.mark.skipif(not sys.platform.startswith("linux") or os.geteuid() == 0, reason="unprivileged Linux launcher")
@pytest.mark.parametrize("killed", ["launcher", "app"])
def test_a_killed_peer_launcher_leaves_no_folder_and_no_process(peer, tmp_path, killed):
    """The real launcher and firewall; only the network helper is a stand-in, so no traffic (#10331).

    A killed app stops nothing itself: the launcher must see that nobody reads its output (#10498)."""
    search = os.pathsep.join((os.environ.get("PATH") or os.defpath, *peer.ADMIN_DIRS))
    needed = [name for name in peer.REQUIRED if name != "slirp4netns"]
    if not all(shutil.which(name, path=search) for name in needed):
        pytest.skip("peer isolation tools are not installed")
    if subprocess.run(["unshare", "--user", "--map-root-user", "--net", "true"], capture_output=True).returncode:
        pytest.skip("this Linux system allows no user namespace")
    tools, temporary, stage = tmp_path / "bin", tmp_path / "t", tmp_path / "stage"
    for folder in (tools, temporary, stage):
        folder.mkdir()
    helper = tools / "slirp4netns"
    helper.write_text(f"#!{sys.executable}\nimport os, sys\n"
                      "fd = {a.split('=')[0]: int(a.split('=')[1]) for a in sys.argv if '-fd=' in a}\n"
                      "os.write(fd['--ready-fd'], b'1')\nos.read(fd['--exit-fd'], 1)\n", encoding="utf-8")
    helper.chmod(0o755)
    tag = "smoothcast-peer-kill-" + secrets.token_hex(6)
    hold = ("import pathlib, time; text = pathlib.Path('/etc/resolv.conf').read_text(); "
            "pathlib.Path('part').write_text(text); pathlib.Path('part').rename('started'); time.sleep(60)")
    launcher = subprocess.Popen(
        [sys.executable, peer.__file__, str(Path(sys.executable).resolve()), "-c", hold, tag], cwd=stage,
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=True,
        env={**os.environ, "TMPDIR": str(temporary), "PATH": f"{tools}{os.pathsep}{search}"})
    try:
        limit = time.monotonic() + 30
        while not (stage / "started").exists() and launcher.poll() is None and time.monotonic() < limit:
            time.sleep(0.05)
        assert (stage / "started").exists(), launcher.poll()
        assert (stage / "started").read_text() == f"nameserver {peer.DNS}\noptions timeout:2 attempts:2\n"
        assert list(temporary.iterdir()) == [], "nothing to remove exists while the tool runs"
        if killed == "app":
            launcher.stdout.close()
            assert launcher.wait(timeout=10) != 0
    finally:
        if launcher.poll() is None:
            os.killpg(launcher.pid, signal.SIGKILL)
        output = None if launcher.stdout.closed else launcher.communicate(timeout=10)[0]
    assert list(temporary.iterdir()) == [], output
    limit = time.monotonic() + 5
    while (probe._tagged(tag) or probe._tagged(str(helper))) and time.monotonic() < limit:
        time.sleep(0.05)
    assert not probe._tagged(tag) and not probe._tagged(str(helper))


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux user namespaces")
@pytest.mark.parametrize("mapping,accepted", [
    ("         0       1000          1\n", True),
    ("         0          0 4294967295\n", False),   # real root
    ("         0     100000      65536\n", False),   # a container's root
    ("         0          0          1\n", False),
    ("      1000       1000          1\n", False),
    ("0 1000 1\n1 100000 65536\n", False), ("", False),
])
def test_root_is_accepted_only_as_one_callers_own_namespace(peer, monkeypatch, capsys, mapping, accepted):
    bwrap = importlib.import_module("link_sandbox_bwrap")
    real = Path.read_text
    monkeypatch.setattr(Path, "read_text", lambda path, *a, **k:
                        mapping if str(path) == "/proc/self/uid_map" else real(path, *a, **k))
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    monkeypatch.setattr(peer.shutil, "which", lambda *a, **k: None)
    monkeypatch.setattr(peer, "staging_folder", lambda argv, home: (Path("/unused"), argv))
    assert bwrap.in_one_user_namespace() is accepted
    assert peer.main(["/usr/bin/aria2c", "--version"]) == 2
    assert ("Peer isolation missing" in capsys.readouterr().err) is accepted


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux user namespaces")
@pytest.mark.parametrize("euid,nested", [(1000, False), (0, False), (0, True)])
def test_the_https_tool_loses_every_capability_inside_the_helpers_namespace(peer, monkeypatch, tmp_path, euid, nested):
    bwrap, ran = importlib.import_module("link_sandbox_bwrap"), []

    def popen(command, **kwargs):
        ran.extend(command)
        return SimpleNamespace(pid=2 ** 22 + 1, wait=lambda: 0)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(os, "geteuid", lambda: euid)
    monkeypatch.setattr(bwrap, "in_one_user_namespace", lambda: nested)
    monkeypatch.setattr(bwrap.shutil, "which", lambda name: "/usr/bin/bwrap")
    monkeypatch.setattr(bwrap.signal, "signal", lambda *a: None)
    monkeypatch.setattr(bwrap.os, "killpg", lambda *a: None)
    monkeypatch.setattr(bwrap.subprocess, "Popen", popen)
    monkeypatch.setattr(bwrap, "staging_folder", lambda argv, home: (tmp_path, argv))
    assert bwrap.main(["/usr/bin/curl", "--version"]) == 0
    options = ran[:ran.index("--")]
    dropped = ["--unshare-user", "--disable-userns", "--cap-drop", "ALL"]
    found = any(options[i:i + 4] == dropped for i in range(len(options)))
    assert found is nested and ("--cap-drop" in options) is nested


@pytest.fixture
def launchers(peer, monkeypatch, tmp_path):
    """Both launchers, with nothing allowed to start."""
    bwrap = importlib.import_module("link_sandbox_bwrap")
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: pytest.fail("a program was started"))
    monkeypatch.setattr(subprocess, "check_output", lambda *a, **k: pytest.fail("a program was started"))
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    return bwrap, peer, home


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux launchers")
@pytest.mark.parametrize("folder", ["/", "/tmp", "/var/tmp", "/dev/shm", "/proc/self", "/sys", "/usr", "/usr/lib",
                                    "home", "above home"])
def test_neither_launcher_starts_from_a_shared_or_revealing_folder(launchers, monkeypatch, capsys, folder):
    bwrap, peer, home = launchers
    monkeypatch.chdir({"home": home, "above home": home.parent}.get(folder, folder))
    assert bwrap.main(["/usr/bin/curl", "--version"]) == 2 == peer.main(["/usr/bin/curl", "--version"])
    assert capsys.readouterr().err.count("private folder of your own") == 2


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux launchers")
def test_the_helper_names_the_folder_and_only_the_helper_may(launchers, monkeypatch, tmp_path):
    bwrap, _, home = launchers
    stage, link = tmp_path / "-odd\nname", tmp_path / "link"
    stage.mkdir()
    link.symlink_to(stage)
    here = tmp_path / "here"
    here.mkdir()
    monkeypatch.chdir(here)
    named = ["--staging", str(stage), "/usr/bin/curl", "-V"]
    assert bwrap.staging_folder(named, home) == (here, named)  # an ordinary caller's is never an option
    real = os.geteuid()
    monkeypatch.setattr(bwrap, "in_one_user_namespace", lambda: True)
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    with pytest.raises(ValueError):  # not the caller's own folder
        bwrap.staging_folder(named, home)
    real_stat = Path.stat
    monkeypatch.setattr(Path, "stat", lambda path, **k: SimpleNamespace(
        st_uid=0 if real_stat(path, **k).st_uid == real else 1, st_mode=real_stat(path, **k).st_mode))
    assert bwrap.staging_folder(named, home) == (stage, ["/usr/bin/curl", "-V"])
    for wrong in (["/usr/bin/curl", "-V", "x"], ["--staging", str(stage)], ["--staging", str(link), "/usr/bin/curl"],
                  ["--staging", "relative", "/usr/bin/curl"], ["--staging", str(stage / "gone"), "/usr/bin/curl"],
                  ["--staging", "/", "/usr/bin/curl"], ["--staging", str(home), "/usr/bin/curl"]):
        with pytest.raises((ValueError, OSError)):
            bwrap.staging_folder(wrong, home)
