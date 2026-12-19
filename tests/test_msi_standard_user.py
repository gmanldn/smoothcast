"""Portable checks for the standard-user MSI run (#532); never creates an account."""
from __future__ import annotations

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "ci"))
import msi_standard_user as std  # noqa: E402


def test_account_is_non_ascii_and_a_valid_local_name_length():
    assert not USER_ASCII(std.USER) and len(std.USER) <= 20


def USER_ASCII(text):
    return text.isascii()


def test_launch_script_quotes_values_and_loads_the_profile():
    script = std.launch_script("p'w", "msiexec.exe", ["/i", "C:\\a b\\x.msi"], 60)
    assert "'p''w'" in script and "'C:\\a b\\x.msi'" in script and "-LoadUserProfile" in script
    assert "'.\\Zoë Ünï'" in script and "WaitForExit(60000)" in script
    assert "-RedirectStandardOutput" in script and "-RedirectStandardError" in script
    assert "-WorkingDirectory" in script and "/" not in script.split("-WorkingDirectory")[1].split("-PassThru")[0]


def test_child_environment_is_pinned_to_the_accounts_own_profile():
    env = std.profile_environment("C:\\Users\\Zoë Ünï")
    for name in ("USERPROFILE", "LOCALAPPDATA", "APPDATA", "TEMP"):
        assert f"$env:{name} = " in env
    assert "'C:\\Users\\Zoë Ünï\\AppData\\Local'" in env


def test_long_scripts_go_through_a_file_never_a_long_command_line(tmp_path, monkeypatch):
    seen = {}

    def fake_run(password, exe, args, *, timeout):
        seen["args"] = args
        seen["text"] = Path(args[-1]).read_text(encoding="utf-8-sig")
        return 0

    monkeypatch.setattr(std, "PUBLIC", str(tmp_path))
    monkeypatch.setattr(std, "run_as_user", fake_run)
    long_script = "'x' * 5000 + ' " + "y" * 3000 + "'"
    assert std.run_script_as_user("pw", long_script, tmp_path / "o.txt", profile="C:\\Users\\Zoë Ünï") == 0
    assert seen["args"][-2] == "-File" and len(" ".join(seen["args"])) < 400
    assert long_script in seen["text"] and "$env:LOCALAPPDATA" in seen["text"]
    assert "Out-File" in seen["text"] and seen["text"].rstrip().endswith("exit $LASTEXITCODE")
    assert "catch" in seen["text"] and "exit 99" in seen["text"]
    assert not list(tmp_path.glob("std-*.ps1"))        # removed afterwards


def test_record_is_green_only_with_every_step_in_order():
    ok = {n: {"status": "pass", "detail": ""} for n in std.STEPS}
    assert std.record(commit="c", version="1", sha256=None, os_build="b", steps=ok)["ok"]
    assert not std.record(commit="c", version="1", sha256=None, os_build="b",
                          steps=dict(list(ok.items())[:2]))["ok"]


def test_refuses_a_machine_that_is_not_disposable_ci(tmp_path, monkeypatch):
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    report = tmp_path / "r" / "x.json"
    assert std.main(["--candidate-dir", str(tmp_path), "--report", str(report)]) == 1
    assert "disposable" in report.read_text(encoding="utf-8")


def test_throwaway_password_fits_net_user_without_a_prompt():
    password = std.throwaway_password()
    assert len(password) == 14  # `net user` prompts for confirmation past 14 characters
    assert password != std.throwaway_password()
    # The fixed frame guarantees upper, lower and symbol; the random hex is the entropy.
    assert password.startswith("Sc!") and password.endswith("Z")
    int(password[3:-1], 16)


import subprocess


def test_installer_policy_is_set_for_the_run_and_the_previous_value_returned(monkeypatch):
    calls = []

    def fake(args, **_kw):
        calls.append(args)
        out = "    DisableMSI    REG_DWORD    0x1\n" if args[1] == "query" else ""
        return subprocess.CompletedProcess(args, 0, out, "")

    monkeypatch.setattr(std.subprocess, "run", fake)
    assert std.set_installer_policy("0") == "1"
    assert calls[-1][1] == "add" and calls[-1][calls[-1].index("/d") + 1] == "0"
