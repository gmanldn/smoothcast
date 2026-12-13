"""Consent and attach-only behaviour; never register a real service."""
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "setup"))   # standalone runs have no earlier test to add it

import first_install  # noqa: E402


def test_decline_persists_and_does_not_enable(tmp_path):
    calls = []
    first_install.offer(tmp_path, "linux", interactive=True,
                        ask=lambda _: "", enable=calls.append)
    assert (tmp_path / first_install.CHOICE).read_text().strip() == "declined"
    first_install.offer(tmp_path, "linux", interactive=True,
                        ask=lambda _: "yes", enable=calls.append)
    assert calls == []


def test_enable_requires_explicit_yes(tmp_path):
    calls = []
    first_install.offer(tmp_path, "linux", interactive=True,
                        ask=lambda _: "yes", enable=calls.append)
    assert calls == [tmp_path]


def test_noninteractive_and_unsupported_platforms_never_enrol(tmp_path):
    calls = []
    for target, interactive in [("linux", False), ("macos", True), ("windows", True)]:
        first_install.offer(tmp_path, target, interactive=interactive,
                            ask=lambda _: "yes", enable=calls.append)
    assert calls == []
    assert not (tmp_path / first_install.CHOICE).exists()


def test_failed_registration_is_not_success(tmp_path):
    def fail(_):
        raise subprocess.CalledProcessError(1, ["fake-service-manager"])
    first_install.offer(tmp_path, "linux", interactive=True,
                        ask=lambda _: "yes", enable=fail)
    assert not (tmp_path / first_install.CHOICE).exists()


def test_registered_launch_is_attach_only(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setenv("PYTHONPATH", "/untrusted/checkout")
    def call(command, **kw):
        calls.append((command, kw))
        return 0
    assert first_install.attach_registered(tmp_path, ["--web-daemon"], call=call) == 0
    command, options = calls[0]
    assert "daemon_launch.attach(" in command[2]
    assert "daemon_launch.main(" not in command[2]
    assert options["env"]["PYTHONPATH"] == str(tmp_path / "src")
    assert options["cwd"] == tmp_path
