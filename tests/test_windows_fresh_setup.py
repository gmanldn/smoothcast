"""A Windows computer that never had SmoothCast: what setup downloads, copies and starts."""
from __future__ import annotations

import io
import json
import os
from pathlib import Path
import subprocess
import sys
import time

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "setup"), str(ROOT / "src")]
import bootstrap  # noqa: E402
import core_process  # noqa: E402
import daemon_default  # noqa: E402
import daemon_launch  # noqa: E402
import daemon_service  # noqa: E402
import ipc_platform  # noqa: E402


def release(tag, *names, **extra):
    return {"tag_name": tag, "assets": [{"name": n, "browser_download_url": "https://x/" + n} for n in names], **extra}


def dated(tag, **extra):
    exe = f"msys2-x86_64-{tag.replace('-', '')}.exe"
    return release(tag, exe, exe + ".sha256", exe + ".sig", **extra)


NIGHTLY = release("nightly-x86_64", "msys2-x86_64-latest.exe", "msys2-base-x86_64-latest.sfx.exe")


def test_the_nightly_build_is_never_the_installer():
    exe, checksum = bootstrap.newest_msys2_assets([NIGHTLY, dated("2026-11-20"), dated("2026-12-16")])
    assert (exe["name"], checksum["name"]) == ("msys2-x86_64-20261216.exe", "msys2-x86_64-20261216.exe.sha256")


@pytest.mark.parametrize("newest", [
    release("2026-12-16", "msys2-x86_64-20261216.exe"),            # its checksum is not uploaded yet
    release("2026-12-16", "msys2-x86_64-20261120.exe", "msys2-x86_64-20261120.exe.sha256"),  # not its own date
    dated("2026-12-16", draft=True), dated("2026-12-16", prerelease=True)])
def test_an_unfinished_release_gives_way_to_the_one_before(newest):
    assert bootstrap.newest_msys2_assets([newest, dated("2026-11-20")])[0]["name"] == "msys2-x86_64-20261120.exe"


@pytest.mark.parametrize("releases", [[], [NIGHTLY]])
def test_no_dated_release_is_a_clear_refusal(releases):
    with pytest.raises(bootstrap.SetupError, match="Could not identify the official MSYS2 installer"):
        bootstrap.newest_msys2_assets(releases)


@pytest.fixture
def native(tmp_path, monkeypatch):
    """MSYS2's packages and an empty venv; ``answer`` is what the two Pythons print."""
    source, target = tmp_path / "msys2", tmp_path / "venv"
    for name, text in (("psutil/__init__.py", "ready-built"), ("psutil-7.2.2.dist-info/METADATA", "Version: 7.2.2"),
                       ("zeroconf/__init__.py", "")):
        (source / name).parent.mkdir(parents=True)
        (source / name).write_text(text)
    target.mkdir()
    answer = {"native": ["mingw_x86_64_ucrt_gnu", str(source), ["psutil", "psutil-7.2.2.dist-info"]], "venv": str(target)}
    have = []
    monkeypatch.setattr(bootstrap, "works", lambda python, code, *, env=None: bool(have))

    def run(command, **_kwargs):
        value = answer[command[0]]
        if isinstance(value, Exception):
            raise value
        return subprocess.CompletedProcess(command, 0, stdout=json.dumps(value).encode())
    monkeypatch.setattr(bootstrap.subprocess, "run", run)
    return source, target, answer, have


def test_the_venv_gets_msys2s_ready_built_psutil_and_nothing_else(native):
    _source, target, _answer, _have = native
    assert bootstrap.copy_native_psutil(Path("native"), Path("venv"), {}) is True
    assert sorted(p.name for p in target.iterdir()) == ["psutil", "psutil-7.2.2.dist-info"]
    assert (target / "psutil/__init__.py").read_text() == "ready-built"


def test_a_venv_that_has_psutil_is_left_alone(native):
    _source, target, _answer, have = native
    have.append(True)
    assert bootstrap.copy_native_psutil(Path("native"), Path("venv"), {}) is False
    assert list(target.iterdir()) == []


@pytest.mark.parametrize("reply", [
    ["win-amd64", "x", ["psutil"]], ["mingw_x86_64_ucrt_gnu", "x", []],
    ["mingw_x86_64_ucrt_gnu", "no-such-folder", ["psutil"]], None, subprocess.CalledProcessError(1, "python")])
def test_anything_unexpected_leaves_psutil_to_pip(native, reply):
    _source, target, answer, _have = native
    answer["native"] = reply
    assert bootstrap.copy_native_psutil(Path("native"), Path("venv"), {}) is False
    assert not (target / "psutil").exists()


@pytest.mark.parametrize("windows, pid, expected", [
    (True, 10, True), (True, 20, True), (True, 30, False), (True, 99, False), (False, 10, True), (False, 20, False)])
