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


def test_encoded_command_round_trips_without_any_quoting_layer():
    import base64
    text = "'a' + \"b\" ; $x"
    assert base64.b64decode(std.encoded(text)).decode("utf-16-le") == text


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
    import inspect
    source = inspect.getsource(std.run)
    assert 'password = "Sc!" + secrets.token_hex(5) + "Z"' in source
    assert len("Sc!" + "0" * 10 + "Z") == 14
