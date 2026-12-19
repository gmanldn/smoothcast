"""Public Linux bootstrap and explicit update consent; no real install or network."""
from pathlib import Path
import json
import os
import shutil
import subprocess
import sys
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "setup"))
sys.path.insert(0, str(ROOT / "src"))

import operator_install


def test_consent_persists_without_changing_existing_settings(tmp_path):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"schema_version": 1, "room_name": "Kitchen",
                                "unknown_setting": {"keep": 1},
                                "auto_update_installed": False}), encoding="utf-8")
    operator_install.persist_update_consent(path)
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["auto_update_installed"] is True
    assert saved["room_name"] == "Kitchen"
    assert saved["unknown_setting"] == {"keep": 1}


def test_consent_creates_fresh_profile(tmp_path):
    path = tmp_path / "profile" / "config.json"
    operator_install.persist_update_consent(path)
    assert json.loads(path.read_text(encoding="utf-8"))["auto_update_installed"] is True


@pytest.mark.parametrize("raw", [
    '{"schema_version":1,"update_channel":"main","auto_update_installed":false}',
    '{"schema_version":999,"auto_update_installed":false}',
    "{broken",
])
def test_consent_refuses_incompatible_profile_without_mutating_it(tmp_path, raw):
    path = tmp_path / "config.json"
    path.write_text(raw, encoding="utf-8")
    with pytest.raises((ValueError, RuntimeError)):
        operator_install.persist_update_consent(path)
    assert path.read_text(encoding="utf-8") == raw


@pytest.mark.parametrize("failed_check", ["is-enabled", "is-active"])
def test_inactive_scheduler_does_not_persist_consent(tmp_path, monkeypatch, failed_check):
    calls = []

    def run(command, **kwargs):
        calls.append(command)
        return SimpleNamespace(returncode=int(command[2] == failed_check))

    monkeypatch.setattr(operator_install.subprocess, "run", run)
    with pytest.raises(RuntimeError, match="timer is not confirmed"):
        operator_install._enable_auto_updates(tmp_path)
    assert calls[-1] == ["systemctl", "--user", failed_check, "--quiet", "smoothcast-update.timer"]
    assert all(command[0] == "systemctl" for command in calls)


def test_confirmed_scheduler_uses_installed_runtime_to_save(tmp_path, monkeypatch):
    calls = []

    def run(command, **kwargs):
        calls.append((command, kwargs))
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(operator_install.subprocess, "run", run)
    operator_install._enable_auto_updates(tmp_path)
    assert [command[2] for command, _ in calls[:2]] == ["is-enabled", "is-active"]
    command, kwargs = calls[2]
    assert command[0] == str(tmp_path / ".venv/bin/python")
    assert "persist_update_consent()" in command[2]
    assert kwargs["cwd"] == tmp_path
    assert kwargs["env"]["PYTHONPATH"] == os.pathsep.join(
        (str(tmp_path / "setup"), str(tmp_path / "src")))


@pytest.fixture
def bootstrap(tmp_path):
    if not sys.platform.startswith("linux") or not shutil.which("bash"):
        pytest.skip("Ubuntu bootstrap shell contract requires Linux Bash")
    tools = tmp_path / "bin"
    tools.mkdir()
    stage = tmp_path / "stage"
    stage.mkdir()
    log = tmp_path / "installer-args"
    git_log = tmp_path / "git-args"

    def stub(name, body):
        p = tools / name
        p.write_text("#!/bin/bash\nset -eu\n" + body + "\n", encoding="utf-8")
        p.chmod(0o700)

    stub("uname", 'echo Linux')
    stub("id", 'echo "${SC_TEST_UID:-1000}"')
    stub("apt-get", 'exit 99')
    stub("sudo", 'exit 99')
    stub("git", """printf '%s\\n' "$@" > "$SC_GIT_LOG"
test -z "${GIT_DIR+x}"
test "$GIT_CONFIG_GLOBAL" = /dev/null
test "$GIT_CONFIG_NOSYSTEM" = 1
mkdir -p "${@: -1}"
exit "${SC_GIT_RC:-0}" """)
    stub("python3", """if [[ "$1" == -c ]]; then exit 0; fi
printf '%s\\n' "$@" > "$SC_INSTALL_LOG"
exit "${SC_INSTALL_RC:-0}" """)
    env = dict(os.environ, PATH=str(tools) + os.pathsep + os.environ["PATH"],
               TMPDIR=str(stage), SC_INSTALL_LOG=str(log), SC_GIT_LOG=str(git_log),
               GIT_DIR="/not-the-repo")
    return SimpleNamespace(env=env, stage=stage, log=log, git_log=git_log)


def launch_bootstrap(bootstrap, *, stdin=subprocess.DEVNULL):
    return subprocess.run(["bash", str(ROOT / "install.sh")], env=bootstrap.env,
                          stdin=stdin, capture_output=True, text=True, timeout=15,
                          check=False)


def test_unattended_bootstrap_delegates_and_never_enables_updates(bootstrap):
    result = launch_bootstrap(bootstrap)
    assert result.returncode == 0, result.stderr
    args = bootstrap.log.read_text(encoding="utf-8").splitlines()
    assert args[0].endswith("/source/sc.py")
    assert args[1:] == ["--install", "--yes"]
    git_args = bootstrap.git_log.read_text(encoding="utf-8").splitlines()
    assert "https://github.com/gmanldn/smoothcast.git" in git_args
    assert git_args[git_args.index("--branch") + 1] == "develop"
    assert list(bootstrap.stage.iterdir()) == []


@pytest.mark.parametrize(("answer", "expected"), [(b"y\n", True), (b"YES\n", True),
                                                   (b"n\n", False), (b"\n", False),
                                                   (b"\x04", False)])
def test_interactive_consent_requires_affirmative_answer(bootstrap, answer, expected):
    import pty

    master, slave = pty.openpty()
    try:
        os.write(master, answer)
        result = launch_bootstrap(bootstrap, stdin=slave)
    finally:
        os.close(slave)
        os.close(master)
    assert result.returncode == 0, result.stderr
    args = bootstrap.log.read_text(encoding="utf-8").splitlines()
    assert args[1:] == (["--install", "--yes", "--auto-updates"] if expected
                        else ["--install", "--yes"])
    assert list(bootstrap.stage.iterdir()) == []


def test_root_install_refused_before_clone(bootstrap):
    bootstrap.env["SC_TEST_UID"] = "0"
    result = launch_bootstrap(bootstrap)
    assert result.returncode != 0
    assert "not root" in result.stderr
    assert not bootstrap.git_log.exists()
    assert not bootstrap.log.exists()


def test_failed_clone_cleans_stage_without_running_installer(bootstrap):
    bootstrap.env["SC_GIT_RC"] = "23"
    result = launch_bootstrap(bootstrap)
    assert result.returncode == 23
    assert not bootstrap.log.exists()
    assert list(bootstrap.stage.iterdir()) == []


def test_failed_installer_cleans_stage_and_propagates_status(bootstrap):
    bootstrap.env["SC_INSTALL_RC"] = "17"
    result = launch_bootstrap(bootstrap)
    assert result.returncode == 17
    assert list(bootstrap.stage.iterdir()) == []