def test_only_the_started_process_or_its_windows_child_counts(monkeypatch, windows, pid, expected):
    monkeypatch.setattr(ipc_platform, "is_windows", lambda: windows)
    monkeypatch.setattr(ipc_platform, "_windows_parents", lambda: {10: 1, 20: 10, 30: 20})
    assert ipc_platform.started_as(pid, 10) is expected


def test_an_unreadable_process_list_proves_nothing(monkeypatch):
    def denied():
        raise OSError("denied")
    monkeypatch.setattr(ipc_platform, "is_windows", lambda: True)
    monkeypatch.setattr(ipc_platform, "_windows_parents", denied)
    assert ipc_platform.started_as(20, 10) is False


def test_a_daemon_behind_the_venv_launcher_is_announced_not_stopped(monkeypatch, tmp_path):
    class Launcher:
        pid, stopped = os.getpid() + 1, False

        def poll(self):
            return None

        def terminate(self):
            self.stopped = True

        def wait(self, _timeout=None):
            return 0
    launcher, out = Launcher(), io.StringIO()
    monkeypatch.setattr(daemon_launch, "launch_environment", dict)
    monkeypatch.setattr(daemon_launch, "read_endpoint",
                        lambda: {"pid": os.getpid(), "url": "http://127.0.0.1:50000/"})
    monkeypatch.setattr(ipc_platform, "is_windows", lambda: True)
    monkeypatch.setattr(ipc_platform, "_windows_parents", lambda: {os.getpid(): launcher.pid})
    code = daemon_launch.start(["x"], cwd=tmp_path, env={}, quiet=True, out=out, timeout=0.2,
                               popen=lambda *a, **k: (launcher, tmp_path / "log"))
    assert (code, launcher.stopped) == (0, False), out.getvalue()


def test_a_stop_request_for_the_venv_launcher_reaches_the_daemon(monkeypatch, tmp_path):
    target = tmp_path / "run" / "core.stop"
    monkeypatch.setattr(ipc_platform, "is_windows", lambda: True)
    monkeypatch.setattr(ipc_platform, "_windows_parents", lambda: {77: 70, 88: 80})
    daemon_service.request_stop(70, path=target)
    assert daemon_service.consume_stop_request(target, pid=88) is False and target.exists()
    assert daemon_service.consume_stop_request(target, pid=77) is True and not target.exists()


@pytest.mark.skipif(os.name != "nt", reason="only Windows starts a venv's Python as a second process")
def test_a_real_venv_python_is_recognised_by_the_process_we_started(tmp_path):
    subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(tmp_path / "v")], check=True, timeout=120)
    python = next(p for p in (tmp_path / "v/Scripts/python.exe", tmp_path / "v/bin/python.exe") if p.is_file())
    target = tmp_path / "pid"
    code = "import os,sys,time; open(sys.argv[1], 'w').write(str(os.getpid()) + '.'); time.sleep(60)"
    child = subprocess.Popen([str(python), "-c", code, str(target)])
    try:
        deadline = time.monotonic() + 30
        while not (target.is_file() and target.read_text().endswith(".")) and time.monotonic() < deadline:
            time.sleep(0.05)
        pid = int(target.read_text().rstrip("."))
        assert pid != child.pid, "this Python does not start a second process, so the test proves nothing"
        assert ipc_platform.started_as(pid, child.pid)
        assert not ipc_platform.started_as(os.getpid(), child.pid)
    finally:
        child.kill()
        child.wait(10)


@pytest.mark.parametrize("reply, expected", [
    ([True, ["python", "sc_core_daemon.py"]], True), ([False, ["python", "sc_core_daemon.py"]], False),
    ([True, ["python", "other.py"]], False), (None, False), ("nonsense", False)])
def test_a_second_start_without_psutil_asks_smoothcasts_own_python(monkeypatch, tmp_path, reply, expected):
    asked, given = [], {}

    def run(command, **_kwargs):
        asked.append(command)
        return subprocess.CompletedProcess(command, 0, stdout=json.dumps(reply).encode())
    real_is_dir, real_find = Path.is_dir, daemon_default.importlib.util.find_spec
    monkeypatch.setattr(Path, "is_dir", lambda path: path != Path("/proc") and real_is_dir(path))
    monkeypatch.setattr(daemon_default.importlib.util, "find_spec",
                        lambda name, *a: None if name == "psutil" else real_find(name, *a))
    monkeypatch.setattr(core_process.subprocess, "run", run)

    def attach(**kwargs):
        given.update(kwargs)
        return 0
    assert daemon_default.run([daemon_default.BOOT_FLAG], python="venv-python", root=tmp_path, env={},
                              running=lambda: True, attach=attach) == 0
    assert given["verify"](77) is expected
    assert asked[0][0] == "venv-python" and asked[0][-1] == "77"


def test_smoothcasts_own_python_answers_for_a_real_process():
    pytest.importorskip("psutil")
    owned, argv = core_process.runtime_process_info(sys.executable, dict(os.environ))(os.getpid())
    assert owned is True and argv
