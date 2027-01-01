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
import bootstrap
import core_process
import daemon_default
import daemon_launch
import daemon_service
import ipc_platform
import launch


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


MINGW = ["mingw_x86_64_ucrt_gnu", 3, 14]


@pytest.fixture
def native(tmp_path, monkeypatch):
    """MSYS2's packages and a venv; ``answer`` is what the two Pythons say about themselves."""
    source, target = tmp_path / "msys2", tmp_path / "venv"
    for name, text in (("psutil/__init__.py", "ready-built"), ("psutil-7.2.2.dist-info/METADATA", "Version: 7.2.2"),
                       ("zeroconf/__init__.py", "")):
        (source / name).parent.mkdir(parents=True)
        (source / name).write_text(text)
    target.mkdir()
    answer = {"native": [MINGW, str(source)], "venv": [MINGW, str(target)], "loads": True}

    def works(_python, _code, *, env=None):
        """What PSUTIL_CHECK finds: both folders, a build that loads, and an accepted version."""
        found = list(target.glob("psutil-7.*.dist-info"))
        return bool(answer["loads"] and (target / "psutil/__init__.py").is_file() and found)
    monkeypatch.setattr(bootstrap, "works", works)

    def run(command, **_kwargs):
        value = answer[command[0]]
        if isinstance(value, Exception):
            raise value
        return subprocess.CompletedProcess(command, 0, stdout=json.dumps(value).encode())
    monkeypatch.setattr(bootstrap.subprocess, "run", run)
    return source, target, answer


def copy():
    return bootstrap.copy_native_psutil(Path("native"), Path("venv"), {})


def test_the_venv_gets_msys2s_ready_built_psutil_and_nothing_else(native):
    _source, target, _answer = native
    assert copy() is True
    assert sorted(p.name for p in target.iterdir()) == ["psutil", "psutil-7.2.2.dist-info"]
    assert (target / "psutil/__init__.py").read_text() == "ready-built"


def test_a_venv_that_has_psutil_is_left_alone(native):
    _source, target, _answer = native
    for name in ("psutil/__init__.py", "psutil-7.0.0.dist-info/METADATA"):
        (target / name).parent.mkdir()
        (target / name).write_text("the venv's own")
    assert copy() is False
    assert (target / "psutil/__init__.py").read_text() == "the venv's own"


@pytest.mark.parametrize("left", [["psutil/__init__.py"], ["psutil/__init__.py", "psutil-5.0.0.dist-info/METADATA"]],
                         ids=["cut off half-way", "too old"])
def test_a_half_copied_or_too_old_psutil_is_replaced(native, left):
    _source, target, _answer = native
    for name in left:
        (target / name).parent.mkdir()
        (target / name).write_text("old")
    assert copy() is True
    assert sorted(p.name for p in target.iterdir()) == ["psutil", "psutil-7.2.2.dist-info"]
    assert (target / "psutil/__init__.py").read_text() == "ready-built"


def test_a_copy_that_does_not_load_is_removed_so_pip_can_install_one(native):
    _source, target, answer = native
    answer["loads"] = False
    assert copy() is False and list(target.iterdir()) == []


@pytest.mark.parametrize("venv_build", [["win-amd64", 3, 14], ["mingw_x86_64_ucrt_gnu", 3, 13]])
def test_a_venv_of_another_python_never_gets_msys2s_build(native, venv_build):
    _source, target, answer = native
    answer["venv"][0] = venv_build
    assert copy() is False and list(target.iterdir()) == []


@pytest.mark.parametrize("reply", [
    [["win-amd64", 3, 14], "x"], [MINGW, "no-such-folder"], [], None, [None, None],
    subprocess.CalledProcessError(1, "python")])
def test_anything_unexpected_leaves_psutil_to_pip(native, reply):
    _source, target, answer = native
    answer["native"] = reply
    assert copy() is False and list(target.iterdir()) == []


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


def test_an_unproven_process_is_not_asked_about_ten_times_a_second(monkeypatch):
    asked, now = [], [100.0]
    monkeypatch.setattr(core_process.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(core_process.subprocess, "run", lambda command, **_k: asked.append(command) or
                        subprocess.CompletedProcess(command, 0, stdout=b"null"))
    ask = core_process.runtime_process_info("venv-python")
    for _ in range(300):  # thirty seconds of polling
        assert ask(77) is None
        now[0] += 0.1
    assert len(asked) <= 16


def test_the_loser_of_a_start_race_uses_the_same_check(monkeypatch, tmp_path):
    """Two quick starts: the second's own daemon leaves, and it must still find the first."""
    class Lost:
        pid = 1

        def poll(self):
            return daemon_launch.ALREADY_RUNNING
    monkeypatch.setattr(daemon_launch, "launch_environment", dict)
    monkeypatch.setattr(daemon_launch, "core_running", lambda: True)
    monkeypatch.setattr(daemon_launch, "read_endpoint", lambda: {"pid": 77, "url": "http://127.0.0.1:50000/"})
    monkeypatch.setattr(core_process, "is_core_process", lambda _pid: False)  # this Python cannot tell
    out = io.StringIO()
    assert daemon_launch.start(["x"], cwd=tmp_path, env={}, quiet=True, out=out, verify=lambda pid: pid == 77,
                               popen=lambda *a, **k: (Lost(), tmp_path / "log")) == 0, out.getvalue()


def test_a_service_start_drops_a_stop_request_left_by_a_killed_one(monkeypatch, tmp_path):
    target = tmp_path / "core.stop"
    daemon_service.request_stop(os.getpid(), path=target)
    monkeypatch.setattr(daemon_service, "stop_request_path", lambda: target)
    seen = []
    daemon_service.run_foreground(lambda *a, **k: seen.append(target.exists()) or 5, ["d"], cwd=tmp_path, env={},
                                  opener=None, quiet=True, install=lambda _cb: lambda: None)
    assert seen == [False]


def test_the_start_after_an_update_passes_the_check_on(monkeypatch, tmp_path):
    given = {}
    monkeypatch.setattr(launch.managed_startup, "adopt_pending", lambda *_a: False)
    monkeypatch.setattr(daemon_launch, "start",
                        lambda *_a, **kwargs: given.update(kwargs) or daemon_launch.ALREADY_RUNNING)
    check = object()
    assert launch.start_managed_daemon(["x"], cwd=tmp_path, env={}, opener=None, quiet=True, pending=("t", "c"),
                                       verify=check) == daemon_launch.ALREADY_RUNNING
    assert given["verify"] is check
