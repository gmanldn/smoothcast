"""The Flatpak's own link launcher and how the app finds it (#10766). The attacks themselves run hosted."""
import importlib.machinery
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

import frozen_runtime
import link_acquisition as links
import link_provision
import link_sandbox_probe as probe
import link_ubuntu_limit

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "packaging/flatpak/io.github.gmanldn.SmoothCast.json"
pytestmark = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Flatpak runs on Linux only")


@pytest.fixture
def launcher():
    loader = importlib.machinery.SourceFileLoader("link_sandbox_flatpak", str(ROOT / "scripts/link_sandbox_flatpak.py"))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(module)
    return module


@pytest.fixture
def flatpak(monkeypatch, tmp_path):
    """The app as the Flatpak installs it."""
    root = tmp_path / "share"
    (root / "scripts").mkdir(parents=True)
    (root / "scripts/link-sandbox").write_text("#!/bin/sh\n", encoding="utf-8")
    (root / "scripts/link-sandbox").chmod(0o755)
    monkeypatch.setattr(frozen_runtime, "FLATPAK_ROOT", root)
    monkeypatch.setattr(frozen_runtime, "in_flatpak", lambda: True)
    monkeypatch.delenv("SMOOTHCAST_LINK_SANDBOX", raising=False)
    return root


def test_the_flatpak_has_its_own_launcher_and_only_youtube(flatpak, monkeypatch, tmp_path):
    program = str(flatpak / "scripts/link-sandbox")
    assert link_provision.default_launcher() == program == link_provision.packaged_launcher()
    assert link_provision.install() == (True, program)
    assert link_provision.unsupported_platform() == "" == link_provision.unsupported_reason()
    assert link_provision.magnets_unsupported() == "Flatpak"
    assert "not available in SmoothCast for Flatpak" in link_provision.unsupported_reason(peer=True)
    assert link_provision._sandbox_root() == flatpak
    assert probe._test_command(program, "/py", {"test": "isolation"}) == [program, "isolation-test", '{"test": "isolation"}']
    monkeypatch.setattr(sys, "executable", str(tmp_path / "python3"))
    (tmp_path / "qjs").write_text("", encoding="ascii")
    (tmp_path / "qjs").chmod(0o755)
    assert links._js_runtime(tmp_path / "yt-dlp") == ["--js-runtimes", f"quickjs:{tmp_path / 'qjs'}"]
    assert links._youtube_start(tmp_path / "yt-dlp")[1:4] == ["--no-plugin-dirs", "--no-remote-components", "--no-js-runtimes"]


def test_a_finished_download_needs_no_windows_step(flatpak, monkeypatch, tmp_path):
    """Its folder is the user's alone already, and there is no icacls here."""
    monkeypatch.setattr(subprocess, "run", lambda *_a, **_k: pytest.fail("a program was started"))
    assert frozen_runtime.keep_inherited_access(tmp_path / "film.mp4") is True


def test_ubuntus_own_limit_does_not_concern_the_flatpak(flatpak, monkeypatch):
    monkeypatch.setattr(link_ubuntu_limit, "namespaces_limited", lambda: True)
    monkeypatch.setattr(link_ubuntu_limit, "_namespace_refused", lambda _command: True)
    monkeypatch.setattr(link_ubuntu_limit.shutil, "which", lambda name: "/usr/bin/" + name)
    assert link_ubuntu_limit.namespace_block() == ""
    assert probe._namespace_limit() == ""
    monkeypatch.setattr(frozen_runtime, "in_flatpak", lambda: False)
    assert link_ubuntu_limit.namespace_block() == "all"


@pytest.mark.parametrize("command", [
    [], ["/usr/bin/true"], ["yt-dlp", "--version"], ["/app/bin/python3", "-c", "1"], ["/app/bin/ffmpeg", "-version"],
    ["/app/bin/../bin/yt-dlp"], ["--watch"], ["--prepare", "x"], ["isolation-test"]])
