"""What the web-link launcher shows its tool: exactly the listed folders, and the tool (#10703)."""
from __future__ import annotations

import importlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

import pytest

ROOT = Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux launchers")


@pytest.fixture
def bwrap(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    return importlib.import_module("link_sandbox_bwrap")


@pytest.fixture
def system(bwrap, monkeypatch, tmp_path):
    """A small system of its own: folders, a Python and a tool in them, a home and a staging folder."""
    usr, home, stage = tmp_path / "usr", tmp_path / "home", tmp_path / "stage"
    for folder in (usr / "bin", home, stage, tmp_path / "etc"):
        folder.mkdir(parents=True)
    for name in ("python3", "curl"):
        (usr / "bin" / name).write_bytes(b"")
    (tmp_path / "etc" / "certs").mkdir()
    monkeypatch.setattr(bwrap, "SYSTEM_FOLDERS", (str(usr),))
    monkeypatch.setattr(bwrap, "system_mounts", lambda: bwrap.read_only(usr, tmp_path / "etc" / "certs"))
    monkeypatch.setattr(bwrap, "library_links", lambda: [])
    for name, value in (("executable", str(usr / "bin" / "python3")), ("prefix", str(usr)), ("base_prefix", str(usr))):
        monkeypatch.setattr(sys, name, value)
    return tmp_path


def shown(command: list[str]) -> list[tuple[str, str]]:
    """Every option that puts something of this computer in the sandbox."""
    options = command[:command.index("--")]
    return [(option, options[at + 2]) for at, option in enumerate(options) if "bind" in option or option == "--symlink"]


def command(bwrap, system, *argv) -> list[str]:
    return bwrap.sandbox_command("bwrap", [str(word) for word in argv], system / "home", system / "stage", 9, False)


def test_the_lists_are_short_and_shared(bwrap):
    peer = importlib.import_module("link_sandbox_peer")
    assert bwrap.SYSTEM_FOLDERS == ("/usr", "/bin", "/lib", "/lib64", "/sbin") == peer.RUNTIME
    assert bwrap.ETC == ("/etc/ld.so.cache", "/etc/ssl/certs", "/etc/nsswitch.conf", "/etc/localtime", "/etc/ssl/cert.pem",
                         "/etc/pki/tls/certs", "/etc/pki/ca-trust/extracted", "/etc/ca-certificates/extracted")
    assert peer.ETC is bwrap.ETC and peer.system_mounts is bwrap.system_mounts
    there = [path for path in (*bwrap.SYSTEM_FOLDERS, *bwrap.ETC) if Path(path).exists()]
    assert bwrap.system_mounts() == [word for path in there for word in ("--ro-bind", path, path)]


def test_a_system_tool_sees_the_system_and_its_staging_folder_only(bwrap, system):
    usr, stage = system / "usr", system / "stage"
    built = command(bwrap, system, usr / "bin" / "curl", "--version")
    assert built == [
        "bwrap", "--ro-bind", str(usr), str(usr), "--ro-bind", str(system / "etc" / "certs"), str(system / "etc" / "certs"),
        "--tmpfs", str(system / "home"), "--tmpfs", "/tmp", "--tmpfs", "/run", "--dev", "/dev", "--proc", "/proc",
        "--unshare-net", "--unshare-pid", "--unshare-ipc", "--die-with-parent", "--new-session",
        "--bind", str(stage), str(stage), "--remount-ro", "/", "--chdir", str(stage),
        "--", str(usr / "bin" / "python3"), "-I", "-S", "-c", bwrap.INSIDE, "9", str(usr / "bin" / "curl"), "--version"]


def extra(bwrap, system, *argv) -> list[tuple[str, str]]:
    usual = shown(command(bwrap, system, system / "usr" / "bin" / "curl"))
    return [each for each in shown(command(bwrap, system, *argv)) if each not in usual]


def test_a_tool_elsewhere_adds_itself_and_never_its_neighbours(bwrap, system):
    drive = system / "drive"
    drive.mkdir()
    for name in ("tool", "script", "private"):
        (drive / name).write_bytes(b"")
    assert extra(bwrap, system, drive / "tool", drive / "script", "/absent", "private") == [
        ("--ro-bind", str(drive / "tool")), ("--ro-bind", str(drive / "script"))]
    link = system / "usr" / "bin" / "linked"
    link.symlink_to(drive / "tool")
    assert extra(bwrap, system, link) == [("--ro-bind", str(drive / "tool"))]


def test_a_tool_under_home_adds_its_folder_and_never_home_itself(bwrap, system):
    home = system / "home"
    (home / "tools").mkdir()
    for path in (home / "tools" / "tool", home / "tool", home / "notes"):
        path.write_bytes(b"")
    assert extra(bwrap, system, home / "tools" / "tool") == [("--ro-bind", str(home / "tools"))]
    assert extra(bwrap, system, home / "tool") == [("--ro-bind", str(home / "tool"))]
    assert extra(bwrap, system, system / "usr" / "bin" / "curl", home / "notes") == [("--ro-bind", str(home / "notes"))]


def test_a_file_in_the_staging_folder_stays_writable(bwrap, system):
    (system / "stage" / "film.mp4").write_bytes(b"")
    assert extra(bwrap, system, system / "usr" / "bin" / "curl", system / "stage" / "film.mp4") == []


def test_a_python_outside_the_system_folders_adds_its_programs_and_libraries(bwrap, system, monkeypatch):
    base = system / "opt" / "python"
    for name in ("bin", "lib", "share"):
        (base / name).mkdir(parents=True)
    (base / "bin" / "python3").write_bytes(b"")
    monkeypatch.setattr(sys, "base_prefix", str(base))
    monkeypatch.setattr(sys, "executable", str(base / "bin" / "python3"))
    assert extra(bwrap, system, system / "usr" / "bin" / "curl") == []  # the same Python in both
    assert [path for _, path in shown(command(bwrap, system, system / "usr" / "bin" / "curl"))] == [
        str(system / "usr"), str(system / "etc" / "certs"), str(base / "bin"), str(base / "lib"), str(system / "stage")]


def test_an_environment_with_a_copied_python_uses_the_real_one(bwrap, system, monkeypatch):
    real = system / "usr" / "bin" / f"python{sys.version_info[0]}.{sys.version_info[1]}"
    real.write_bytes(b"")
    environment = system / "home" / "app" / ".venv"
    (environment / "bin").mkdir(parents=True)
    (environment / "bin" / "python").write_bytes(b"")
    monkeypatch.setattr(sys, "prefix", str(environment))
    monkeypatch.setattr(sys, "executable", str(environment / "bin" / "python"))
    built = command(bwrap, system, sys.executable, "-c", "pass")
    assert built[built.index("--") + 1] == str(real) and built[-3:] == [str(real), "-c", "pass"]
    assert str(environment) not in " ".join(built)


@pytest.mark.parametrize("place", ["home/python", "odd"])
def test_a_python_that_cannot_be_shown_is_refused_with_the_reason(bwrap, system, monkeypatch, capsys, place):
    base = system / place
    (base / "bin").mkdir(parents=True)
    (base / "bin" / "python3").write_bytes(b"")
    monkeypatch.setattr(sys, "executable", str(base / "bin" / "python3"))
    monkeypatch.setattr(sys, "base_prefix", str(base if place != "odd" else system / "another"))
    monkeypatch.setenv("HOME", str(system / "home"))
    monkeypatch.chdir(system / "stage")
    monkeypatch.setattr(bwrap, "foreign_call", lambda argv: False)
    monkeypatch.setattr(bwrap.shutil, "which", lambda name: "/usr/bin/bwrap")
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: pytest.fail("a program was started"))
    assert bwrap.main([str(system / "usr" / "bin" / "curl")]) == 2
    assert "needs a Python outside your home folder" in capsys.readouterr().err


