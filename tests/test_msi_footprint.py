"""Portable checks for the MSI system-footprint proof (#533); never touches Windows."""
from __future__ import annotations

import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "ci"))
import msi_footprint as fp  # noqa: E402


def snap(**kw):
    return {name: kw.get(name, []) for name in fp.CATEGORIES}


def test_parse_accepts_bare_strings_and_lists_and_missing_categories():
    text = "noise\n" + json.dumps({"services": "a|b", "run_keys": ["z", "y"]})
    got = fp.parse_snapshot(text)
    assert got["services"] == ["a|b"] and got["run_keys"] == ["y", "z"] and got["firewall_rules"] == []


def test_identical_snapshots_have_no_difference():
    assert fp.diff_snapshots(snap(services=["a"]), snap(services=["a"])) == {}


def test_added_and_removed_entries_are_reported_per_category():
    diff = fp.diff_snapshots(snap(firewall_rules=["x"]), snap(firewall_rules=["y"], scheduled_tasks=["\\t"]))
    assert diff == {"firewall_rules": {"added": ["y"], "removed": ["x"]},
                    "scheduled_tasks": {"added": ["\\t"], "removed": []}}


def test_any_entry_naming_the_product_is_flagged_case_insensitively():
    found = fp.mentions_product(snap(run_keys=["HKCU|SMOOTHCAST|c:\\x"], services=["other"]))
    assert found == ["run_keys: HKCU|SMOOTHCAST|c:\\x"]


def test_snapshot_script_covers_every_category_and_never_modifies():
    for name in fp.CATEGORIES:
        assert name in fp.SNAPSHOT_SCRIPT
    for verb in ("Set-", "New-", "Remove-", "Add-"):
        assert verb not in fp.SNAPSHOT_SCRIPT


GOOD = {"exists": True, "install": "C:\\Users\\Zoe\\AppData\\Local\\Programs\\SmoothCast",
        "target": "C:\\Users\\Zoe\\AppData\\Local\\Programs\\SmoothCast\\SmoothCast.exe",
        "workdir": "C:\\Users\\Zoe\\AppData\\Local\\Programs\\SmoothCast\\", "icon": "C:\\x\\SmoothCast.ico,0",
        "target_exists": True}


def test_a_correct_shortcut_has_no_problems_even_with_case_and_trailing_slash_differences():
    assert fp.check_shortcut(GOOD) == []
    assert fp.check_shortcut({**GOOD, "target": GOOD["target"].upper()}) == []


def test_each_shortcut_defect_is_reported():
    assert "not created" in fp.check_shortcut({"exists": False})[0]
    assert any("target is" in p for p in fp.check_shortcut({**GOOD, "target": "C:\\other\\SmoothCastCLI.exe"}))
    assert any("does not exist" in p for p in fp.check_shortcut({**GOOD, "target_exists": False}))
    assert any("working directory" in p for p in fp.check_shortcut({**GOOD, "workdir": "C:\\Windows"}))
    assert any("icon" in p for p in fp.check_shortcut({**GOOD, "icon": ",0"}))


def test_steps_order_puts_the_shortcut_check_between_install_and_uninstall():
    assert fp.STEPS.index("start_menu_shortcut_resolves") == fp.STEPS.index("install_adds_no_system_hook") + 1


# The exact values from the hosted run at a3fd55570: Windows updated Defender while the MSI was being checked.
PLATFORM = "C:\\ProgramData\\Microsoft\\Windows Defender\\Platform\\"
OLD, NEW = "4.18.26100.4-0", "4.18.26110.10-0"
EXES = {"MDCoreSvc": "MpDefenderCoreService.exe", "WdNisSvc": "NisSrv.exe", "WinDefend": "MsMpEng.exe"}


def defender(version, *names):
    return [f'{name}|"{PLATFORM}{version}\\{EXES[name]}"' for name in names or EXES]


def check(monkeypatch, tmp_path, before, installed, removed=None, signature_problems=()):
    """The whole footprint run with only Windows itself replaced."""
    snapshots = iter([snap(**before), snap(**installed), snap(**(installed if removed is None else removed))])
    monkeypatch.setattr(fp.smoke, "require_disposable", lambda *_: None)
    monkeypatch.setattr(fp.smoke, "candidate_from", lambda _: (tmp_path / "a.msi", "0" * 64, "2.8.1"))
    monkeypatch.setattr(fp, "take_snapshot", lambda: next(snapshots))
    monkeypatch.setattr(fp, "msiexec", lambda *_: 0)
    monkeypatch.setattr(fp, "read_shortcut", lambda: GOOD)
    asked = []
    monkeypatch.setattr(fp, "signature_problems", lambda paths: asked.extend(paths) or list(signature_problems),
                        raising=False)
    return fp.run(tmp_path, tmp_path / "report.json", commit="c"), asked