def test_other_programs_are_refused_before_anything_starts(launcher, monkeypatch, command):
    monkeypatch.setattr(launcher.subprocess, "Popen", lambda *_a, **_k: pytest.fail("a program was started"))
    assert launcher.main(command) == 2


def test_only_a_private_folder_of_the_app_can_be_written(launcher, monkeypatch, tmp_path):
    data = tmp_path / ".var/app/the.app"
    job = data / "data/cast-control/job"
    job.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("FLATPAK_ID", raising=False)  # the qualification passes nothing on
    info = tmp_path / "info"
    info.write_text("[Application]\nname=the.app\nruntime=runtime/a/b/c\n\n[Instance]\nname=other\n", encoding="utf-8")
    monkeypatch.setattr(launcher, "INFO", info)
    monkeypatch.chdir(job)
    assert launcher.staging_folder() == job.resolve()
    for place in (data, data / "data", tmp_path, Path("/")):
        monkeypatch.chdir(place)
        with pytest.raises(launcher.Refused):
            launcher.staging_folder()
    info.write_text("[Instance]\nname=other\n", encoding="utf-8")
    monkeypatch.chdir(job)
    with pytest.raises(launcher.Refused, match="which app"):
        launcher.staging_folder()


TREE = {  # process: (parent, its number in each sandbox), as in /proc/PID/status
    7: (1, ["7"]), 20: (7, ["20"]), 21: (20, ["21", "1"]), 22: (21, ["22", "2"]), 23: (22, ["23", "3"]),
    30: (21, ["30", "9", "1"]), 31: (30, ["31", "10", "2"])}


def test_the_first_process_of_the_second_sandbox_is_found(launcher, monkeypatch):
    monkeypatch.setattr(launcher, "status", lambda pid: TREE.get(pid, (1, ["7"])))
    assert launcher.first_process(23) == 21 == launcher.first_process(21)


@pytest.mark.parametrize("pid", [0, 20, 31])
def test_a_sandbox_that_cannot_be_seen_is_refused(launcher, monkeypatch, pid):
    """0: the system names no process, as without --expose-pids. 20: not in a sandbox. 31: one too deep."""
    monkeypatch.setattr(launcher, "status", lambda number: TREE.get(number, (1, ["7"])))
    with pytest.raises(launcher.Refused):
        launcher.first_process(pid)


def test_this_systems_own_process_list_is_understood(launcher):
    parent, numbers = launcher.status(os.getpid())
    assert parent == os.getppid() and numbers[-1].isdigit()


def test_the_watcher_kills_when_its_launcher_is_gone():
    victim = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    waiting = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    handle, second = os.pidfd_open(victim.pid), os.pidfd_open(waiting.pid)
    try:
        watcher = subprocess.Popen([sys.executable, str(ROOT / "scripts/link_sandbox_flatpak.py"), "--watch", str(handle), str(second)],
                                   stdin=subprocess.PIPE, stdout=subprocess.PIPE, pass_fds=(handle, second))
        assert watcher.stdout.readline() == b"ready\n" and victim.poll() is None
        watcher.stdin.close()
        assert watcher.wait(20) == 0 and victim.wait(20) == -9 == waiting.wait(20)
    finally:
        for number, process in ((handle, victim), (second, waiting)):
            os.close(number)
            process.kill()
            process.wait(20)


def test_what_runs_inside_writes_nowhere_else_and_waits_for_the_launcher(launcher, tmp_path):
    """Without Landlock on this machine the program must not start at all."""
    import socket
    staging = tmp_path / "job"
    staging.mkdir()
    ours, theirs = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    code = ("import pathlib, sys; pathlib.Path('ran').touch()\n"
            "try: pathlib.Path(sys.argv[1]).touch()\nexcept PermissionError: pathlib.Path('refused').touch()")
    child = subprocess.Popen([sys.executable, "-I", "-S", "-c", launcher.INSIDE.replace("3128", "0"), str(theirs.fileno()), "0",
                              str(staging), sys.executable, "-I", "-c", code, str(tmp_path / "outside")],
                             cwd=staging, stdin=subprocess.DEVNULL, pass_fds=(theirs.fileno(),), stderr=subprocess.PIPE)
    theirs.close()
    ours.settimeout(20)
    with ours:
        ready = ours.recv(16)
        assert not (staging / "ran").exists()
        if ready == b"here":
            ours.sendall(b"go")
        error = child.communicate(timeout=30)[1].decode()
    assert not (tmp_path / "outside").exists()
    if ready:
        assert child.returncode == 0 and (staging / "ran").exists() and (staging / "refused").exists(), error
    else:
        assert child.returncode and "cannot limit writing" in error and not (staging / "ran").exists()


