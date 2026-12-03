"""Portable checks for the MSI system-footprint proof (#533); never touches Windows."""
from __future__ import annotations

import json
from pathlib import Path
import sys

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
