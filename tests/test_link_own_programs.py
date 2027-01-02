"""Our own pinned programs inside the two launchers (#9905): checked at every start, never changeable."""
from __future__ import annotations

import hashlib
import importlib
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.skipif(not sys.platform.startswith("linux") or getattr(os, "geteuid", lambda: 0)() == 0,
                                reason="unprivileged Linux launcher")


@pytest.fixture
def peer(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    return importlib.import_module("link_sandbox_peer")


@pytest.fixture
def bwrap(peer):
    return importlib.import_module("link_sandbox_bwrap")


@pytest.fixture
def program(tmp_path):
    path = tmp_path / "tools" / "aria2c"
    path.parent.mkdir()
    path.write_bytes(b"our program")
    path.chmod(0o500)
    return path


def own(path, name="aria2c"):
    return ["--own", f"{name}={hashlib.sha256(Path(path).read_bytes()).hexdigest()}={path}"]


def test_named_programs_are_read_and_the_command_is_left(bwrap, program):
    found, rest = bwrap.own_programs([*own(program), *own(program, "bwrap"), str(program), "--own", "x"])
    assert found == {name: (str(program), b"our program") for name in ("aria2c", "bwrap")}
    assert rest == [str(program), "--own", "x"]
    assert bwrap.own_programs(["/usr/bin/curl"]) == ({}, ["/usr/bin/curl"])


def _changed(path):
    path.chmod(0o700)
    path.write_bytes(b"our progrbm")


def _linked(path):
    real = path.with_name("real")
    path.rename(real)
    path.symlink_to(real)


@pytest.mark.parametrize("harm", [_changed, _linked, Path.unlink, lambda path: path.chmod(0o520),
                                  lambda path: path.chmod(0o502)],
                         ids=["changed", "a link", "missing", "group may write", "others may write"])
def test_a_program_that_is_not_the_expected_file_is_refused(peer, bwrap, program, monkeypatch, capsys, harm):
    words = own(program)
    harm(program)
    with pytest.raises((OSError, ValueError)):
        bwrap.own_programs([*words, str(program)])
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: pytest.fail("something started"))
    for launcher in (peer, bwrap):
        assert launcher.main([*words, str(program), "--version"]) == 2
        assert "missing or changed" in capsys.readouterr().err


@pytest.mark.parametrize("words", [["--own"], ["--own", "aria2c=/x"], ["--own", "nft=" + "0" * 64 + "=/x"],
                                   ["--own", "aria2c=" + "0" * 64 + "=relative"]])
def test_only_the_three_programs_in_the_exact_form_are_accepted(bwrap, words):
    with pytest.raises(ValueError):
        bwrap.own_programs(words)


def test_one_program_cannot_be_named_twice(bwrap, program):
    with pytest.raises(ValueError):
        bwrap.own_programs([*own(program), *own(program)])


def test_under_the_ubuntu_helper_the_word_is_an_unknown_call(peer, bwrap, program, monkeypatch, capsys):
    """The helper always names the staging folder first; what the caller adds may not name programs."""
    for module in (peer, bwrap):
        monkeypatch.setattr(module, "in_one_user_namespace", lambda: True)
        monkeypatch.setattr(module, "own_programs", lambda _argv: pytest.fail("read a caller's program"))
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    monkeypatch.setattr(bwrap, "staging_folder", lambda argv, _home: (Path("/unused"), argv[2:]))
    monkeypatch.setattr(peer, "staging_folder", bwrap.staging_folder)
    for launcher in (peer, bwrap):
        assert launcher.main(["--staging", "/unused", *own(program), str(program), "--version"]) == 2
        assert "not a call SmoothCast makes" in capsys.readouterr().err


def test_a_program_in_the_folder_the_tool_may_write_to_is_refused(peer, bwrap, program, monkeypatch, capsys):
    monkeypatch.chdir(program.parent)
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: pytest.fail("something started"))
    for launcher in (peer, bwrap):
        assert launcher.main([*own(program), str(program), "--version"]) == 2
        assert "private folder of your own" in capsys.readouterr().err


def test_the_worker_sees_a_read_only_copy_and_not_the_home_folder(peer, program, tmp_path):
    stage = tmp_path / "stage"
    stage.mkdir()
    command = peer.worker_command("/usr/bin/bwrap", [str(program), "--version"], stage, 7, 9)
    at = command.index("--ro-bind-data", command.index("/etc/resolv.conf"))
    assert command[at - 2:at + 3] == ["--perms", "0555", "--ro-bind-data", "9", peer.OWN_ARIA2C]
    assert command[-3:] == ["--", peer.OWN_ARIA2C, "--version"]
    assert not any(str(program.parent) in word for word in command)
    plain = peer.worker_command("/usr/bin/bwrap", ["/usr/bin/aria2c", "--version"], stage, 7)
    added = ["--perms", "0555", "--ro-bind-data", "9", peer.OWN_ARIA2C]
    assert [word for i, word in enumerate(command) if not at - 2 <= i < at + 3][:-2] == plain[:-2]
    assert len(command) == len(plain) + len(added)


def test_only_our_aria2c_runs_inside_never_the_other_two(peer, program, monkeypatch, tmp_path):
    stage, seen = tmp_path / "stage", {}
    stage.mkdir()
    monkeypatch.chdir(stage)
    monkeypatch.setattr(peer.shutil, "which", lambda name, path=None: "/usr/bin/" + name)
    monkeypatch.setattr(peer.subprocess, "check_output", lambda *a, **k: "[]")
    monkeypatch.setattr(peer, "host_networks", lambda _rows: [])
    monkeypatch.setattr(peer, "run", lambda argv, tools, _stage, _dns, _nets, given: seen.update(
        argv=argv, tools=tools, given=given) or 0)
    words = [*own(program), *own(program, "slirp4netns")]
    assert peer.main([*words, str(program), "--version"]) == 0
    assert seen["tools"]["slirp4netns"] == str(program) and seen["tools"]["bwrap"] == "/usr/bin/bwrap"
    assert os.read(seen["given"], 100) == b"our program"
    with pytest.raises(OSError):
        os.write(seen["given"], b"x")
    os.close(seen["given"])
    assert peer.main([*words, "/usr/bin/curl", "--version"]) == 0 and seen["given"] is None


def test_a_real_sandbox_runs_the_copy_and_cannot_change_it(peer, tmp_path):
    """Real bubblewrap, no network part: the program inside is the checked content, read-only."""
    tool = shutil.which("bwrap")
    if not tool or subprocess.run([tool, "--ro-bind", "/", "/", "--unshare-user", "true"], capture_output=True).returncode:
        pytest.skip("no working bubblewrap")
    stage = tmp_path / "stage"
    stage.mkdir()
    script = (b"#!/bin/sh\n(echo x >> /opt/aria2c) 2>/dev/null && echo CHANGED\nrm -f /opt/aria2c 2>/dev/null && echo REMOVED\n"
              b"ls -d " + str(tmp_path).encode() + b"/* /home/* 2>/dev/null\necho ran\n")
    given = peer.sealed(script)
    resolver, filled = os.pipe()
    os.write(filled, b"nameserver 10.0.2.3\n")
    os.close(filled)
    command = peer.worker_command(tool, ["/anything/aria2c"], stage, resolver, given)
    done = subprocess.run(command, pass_fds=(resolver, given), capture_output=True, text=True, timeout=30)
    os.close(given)
    os.close(resolver)
    assert done.stdout.split() == [str(stage), "ran"], done.stderr