def test_the_manifest_brings_the_whole_worker():
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    modules = {module["name"]: module for module in manifest["modules"] if isinstance(module, dict)}
    lock = json.loads((ROOT / "packaging/quickjs.lock.json").read_text(encoding="utf-8"))
    (source,) = modules["quickjs"]["sources"]
    assert (source["url"], source["sha256"]) == (lock["url"], lock["sha256"])
    build = "\n".join(modules["smoothcast"]["build-commands"])
    for name in ("link_sandbox_flatpak.py", "link_isolation_test.py", "link_egress.py", "task_runtime.py", "scripts/link-sandbox"):
        assert name in build
    assert "--env=TMPDIR=/var/tmp" in manifest["finish-args"]
    wheels = (MANIFEST.parent / "requirements.lock.txt").read_text(encoding="utf-8")
    assert "yt-dlp==" in wheels and "yt-dlp-ejs==" in wheels


@pytest.fixture
def scratch(monkeypatch, tmp_path):
    import tempfile

    import flatpak_scratch
    monkeypatch.setattr(tempfile, "tempdir", None)
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    monkeypatch.setattr(flatpak_scratch, "_held", [])
    yield flatpak_scratch
    for number in flatpak_scratch._held:
        os.close(number)


def test_a_run_has_its_own_temporary_folder_and_the_next_one_clears_it(scratch, tmp_path):
    import tempfile
    (tmp_path / "other").write_text("", encoding="ascii")
    (tmp_path / "smoothcast-run-linkaaaa").symlink_to(tmp_path)
    first = scratch.begin(tmp_path)
    (first / "sc-captions-1").mkdir()
    assert tempfile.gettempdir() == os.environ["TMPDIR"] == str(first)
    assert scratch.clear(tmp_path) == 0 and first.is_dir()          # it still runs
    os.close(scratch._held.pop())                                    # it was killed
    second = scratch.begin(tmp_path)
    assert not first.exists() and second.is_dir()
    assert (tmp_path / "other").exists() and (tmp_path / "smoothcast-run-linkaaaa").is_symlink()


def test_a_folder_stays_while_a_program_of_that_run_still_works(scratch, tmp_path):
    first = scratch.begin(tmp_path)
    child = subprocess.Popen([sys.executable, "-c", "print(1, flush=True); import time; time.sleep(60)"], stdout=subprocess.PIPE)
    try:
        assert child.stdout.readline()
        os.close(scratch._held.pop())
        assert scratch.clear(tmp_path) == 0 and first.is_dir()
    finally:
        child.kill()
        child.communicate(timeout=20)
    assert scratch.clear(tmp_path) == 1 and not first.exists()


def test_a_full_disk_does_not_keep_the_app_from_starting(scratch, monkeypatch, tmp_path):
    def full(*_args, **_kwargs):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(scratch.tempfile, "mkdtemp", full)
    assert scratch.begin(tmp_path) == tmp_path and os.environ["TMPDIR"] == str(tmp_path) and not scratch._held


def test_a_folder_without_its_lock_goes_only_when_it_is_not_new(scratch, tmp_path):
    made = tmp_path / "smoothcast-run-abcd1234"
    made.mkdir()
    assert scratch.clear(tmp_path) == 0
    os.utime(made, (1, 1))
    assert scratch.clear(tmp_path) == 1
