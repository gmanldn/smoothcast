"""A .deb's isolated link worker: its own files, the system Python, the same policy (#9905)."""
from __future__ import annotations

import ast
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

import frozen_runtime
import link_provision
import link_sandbox_probe
import link_ubuntu_limit

ROOT = Path(__file__).resolve().parents[1]
SPEC = ROOT / "packaging" / "SmoothCast.spec"
linux_only = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux launchers")
system_python = pytest.mark.skipif(
    not sys.platform.startswith("linux") or not Path("/usr/bin/python3").is_file(),
    reason="needs the distribution's Python")


def sandbox_files(platform: str) -> list[tuple[str, str]]:
    """Evaluate the spec's own list, so the test stages exactly what a build would."""
    node = next(node for node in ast.parse(SPEC.read_text(encoding="utf-8")).body
                if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") == "SANDBOX")
    fake_sys = type("Sys", (), {"platform": platform})
    return eval(compile(ast.Expression(node.value), str(SPEC), "eval"),
                {"ROOT": ROOT, "sys": fake_sys, "str": str})


@pytest.fixture
def package(monkeypatch, tmp_path):
    """An installed bundle: a non-Python executable, private data folder and build commit."""
    bundle = tmp_path / "usr/lib/smoothcast/_internal"
    for source, folder in sandbox_files("linux"):
        (bundle / folder).mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, bundle / folder / Path(source).name)
    app = bundle.parent / "SmoothCast"
    app.write_text("#!/bin/sh\necho not python >&2\nexit 9\n", encoding="utf-8")
    app.chmod(0o755)
    (bundle / frozen_runtime.BUILD_COMMIT_FILE).write_text("a" * 40 + "\n", encoding="ascii")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(bundle), raising=False)
    monkeypatch.setattr(sys, "executable", str(app))
    monkeypatch.setattr(link_provision, "_SCRIPT",
                        link_provision._sandbox_root() / "scripts" / "link_sandbox_bwrap.py")
    wrapper = tmp_path / "config" / "link-sandbox"
    monkeypatch.setattr(link_provision, "wrapper_path", lambda: wrapper)
    tools = {}
    for name in ("bwrap", "unshare", "slirp4netns", "nft", "ip"):
        tools[name] = tmp_path / name
        tools[name].write_bytes(name.encode())
    monkeypatch.setattr(link_provision, "_ADMIN_DIRS", ())
    monkeypatch.setattr(link_ubuntu_limit, "_USERNS_LIMIT", tmp_path / "userns")  # hosted CI is Ubuntu
    monkeypatch.setattr(link_provision.shutil, "which", lambda name: str(tools[name]) if name in tools else None)
    monkeypatch.setattr(link_provision.os, "geteuid", lambda: 1000, raising=False)
    return bundle, wrapper, tools


def test_only_a_linux_build_carries_the_worker_and_everything_it_imports():
    assert sandbox_files("win32") == [] == sandbox_files("darwin")
    files = {f"{folder}/{Path(source).name}" for source, folder in sandbox_files("linux")}
    assert files == {"sandbox/scripts/link_sandbox_bwrap.py", "sandbox/scripts/link_sandbox_peer.py",
                     "sandbox/scripts/link_isolation_test.py",
                     "sandbox/src/link_egress.py", "sandbox/src/task_runtime.py"}
    assert "*SANDBOX," in SPEC.read_text(encoding="utf-8")


@system_python
@pytest.mark.parametrize("peer", [False, True])
def test_a_package_installs_a_launcher_that_runs_on_the_system_python(package, peer, monkeypatch, tmp_path):
    _, wrapper, _ = package
    assert link_provision.install(peer=peer) == (True, str(wrapper))
    assert link_provision.default_launcher() == str(wrapper)
    assert link_provision.is_peer_launcher(str(wrapper)) is peer
    text = wrapper.read_text(encoding="utf-8")
    assert "unset LD_LIBRARY_PATH\n" in text and sys.executable not in text
    # The user's environment must not choose the interpreter's modules.
    poison = tmp_path / "poison"
    poison.mkdir()
    (poison / "ipaddress.py").write_text("raise SystemExit(77)\n", encoding="utf-8")
    done = subprocess.run([str(wrapper)], cwd=tmp_path, capture_output=True, text=True, timeout=30, check=False,
                          env={"PATH": str(poison), "PYTHONPATH": str(poison), "HOME": str(tmp_path)})
    # With no command both launchers refuse, but only after importing everything they need.
    assert done.returncode == 2, done.stderr
    assert ("unprivileged owner" if peer else "usage: link_sandbox_bwrap.py") in done.stderr
    assert not list(link_provision._SCRIPT.parent.parent.rglob("__pycache__"))