LOOK = r"""
import json, os, sys
def read(path):
    try: return open(path).read()
    except OSError: return None
def write(path):
    try: open(path, "w").close(); return True
    except OSError: return False
found = {"top": sorted(os.listdir("/")), "etc": sorted(os.listdir("/etc")), "canary": read(sys.argv[1]),
         "beside": write(sys.argv[1] + ".new"), "root": write("/new"), "stage": write("new")}
print(json.dumps(found))
"""


@pytest.mark.skipif(not shutil.which("bwrap"), reason="needs bubblewrap")
def test_only_the_listed_folders_exist_inside(bwrap, tmp_path):
    if subprocess.run(["bwrap", "--ro-bind", "/", "/", "--unshare-net", "true"], capture_output=True, timeout=20).returncode:
        pytest.skip("bubblewrap cannot create namespaces here")
    with tempfile.TemporaryDirectory(prefix="sc-mounts-", dir="/var/tmp") as elsewhere:
        canary = Path(elsewhere) / "canary"
        canary.write_text("canary", encoding="ascii")
        # Not an argument that starts with "/": a file that the tool is given by name is shown to it.
        look = LOOK.replace("sys.argv[1]", repr(str(canary)))
        alone = json.loads(subprocess.check_output([sys.executable, "-c", look], cwd=tmp_path, text=True, timeout=60))
        assert alone["canary"] == "canary" and alone["beside"] and alone["stage"]
        done = subprocess.run([sys.executable, str(ROOT / "scripts" / "link_sandbox_bwrap.py"), sys.executable, "-c", look],
                              cwd=tmp_path, capture_output=True, text=True, timeout=60)
        assert done.returncode == 0, done.stderr
    inside = json.loads(done.stdout)
    assert inside["canary"] is None and not inside["beside"] and not inside["root"] and inside["stage"]
    base = Path(sys.base_prefix)
    allowed = {path.split("/")[1] for path in (*bwrap.SYSTEM_FOLDERS, "/etc", "/dev", "/proc", "/run", "/tmp",
               str(Path.home()), str(tmp_path.resolve()), str(base), str(base.resolve()))}
    assert set(inside["top"]) <= allowed and "var" not in inside["top"]
    assert set(inside["etc"]) <= {path.split("/")[2] for path in bwrap.ETC} | {"alternatives"}
    assert os.access(tmp_path / "new", os.F_OK)
