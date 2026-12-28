"""Opt-in boot service definitions (#3720): generated text, parse checks, injected runner only."""
from __future__ import annotations

import io
import plistlib
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path, PurePosixPath

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import install_service as svc  # noqa: E402

PY, LAUNCHER = Path("/opt/py thon/bin/python3"), Path("/home/u/.local/opt/SmoothCast/sc.py")


class Runner:
    def __init__(self, code: int = 0):
        self.calls: list[list[str]] = []
        self.code = code

    def __call__(self, command):
        self.calls.append(list(command))
        return self.code


def target(kind, tmp_path, runner=None, monkeypatch=None):
    if monkeypatch is not None:
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    return svc.Target(kind, python=PY, launcher=LAUNCHER, home=tmp_path, runner=runner or Runner(),
                      data_dir=tmp_path / "local", uid=501)


def test_systemd_unit_supervises_foreground_and_never_logs_a_pin():
    unit = svc.systemd_unit(PurePosixPath("/opt/py thon/bin/python3"),
                            PurePosixPath("/home/u/.local/opt/SmoothCast/sc.py"))
    assert 'ExecStart="/opt/py thon/bin/python3" "/home/u/.local/opt/SmoothCast/sc.py" --boot --foreground' in unit
    for line in ("Restart=on-failure", "RestartPreventExitStatus=3", "WantedBy=default.target",
                 "StandardOutput=journal", "KillMode=mixed",
                 "Environment=SMOOTHCAST_NO_BROWSER=1"):
        assert line in unit
    assert "pin" not in unit.lower() and "BOOT_FOREGROUND" not in unit
    assert svc.MARKER in unit and "Restart=always" not in unit


def test_systemd_quoting_escapes_specifiers_and_quotes():
    unit = svc.systemd_unit(PurePosixPath('/p/100%/we"ird$/python'),
                            PurePosixPath("/home/u/.local/opt/SmoothCast/sc.py"))
    assert '"/p/100%%/we\\"ird$$/python"' in unit


def test_launchd_plist_round_trips_and_keeps_alive_only_on_failure(tmp_path):
    plist = plistlib.loads(svc.launchd_plist(PY, LAUNCHER, tmp_path / "s.log"))
    assert plist["ProgramArguments"] == [str(PY), str(LAUNCHER), "--boot", "--foreground"]
    assert plist["KeepAlive"] == {"SuccessfulExit": False} and plist["RunAtLoad"] is True
    assert "SMOOTHCAST_BOOT_FOREGROUND" not in plist["EnvironmentVariables"]
    assert plist["StandardErrorPath"] == str(tmp_path / "s.log")


def test_task_xml_is_utf16_valid_xml_for_the_logon_user_only():
    raw = svc.task_xml(Path(r"C:\Py\python.exe"), Path(r"C:\SC\sc.py"))
    assert raw[:2] in (b"\xff\xfe", b"\xfe\xff")
    root = ET.fromstring(raw.decode("utf-16").split("?>", 1)[1])
    ns = {"t": "http://schemas.microsoft.com/windows/2004/02/mit/task"}
    assert root.find("t:Triggers/t:LogonTrigger", ns) is not None
    assert root.find("t:Principals/t:Principal/t:RunLevel", ns).text == "LeastPrivilege"
    assert root.find("t:Settings/t:RestartOnFailure/t:Count", ns).text == "5"
    arguments = root.find("t:Actions/t:Exec/t:Arguments", ns).text
    assert "BOOT_FOREGROUND" not in arguments and arguments.endswith('sc.py" --boot --foreground"')
    assert svc.MARKER in root.find("t:RegistrationInfo/t:Description", ns).text


@pytest.mark.parametrize("kind", ["systemd", "launchd", "schtasks"])
def test_install_check_remove_cycle_with_injected_runner(kind, tmp_path, monkeypatch):
    runner = Runner()
    t = target(kind, tmp_path, runner, monkeypatch)
    assert t.check() is False
    assert t.install(start=False) == 0
    assert t.check() is True and t.ours() is True
    assert not any("start" in c or "bootstrap" in c or "/Run" in c for c in runner.calls)
    runner.calls.clear()
    assert t.remove() == 0
    assert not t.path.exists() and runner.calls  # unregistered through the manager
    assert t.remove() == 0  # idempotent


def test_systemd_install_enables_without_now_and_start_is_explicit(tmp_path, monkeypatch):
    runner = Runner()
    t = target("systemd", tmp_path, runner, monkeypatch)
    t.install(start=True)
    assert ["systemctl", "--user", "enable", svc.SYSTEMD_NAME] in runner.calls
    assert all("--now" not in c for c in runner.calls)
    assert runner.calls[-1] == ["systemctl", "--user", "start", svc.SYSTEMD_NAME]


def test_foreign_file_is_never_overwritten_or_removed(tmp_path, monkeypatch):
    runner = Runner()
    t = target("systemd", tmp_path, runner, monkeypatch)
    t.path.parent.mkdir(parents=True)
    t.path.write_text("[Service]\nExecStart=/bin/true\n")
    with pytest.raises(RuntimeError):
        t.install(start=False)
    with pytest.raises(RuntimeError):
        t.remove()
    assert t.path.read_text().startswith("[Service]") and runner.calls == []


def test_failed_register_does_not_start(tmp_path, monkeypatch):
    runner = Runner(code=1)
    t = target("systemd", tmp_path, runner, monkeypatch)
    assert t.install(start=True) == 1
    assert all("start" not in c[2:3] for c in runner.calls)


def test_cli_default_prints_and_writes_nothing(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setattr(svc, "detect_platform", lambda: "systemd")
    runner, out = Runner(), io.StringIO()
    code = svc.main(["--launcher", str(LAUNCHER), "--python", str(PY)], runner=runner, out=out)
    assert code == 0 and "Restart=on-failure" in out.getvalue()
    assert not (tmp_path / "config").exists() and runner.calls == []


def test_cli_install_check_remove(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setattr(svc, "detect_platform", lambda: "systemd")
    base = ["--launcher", str(LAUNCHER), "--python", str(PY)]
    runner, out = Runner(), io.StringIO()
    assert svc.main([*base, "--check"], runner=runner, out=out) == 1
    assert svc.main([*base, "--install"], runner=runner, out=out) == 0
    assert "enable-linger" in out.getvalue()
    assert svc.main([*base, "--check"], runner=runner, out=out) == 0
    assert svc.main([*base, "--remove"], runner=runner, out=out) == 0
    assert svc.main([*base, "--check"], runner=runner, out=out) == 1


def test_start_requires_install():
    with pytest.raises(SystemExit):
        svc.main(["--start"], runner=Runner(), out=io.StringIO())


@pytest.mark.skipif(not shutil.which("systemd-analyze"), reason="systemd-analyze unavailable")
def test_generated_unit_passes_systemd_analyze_verify(tmp_path):
    python = Path(sys.executable)
    launcher = tmp_path / "sc.py"
    launcher.write_text("")
    unit = tmp_path / svc.SYSTEMD_NAME
    unit.write_text(svc.systemd_unit(python, launcher))
    result = subprocess.run(["systemd-analyze", "--user", "verify", str(unit)],
                            capture_output=True, text=True, timeout=60)
    problems = [line for line in result.stderr.splitlines()
                if str(unit) in line and "default.target" not in line]
    assert result.returncode == 0 or not problems, result.stderr