@system_python
def test_changing_the_package_or_its_files_needs_a_new_qualification(package):
    bundle, wrapper, _ = package
    assert link_provision.install(peer=True)[0]
    first = wrapper.read_bytes()
    (bundle / frozen_runtime.BUILD_COMMIT_FILE).write_text("b" * 40 + "\n", encoding="ascii")
    assert not link_provision.is_peer_launcher(str(wrapper))
    assert link_provision.default_launcher() == ""
    assert link_provision.install()[0]
    assert wrapper.read_bytes() != first and link_provision.is_peer_launcher(str(wrapper))
    for name in ("src/task_runtime.py", "src/link_egress.py", "scripts/link_sandbox_bwrap.py",
                 "scripts/link_sandbox_peer.py", "scripts/link_isolation_test.py"):
        assert link_provision.is_peer_launcher(str(wrapper))
        with (bundle / "sandbox" / name).open("a", encoding="utf-8") as handle:
            handle.write("\n")
        assert not link_provision.is_peer_launcher(str(wrapper)), name
        assert link_provision.install()[0]


@system_python
def test_the_probe_uses_the_system_python_too(package, tmp_path):
    launcher = tmp_path / "record"
    launcher.write_text(f'#!/bin/sh\necho "$1" > {tmp_path}/python\nexit 3\n', encoding="utf-8")
    launcher.chmod(0o755)
    assert not link_sandbox_probe.qualify(str(launcher), lan_ip=None).verified
    chosen = (tmp_path / "python").read_text(encoding="utf-8").strip()
    assert Path(chosen) == Path("/usr/bin/python3").resolve()


@linux_only
def test_only_a_trusted_supported_system_python_is_accepted(package, monkeypatch, tmp_path):
    folder = tmp_path / "bin"
    folder.mkdir()
    link = folder / "python3"
    monkeypatch.setattr(link_provision, "_SYSTEM_PYTHON", link)
    real_stat = Path.stat

    def owned_by_root(path, **kwargs):
        info = list(real_stat(path, **kwargs))
        info[4] = 0
        return os.stat_result(info)

    def choose(name, mode, *, root=True):
        target = folder / name
        target.write_bytes(b"")
        target.chmod(mode)
        link.unlink(missing_ok=True)
        link.symlink_to(target)
        with monkeypatch.context() as patch:
            if root:
                patch.setattr(Path, "stat", owned_by_root)
            return link_provision.interpreter()

    assert link_provision.interpreter() == ""  # none installed
    assert choose("python3.12", 0o755) == str(folder / "python3.12")
    assert choose("python3.9", 0o755) == ""
    assert choose("python3.13", 0o775) == "", "another account could replace it"
    assert choose("something-else", 0o755) == ""
    if os.getuid():  # root owns its own test files
        assert choose("python3.14", 0o755, root=False) == ""


@linux_only
def test_a_package_without_the_recommended_tools_names_them_and_never_says_reinstall(package, monkeypatch, tmp_path):
    _, wrapper, tools = package
    monkeypatch.setattr(link_provision, "_SYSTEM_PYTHON", tmp_path / "absent")
    for name in ("bwrap", "slirp4netns", "nft"):
        del tools[name]
    reason = link_provision.unsupported_reason(peer=True)
    assert "sudo apt install bubblewrap slirp4netns nftables python3 aria2" in reason
    assert "bubblewrap" in link_provision.unsupported_reason()
    tools["bwrap"] = tmp_path / "bwrap"
    assert "package 'python3'" in link_provision.unsupported_reason()
    assert not any("reinstall" in text for text in (
        reason, link_provision.unsupported_reason(), link_provision.install()[1]))
    assert not wrapper.exists()


@pytest.mark.parametrize("platform, name", [("win32", "Windows"), ("darwin", "macOS")])
def test_other_systems_are_told_plainly_and_offered_nothing_that_cannot_work(monkeypatch, capsys, platform, name):
    import link_acquisition
    monkeypatch.delenv("SMOOTHCAST_LINK_SANDBOX", raising=False)
    monkeypatch.setattr(link_provision.sys, "platform", platform)
    for peer in (False, True):
        reason = link_provision.unsupported_reason(peer=peer)
        assert reason == f"magnet search and downloads are not available in SmoothCast for {name} yet"
    assert link_acquisition.diagnostics_main(["--setup-peer"]) == 1
    printed = capsys.readouterr().out
    assert f"not available in SmoothCast for {name}" in printed and "nstall" not in printed


def test_deb_recommends_cover_every_tool_the_worker_looks_for():
    from scripts.ci.build_debian_deb import DEBIAN_13_DEPENDS, RECOMMENDS
    names = {part.split("(")[0].strip() for part in RECOMMENDS.split(",")}
    assert names == {"aria2", "bubblewrap", "curl", "python3",
                     *set(link_provision._PEER_PACKAGES.values()) - {"util-linux"}}
    assert not names & {part.split("(")[0].strip() for part in DEBIAN_13_DEPENDS.split(",")}
    assert f"python3 (>= 3.{link_provision._MIN_PYTHON})" in RECOMMENDS