def test_windows_updating_defender_during_the_check_is_not_blamed_on_the_msi(monkeypatch, tmp_path):
    result, asked = check(monkeypatch, tmp_path, {"services": defender(OLD)}, {"services": defender(NEW)})
    assert result["ok"], result["steps"]
    assert set(asked) == {f"{PLATFORM}{NEW}\\{exe}" for exe in EXES.values()}, "each new program's signature is checked"
    assert NEW in result["steps"]["install_adds_no_system_hook"]["detail"], "the update is recorded, not hidden"


@pytest.mark.parametrize("extra", [
    "SmoothCastHelper|C:\\x\\helper.exe",
    "Other|C:\\x\\other.exe",
    f'Other|"{PLATFORM}{NEW}\\MsMpEng.exe"',
])
def test_a_service_added_beside_a_defender_update_still_fails(monkeypatch, tmp_path, extra):
    result, _ = check(monkeypatch, tmp_path, {"services": defender(OLD)}, {"services": [*defender(NEW), extra]})
    assert not result["ok"] and result["steps"]["install_adds_no_system_hook"]["status"] == "fail"
    assert extra.split("|")[0] in result["steps"]["install_adds_no_system_hook"]["detail"]


@pytest.mark.parametrize(("before", "after"), [
    ([], defender(NEW, "MDCoreSvc")),
    (defender(OLD), defender(NEW, "WdNisSvc", "WinDefend")),
    (defender(NEW), defender(OLD)),
    (defender(OLD, "MDCoreSvc"), ['MDCoreSvc|"C:\\x\\MpDefenderCoreService.exe"']),
    (defender(OLD, "MDCoreSvc"), [f'MDCoreSvc|"{PLATFORM}{NEW}\\helper.exe"']),
    (defender(OLD, "MDCoreSvc"), [f'MDCoreSvc|"{PLATFORM}{NEW}\\..\\MpDefenderCoreService.exe"']),
    (defender(OLD, "MDCoreSvc"), [f'MDCoreSvc|"{PLATFORM}{NEW}\\MpDefenderCoreService.exe" --run x']),
    (defender(OLD, "MDCoreSvc"), [*defender(NEW, "MDCoreSvc"), 'MDCoreSvc|"C:\\x\\y.exe"']),
    (['MDCoreSvc|"C:\\x\\MpDefenderCoreService.exe"'], defender(NEW, "MDCoreSvc")),
], ids=["new", "vanished", "older", "other-folder", "other-program", "escaped", "arguments", "twice", "not-defender-before"])
def test_borrowing_a_defender_name_still_fails(monkeypatch, tmp_path, before, after):
    result, _ = check(monkeypatch, tmp_path, {"services": before}, {"services": after})
    assert result["steps"]["install_adds_no_system_hook"]["status"] == "fail"


def test_a_defender_program_microsoft_did_not_sign_fails(monkeypatch, tmp_path):
    result, _ = check(monkeypatch, tmp_path, {"services": defender(OLD)}, {"services": defender(NEW)},
                      signature_problems=["MsMpEng.exe: NotSigned"])
    assert "NotSigned" in result["steps"]["install_adds_no_system_hook"]["detail"]


def test_a_defender_update_during_uninstall_passes_but_a_left_task_does_not(monkeypatch, tmp_path):
    old, new = {"services": defender(OLD)}, {"services": defender(NEW)}
    assert check(monkeypatch, tmp_path, old, old, new)[0]["ok"]
    result, _ = check(monkeypatch, tmp_path, old, old, {**new, "scheduled_tasks": ["\\Left"]})
    assert result["steps"]["uninstall_restores_baseline"]["status"] == "fail"


def test_a_failure_keeps_the_complete_difference_on_disk(monkeypatch, tmp_path):
    check(monkeypatch, tmp_path, {}, {"services": [f"s{n}|{'x' * 200}" for n in range(9)], "startup_files": ["last"]})
    assert "last" in (tmp_path / "msi-footprint-logs" / "install-changes.json").read_text("utf-8")


FACTS = {"path": "p\\MsMpEng.exe", "status": "Valid", "subject": "CN=Microsoft Windows Publisher, O=Microsoft Corporation, C=US",
         "issuer": "CN=Microsoft Windows Production PCA 2011, O=Microsoft Corporation, C=US"}


def test_only_a_valid_microsoft_signature_from_microsofts_own_authority_is_accepted():
    assert fp.check_signatures([FACTS["path"]], [FACTS]) == []
    for wrong in ({"status": "NotSigned"}, {"status": "HashMismatch"}, {"subject": "CN=x, O=Someone, C=US"},
                  {"issuer": "CN=y, O=Another CA, C=US"}, {"subject": None}, {"path": "other"},
                  {"subject": "CN=x, O=Microsoft Corporation Ltd, C=US"}):
        assert fp.check_signatures([FACTS["path"]], [{**FACTS, **wrong}]), wrong
    assert fp.check_signatures([FACTS["path"]], []), "an unanswered path is a problem"
